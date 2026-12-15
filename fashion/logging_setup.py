"""Логування з конфігураційного файлу (logging.config.dictConfig).

    LOG_CONFIG=fashion/config/logging.json        INFO: записи, пошукові запити та їхній статус (типово)
    LOG_CONFIG=fashion/config/logging.debug.json  DEBUG: кожен запит до БД, вузол і час відповіді
    LOG_LEVEL=ERROR|WARNING|INFO|DEBUG            швидко перевизначити рівень логерів fashion.*

Логи йдуть у stdout (docker logs), у файл LOG_DIR/<команда>.log (у Docker змонтовано в ./logs)
і, якщо є Redis, у спільний журнал усіх процесів (fashion/adapters/log_stream.py): його показує
сторінка «Логи» вебінтерфейсу, там же рівні змінюються без перезапуску.
"""
import json
import logging
import logging.config
import os
import socket
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).parent / "config" / "logging.json"


class HostnameFilter(logging.Filter):
    """Додає до запису ім'я хоста: у Docker це id контейнера, тож у спільному файлі видно джерело."""
    hostname = socket.gethostname()

    def filter(self, record: logging.LogRecord) -> bool:
        record.hostname = self.hostname
        return True


def setup_logging(log_dir: Path, file_name: str = "app.log") -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / file_name
    config_path = Path(os.getenv("LOG_CONFIG") or DEFAULT_CONFIG)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    for handler in config.get("handlers", {}).values():
        if "filename" in handler:
            handler["filename"] = handler["filename"].replace("{log_file}", str(log_file))
    if level := os.getenv("LOG_LEVEL", "").upper():
        for name in ("fashion", "fashion.db"):
            config.setdefault("loggers", {}).setdefault(name, {})["level"] = level
    logging.config.dictConfig(config)
    logging.getLogger("fashion.logging").debug("Конфігурація логів: %s", config_path)
    return log_file


def configured_levels(names) -> dict[str, str]:
    """Рівні логерів після dictConfig — «рівні за замовчуванням», до яких повертає кнопка «скинути»."""
    result = {}
    for name in names:
        level = logging.getLogger(name).level
        if level:
            result[name] = logging.getLevelName(level)
    return result
