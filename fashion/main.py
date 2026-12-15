"""Composition root і командний рядок.

    python -m fashion.main serve                       вебінтерфейс, панель керування і REST API (:8000)
    python -m fashion.main generator                   генератор, швидкість задає панель керування (0..5000/с)
    python -m fashion.main reader                      фонове читання, швидкість задає панель керування
    python -m fashion.main generate [--count N] [--rate R] [--seed S]   разова генерація N записів
    python -m fashion.main queries                     усі запити до MongoDB на живих даних
    python -m fashion.main reindex                     перебудувати Elasticsearch і Neo4j з MongoDB
    python -m fashion.main rename-designers            нові імена дизайнерам старого формату
    python -m fashion.main migrate [--status]          застосувати міграції схеми / показати журнал
    python -m fashion.main transfer --target-uri URI   онлайн-перенесення бази на інший сервер
    python -m fashion.main benchmark [--docs N]        запис: один шард проти трьох
    python -m fashion.main loadtest [--rps 10 20 50]   навантажувальний тест HTTP API (затримка, RPS)

Налаштування — змінні оточення (див. Settings): MONGO_URI, MONGO_DB, MONGO_READ_PREFERENCE,
MONGO_TRANSACTIONS, AUTO_MIGRATE, ES_URL (кілька вузлів через кому), ES_INDEX_PREFIX, ES_REPLICAS,
NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, REDIS_URL (redis://… або sentinel://h1:26379,h2:26379/master/db;
порожня змінна вимикає відповідну БД), LOG_DIR, LOG_CONFIG, LOG_LEVEL, GENERATOR_COUNT,
GENERATOR_RATE, READER_RATE.
"""
import argparse
import logging
import os
import random
import signal
import sys
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from neo4j import GraphDatabase
from pymongo import MongoClient, UpdateOne
from pymongo.database import Database

from fashion.adapters.inbound import (
    AnalyticsController, BrandController, ClusterController, CollectionController, DataGenerator,
    DesignerController, LogController, MonitorController, RecommendationController, SearchController,
    ShadowReader, person_name,
)
from fashion.adapters.migrations import MigrationContext, MigrationRunner, is_sharded_cluster
from fashion.adapters.outbound import (
    ElasticsearchClusterStatusRepository, ElasticsearchSearchRepository, MongoBrandRepository,
    MongoClusterStatusRepository, MongoCollectionRepository, MongoDesignerRepository,
    MongoGarmentRepository, MongoProjectionOutboxRepository, MongoShardQueryRepository,
    MongoStorageStatsRepository, MongoUnitOfWork, Neo4jClusterStatusRepository,
    Neo4jRecommendationRepository, Neo4jRelationRepository, RedisCacheRepository,
    RedisClusterStatusRepository, RedisLogStoreRepository, RedisSearchLogRepository,
    RedisWorkerControlRepository,
    connect_orm, elasticsearch_client, init_neo4j_schema, mongo_client, redis_client, redis_sentinel,
)
from fashion.application.dto import BrandCreateDto, CollectionFilterDto, DesignerCreateDto
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.facades import (
    AnalyticsFacade, BrandFacade, ClusterFacade, CollectionFacade, DesignerFacade, GenerationFacade, LogFacade,
    MonitoringFacade, RecommendationFacade, SearchFacade,
)
from fashion.application.services import (
    BrandInformationService, BrandRecommendationService, ClusterStatusService, CollaborationService,
    CollectionInformationService, DataGenerationService, DesignerInformationService,
    FullTextSearchService, GarmentInformationService, LogService, MonitoringService, ReadModelProjector,
    SearchCacheService, SearchStatisticsService, ShardMapReduceService,
)
from fashion.adapters import log_stream
from fashion.logging_setup import configured_levels, setup_logging

log = logging.getLogger("fashion.main")


