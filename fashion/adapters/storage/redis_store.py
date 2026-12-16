"""Redis: кеш пошуку, історія запитів, швидкість генератора і читача, журнал логів, стан Sentinel."""
import json
import logging
import time
from dataclasses import asdict
from urllib.parse import urlparse

import redis
from redis.sentinel import Sentinel

from fashion.adapters.storage.cluster_nodes import host_name, node_of
from fashion.application.dto import (
    ClusterComponentDto, LogEntryDto, LogLevelDto, ReplicaMemberDto, SearchLogEntryDto,
)
from fashion.application.ports_out import (
    CacheRepository, ClusterStatusRepository, LogStoreRepository, SearchLogRepository,
    WorkerControlRepository,
)


def _parse_sentinel_url(url: str) -> tuple[list[tuple[str, int]], str, int]:
    """sentinel://host1:26379,host2:26379/<ім'я master>/<номер БД>"""
    parsed = urlparse(url)
    hosts = []
    for item in parsed.netloc.split(","):
        host, _, port = item.partition(":")
        hosts.append((host, int(port or 26379)))
    parts = [p for p in parsed.path.split("/") if p]
    return hosts, (parts[0] if parts else "mymaster"), int(parts[1]) if len(parts) > 1 else 0


def redis_sentinel(url: str) -> Sentinel | None:
    if not url.startswith("sentinel://"):
        return None
    hosts, _, _ = _parse_sentinel_url(url)
    return Sentinel(hosts, socket_timeout=1.0, sentinel_kwargs={"socket_timeout": 1.0,
                                                                 "socket_connect_timeout": 1.0})


def redis_client(url: str, sentinel: Sentinel | None = None) -> redis.Redis:
    # Короткі тайм-аути: недоступний кеш не має гальмувати пошук
    options = dict(decode_responses=True, socket_timeout=1.0, socket_connect_timeout=1.0,
                   health_check_interval=30)
    if url.startswith("sentinel://"):
        # Адреса master береться в сентинелів при кожному новому з'єднанні: після failover
        # клієнт сам переходить на нового master
        _, master, db = _parse_sentinel_url(url)
        return (sentinel or redis_sentinel(url)).master_for(master, db=db, **options)
    return redis.Redis.from_url(url, **options)


class _RedisRepository:
    def __init__(self, client: redis.Redis):
        self._redis = client
        self._log = logging.getLogger("fashion.db.redis")

    def _timed(self, name: str, started: float) -> None:
        if self._log.isEnabledFor(logging.DEBUG):
            pool = self._redis.connection_pool
            self._log.debug("%s -> %s %.2f мс", name,
                            getattr(pool, "service_name", None) or pool.connection_kwargs.get("host"),
                            (time.perf_counter() - started) * 1000)


class RedisCacheRepository(_RedisRepository, CacheRepository):
    """Кеш не критичний: якщо Redis недоступний, get повертає промах, put нічого не робить."""
    def get(self, key: str) -> dict | None:
        started = time.perf_counter()
        try:
            raw = self._redis.get(key)
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, кеш пропущено: %s", error)
            return None
        self._timed(f"GET {key} ({'hit' if raw else 'miss'})", started)
        return json.loads(raw) if raw else None

    def put(self, key: str, value: dict, ttl_seconds: int = 60) -> None:
        started = time.perf_counter()
        try:
            self._redis.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ttl_seconds)
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, результат не закешовано: %s", error)
            return
        self._timed(f"SET {key}", started)

    def invalidate(self, prefix: str) -> None:
        try:
            keys = list(self._redis.scan_iter(match=f"{prefix}*", count=1000))
            for start in range(0, len(keys), 500):
                self._redis.unlink(*keys[start:start + 500])
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, кеш не скинуто (застаріє за TTL): %s", error)


class RedisSearchLogRepository(_RedisRepository, SearchLogRepository):
    KEY = "stats:searches"
    KEEP = 100

    def record(self, entry: SearchLogEntryDto) -> None:
        try:
            self._redis.pipeline().lpush(self.KEY, json.dumps(asdict(entry), ensure_ascii=False)) \
                .ltrim(self.KEY, 0, self.KEEP - 1).execute()
        except redis.RedisError as error:
            self._log.warning("Статистику пошуку не записано: %s", error)

    def recent(self, limit: int = 20) -> list[SearchLogEntryDto]:
        try:
            rows = self._redis.lrange(self.KEY, 0, limit - 1)
        except redis.RedisError as error:
            self._log.warning("Статистика пошуку недоступна: %s", error)
            return []
        return [SearchLogEntryDto(**json.loads(row)) for row in rows]


class RedisWorkerControlRepository(_RedisRepository, WorkerControlRepository):
    """control:<воркер>:rate — цільова швидкість; stats:<воркер> — лічильники (HINCRBY);
    stats:<воркер>:latency — останні 1000 затримок, мс."""
    LATENCY_KEEP = 1000

    def get_rate(self, worker: str) -> float | None:
        value = self._redis.get(f"control:{worker}:rate")
        return float(value) if value is not None else None

    def set_rate(self, worker: str, rate: float) -> None:
        self._redis.set(f"control:{worker}:rate", rate)

    def add_counters(self, worker: str, values: dict[str, int]) -> None:
        pipeline = self._redis.pipeline()
        for name, value in values.items():
            pipeline.hincrby(f"stats:{worker}", name, value)
        pipeline.execute()

    def counters(self, worker: str) -> dict[str, int]:
        return {k: int(v) for k, v in self._redis.hgetall(f"stats:{worker}").items()}

    def add_latencies(self, worker: str, values_ms: list[float]) -> None:
        key = f"stats:{worker}:latency"
        self._redis.pipeline().lpush(key, *[round(v, 3) for v in values_ms]) \
            .ltrim(key, 0, self.LATENCY_KEEP - 1).execute()

    def latencies(self, worker: str) -> list[float]:
        return [float(v) for v in self._redis.lrange(f"stats:{worker}:latency", 0, -1)]


