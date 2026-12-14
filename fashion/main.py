"""Composition root і командний рядок.

    python -m fashion.main serve                                        вебінтерфейс і REST API (:8000)
    python -m fashion.main generate [--count N] [--rate R] [--seed S]   генератор даних -> MongoDB + Elasticsearch
    python -m fashion.main queries                                      усі запити до MongoDB на живих даних
    python -m fashion.main reindex                                      перебудувати індекс Elasticsearch з MongoDB
    python -m fashion.main benchmark [--docs N]                         запис: один шард проти трьох

Налаштування — змінні оточення MONGO_URI, MONGO_DB, ES_URL (порожня — без Elasticsearch), LOG_DIR,
GENERATOR_COUNT, GENERATOR_RATE.
"""
import argparse
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from elasticsearch import Elasticsearch
from pymongo import MongoClient
from pymongo.database import Database

from fashion.adapters.inbound import (
    AnalyticsController, BrandController, CollectionController, DataGenerator,
    DesignerController, SearchController,
)
from fashion.adapters.outbound import (
    ElasticsearchSearchRepository, MongoBrandRepository, MongoCollectionRepository,
    MongoDesignerRepository, MongoGarmentRepository, MongoShardQueryRepository,
    init_mongo_schema, init_mongo_sharding,
)
from fashion.application.dto import BrandCreateDto, CollectionFilterDto, DesignerCreateDto
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.facades import (
    AnalyticsFacade, BrandFacade, CollectionFacade, DesignerFacade, GenerationFacade, SearchFacade,
)
from fashion.application.services import (
    BrandInformationService, CollaborationService, CollectionInformationService,
    DataGenerationService, DesignerInformationService, FullTextSearchService,
    GarmentInformationService, ShardMapReduceService,
)
from fashion.logging_setup import setup_logging

log = logging.getLogger("fashion.main")


@dataclass
class Application:
    client: MongoClient
    db: Database
    sharded: bool
    designer_repository: MongoDesignerRepository
    brand_repository: MongoBrandRepository
    collection_repository: MongoCollectionRepository
    garment_repository: MongoGarmentRepository
    search_index: ElasticsearchSearchRepository | None
    designers: DesignerInformationService
    brands: BrandInformationService
    collections: CollectionInformationService
    garments: GarmentInformationService
    collection_facade: CollectionFacade
    generator: DataGenerator
    designer_controller: DesignerController
    brand_controller: BrandController
    collection_controller: CollectionController
    search_controller: SearchController | None
    analytics_controller: AnalyticsController


