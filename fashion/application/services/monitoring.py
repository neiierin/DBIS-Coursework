"""Панель керування і стан кластера: швидкість запису/читання, репліки, вузли."""
import logging
import os
import socket
import statistics
import threading
import time
from collections import deque

from fashion.application.dto import (
    ClusterComponentDto, ClusterStatusDto, MonitorStatsDto, RateSampleDto, WorkerRatesDto,
)
from fashion.application.ports_out import (
    ClusterStatusRepository, MemoryProbe, StorageStatsRepository, WorkerControlRepository,
)
from fashion.application.services.projection import NO_PROJECTION, ReadModelProjector
from fashion.application.services.search import SearchStatisticsService


log = logging.getLogger("fashion.services")


class ClusterStatusService:
    """Зводить стан реплік усіх сховищ: який член набору первинний, хто відстає, хто недоступний,
    і скільки змін чекає в черзі проєкцій. Опитування — паралельне, з короткими тайм-аутами:
    сторінка стану має відкриватися саме тоді, коли частина кластера лежить."""
    def __init__(self, sources: list[ClusterStatusRepository], projector: ReadModelProjector):
        self._sources = sources
        self._projector = projector

    def status(self) -> ClusterStatusDto:
        from concurrent.futures import ThreadPoolExecutor
        started = time.perf_counter()

        def collect(source: ClusterStatusRepository) -> list[ClusterComponentDto]:
            try:
                return source.status()
            except Exception as error:  # noqa: BLE001
                return [ClusterComponentDto(type(source).__name__, "unknown", "down", str(error)[:200])]
        with ThreadPoolExecutor(max_workers=max(1, len(self._sources))) as pool:
            components = [c for part in pool.map(collect, self._sources) for c in part]
        nodes = sorted({m.node for c in components for m in c.members if m.node})
        return ClusterStatusDto(
            components=components, nodes=nodes, outbox_pending=self._projector.pending(),
            served_by=os.getenv("HOSTNAME") or socket.gethostname(),
            took_ms=round((time.perf_counter() - started) * 1000, 1))