class RedisClusterStatusRepository(ClusterStatusRepository):
    """Master і репліки — за даними Sentinel; сентинели — пінгом кожного."""
    def __init__(self, sentinel: Sentinel, master: str):
        self._sentinel = sentinel
        self._master = master

    def status(self) -> list[ClusterComponentDto]:
        sentinels = []
        for client in self._sentinel.sentinels:
            host = host_name(client.connection_pool.connection_kwargs.get("host", "?"))
            try:
                client.ping()
                sentinels.append(ReplicaMemberDto(host, node_of(host), "SENTINEL", True))
            except redis.RedisError:
                sentinels.append(ReplicaMemberDto(host, node_of(host), "DOWN", False))
        alive_sentinels = sum(s.healthy for s in sentinels)
        try:
            master_host, master_port = self._sentinel.discover_master(self._master)
            replicas = self._sentinel.discover_slaves(self._master)
        except redis.RedisError as error:
            return [ClusterComponentDto("redis", "redis", "down", f"master не визначено: {error}"[:200], sentinels)]
        master_host = host_name(master_host)
        members = [ReplicaMemberDto(f"{master_host}:{master_port}", node_of(master_host), "master", True)]
        members += [ReplicaMemberDto(f"{host_name(h)}:{p}", node_of(h), "replica", True) for h, p in replicas]
        known = {"redis", "redis-replica", "redis-replica-2"} - {m.host.split(":")[0] for m in members}
        members += [ReplicaMemberDto(f"{h}:6379", node_of(h), "DOWN", False) for h in sorted(known)]
        healthy = all(m.healthy for m in members) and alive_sentinels == len(sentinels)
        detail = (f"master {master_host}, реплік {len(replicas)}, сентинелів {alive_sentinels} з {len(sentinels)} "
                  f"(кворум failover — 2)")
        return [ClusterComponentDto("redis", "redis", "ok" if healthy else "degraded", detail,
                                    members + sentinels)]


class RedisLogStoreRepository(LogStoreRepository):
    """logs:stream — журнал (останні CAPACITY записів), control:log-levels — рівні з інтерфейсу,
    logs:services — час останнього сигналу процесів. Сам не логує, щоб не зациклитись."""
    STREAM = "logs:stream"
    LEVELS = "control:log-levels"
    SERVICES = "logs:services"
    CAPACITY = 50_000

    def __init__(self, client: redis.Redis):
        self._redis = client

    def append(self, service: str, records: list[dict]) -> None:
        pipeline = self._redis.pipeline(transaction=False)
        for r in records:
            pipeline.xadd(self.STREAM, {"t": r["at"], "l": r["level"], "s": service, "n": r["logger"],
                                        "m": r["message"]},
                          maxlen=self.CAPACITY, approximate=True)
        pipeline.hset(self.SERVICES, service, time.time())
        pipeline.execute()

    @staticmethod
    def _entry(raw_id: str, f: dict) -> LogEntryDto:
        return LogEntryDto(id=raw_id, at=float(f.get("t", 0)), level=f.get("l", "INFO"),
                           service=f.get("s", "?"), logger=f.get("n", ""), message=f.get("m", ""))

    def read(self, newer_than: str | None = None, older_than: str | None = None,
             since_ms: int | None = None, count: int = 1000, newest_first: bool = True) -> list[LogEntryDto]:
        if newest_first:
            rows = self._redis.xrevrange(self.STREAM, max=f"({older_than}" if older_than else "+",
                                         min=str(since_ms) if since_ms else "-", count=count)
        else:
            rows = self._redis.xrange(self.STREAM, min=f"({newer_than}" if newer_than else "-",
                                      max="+", count=count)
        return [self._entry(i, f) for i, f in rows]

    def last_id(self) -> str | None:
        rows = self._redis.xrevrange(self.STREAM, count=1)
        return rows[0][0] if rows else None

    def length(self) -> int:
        return int(self._redis.xlen(self.STREAM))

    def capacity(self) -> int:
        return self.CAPACITY

    def levels(self) -> list[LogLevelDto]:
        result = []
        for key, level in self._redis.hgetall(self.LEVELS).items():
            service, _, logger = key.partition("|")
            result.append(LogLevelDto(logger=logger, level=level, service=service))
        return result

    def set_level(self, level: LogLevelDto) -> None:
        self._redis.hset(self.LEVELS, f"{level.service}|{level.logger}", level.level)

    def clear_level(self, logger: str, service: str = "*") -> None:
        self._redis.hdel(self.LEVELS, f"{service}|{logger}")

    def services(self) -> dict[str, float]:
        return {k: float(v) for k, v in self._redis.hgetall(self.SERVICES).items()}
