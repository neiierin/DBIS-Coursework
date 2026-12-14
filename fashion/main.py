"""Composition root і командний рядок.

    python -m fashion.main serve                       вебінтерфейс, панель керування і REST API (:8000)
    python -m fashion.main generator                   генератор, швидкість задає панель керування (0..5000/с)
    python -m fashion.main reader                      фонове читання, швидкість задає панель керування
    python -m fashion.main generate [--count N] [--rate R] [--seed S]   разова генерація N записів
    python -m fashion.main queries                     усі запити до MongoDB на живих даних
    python -m fashion.main reindex                     перебудувати Elasticsearch і Neo4j з MongoDB
    python -m fashion.main benchmark [--docs N]        запис: один шард проти трьох
    python -m fashion.main loadtest [--rps 10 20 50]   навантажувальний тест HTTP API (затримка, RPS)

Налаштування — змінні оточення (див. Settings): MONGO_URI, MONGO_DB, ES_URL, NEO4J_URI,
NEO4J_USER, NEO4J_PASSWORD, REDIS_URL (порожня змінна вимикає відповідну БД), LOG_DIR,
LOG_CONFIG, LOG_LEVEL, GENERATOR_COUNT, GENERATOR_RATE, READER_RATE.
"""
import argparse
import logging
import os
import signal
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from elasticsearch import Elasticsearch
from neo4j import GraphDatabase
from pymongo import MongoClient
from pymongo.database import Database

from fashion.adapters.inbound import (
    AnalyticsController, BrandController, CollectionController, DataGenerator,
    DesignerController, MonitorController, RecommendationController, SearchController,
    ShadowReader,
)
from fashion.adapters.outbound import (
    ElasticsearchSearchRepository, MongoBrandRepository, MongoCollectionRepository,
    MongoDesignerRepository, MongoGarmentRepository, MongoShardQueryRepository,
    MongoStorageStatsRepository, Neo4jRecommendationRepository, Neo4jRelationRepository,
    RedisCacheRepository, RedisSearchLogRepository, RedisWorkerControlRepository,
    init_mongo_schema, init_mongo_sharding, init_neo4j_schema, mongo_client, redis_client,
)
from fashion.application.dto import BrandCreateDto, CollectionFilterDto, DesignerCreateDto
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.facades import (
    AnalyticsFacade, BrandFacade, CollectionFacade, DesignerFacade, GenerationFacade,
    MonitoringFacade, RecommendationFacade, SearchFacade,
)
from fashion.application.services import (
    BrandInformationService, BrandRecommendationService, CollaborationService,
    CollectionInformationService, DataGenerationService, DesignerInformationService,
    FullTextSearchService, GarmentInformationService, MonitoringService, ReadModelProjector,
    SearchCacheService, SearchStatisticsService, ShardMapReduceService,
)
from fashion.logging_setup import setup_logging

log = logging.getLogger("fashion.main")


@dataclass
class Settings:
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "fashion"
    es_url: str | None = None
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    redis_url: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mongo_uri=os.getenv("MONGO_URI", cls.mongo_uri),
            mongo_db=os.getenv("MONGO_DB", cls.mongo_db),
            es_url=os.getenv("ES_URL") or None,
            neo4j_uri=os.getenv("NEO4J_URI") or None,
            neo4j_user=os.getenv("NEO4J_USER", cls.neo4j_user),
            neo4j_password=os.getenv("NEO4J_PASSWORD", ""),
            redis_url=os.getenv("REDIS_URL") or None,
        )


