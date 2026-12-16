"""Збирання застосунку (composition root): підключення до БД -> репозиторії -> сервіси -> фасади
-> контролери. Тут єдине місце, де шари з'єднуються між собою."""
import logging
from dataclasses import dataclass, field

from neo4j import GraphDatabase
from pymongo import MongoClient
from pymongo.database import Database

from fashion.adapters.storage.elasticsearch_index import (
    ElasticsearchClusterStatusRepository, ElasticsearchSearchRepository, elasticsearch_client,
)
from fashion.adapters.storage.migrations import MigrationContext, MigrationRunner, is_sharded_cluster
from fashion.adapters.storage.mongo import MongoUnitOfWork, connect_orm
from fashion.adapters.storage.mongo_cluster import (
    MongoClusterStatusRepository, MongoShardQueryRepository, MongoStorageStatsRepository,
)
from fashion.adapters.storage.mongo_repositories import (
    MongoBrandRepository, MongoCollectionRepository, MongoDesignerRepository, MongoGarmentRepository,
    MongoProjectionOutboxRepository,
)
from fashion.adapters.storage.neo4j_graph import (
    Neo4jClusterStatusRepository, Neo4jRecommendationRepository, Neo4jRelationRepository, init_neo4j_schema,
)
from fashion.adapters.system_memory import LinuxMemoryProbe
from fashion.adapters.storage.redis_store import (
    RedisCacheRepository, RedisClusterStatusRepository, RedisLogStoreRepository, RedisSearchLogRepository,
    RedisWorkerControlRepository, redis_client, redis_sentinel,
)
from fashion.adapters.web.controllers import (
    AnalyticsController, BrandController, ClusterController, CollectionController, DesignerController,
    LogController, MonitorController, RecommendationController, SearchController,
)
from fashion.application.facades import (
    AnalyticsFacade, BrandFacade, ClusterFacade, CollectionFacade, DesignerFacade, GenerationFacade,
    LogFacade, MonitoringFacade, RecommendationFacade, SearchFacade,
)
from fashion.application.services.analytics import ShardMapReduceService
from fashion.application.services.catalog import (
    BrandInformationService, CollectionInformationService, DesignerInformationService,
    GarmentInformationService,
)
from fashion.application.services.generation import DataGenerationService
from fashion.application.services.logs import LogService
from fashion.application.services.monitoring import ClusterStatusService, MonitoringService
from fashion.application.services.projection import ReadModelProjector
from fashion.application.services.relations import BrandRecommendationService, CollaborationService
from fashion.application.services.search import (
    FullTextSearchService, SearchCacheService, SearchStatisticsService,
)
from fashion.logging_setup import configured_levels
from fashion.settings import Settings


log = logging.getLogger("fashion.main")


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
    memory: LinuxMemoryProbe | None = None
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
    memory = LinuxMemoryProbe(settings.memory_pause_mb)
    monitoring = (MonitoringService(worker_control, storage_stats, search_statistics, projector, memory)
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
        memory=memory, log_store=log_store,
        log_controller=LogController(LogFacade(logs)) if logs else None,
        closers=closers,
    )