@dataclass
class Settings:
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "fashion"
    mongo_read_preference: str | None = None   # перекриває readPreference з URI (фоновий читач)
    transactions: bool = True                  # MONGO_TRANSACTIONS=0 — запис без транзакцій
    generator_transactions: bool = False       # GENERATOR_TRANSACTIONS=1 — пакет генератора в транзакції
    auto_migrate: bool = True                  # AUTO_MIGRATE=0 — міграції лише командою migrate
    background_projection: bool = True         # генератор: проєкції в ES/Neo4j у фоновому потоці
    es_url: str | None = None
    es_index_prefix: str = ""                  # тести: окремі індекси test_*
    es_replicas: int = 0
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    redis_url: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mongo_uri=os.getenv("MONGO_URI", cls.mongo_uri),
            mongo_db=os.getenv("MONGO_DB", cls.mongo_db),
            mongo_read_preference=os.getenv("MONGO_READ_PREFERENCE") or None,
            transactions=os.getenv("MONGO_TRANSACTIONS", "1") != "0",
            generator_transactions=os.getenv("GENERATOR_TRANSACTIONS", "0") == "1",
            auto_migrate=os.getenv("AUTO_MIGRATE", "1") != "0",
            background_projection=os.getenv("BACKGROUND_PROJECTION", "1") != "0",
            es_url=os.getenv("ES_URL") or None,
            es_index_prefix=os.getenv("ES_INDEX_PREFIX", ""),
            es_replicas=int(os.getenv("ES_REPLICAS", "0")),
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
    unit_of_work: MongoUnitOfWork
    migrations: MigrationRunner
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
    cluster_controller: ClusterController | None
    log_store: RedisLogStoreRepository | None = None
    log_controller: LogController | None = None
    closers: list = field(default_factory=list)

    def close(self) -> None:
        # спершу фонові потоки, потім клієнти БД: інакше потоки ловлять «MongoClient after close»
        self.projector.stop()
        if self.monitoring:
            self.monitoring.stop()
        for close in self.closers:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def build_application(settings: Settings, migrate: bool | None = None) -> Application:
    """1) клієнти БД -> 2) адаптери-репозиторії -> 3) міграції -> 4) сервіси -> 5) фасади -> 6) контролери.

    MongoDB обов'язкова (джерело істини); Elasticsearch, Neo4j і Redis вмикаються, якщо задано
    їхню адресу, — без них відповідні функції повертають 503 або порожній результат.
    """
    # 1) клієнти БД (ORM-підключення MongoEngine дає і MongoClient для міграцій та транзакцій)
    mongo_options = {"serverSelectionTimeoutMS": 30_000}
    if settings.mongo_read_preference:
        mongo_options["readPreference"] = settings.mongo_read_preference
    client = connect_orm(settings.mongo_uri, settings.mongo_db, **mongo_options)
    db = client[settings.mongo_db]
    sharded = is_sharded_cluster(client)
    es_client = elasticsearch_client(settings.es_url) if settings.es_url else None
    neo4j_driver = None
    if settings.neo4j_uri:
        neo4j_driver = GraphDatabase.driver(settings.neo4j_uri, connection_timeout=5,
                                            max_transaction_retry_time=15,
                                            auth=(settings.neo4j_user, settings.neo4j_password))
        init_neo4j_schema(neo4j_driver)
    sentinel = redis_sentinel(settings.redis_url) if settings.redis_url else None
    redis = redis_client(settings.redis_url, sentinel) if settings.redis_url else None

    # 2) адаптери-репозиторії
    designer_repo = MongoDesignerRepository()
    brand_repo = MongoBrandRepository()
    collection_repo = MongoCollectionRepository()
    garment_repo = MongoGarmentRepository()
    shard_repo = MongoShardQueryRepository(client, settings.mongo_db)
    storage_stats = MongoStorageStatsRepository(db)
    outbox = MongoProjectionOutboxRepository(db)
    unit_of_work = MongoUnitOfWork(client, enabled=settings.transactions)
    search_index = (ElasticsearchSearchRepository(es_client, settings.es_index_prefix, settings.es_replicas)
                    if es_client else None)
    graph = Neo4jRelationRepository(neo4j_driver) if neo4j_driver else None
    recommendation_graph = Neo4jRecommendationRepository(neo4j_driver) if neo4j_driver else None
    cache = RedisCacheRepository(redis) if redis else None
    search_log = RedisSearchLogRepository(redis) if redis else None
    worker_control = RedisWorkerControlRepository(redis) if redis else None
    log_store = RedisLogStoreRepository(redis) if redis else None
    cluster_sources = []
    if sharded:
        mongos_hosts = [h.strip() for h in settings.mongo_uri.split("://", 1)[1].split("/", 1)[0].split(",")]
        cluster_sources.append(MongoClusterStatusRepository(client, mongos_hosts))
    if es_client:
        cluster_sources.append(ElasticsearchClusterStatusRepository(
            es_client, [n.split("//")[-1].split(":")[0] for n in settings.es_url.split(",")]))
    if sentinel:
        master = [p for p in settings.redis_url.split("/") if p][-2]
        cluster_sources.append(RedisClusterStatusRepository(sentinel, master))
    if neo4j_driver:
        cluster_sources.append(Neo4jClusterStatusRepository(
            neo4j_driver, settings.neo4j_uri.split("//")[-1].split(":")[0]))

    # 3) міграції схеми: застосовуються лише відсутні в журналі schema_migrations
    migrations = MigrationRunner(MigrationContext(client, settings.mongo_db, search_index,
                                                  designer_repo, collection_repo))
    if settings.auto_migrate if migrate is None else migrate:
        if applied := migrations.migrate():
            log.info("Застосовано міграції: %s", ", ".join(applied))

    # 4) сервіси
    projector = ReadModelProjector(search_index, graph, cache, outbox, designer_repo, brand_repo,
                                   collection_repo)
    designers = DesignerInformationService(designer_repo, brand_repo, collection_repo, projector, unit_of_work)
    brands = BrandInformationService(brand_repo, designer_repo, collection_repo, projector, unit_of_work)
    collections = CollectionInformationService(collection_repo, brand_repo, designer_repo, projector,
                                               unit_of_work, garment_repo)
    garments = GarmentInformationService(garment_repo, collection_repo, unit_of_work)
    collaboration = CollaborationService(designer_repo, collection_repo, graph)
    recommendation = BrandRecommendationService(recommendation_graph, brand_repo, garment_repo)
    # Генератор за замовчуванням пише без розподілених транзакцій (ідемпотентно)
    generation_uow = (unit_of_work if settings.generator_transactions
                      else MongoUnitOfWork(client, enabled=False))
    generation = DataGenerationService(designer_repo, brand_repo, collection_repo, garment_repo, projector,
                                       generation_uow, settings.background_projection)
    map_reduce = ShardMapReduceService(shard_repo)
    full_text = FullTextSearchService(search_index) if search_index else None
    search_cache = SearchCacheService(cache) if cache else None
    search_statistics = SearchStatisticsService(search_log)
    monitoring = (MonitoringService(worker_control, storage_stats, search_statistics, projector)
                  if worker_control else None)
    cluster = ClusterStatusService(cluster_sources, projector)
    logs = LogService(log_store, configured_levels(LogService.LOGGERS)) if log_store else None

    # 5) фасади
    designer_facade = DesignerFacade(designers, collaboration)
    brand_facade = BrandFacade(brands, collaboration, collections)
    collection_facade = CollectionFacade(collections, garments, brands, designers)
    search_facade = SearchFacade(full_text, search_cache, search_statistics) if full_text else None
    analytics_facade = AnalyticsFacade(map_reduce)
    recommendation_facade = RecommendationFacade(recommendation, brands, collections, garments)
    generation_facade = GenerationFacade(generation)
    monitoring_facade = MonitoringFacade(monitoring) if monitoring else None

    # 6) вхідні адаптери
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
        projector=projector, unit_of_work=unit_of_work, migrations=migrations,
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
        cluster_controller=ClusterController(ClusterFacade(cluster)),
        log_store=log_store,
        log_controller=LogController(LogFacade(logs)) if logs else None,
        closers=closers,
    )


