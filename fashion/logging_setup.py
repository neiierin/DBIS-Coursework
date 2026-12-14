"""Логи у stdout (docker logs) і у файл у каталозі LOG_DIR (у Docker змонтовано в ./logs)."""
import logging
import os
import sys
from pathlib import Path


def setup_logging(log_dir: Path, file_name: str = "app.log") -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / file_name
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(hostname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(log_file, encoding="utf-8")],
    )
    logging.getLogger("elastic_transport").setLevel(logging.WARNING)  # без рядка на кожен HTTP-запит
    # Ім'я хоста = id контейнера: у файлі видно, з якого запуску рядок.
    hostname = os.uname().nodename if hasattr(os, "uname") else os.getenv("COMPUTERNAME", "local")
    old_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = old_factory(*args, **kwargs)
        record.hostname = hostname
        return record

    logging.setLogRecordFactory(factory)
    return log_file
