"""MongoDB: статистика сховища, запити напряму до шардів, стан реплік."""
import logging
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import pymongo
from pymongo import MongoClient, ReadPreference
from pymongo.errors import PyMongoError

from fashion.adapters.storage.cluster_nodes import node_of
from fashion.adapters.storage.mongo import is_sharded_cluster, mongo_client
from fashion.application.dto import (
    ClusterComponentDto, ReplicaMemberDto, ShardDistributionDto, ShardMapResultDto,
)
from fashion.application.errors import DependencyUnavailableError
from fashion.application.ports_out import (
    ClusterStatusRepository, ShardQueryRepository, StorageStatsRepository,
)


log = logging.getLogger("fashion.db.mongo")


def _short(error: Exception) -> str:
    """Перший рядок помилки драйвера без довгого переліку серверів топології."""
    return str(error).split(", Timeout:")[0].split(", full error")[0][:200]


class MongoStorageStatsRepository(StorageStatsRepository):
    """estimatedDocumentCount: лічильник з метаданих кожного шарду, без сканування документів."""
    COLLECTIONS = ("designers", "brands", "collections", "garments")

    def __init__(self, db):
        self._db = db

    def document_counts(self) -> dict[str, int]:
        return {name: self._db[name].estimated_document_count() for name in self.COLLECTIONS}


class MongoShardQueryRepository(ShardQueryRepository):
    """Запити безпосередньо до кожного шарду (в обхід mongos) — map-фаза map-reduce.
    Читання йде з вторинних членів набору (secondaryPreferred): аналітика не навантажує
    первинні вузли, що приймають запис."""
    MAP_PIPELINE = [{"$group": {"_id": {"material": "$material", "type": "$type"},
                                "count": {"$sum": 1}}}]
    ROUTER_PIPELINE = [{"$group": {"_id": "$material", "count": {"$sum": 1}}}]
    COLLECTIONS = ("designers", "brands", "collections", "garments")

    def __init__(self, client: MongoClient, db_name: str):
        self._client = client
        self._db_name = db_name
        self._shard_clients: list[tuple[str, str, MongoClient]] | None = None
        self._lock = threading.Lock()

    def _shards(self) -> list[tuple[str, str, MongoClient]]:
        with self._lock:
            if self._shard_clients is None:
                if is_sharded_cluster(self._client):
                    shards = []
                    for shard in self._client.admin.command("listShards")["shards"]:
                        replica_set, hosts = shard["host"].split("/", 1)
                        shard_client = mongo_client(f"mongodb://{hosts}/?replicaSet={replica_set}",
                                                    serverSelectionTimeoutMS=3_000,
                                                    readPreference="secondaryPreferred")
                        shards.append((shard["_id"], hosts, shard_client))
                    self._shard_clients = shards
                else:  # окремий mongod: увесь набір даних — один «шард»
                    host, port = self._client.address
                    self._shard_clients = [("standalone", f"{host}:{port}", self._client)]
            return self._shard_clients

    def _map_on_shard(self, shard: str, hosts: str, client: MongoClient) -> ShardMapResultDto:
        """Map на одному шарді. Читання — з будь-якого живого члена набору (secondaryPreferred),
        тож шард відповідає, доки живий хоч один з трьох членів (навіть без первинного).
        Якщо не відповідає жоден — шард позначається недоступним, а не валить увесь запит."""
        started = time.perf_counter()
        counts: dict[str, dict[str, int]] = defaultdict(dict)
        documents = 0
        try:
            cursor = client[self._db_name]["garments"].aggregate(self.MAP_PIPELINE)
            for row in cursor:
                counts[row["_id"]["material"]][row["_id"]["type"]] = row["count"]
                documents += row["count"]
        except PyMongoError as error:
            log.warning("Map-reduce: шард %s недоступний (%s)", shard, type(error).__name__)
            return ShardMapResultDto(shard, hosts, {}, 0, round((time.perf_counter() - started) * 1000, 2),
                                     available=False, error=_short(error))
        elapsed_ms = (time.perf_counter() - started) * 1000
        address = cursor.address if hasattr(cursor, "address") and cursor.address else None
        host = f"{address[0]}:{address[1]}" if address else hosts
        return ShardMapResultDto(shard, host, dict(counts), documents, round(elapsed_ms, 2))

    def map_garment_materials(self) -> list[ShardMapResultDto]:
        shards = self._shards()
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:  # шарди опитуються паралельно
            return list(pool.map(lambda shard: self._map_on_shard(*shard), shards))

    ROUTER_TIMEOUT_S = 3.0

    def aggregate_garment_materials_via_router(self) -> dict[str, int]:
        """Контрольна агрегація через mongos. На відміну від map напряму, mongos вимагає, щоб
        шард мав актуальні метадані маршрутизації; член, що лишився сам і щойно перезапустився,
        без первинного вузла не може їх оновити, і mongos чекає до ~150 с. Тому — дедлайн."""
        try:
            with pymongo.timeout(self.ROUTER_TIMEOUT_S):
                rows = list(self._client[self._db_name]["garments"].aggregate(self.ROUTER_PIPELINE))
        except PyMongoError as error:
            raise DependencyUnavailableError(f"mongos: {_short(error)}") from error
        return {row["_id"]: row["count"] for row in rows}

    def _count_on_shard(self, shard: str, hosts: str, client: MongoClient) -> ShardDistributionDto:
        try:
            return ShardDistributionDto(shard, hosts, {name: client[self._db_name][name].count_documents({})
                                                       for name in self.COLLECTIONS})
        except PyMongoError as error:
            return ShardDistributionDto(shard, hosts, {}, available=False, error=_short(error))

    def document_distribution(self) -> list[ShardDistributionDto]:
        shards = self._shards()
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            return list(pool.map(lambda shard: self._count_on_shard(*shard), shards))


