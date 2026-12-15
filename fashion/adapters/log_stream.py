"""Логи кожного процесу -> спільний журнал (LogStoreRepository) і рівні логерів з інтерфейсу.

LogStreamHandler нічого не пише в Redis у потоці, що логує: запис кладеться в обмежений буфер,
а фоновий потік раз на FLUSH_SECONDS відправляє пакет одним конвеєром. Тому повільний або
недоступний Redis не гальмує запити і генератор. Поки Redis недоступний (failover), записи
чекають у буфері; якщо буфер переповнено, витісняються найстаріші, а кількість втрачених
записів потрапляє в журнал окремим попередженням, коли зв'язок відновиться.

LogLevelWatcher раз на POLL_SECONDS читає рівні, задані з інтерфейсу, і застосовує їх до
логерів цього процесу: «<процес>|<логер>» має перевагу над «*|<логер>»; логер без
перевизначення повертається до рівня з файлу конфігурації.
"""
import logging
import os
import re
import socket
import sys
import threading
import time
import traceback
from collections import deque

from fashion.application.ports_out import LogStoreRepository

_internal = threading.local()   # прапорець «запис іде з потоку відправки» — щоб не логувати самих себе


def service_name(command: str) -> str:
    """Ім'я процесу в журналі: hostname контейнера (web, web-2, generator, reader) або команда,
    якщо hostname — випадковий id контейнера (разові команди tools)."""
    host = os.getenv("SERVICE_NAME") or os.getenv("HOSTNAME") or socket.gethostname()
    return command if re.fullmatch(r"[0-9a-f]{12}", host) else host


class LogStreamHandler(logging.Handler):
    BUFFER = 20_000
    FLUSH_SECONDS = 0.5
    BATCH = 2_000
    MESSAGE_LIMIT = 8_000   # довгі траси винятків обрізаються

    def __init__(self, store: LogStoreRepository, service: str, level: int = logging.NOTSET):
        super().__init__(level)
        self._store = store
        self.service = service
        self._buffer: deque[dict] = deque(maxlen=self.BUFFER)
        self._dropped = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._down_since: float | None = None
        self._thread = threading.Thread(target=self._loop, name="log-stream", daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(_internal, "active", False):
            return
        try:
            message = record.getMessage()
            if record.exc_info:
                message += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
            elif record.exc_text:
                message += "\n" + record.exc_text
            item = {"at": record.created, "level": record.levelname, "logger": record.name,
                    "message": message[:self.MESSAGE_LIMIT]}
            with self._lock:
                if len(self._buffer) == self._buffer.maxlen:
                    self._dropped += 1
                self._buffer.append(item)
            if record.levelno >= logging.ERROR:
                self._wake.set()   # помилки — у журнал одразу, не чекаючи пів секунди
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def _take(self) -> list[dict]:
        with self._lock:
            n = min(self.BATCH, len(self._buffer))
            return [self._buffer.popleft() for _ in range(n)]

    def _loop(self) -> None:
        _internal.active = True
        while True:
            self._wake.wait(self.FLUSH_SECONDS)
            self._wake.clear()
            self.flush_now()

    def flush_now(self) -> None:
        previous = getattr(_internal, "active", False)
        _internal.active = True   # записи, що виникнуть під час відправки, не повертаються в журнал
        try:
            self._flush()
        finally:
            _internal.active = previous

    def _flush(self) -> None:
        while True:
            batch = self._take()
            with self._lock:
                dropped, self._dropped = self._dropped, 0
            if dropped:
                batch.append({"at": time.time(), "level": "WARNING", "logger": "fashion.logging",
                              "message": f"Буфер журналу переповнено: втрачено {dropped} записів "
                                         f"(Redis не встигав або був недоступний)"})
            if not batch:
                self._heartbeat()
                return
            try:
                self._store.append(self.service, batch)
            except Exception as error:  # noqa: BLE001 — Redis недоступний: повернути записи в буфер
                with self._lock:
                    room = self._buffer.maxlen - len(self._buffer)
                    self._dropped += max(0, len(batch) - room)
                    self._buffer.extendleft(reversed(batch[-room:] if room else []))
                if self._down_since is None:
                    self._down_since = time.time()
                    print(f"log-stream: журнал недоступний, записи чекають у буфері: {error}",
                          file=sys.stderr, flush=True)
                return
            if self._down_since is not None:
                print(f"log-stream: журнал знову доступний (перерва {time.time() - self._down_since:.1f} с)",
                      file=sys.stderr, flush=True)
                self._down_since = None
            if len(batch) < self.BATCH:
                return

    def _heartbeat(self) -> None:
        now = time.time()
        if now - getattr(self, "_last_beat", 0) < 3:
            return
        self._last_beat = now
        try:
            self._store.append(self.service, [])
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self.flush_now()
        finally:
            super().close()


class LogLevelWatcher:
    POLL_SECONDS = 2.0

    def __init__(self, store: LogStoreRepository, service: str, defaults: dict[str, str]):
        self._store = store
        self._service = service
        self._defaults = dict(defaults)
        self._applied: dict[str, str] = {}
        self._log = logging.getLogger("fashion.logging")

    def apply_once(self) -> None:
        overrides: dict[str, str] = {}
        levels = self._store.levels()
        for item in levels:
            if item.service == "*":
                overrides.setdefault(item.logger, item.level)
        for item in levels:
            if item.service == self._service:
                overrides[item.logger] = item.level   # перевизначення для процесу — пріоритетніше
        for name in set(self._applied) | set(overrides):
            target = overrides.get(name) or self._defaults.get(name) or "NOTSET"
            if self._applied.get(name) == target or (name not in overrides and name not in self._applied):
                continue
            logging.getLogger(name).setLevel(target)
            if name in overrides:
                self._applied[name] = target
            else:
                self._applied.pop(name, None)
            self._log.info("Рівень логера %s: %s%s", name, target,
                           "" if name in overrides else " (з конфігурації)")

    def start(self) -> threading.Thread:
        def loop():
            while True:
                try:
                    self.apply_once()
                except Exception:  # noqa: BLE001 — Redis недоступний: рівні лишаються як є
                    pass
                time.sleep(self.POLL_SECONDS)
        thread = threading.Thread(target=loop, name="log-levels", daemon=True)
        thread.start()
        return thread


def install(store: LogStoreRepository, command: str, defaults: dict[str, str]) -> LogStreamHandler:
    """Під'єднує процес до спільного журналу: обробник на кореневий логер + стеження за рівнями."""
    service = service_name(command)
    handler = LogStreamHandler(store, service)
    logging.getLogger().addHandler(handler)
    watcher = LogLevelWatcher(store, service, defaults)
    try:
        watcher.apply_once()
    except Exception:  # noqa: BLE001
        pass
    watcher.start()
    logging.getLogger("fashion.logging").info("Процес %s пише в спільний журнал (Redis Stream)", service)
    return handler
