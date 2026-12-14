"""Composition root і командний рядок.

    python -m fashion.main generate [--count N] [--rate R] [--seed S]   генератор даних -> MongoDB
    python -m fashion.main queries                                      усі запити до MongoDB на живих даних

Налаштування — змінні оточення MONGO_URI, MONGO_DB, LOG_DIR, GENERATOR_COUNT, GENERATOR_RATE.
"""
import argparse
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from pymongo import MongoClient
from pymongo.database import Database

from fashion.adapters.inbound import DataGenerator
from fashion.adapters.outbound import (
    MongoBrandRepository, MongoCollectionRepository, MongoDesignerRepository,
    MongoGarmentRepository, init_mongo_schema,
)
from fashion.application.dto import BrandCreateDto, CollectionFilterDto, DesignerCreateDto
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.facades import CollectionFacade, GenerationFacade
from fashion.application.services import (
    BrandInformationService, CollectionInformationService, DataGenerationService,
    DesignerInformationService, GarmentInformationService,
)
from fashion.logging_setup import setup_logging

log = logging.getLogger("fashion.main")


@dataclass
class Application:
    client: MongoClient
    db: Database
    designer_repository: MongoDesignerRepository
    brand_repository: MongoBrandRepository
    collection_repository: MongoCollectionRepository
    garment_repository: MongoGarmentRepository
    designers: DesignerInformationService
    brands: BrandInformationService
    collections: CollectionInformationService
    garments: GarmentInformationService
    collection_facade: CollectionFacade
    generation_facade: GenerationFacade
    generator: DataGenerator


def build_application(mongo_uri: str, db_name: str, rate_per_second: float = 5.0,
                      seed: int | None = None) -> Application:
    """1) клієнти БД -> 2) адаптери-репозиторії -> 3) сервіси -> 4) фасади -> 5) контролери.

    Зараз підключено лише MongoDB; Neo4j, Elasticsearch, Redis і REST-контролери — наступні етапи.
    """
    # 1) клієнти БД
    client = MongoClient(mongo_uri, uuidRepresentation="standard", serverSelectionTimeoutMS=30_000)
    db = client[db_name]
    init_mongo_schema(db)

    # 2) адаптери-репозиторії
    designer_repo = MongoDesignerRepository(db)
    brand_repo = MongoBrandRepository(db)
    collection_repo = MongoCollectionRepository(db)
    garment_repo = MongoGarmentRepository(db)

    # 3) сервіси
    designers = DesignerInformationService(designer_repo, brand_repo, collection_repo)
    brands = BrandInformationService(brand_repo, designer_repo, collection_repo)
    collections = CollectionInformationService(collection_repo, brand_repo, designer_repo)
    garments = GarmentInformationService(garment_repo, collection_repo)
    generation = DataGenerationService(designer_repo, brand_repo, collection_repo, garment_repo)

    # 4) фасади
    collection_facade = CollectionFacade(collections, garments, brands, designers)
    generation_facade = GenerationFacade(generation)

    # 5) вхідні адаптери
    generator = DataGenerator(generation_facade, rate_per_second, seed)

    return Application(client, db, designer_repo, brand_repo, collection_repo, garment_repo,
                       designers, brands, collections, garments, collection_facade,
                       generation_facade, generator)