@dataclass
class Application:
    settings: Settings
    client: MongoClient
    db: Database
    sharded: bool
    designer_repository: MongoDesignerRepository
    brand_repository: MongoBrandRepository
    collection_repository: MongoCollectionRepository
    garment_repository: MongoGarmentRepository
    search_index: ElasticsearchSearchRepository | None
    graph: Neo4jRelationRepository | None
    designers: DesignerInformationService
    brands: BrandInformationService
    collections: CollectionInformationService
    garments: GarmentInformationService
    projector: ReadModelProjector
    collection_facade: CollectionFacade
    brand_facade: BrandFacade
    search_facade: SearchFacade | None
    generation_facade: GenerationFacade
    monitoring_facade: MonitoringFacade | None
    monitoring: MonitoringService | None
    designer_controller: DesignerController
    brand_controller: BrandController
    collection_controller: CollectionController
    search_controller: SearchController | None
    analytics_controller: AnalyticsController
    recommendation_controller: RecommendationController
    monitor_controller: MonitorController | None
    closers: list = field(default_factory=list)

    def close(self) -> None:
        for close in self.closers:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def build_application(settings: Settings) -> Application:
    """1) клієнти БД -> 2) адаптери-репозиторії -> 3) сервіси -> 4) фасади -> 5) контролери.

    MongoDB обов'язкова (джерело істини); Elasticsearch, Neo4j і Redis вмикаються, якщо задано
    їхню адресу, — без них відповідні функції повертають 503 або порожній результат.
    """
    # 1) клієнти БД
    client = mongo_client(settings.mongo_uri, serverSelectionTimeoutMS=30_000)
    db = client[settings.mongo_db]
    init_mongo_schema(db)
    sharded = init_mongo_sharding(client, settings.mongo_db)
    es_client = Elasticsearch(settings.es_url, request_timeout=30) if settings.es_url else None
    neo4j_driver = None
    if settings.neo4j_uri:
        neo4j_driver = GraphDatabase.driver(settings.neo4j_uri,
                                            auth=(settings.neo4j_user, settings.neo4j_password))
        init_neo4j_schema(neo4j_driver)
    redis = redis_client(settings.redis_url) if settings.redis_url else None

    # 2) адаптери-репозиторії
    designer_repo = MongoDesignerRepository(db)
    brand_repo = MongoBrandRepository(db)
    collection_repo = MongoCollectionRepository(db)
    garment_repo = MongoGarmentRepository(db)
    shard_repo = MongoShardQueryRepository(client, settings.mongo_db)
    storage_stats = MongoStorageStatsRepository(db)
    search_index = ElasticsearchSearchRepository(es_client) if es_client else None
    graph = Neo4jRelationRepository(neo4j_driver) if neo4j_driver else None
    recommendation_graph = Neo4jRecommendationRepository(neo4j_driver) if neo4j_driver else None
    cache = RedisCacheRepository(redis) if redis else None
    search_log = RedisSearchLogRepository(redis) if redis else None
    worker_control = RedisWorkerControlRepository(redis) if redis else None

    # 3) сервіси
    projector = ReadModelProjector(search_index, graph, cache)
    designers = DesignerInformationService(designer_repo, brand_repo, collection_repo, projector)
    brands = BrandInformationService(brand_repo, designer_repo, collection_repo, projector)
    collections = CollectionInformationService(collection_repo, brand_repo, designer_repo, projector)
    garments = GarmentInformationService(garment_repo, collection_repo)
    collaboration = CollaborationService(designer_repo, collection_repo, graph)
    recommendation = BrandRecommendationService(recommendation_graph, brand_repo, garment_repo)
    generation = DataGenerationService(designer_repo, brand_repo, collection_repo, garment_repo, projector)
    map_reduce = ShardMapReduceService(shard_repo)
    full_text = FullTextSearchService(search_index) if search_index else None
    search_cache = SearchCacheService(cache) if cache else None
    search_statistics = SearchStatisticsService(search_log)
    monitoring = (MonitoringService(worker_control, storage_stats, search_statistics)
                  if worker_control else None)

    # 4) фасади
    designer_facade = DesignerFacade(designers, collaboration)
    brand_facade = BrandFacade(brands, collaboration, collections)
    collection_facade = CollectionFacade(collections, garments, brands, designers)
    search_facade = SearchFacade(full_text, search_cache, search_statistics) if full_text else None
    analytics_facade = AnalyticsFacade(map_reduce)
    recommendation_facade = RecommendationFacade(recommendation, brands, collections, garments)
    generation_facade = GenerationFacade(generation)
    monitoring_facade = MonitoringFacade(monitoring) if monitoring else None

    # 5) вхідні адаптери
    closers = [client.close]
    if neo4j_driver:
        closers.append(neo4j_driver.close)
    if redis:
        closers.append(redis.close)
    return Application(
        settings=settings, client=client, db=db, sharded=sharded,
        designer_repository=designer_repo, brand_repository=brand_repo,
        collection_repository=collection_repo, garment_repository=garment_repo,
        search_index=search_index, graph=graph,
        designers=designers, brands=brands, collections=collections, garments=garments,
        projector=projector,
        collection_facade=collection_facade, brand_facade=brand_facade,
        search_facade=search_facade, generation_facade=generation_facade,
        monitoring_facade=monitoring_facade, monitoring=monitoring,
        designer_controller=DesignerController(designer_facade),
        brand_controller=BrandController(brand_facade),
        collection_controller=CollectionController(collection_facade),
        search_controller=SearchController(search_facade) if search_facade else None,
        analytics_controller=AnalyticsController(analytics_facade),
        recommendation_controller=RecommendationController(recommendation_facade),
        monitor_controller=MonitorController(monitoring_facade) if monitoring_facade else None,
        closers=closers,
    )