class MongoClusterStatusRepository(ClusterStatusRepository):
    """Стан наборів реплік (config-сервери і шарди) та маршрутизаторів mongos.
    replSetGetStatus виконується на будь-якому доступному члені (readPreference nearest),
    тож стан видно й тоді, коли первинного вузла немає."""
    def __init__(self, client: MongoClient, mongos_hosts: list[str]):
        self._client = client
        self._mongos_hosts = mongos_hosts
        self._clients: dict[str, MongoClient] = {}
        self._lock = threading.Lock()

    def _client_for(self, key: str, uri: str) -> MongoClient:
        with self._lock:
            if key not in self._clients:
                self._clients[key] = MongoClient(uri, serverSelectionTimeoutMS=2_000, connectTimeoutMS=1_000,
                                                 socketTimeoutMS=3_000, uuidRepresentation="standard")
            return self._clients[key]

    def _replica_set(self, name: str, connection: str) -> ClusterComponentDto:
        replica_set, hosts = connection.split("/", 1)
        client = self._client_for(name, f"mongodb://{hosts}/?replicaSet={replica_set}&readPreference=nearest")
        try:
            status = client.admin.command("replSetGetStatus", read_preference=ReadPreference.NEAREST)
        except PyMongoError as error:
            members = [ReplicaMemberDto(h, node_of(h), "DOWN", False) for h in hosts.split(",")]
            return ClusterComponentDto(name, "mongo-rs", "down", f"жоден член не відповідає: {error}"[:200], members)
        primary = next((m for m in status["members"] if m["stateStr"] == "PRIMARY"), None)
        members = []
        for m in status["members"]:
            healthy = m.get("health", 0) == 1 and m["stateStr"] in ("PRIMARY", "SECONDARY")
            lag = None
            if primary and healthy and m.get("optimeDate") and primary.get("optimeDate"):
                lag = round(max(0.0, (primary["optimeDate"] - m["optimeDate"]).total_seconds()), 1)
            state = m["stateStr"] if m.get("health", 0) == 1 else "DOWN"
            members.append(ReplicaMemberDto(m["name"], node_of(m["name"]), state, healthy, lag,
                                            detail=f"синхронізується з {m['syncSourceHost']}" if m.get("syncSourceHost") else ""))
        alive = sum(m.healthy for m in members)
        status_name = "down" if primary is None else ("ok" if alive == len(members) else "degraded")
        detail = (f"первинний: {primary['name']}, живих {alive} з {len(members)}" if primary
                  else f"немає первинного вузла (живих {alive} з {len(members)}): запис неможливий")
        return ClusterComponentDto(name, "mongo-rs", status_name, detail, members)

    def _mongos(self) -> ClusterComponentDto:
        members = []
        for host in self._mongos_hosts:
            client = self._client_for(f"mongos:{host}", f"mongodb://{host}/?directConnection=true")
            try:
                client.admin.command("ping")
                members.append(ReplicaMemberDto(host, node_of(host), "UP", True))
            except PyMongoError:
                members.append(ReplicaMemberDto(host, node_of(host), "DOWN", False))
        alive = sum(m.healthy for m in members)
        return ClusterComponentDto("mongos", "mongos", "ok" if alive == len(members) else
                                   ("degraded" if alive else "down"),
                                   f"маршрутизаторів доступно {alive} з {len(members)}", members)

    def status(self) -> list[ClusterComponentDto]:
        shard_map = self._client.admin.command("getShardMap")["map"]
        sets = [("cfgrs", shard_map["config"])] + sorted(
            (name, conn) for name, conn in shard_map.items() if name != "config" and "/" in conn
            and name == conn.split("/", 1)[0])
        with ThreadPoolExecutor(max_workers=len(sets)) as pool:
            components = list(pool.map(lambda item: self._replica_set(*item), sets))
        return [self._mongos()] + components
