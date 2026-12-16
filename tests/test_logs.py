"""Журнал подій: пошук, живе оновлення, рівні логерів (без БД — журнал у пам'яті)."""
import logging
import time

import pytest

from fashion.adapters.log_stream import LogLevelWatcher, LogStreamHandler
from fashion.application.dto import LogEntryDto, LogLevelDto, LogQueryDto
from fashion.application.ports_out import LogStoreRepository
from fashion.application.services.logs import LogService


class MemoryLogStore(LogStoreRepository):
    """Те саме, що Redis Stream: id ростуть, читання від нових або від старих."""
    def __init__(self):
        self.entries: list[LogEntryDto] = []
        self.overrides: dict[tuple[str, str], str] = {}
        self.beats: dict[str, float] = {}
        self._seq = 0

    def append(self, service, records):
        for r in records:
            self._seq += 1
            self.entries.append(LogEntryDto(f"{1000 + self._seq}-0", r["at"], r["level"], service,
                                            r["logger"], r["message"]))
        self.beats[service] = time.time()

    @staticmethod
    def _n(entry_id):
        return int(entry_id.split("-")[0])

    def read(self, newer_than=None, older_than=None, since_ms=None, count=1000, newest_first=True):
        if newest_first:
            rows = [e for e in reversed(self.entries) if not older_than or self._n(e.id) < self._n(older_than)]
        else:
            rows = [e for e in self.entries if not newer_than or self._n(e.id) > self._n(newer_than)]
        return rows[:count]

    def last_id(self):
        return self.entries[-1].id if self.entries else None

    def length(self):
        return len(self.entries)

    def capacity(self):
        return 50_000

    def levels(self):
        return [LogLevelDto(lg, lvl, svc) for (svc, lg), lvl in self.overrides.items()]

    def set_level(self, level):
        self.overrides[(level.service, level.logger)] = level.level

    def clear_level(self, logger, service="*"):
        self.overrides.pop((service, logger), None)

    def services(self):
        return dict(self.beats)


@pytest.fixture()
def store():
    s = MemoryLogStore()
    now = time.time()
    s.append("web", [{"at": now, "level": "INFO", "logger": "fashion.web", "message": "GET /api/brands -> 200"},
                     {"at": now, "level": "ERROR", "logger": "fashion.web", "message": "MongoDB недоступна: shard2"}])
    s.append("generator", [{"at": now, "level": "WARNING", "logger": "fashion.generator",
                            "message": "Пакет повторено після збою"},
                           {"at": now, "level": "DEBUG", "logger": "fashion.db.mongo",
                            "message": "insert fashion.garments -> shard2:27017 3.1 мс"}])
    return s


def test_search_filters_by_level_service_logger_and_text(store):
    logs = LogService(store)
    assert [e.level for e in logs.search(LogQueryDto(levels=["ERROR"])).entries] == ["ERROR"]
    assert {e.service for e in logs.search(LogQueryDto(services=["generator"])).entries} == {"generator"}
    assert [e.logger for e in logs.search(LogQueryDto(logger="fashion.db")).entries] == ["fashion.db.mongo"]
    assert logs.search(LogQueryDto(logger="fashion.d")).entries == []          # префікс — лише по крапці
    found = logs.search(LogQueryDto(text="SHARD2")).entries                    # без урахування регістру
    assert {e.level for e in found} == {"ERROR", "DEBUG"}
    assert len(logs.search(LogQueryDto(text=r"shard\d:\d+", regex=True)).entries) == 1


def test_search_newest_first_and_paging(store):
    logs = LogService(store)
    first = logs.search(LogQueryDto(limit=2))
    assert [e.message for e in first.entries][0].startswith("insert")         # найновіший — першим
    older = logs.search(LogQueryDto(limit=2, before_id=first.entries[-1].id))
    assert len(older.entries) == 2 and older.exhausted
    assert {e.id for e in first.entries}.isdisjoint({e.id for e in older.entries})


def test_live_update_returns_only_new(store):
    logs = LogService(store)
    last = logs.search(LogQueryDto()).last_id
    store.append("web-2", [{"at": time.time(), "level": "INFO", "logger": "fashion.web", "message": "нове"}])
    fresh = logs.search(LogQueryDto(after_id=last))
    assert [e.message for e in fresh.entries] == ["нове"]


def test_bad_regex_and_bad_level_rejected(store):
    logs = LogService(store)
    with pytest.raises(ValueError):
        logs.search(LogQueryDto(text="(", regex=True))
    with pytest.raises(ValueError):
        logs.set_level(LogLevelDto("fashion.db", "TRACE"))
    with pytest.raises(ValueError):
        logs.set_level(LogLevelDto("fashion db; drop", "DEBUG"))


def test_watcher_applies_service_override_and_reverts():
    store = MemoryLogStore()
    name = "fashion.test.watcher"
    logging.getLogger(name).setLevel("INFO")
    watcher = LogLevelWatcher(store, "web-2", {name: "INFO"})
    store.set_level(LogLevelDto(name, "ERROR", "*"))
    store.set_level(LogLevelDto(name, "DEBUG", "web-2"))     # для свого процесу — пріоритетніше
    watcher.apply_once()
    assert logging.getLogger(name).level == logging.DEBUG
    store.clear_level(name, "web-2")
    watcher.apply_once()
    assert logging.getLogger(name).level == logging.ERROR
    store.clear_level(name, "*")
    watcher.apply_once()
    assert logging.getLogger(name).level == logging.INFO     # повернувся до конфігурації


def test_handler_buffers_while_store_is_down():
    class FlakyStore(MemoryLogStore):
        down = True

        def append(self, service, records):
            if self.down:
                raise ConnectionError("Redis недоступний")
            super().append(service, records)

    store = FlakyStore()
    handler = LogStreamHandler(store, "web")
    logger = logging.getLogger("fashion.test.handler")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.error("під час failover")
        handler.flush_now()
        assert store.entries == []                     # Redis лежить — запис чекає в буфері
        store.down = False
        handler.flush_now()
        assert [e.message for e in store.entries] == ["під час failover"]
    finally:
        logger.removeHandler(handler)
