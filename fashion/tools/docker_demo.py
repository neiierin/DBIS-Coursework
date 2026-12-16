"""Перевірка роботи в Docker: зберегти дизайнера в MongoDB, прочитати його назад і записати результат у лог.

Запуск: docker compose up --build
Лог дублюється у stdout (docker logs) і у файл $LOG_DIR/app.log, який змонтовано на комп'ютер у ./logs.
"""
import logging
import os
import sys
from pathlib import Path
from uuid import uuid4

from pymongo.errors import PyMongoError

from fashion.adapters.storage.migrations import MigrationContext, MigrationRunner
from fashion.adapters.storage.mongo import connect_orm
from fashion.adapters.storage.mongo_repositories import MongoDesignerRepository
from fashion.domain.models import Designer
from fashion.logging_setup import setup_logging


log = logging.getLogger("fashion.docker_demo")


def main() -> int:
    log_file = setup_logging(Path(os.getenv("LOG_DIR", "logs")))
    uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    db_name = os.getenv("MONGO_DB", "fashion")
    log.info("Старт. MongoDB: %s, база: %s, лог-файл: %s", uri, db_name, log_file)

    client = connect_orm(uri, db_name, serverSelectionTimeoutMS=30_000)   # ORM (MongoEngine)
    try:
        version = client.server_info()["version"]
        log.info("Підключено до MongoDB %s", version)

        MigrationRunner(MigrationContext(client, db_name)).migrate()   # схема: $jsonSchema, індекси
        repository = MongoDesignerRepository()
        designer = Designer(id=uuid4(), name=f"Demo Designer {uuid4().hex[:6]}",
                            biography="Тестовий запис, створений з контейнера застосунку.",
                            style="minimalism")

        repository.create(designer)
        log.info("Збережено: %s", designer)

        loaded = repository.get_by_id(designer.id)
        log.info("Прочитано: %s", loaded)

        if loaded != designer:
            log.error("Прочитаний запис не збігається зі збереженим")
            return 1

        total = client[db_name]["designers"].count_documents({})
        log.info("Усього дизайнерів у базі: %d", total)
        log.info("Перевірка пройдена: записаний і прочитаний документ збігаються")
        return 0
    except PyMongoError:
        log.exception("Помилка роботи з MongoDB")
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