def run_queries(app: Application) -> None:
    """Виконує кожен запит до MongoDB на наявних даних і пише результат у лог."""
    log.info("=== Кількість документів ===")
    for name in ("designers", "brands", "collections", "garments"):
        log.info("%s: %d", name, app.db[name].count_documents({}))

    collection = next(iter(app.collection_repository.get_all(page=0, size=1)), None)
    if collection is None:
        log.warning("Колекцій немає: спершу запустіть generate")
        return
    brand = app.brand_repository.get_by_id(collection.brand_id)
    designer_id = collection.designer_ids[0]

    log.info("=== Пошук ===")
    log.info("designers.get_all(page=0, size=5): %s",
             [d.name for d in app.designer_repository.get_all(page=0, size=5)])
    log.info("designers.get_by_id(%s): %s", designer_id, app.designer_repository.get_by_id(designer_id))
    log.info("designers.get_by_ids(designer_ids колекції): %s",
             [d.name for d in app.designer_repository.get_by_ids(collection.designer_ids)])
    log.info("brands.find_by_style_category(%r): %d брендів",
             brand.style_category, len(app.brand_repository.find_by_style_category(brand.style_category)))
    log.info("brands.find_by_head_designer_id(%s): %s", brand.head_designer_id,
             [b.name for b in app.brand_repository.find_by_head_designer_id(brand.head_designer_id)])

    by_season_year = CollectionFilterDto(season=collection.season, year=collection.year, size=50)
    log.info("collections.find_by_filter(season=%s, year=%d): %d колекцій", collection.season,
             collection.year, len(app.collection_repository.find_by_filter(by_season_year)))
    by_style = CollectionFilterDto(style=brand.style_category, size=50)
    log.info("CollectionInformationService.filter(style=%r) -> brand_id $in: %d колекцій",
             brand.style_category, len(app.collections.filter(by_style)))
    log.info("collections.find_by_brand_id(%s): %d колекцій", brand.id,
             len(app.collection_repository.find_by_brand_id(brand.id)))
    log.info("collections.find_by_designer_id(%s): %d колекцій", designer_id,
             len(app.collection_repository.find_by_designer_id(designer_id)))
    log.info("garments.find_by_collection_id(%s): %s", collection.id,
             [g.name for g in app.garment_repository.find_by_collection_id(collection.id)])

    details = app.collection_facade.get_collection(collection.id)
    log.info("CollectionFacade.get_collection: «%s» %s %d, бренд %s, дизайнери %s, моделей одягу %d",
             details.collection.title, details.collection.season, details.collection.year,
             details.brand.name, [d.name for d in details.designers], len(details.garments))

    log.info("=== Запис: створення, оновлення, видалення ===")
    created = app.designers.create(DesignerCreateDto(name="Тимчасовий Дизайнер",
                                                     biography="Запис для перевірки CRUD.",
                                                     style="мінімалізм"))
    log.info("create: %s", created)
    updated = app.designers.update(created.id, DesignerCreateDto(name="Тимчасовий Дизайнер",
                                                                 biography="Біографію оновлено.",
                                                                 style="авангард"))
    log.info("update: %s", updated)
    app.designers.delete(created.id)
    log.info("delete: після видалення get_by_id -> %s", app.designer_repository.get_by_id(created.id))

    log.info("=== Перевірка посилань ===")
    try:
        app.designers.delete(brand.head_designer_id)
    except IntegrityViolationError as error:
        log.info("Видалення головного дизайнера відхилено: %s", error)
    try:
        app.brands.create(BrandCreateDto(name="Без дизайнера", head_designer_id=created.id,
                                         style_category="класика"))
    except NotFoundError as error:
        log.info("Бренд із неіснуючим головним дизайнером відхилено: %s", error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fashion.main")
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="генерувати дані в MongoDB")
    generate.add_argument("--count", type=int, default=int(os.getenv("GENERATOR_COUNT", "500")),
                          help="скільки записів створити; 0 — без обмеження")
    generate.add_argument("--rate", type=float, default=float(os.getenv("GENERATOR_RATE", "5")),
                          help="записів за секунду; 0 — без затримки")
    generate.add_argument("--seed", type=int, default=None)
    commands.add_parser("queries", help="виконати всі запити до MongoDB і вивести результат")
    args = parser.parse_args(argv)

    setup_logging(Path(os.getenv("LOG_DIR", "logs")), f"{args.command}.log")
    mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    db_name = os.getenv("MONGO_DB", "fashion")
    log.info("MongoDB: %s, база: %s", mongo_uri, db_name)

    app = build_application(mongo_uri, db_name,
                            rate_per_second=getattr(args, "rate", 5.0),
                            seed=getattr(args, "seed", None))
    try:
        if args.command == "generate":
            app.generator.run(args.count or None)
        else:
            run_queries(app)
    except KeyboardInterrupt:
        log.info("Зупинено користувачем")
    finally:
        app.client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