class MonitoringService:
    """Цільові швидкості воркерів (через Redis) і статистика в реальному часі.

    Швидкість запису рахується з кількості документів у MongoDB (запит до БД),
    а не зі слів генератора: так видно, що дані справді доходять до сховища.
    """
    WORKERS = ("generator", "reader")
    MAX_RATES = {"generator": 5000.0, "reader": 2000.0}
    HISTORY_SIZE = 120
    MIN_SAMPLE_SECONDS = 0.5

    def __init__(self, control: WorkerControlRepository, storage: StorageStatsRepository,
                 search_statistics: SearchStatisticsService,
                 projector: ReadModelProjector | None = None, memory: MemoryProbe | None = None):
        self._control = control
        self._memory = memory
        self._storage = storage
        self._search_statistics = search_statistics
        self._projector = projector or NO_PROJECTION
        self._lock = threading.Lock()
        self._previous: tuple[float, int, int, int] | None = None  # час, у БД, згенеровано, прочитано
        self._history: deque[RateSampleDto] = deque(maxlen=self.HISTORY_SIZE)
        self._sampler: threading.Thread | None = None
        self._snapshot: tuple | None = None   # останні виміряні значення (counts, ms, лічильники)
        self._stopped = threading.Event()

    def get_rates(self) -> WorkerRatesDto:
        return WorkerRatesDto(**{w: self._control.get_rate(w) or 0.0 for w in self.WORKERS})

    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto:
        for worker, rate in (("generator", generator), ("reader", reader)):
            if rate is None:
                continue
            if not 0 <= rate <= self.MAX_RATES[worker]:
                raise ValueError(f"{worker}: швидкість має бути від 0 до {self.MAX_RATES[worker]:.0f}")
            self._control.set_rate(worker, float(rate))
            log.info("Нова цільова швидкість %s: %s/с", worker, rate)
        return self.get_rates()

    def start_sampler(self, interval_seconds: float = 1.0) -> threading.Thread:
        """Фоновий потік: раз на секунду запитує кількість документів у MongoDB і лічильники
        воркерів. Історія швидкостей є одразу, а скільки б вкладок не було відкрито,
        до БД іде один запит кількості за секунду."""
        def loop():
            while not self._stopped.is_set():
                try:
                    self._sample()
                except Exception as error:  # noqa: BLE001 — БД недоступна: пробуємо наступної секунди
                    if not self._stopped.is_set():
                        log.warning("Статистику не оновлено: %s", error)
                self._stopped.wait(interval_seconds)
        thread = threading.Thread(target=loop, name="monitor-sampler", daemon=True)
        thread.start()
        self._sampler = thread
        return thread

    def stop(self) -> None:
        """Зупинка процесу: фоновий вимір завершується до закриття клієнтів БД."""
        self._stopped.set()

    def _sample(self) -> tuple:
        started = time.perf_counter()
        counts = self._storage.document_counts()
        count_ms = (time.perf_counter() - started) * 1000
        generator = self._control.counters("generator")
        reader = self._control.counters("reader")
        now = time.time()
        with self._lock:
            current = (now, sum(counts.values()), generator.get("generated", 0), reader.get("reads", 0))
            if self._previous is None:
                self._previous = current
            elif now - self._previous[0] >= self.MIN_SAMPLE_SECONDS:
                elapsed = now - self._previous[0]
                rates = [max(0.0, (c - p) / elapsed) for c, p in zip(current[1:], self._previous[1:])]
                self._history.append(RateSampleDto(at=round(now, 3), write_rate=round(rates[0], 1),
                                                   generated_rate=round(rates[1], 1),
                                                   read_rate=round(rates[2], 1)))
                self._previous = current
            self._snapshot = (counts, count_ms, generator, reader)
        log.debug("Статистика: у БД %d документів (запит %.1f мс)", current[1], count_ms)
        return self._snapshot

    def stats(self) -> MonitorStatsDto:
        if self._sampler is None or self._snapshot is None:
            self._sample()   # без фонового потоку — вимір на запит
        with self._lock:
            counts, count_ms, generator, reader = self._snapshot
            now = time.time()
            last = self._history[-1] if self._history else RateSampleDto(now, 0.0, 0.0, 0.0)
            history = list(self._history)
        saved_total = sum(counts.values())

        reads = reader.get("reads", 0)
        return MonitorStatsDto(
            rates=self.get_rates(),
            generated_total=generator.get("generated", 0),
            generator_failed=generator.get("failed", 0),
            saved_total=saved_total,
            saved_by_collection=dict(counts),
            count_ms=round(count_ms, 2),
            write_rate=last.write_rate,
            generated_rate=last.generated_rate,
            reads_total=reads,
            read_rate=last.read_rate,
            read_errors=reader.get("errors", 0),
            read_skipped=reader.get("skipped", 0),
            read_repeat_share=round(reader.get("repeats", 0) / reads, 3) if reads else 0.0,
            read_latency_ms=self._latency_summary(self._control.latencies("reader")),
            history=history,
            recent_searches=self._search_statistics.recent(15),
            outbox_pending=self._projector.pending(),
            memory_available_mb=self._memory.available_mb() if self._memory else None,
            memory_pause_below_mb=self._memory.pause_below_mb if self._memory else None,
            generator_memory_pauses=generator.get("memory_pauses", 0),
        )

    @staticmethod
    def _latency_summary(values: list[float]) -> dict[str, float]:
        if not values:
            return {"avg": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
        ordered = sorted(values)
        return {
            "avg": round(statistics.fmean(ordered), 2),
            "p50": round(ordered[len(ordered) // 2], 2),
            "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
            "max": round(ordered[-1], 2),
        }

    def target_rate(self, worker: str) -> float | None:
        return self._control.get_rate(worker)

    def report(self, worker: str, counters: dict[str, int], latencies_ms: list[float] | None = None) -> None:
        if counters:
            self._control.add_counters(worker, counters)
        if latencies_ms:
            self._control.add_latencies(worker, latencies_ms)
