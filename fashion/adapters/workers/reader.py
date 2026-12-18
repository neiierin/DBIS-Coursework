"""Фонове («тіньове») читання: імітує відвідувачів, що відкривають картки колекцій і брендів."""
import logging
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pymongo

from fashion.application.ports_in import BrandUseCase, CollectionUseCase, WorkerUseCase


class ShadowReader:
    """Імітує відвідувачів: відкриває картки колекцій (MongoDB) і брендів (MongoDB + Neo4j)
    з частотою, яку задає панель керування. Повтори не перевищують ~10% (вимога — до 20%):
    нові id беруться випадковою вибіркою з БД, повтор — з уже прочитаних у цьому раунді."""
    TICK_SECONDS = 0.05
    CONTROL_POLL_SECONDS = 0.5
    REPORT_SECONDS = 1.0
    REPEAT_PROBABILITY = 0.10
    MAX_REPEAT_SHARE = 0.20
    BRAND_SHARE = 0.3
    SAMPLE_SIZE = 500
    READ_TIMEOUT_S = 5.0

    def __init__(self, collections: CollectionUseCase, brands: BrandUseCase, workers: WorkerUseCase,
                 threads: int = 16, seed: int | None = None):
        self._collections = collections
        self._brands = brands
        self._workers = workers
        self._threads = threads
        self._random = random.Random(seed)
        self._lock = threading.Lock()
        self._fresh: list[UUID] = []
        self._seen: list[UUID] = []
        self._seen_set: set[UUID] = set()
        self._brand_ids: list[UUID] = []
        self._counters: Counter[str] = Counter()
        self._latencies: list[float] = []
        self._in_flight = 0
        self._log = logging.getLogger("fashion.reader")

    def run(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        pool = ThreadPoolExecutor(max_workers=self._threads, thread_name_prefix="reader")
        rate, done = 0.0, 0
        window_start = last_poll = last_report = time.monotonic() - self.CONTROL_POLL_SECONDS
        self._log.info("Фоновий читач запущено (%d потоків)", self._threads)
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now - last_poll >= self.CONTROL_POLL_SECONDS:
                    last_poll = now
                    new_rate = self._target_rate(rate)
                    if new_rate != rate:
                        self._log.info("Швидкість читання: %s -> %s читань/с", rate, new_rate)
                        rate, window_start, done = new_rate, now, 0
                if now - last_report >= self.REPORT_SECONDS:
                    last_report = now
                    self._report()
                if rate <= 0:
                    stop.wait(self.CONTROL_POLL_SECONDS)
                    continue
                due = int(rate * (now - window_start)) - done
                if due <= 0:
                    stop.wait(self.TICK_SECONDS)
                    continue
                for _ in range(due):
                    with self._lock:
                        if self._in_flight >= self._threads * 4:   # БД не встигає — не накопичуємо черги
                            self._counters["skipped"] += 1
                            continue
                        self._in_flight += 1
                    pool.submit(self._read_one)
                done += due
                if due > rate:  # відставання більше секунди — скидаємо вікно
                    window_start, done = time.monotonic(), 0
        finally:
            pool.shutdown(wait=True)
            self._report()
            self._log.info("Фоновий читач зупинено")

    def _target_rate(self, fallback: float) -> float:
        try:
            rate = self._workers.target_rate("reader")
        except Exception as error:  # noqa: BLE001
            self._log.warning("Швидкість читання з панелі керування недоступна: %s", error)
            return fallback
        return rate or 0.0

    def _next_id(self) -> tuple[UUID | None, bool]:
        with self._lock:
            reads = self._counters["reads"]
            can_repeat = self._seen and (self._counters["repeats"] + 1) / (reads + 1) <= self.MAX_REPEAT_SHARE
            if can_repeat and self._random.random() < self.REPEAT_PROBABILITY:
                return self._random.choice(self._seen), True
            if not self._fresh:
                sample = self._collections.sample_collection_ids(self.SAMPLE_SIZE)
                self._fresh = [i for i in sample if i not in self._seen_set]
                if not self._fresh and sample:   # усе вже прочитано — новий раунд
                    self._seen.clear()
                    self._seen_set.clear()
                    self._fresh = sample
            if not self._fresh:
                return None, False
            collection_id = self._fresh.pop()
            self._seen.append(collection_id)
            self._seen_set.add(collection_id)
            return collection_id, False

    def _read_one(self) -> None:
        # Дедлайн звернень до MongoDB (CSOT): завислий шард не займає потоки читача хвилинами
        with pymongo.timeout(self.READ_TIMEOUT_S):
            self._read_one_timed()

    def _read_one_timed(self) -> None:
        started = time.perf_counter()
        try:
            if self._brand_ids and self._random.random() < self.BRAND_SHARE:
                with self._lock:
                    brand_id = self._random.choice(self._brand_ids)
                self._brands.get_brand(brand_id)            # MongoDB + граф Neo4j
                repeat = False
            else:
                collection_id, repeat = self._next_id()
                if collection_id is None:
                    return
                card = self._collections.get_collection(collection_id)  # MongoDB (кілька шардів)
                with self._lock:
                    if len(self._brand_ids) < 5000:
                        self._brand_ids.append(card.brand.id)
            elapsed_ms = (time.perf_counter() - started) * 1000
            with self._lock:
                self._counters["reads"] += 1
                self._counters["repeats"] += int(repeat)
                self._latencies.append(elapsed_ms)
        except Exception as error:  # noqa: BLE001 — помилка читання рахується, читач працює далі
            with self._lock:
                self._counters["errors"] += 1
            self._log.warning("Помилка читання: %s", error)
        finally:
            with self._lock:
                self._in_flight -= 1

    def _report(self) -> None:
        with self._lock:
            counters, latencies = dict(self._counters), self._latencies
            self._counters, self._latencies = Counter(), []
        if not counters and not latencies:
            return
        try:
            self._workers.report("reader", counters, latencies)
        except Exception as error:  # noqa: BLE001
            self._log.warning("Статистику читача не передано: %s", error)
            with self._lock:
                self._counters.update(counters)