def reindex(app: Application) -> None:
    """Перебудовує моделі читання (Elasticsearch, Neo4j) з MongoDB — джерела істини (розділ 4 звіту)."""
    if app.search_index is None and app.graph is None:
        log.error("ES_URL і NEO4J_URI не задано — перебудовувати нічого")
        return
    totals = {"designers": 0, "brands": 0, "collections": 0}
    for name, repository in (("designers", app.designer_repository), ("brands", app.brand_repository),
                             ("collections", app.collection_repository)):
        page = 0
        while batch := repository.get_all(page=page, size=1000):
            app.projector.project(**{name: batch}, strict=True, invalidate_cache=False)
            totals[name] += len(batch)
            page += 1
        log.info("Перебудовано %s: %d", name, totals[name])
    app.projector.invalidate_search_cache()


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


def _stop_event() -> threading.Event:
    """Event, який встановлюють SIGTERM (docker stop) і Ctrl+C: воркер дописує поточний пакет."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return stop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fashion.main")
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="разова генерація даних")
    generate.add_argument("--count", type=int, default=int(os.getenv("GENERATOR_COUNT", "500")),
                          help="скільки записів створити; 0 — без обмеження")
    generate.add_argument("--rate", type=float, default=float(os.getenv("GENERATOR_RATE", "5")),
                          help="записів за секунду; 0 — без затримки")
    generate.add_argument("--seed", type=int, default=None)
    generator = commands.add_parser("generator", help="генератор зі швидкістю з панелі керування")
    generator.add_argument("--rate", type=float, default=float(os.getenv("GENERATOR_RATE", "0")),
                           help="початкова швидкість, якщо на панелі ще не задано; 0 — пауза")
    reader = commands.add_parser("reader", help="фонове читання зі швидкістю з панелі керування")
    reader.add_argument("--rate", type=float, default=float(os.getenv("READER_RATE", "0")))
    reader.add_argument("--threads", type=int, default=16)
    commands.add_parser("queries", help="виконати всі запити до MongoDB і вивести результат")
    commands.add_parser("reindex", help="перебудувати Elasticsearch і Neo4j з MongoDB")
    serve = commands.add_parser("serve", help="вебінтерфейс і REST API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    benchmark = commands.add_parser("benchmark", help="швидкість запису: один шард проти трьох")
    benchmark.add_argument("--docs", type=int, default=20_000, help="документів на прогін (пакетний режим)")
    benchmark.add_argument("--repeats", type=int, default=3)
    loadtest = commands.add_parser("loadtest", help="навантажувальний тест HTTP API")
    loadtest.add_argument("--url", default=os.getenv("API_URL", "http://web:8000"))
    loadtest.add_argument("--rps", type=float, nargs="+", default=[10, 20, 50])
    loadtest.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args(argv)

    setup_logging(Path(os.getenv("LOG_DIR", "logs")), f"{args.command}.log")
    settings = Settings.from_env()
    log.info("MongoDB: %s/%s, Elasticsearch: %s, Neo4j: %s, Redis: %s", settings.mongo_uri,
             settings.mongo_db, settings.es_url or "вимкнено", settings.neo4j_uri or "вимкнено",
             settings.redis_url or "вимкнено")

    if args.command == "benchmark":
        from fashion.benchmark import run_benchmark
        run_benchmark(settings.mongo_uri, Path(os.getenv("LOG_DIR", "logs")), args.docs, args.repeats)
        return 0
    if args.command == "loadtest":
        from fashion.loadtest import run_loadtest
        run_loadtest(args.url, args.rps, args.seconds, Path(os.getenv("LOG_DIR", "logs")))
        return 0

    app = build_application(settings)
    log.info("Шардований кластер: %s", "так" if app.sharded else "ні (окремий mongod)")
    try:
        if args.command == "generate":
            DataGenerator(app.generation_facade, args.rate, args.seed).run(args.count or None)
        elif args.command in ("generator", "reader"):
            if app.monitoring_facade is None:
                log.error("REDIS_URL не задано: швидкість нема звідки читати")
                return 1
            if app.monitoring_facade.target_rate(args.command) is None:
                app.monitoring_facade.set_rates(**{"generator": None, "reader": None, args.command: args.rate})
            stop = _stop_event()
            if args.command == "generator":
                DataGenerator(app.generation_facade, args.rate,
                              workers=app.monitoring_facade).run(controlled=True, stop=stop)
            else:
                ShadowReader(app.collection_facade, app.brand_facade, app.monitoring_facade,
                             threads=args.threads).run(stop=stop)
        elif args.command == "queries":
            run_queries(app)
        elif args.command == "reindex":
            reindex(app)
        elif args.command == "serve":
            import uvicorn
            from fashion.adapters.web import Controllers, create_app
            if app.monitoring:
                app.monitoring.start_sampler()
            web = create_app(Controllers(
                designers=app.designer_controller, brands=app.brand_controller,
                collections=app.collection_controller, search=app.search_controller,
                analytics=app.analytics_controller, recommendations=app.recommendation_controller,
                monitor=app.monitor_controller))
            uvicorn.run(web, host=args.host, port=args.port, log_config=None)
    except KeyboardInterrupt:
        log.info("Зупинено користувачем")
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