def build_application(mongo_uri: str, db_name: str, es_url: str | None = None,
                      rate_per_second: float = 5.0, seed: int | None = None) -> Application:
    """1) клієнти БД -> 2) адаптери-репозиторії -> 3) сервіси -> 4) фасади -> 5) контролери.

    Підключено MongoDB (окремий вузол або шардований кластер через mongos) та Elasticsearch;
    Neo4j і Redis — наступні етапи.
    """
    # 1) клієнти БД
    client = MongoClient(mongo_uri, uuidRepresentation="standard", serverSelectionTimeoutMS=30_000)
    db = client[db_name]
    init_mongo_schema(db)
    sharded = init_mongo_sharding(client, db_name)
    es_client = Elasticsearch(es_url, request_timeout=30) if es_url else None

    # 2) адаптери-репозиторії
    designer_repo = MongoDesignerRepository(db)
    brand_repo = MongoBrandRepository(db)
    collection_repo = MongoCollectionRepository(db)
    garment_repo = MongoGarmentRepository(db)
    shard_repo = MongoShardQueryRepository(client, db_name)
    search_index = ElasticsearchSearchRepository(es_client) if es_client else None

    # 3) сервіси
    designers = DesignerInformationService(designer_repo, brand_repo, collection_repo, search_index)
    brands = BrandInformationService(brand_repo, designer_repo, collection_repo)
    collections = CollectionInformationService(collection_repo, brand_repo, designer_repo, search_index)
    garments = GarmentInformationService(garment_repo, collection_repo)
    collaboration = CollaborationService(designer_repo, collection_repo)
    generation = DataGenerationService(designer_repo, brand_repo, collection_repo, garment_repo,
                                       search_index=search_index)
    map_reduce = ShardMapReduceService(shard_repo)
    full_text = FullTextSearchService(search_index) if search_index else None

    # 4) фасади
    designer_facade = DesignerFacade(designers, collaboration)
    brand_facade = BrandFacade(brands, collaboration, collections)
    collection_facade = CollectionFacade(collections, garments, brands, designers)
    search_facade = SearchFacade(full_text) if full_text else None
    analytics_facade = AnalyticsFacade(map_reduce)
    generation_facade = GenerationFacade(generation)

    # 5) вхідні адаптери
    return Application(
        client=client, db=db, sharded=sharded,
        designer_repository=designer_repo, brand_repository=brand_repo,
        collection_repository=collection_repo, garment_repository=garment_repo,
        search_index=search_index,
        designers=designers, brands=brands, collections=collections, garments=garments,
        collection_facade=collection_facade,
        generator=DataGenerator(generation_facade, rate_per_second, seed),
        designer_controller=DesignerController(designer_facade),
        brand_controller=BrandController(brand_facade),
        collection_controller=CollectionController(collection_facade),
        search_controller=SearchController(search_facade) if search_facade else None,
        analytics_controller=AnalyticsController(analytics_facade),
    )


def reindex(app: Application) -> None:
    """Перебудовує індекс Elasticsearch з MongoDB — джерела істини (розділ 4 звіту)."""
    if app.search_index is None:
        log.error("ES_URL не задано — Elasticsearch не підключено")
        return
    for name, repository, index in (("designers", app.designer_repository, app.search_index.index_designer),
                                    ("collections", app.collection_repository, app.search_index.index_collection)):
        page, total = 0, 0
        while batch := repository.get_all(page=page, size=500):
            for entity in batch:
                index(entity)
            total += len(batch)
            page += 1
        log.info("Проіндексовано %s: %d", name, total)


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
    commands.add_parser("reindex", help="перебудувати індекс Elasticsearch з MongoDB")
    serve = commands.add_parser("serve", help="вебінтерфейс і REST API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    benchmark = commands.add_parser("benchmark", help="швидкість запису: один шард проти трьох")
    benchmark.add_argument("--docs", type=int, default=20_000, help="документів на прогін (пакетний режим)")
    benchmark.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args(argv)

    setup_logging(Path(os.getenv("LOG_DIR", "logs")), f"{args.command}.log")
    mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    db_name = os.getenv("MONGO_DB", "fashion")
    es_url = os.getenv("ES_URL") or None
    log.info("MongoDB: %s, база: %s, Elasticsearch: %s", mongo_uri, db_name, es_url or "вимкнено")

    if args.command == "benchmark":
        from fashion.benchmark import run_benchmark
        run_benchmark(mongo_uri, Path(os.getenv("LOG_DIR", "logs")), args.docs, args.repeats)
        return 0

    app = build_application(mongo_uri, db_name, es_url,
                            rate_per_second=getattr(args, "rate", 5.0),
                            seed=getattr(args, "seed", None))
    log.info("Шардований кластер: %s", "так" if app.sharded else "ні (окремий mongod)")
    try:
        if args.command == "generate":
            app.generator.run(args.count or None)
        elif args.command == "queries":
            run_queries(app)
        elif args.command == "reindex":
            reindex(app)
        elif args.command == "serve":
            import uvicorn
            from fashion.adapters.web import create_app
            web = create_app(app.designer_controller, app.brand_controller, app.collection_controller,
                             app.search_controller, app.analytics_controller)
            uvicorn.run(web, host=args.host, port=args.port, log_config=None)
    except KeyboardInterrupt:
        log.info("Зупинено користувачем")
    finally:
        app.client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
