"""Спільний журнал подій: пошук у логах і рівні логування без перезапуску."""
import logging
import re
import time

from fashion.application.dto import (
    LogEntryDto, LogLevelDto, LogQueryDto, LogSearchResultDto, LogServiceDto, LogSettingsDto,
)
from fashion.application.ports_out import LogStoreRepository


log = logging.getLogger("fashion.services")


class LogService:
    """Пошук по спільному журналу і керування рівнями логерів (діють без перезапуску)."""
    LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
    LOGGERS = ("fashion", "fashion.db", "fashion.db.mongo", "fashion.db.elasticsearch", "fashion.db.neo4j",
               "fashion.db.redis", "fashion.web", "fashion.services", "fashion.generator", "fashion.reader",
               "fashion.migrations", "fashion.main", "uvicorn.access", "uvicorn.error")
    SCAN_CHUNK = 2000
    MAX_LIMIT = 1000
    ALIVE_SECONDS = 15

    def __init__(self, store: LogStoreRepository, defaults: dict[str, str] | None = None):
        self._store = store
        self._defaults = defaults or {}

    def search(self, query: LogQueryDto) -> LogSearchResultDto:
        started = time.perf_counter()
        match = self._matcher(query)
        limit = max(1, min(query.limit, self.MAX_LIMIT))
        since_ms = int((time.time() - query.since_seconds) * 1000) if query.since_seconds else None
        found: list[LogEntryDto] = []
        scanned = 0
        exhausted = False
        if query.after_id:
            # живе оновлення: усе нове після after_id (від старих до нових), відповідь — від нових
            cursor = query.after_id
            while True:
                chunk = self._store.read(newer_than=cursor, count=self.SCAN_CHUNK, newest_first=False)
                scanned += len(chunk)
                found.extend(e for e in chunk if match(e))
                if len(chunk) < self.SCAN_CHUNK:
                    break
                cursor = chunk[-1].id
            found = found[-limit:][::-1]
            exhausted = True
        else:
            cursor = query.before_id
            while len(found) < limit:
                chunk = self._store.read(older_than=cursor, since_ms=since_ms, count=self.SCAN_CHUNK)
                scanned += len(chunk)
                found.extend(e for e in chunk if match(e))
                if len(chunk) < self.SCAN_CHUNK:
                    exhausted = True
                    break
                cursor = chunk[-1].id
            found = found[:limit]
        last_id = self._store.last_id()
        return LogSearchResultDto(entries=found, scanned=scanned, exhausted=exhausted,
                                  last_id=last_id, took_ms=round((time.perf_counter() - started) * 1000, 1))

    def _matcher(self, query: LogQueryDto):
        levels = {lvl.upper() for lvl in query.levels}
        if "ERROR" in levels:
            levels.add("CRITICAL")
        services = set(query.services)
        logger = query.logger.strip()
        text = query.text.strip()
        if text and query.regex:
            try:
                pattern = re.compile(text, re.IGNORECASE)
            except re.error as error:
                raise ValueError(f"Неправильний регулярний вираз: {error}") from None
            contains = lambda s: pattern.search(s) is not None  # noqa: E731
        else:
            needle = text.casefold()
            contains = lambda s: needle in s.casefold()  # noqa: E731

        def match(entry: LogEntryDto) -> bool:
            if levels and entry.level not in levels:
                return False
            if services and entry.service not in services:
                return False
            if logger and not (entry.logger == logger or entry.logger.startswith(logger + ".")):
                return False
            return not text or contains(entry.message) or contains(entry.logger)
        return match

    def settings(self) -> LogSettingsDto:
        now = time.time()
        services = [LogServiceDto(name, round(seen, 3), now - seen < self.ALIVE_SECONDS)
                    for name, seen in sorted(self._store.services().items())]
        return LogSettingsDto(loggers=list(self.LOGGERS), defaults=dict(self._defaults),
                              overrides=sorted(self._store.levels(), key=lambda o: (o.logger, o.service)),
                              services=services, stream_length=self._store.length(),
                              stream_capacity=self._store.capacity())

    def set_level(self, level: LogLevelDto) -> LogSettingsDto:
        name = level.level.upper()
        if name not in self.LEVELS:
            raise ValueError(f"Рівень має бути одним із {', '.join(self.LEVELS)}")
        if not re.fullmatch(r"[A-Za-z0-9_.]+", level.logger or ""):
            raise ValueError("Ім'я логера: латиниця, цифри, крапки (наприклад fashion.db.mongo)")
        if not re.fullmatch(r"\*|[A-Za-z0-9_.-]+", level.service or ""):
            raise ValueError("Процес: «*» (усі) або ім'я процесу, наприклад web-2")
        self._store.set_level(LogLevelDto(level.logger, name, level.service))
        log.info("Рівень логера %s у %s змінено на %s", level.logger,
                    "усіх процесах" if level.service == "*" else f"процесі {level.service}", name)
        return self.settings()

    def reset_level(self, logger: str, service: str = "*") -> LogSettingsDto:
        self._store.clear_level(logger, service)
        log.info("Рівень логера %s (%s) повернуто до значення з конфігурації", logger, service)
        return self.settings()