def reindex(app: Application) -> None:
    """Перебудовує моделі читання (Elasticsearch, Neo4j) з MongoDB — джерела істини."""
    if app.search_index is None and app.graph is None:
        log.error("ES_URL і NEO4J_URI не задано — перебудовувати нічого")
        return
    totals = {"designers": 0, "brands": 0, "collections": 0}
    for name, repository in (("designers", app.designer_repository), ("brands", app.brand_repository),
                             ("collections", app.collection_repository)):
        for batch in repository.iterate_all(1000):   # keyset-пагінація: без skip
            app.projector.project(**{name: batch}, strict=True, invalidate_cache=False)
            totals[name] += len(batch)
        log.info("Перебудовано %s: %d", name, totals[name])
    app.projector.invalidate_search_cache()


def rename_designers(app: Application) -> None:
    """«Ім'я Прізвище» -> «Ім'я По батькові Прізвище» (ім'я залежить від id, тож повтор нічого не змінить)."""
    total = 0
    for batch in app.designer_repository.iterate_all(1000):
        updates, renamed = [], []
        for d in batch:
            if len(d.name.split()) != 2:
                continue
            name, female = person_name(random.Random(d.id.int))
            bio = d.biography.replace(d.name, name, 1)
            bio = bio.replace("дизайнер(ка)", "дизайнерка" if female else "дизайнер", 1)
            updates.append(UpdateOne({"_id": d.id}, {"$set": {"name": name, "biography": bio},
                                                     "$inc": {"version": 1}}))
            renamed.append(replace(d, name=name, biography=bio, version=d.version + 1))
        if updates:
            app.db.designers.bulk_write(updates, ordered=False)
            app.projector.project(designers=renamed, strict=True, invalidate_cache=False)
            total += len(updates)
            log.info("Перейменовано %d", total)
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
    commands.add_parser("rename-designers", help="нові імена дизайнерам старого формату")
    migrate = commands.add_parser("migrate", help="застосувати міграції схеми")
    migrate.add_argument("--status", action="store_true", help="лише показати журнал міграцій")
    transfer = commands.add_parser("transfer", help="онлайн-перенесення бази на інший сервер")
    transfer.add_argument("--target-uri", required=True)
    transfer.add_argument("--target-db", default=None, help="за замовчуванням — та сама назва бази")
    transfer.add_argument("--idle", type=float, default=5.0, help="завершити, коли змін немає N секунд")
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

    app = build_application(settings, migrate=False if args.command == "migrate" else None)
    journal = None
    if app.log_store is not None:   # логи процесу -> спільний журнал (сторінка «Логи»)
        journal = log_stream.install(app.log_store, args.command, configured_levels(LogService.LOGGERS))
    log.info("Шардований кластер: %s, транзакції: %s", "так" if app.sharded else "ні (окремий mongod)",
             "так" if app.unit_of_work.transactional else "ні")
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
                app.projector.start_recovery()   # відкладені проєкції (outbox) — у фоні
                DataGenerator(app.generation_facade, args.rate,
                              workers=app.monitoring_facade).run(controlled=True, stop=stop)
            else:
                ShadowReader(app.collection_facade, app.brand_facade, app.monitoring_facade,
                             threads=args.threads).run(stop=stop)
        elif args.command == "queries":
            run_queries(app)
        elif args.command == "reindex":
            reindex(app)
        elif args.command == "rename-designers":
            rename_designers(app)
        elif args.command == "migrate":
            if not args.status:
                applied = app.migrations.migrate()
                log.info("Застосовано: %s", ", ".join(applied) if applied else "нічого (схема актуальна)")
            for migration_id, description, record in app.migrations.status():
                log.info("%-28s %-55s %s", migration_id, description,
                         f"{record['applied_at']:%Y-%m-%d %H:%M:%S} {record['duration_ms']:.0f} мс — "
                         f"{record['summary']}" if record else "ОЧІКУЄ")
        elif args.command == "transfer":
            from fashion.adapters.transfer import transfer as run_transfer
            target = mongo_client(args.target_uri, serverSelectionTimeoutMS=30_000)
            report = run_transfer(app.client, settings.mongo_db, target, args.target_db or settings.mongo_db,
                                  idle_seconds=args.idle)
            target.close()
            return 0 if report.ok else 2
        elif args.command == "serve":
            import uvicorn
            from fashion.adapters.web import Controllers, create_app
            if app.monitoring:
                app.monitoring.start_sampler()
            app.projector.start_recovery()
            web = create_app(Controllers(
                designers=app.designer_controller, brands=app.brand_controller,
                collections=app.collection_controller, search=app.search_controller,
                analytics=app.analytics_controller, recommendations=app.recommendation_controller,
                monitor=app.monitor_controller, cluster=app.cluster_controller, logs=app.log_controller))
            uvicorn.run(web, host=args.host, port=args.port, log_config=None)
    except KeyboardInterrupt:
        log.info("Зупинено користувачем")
    finally:
        if journal is not None:
            journal.close()   # дописати буфер у журнал до закриття з'єднання з Redis
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
