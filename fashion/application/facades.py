import time
from uuid import UUID

from fashion.application.dto import (
    BrandCreateDto, BrandDetailsDto, BrandDto, ClusterStatusDto, CollectionCreateDto, CollectionDetailsDto,
    CollectionDto, CollectionFilterDto, DesignerCardDto, DesignerCreateDto, DesignerDetailsDto, DesignerDto,
    GarmentCreateDto, GarmentDetailsDto, GarmentDto, GenerationBatchDto, LogLevelDto, LogQueryDto,
    LogSearchResultDto, LogSettingsDto, MapReduceResultDto, MonitorStatsDto, RecommendationDto,
    SearchRequestDto, SearchResultDto, ShardDistributionDto, WorkerRatesDto,
)
from fashion.application.ports_in import (
    AnalyticsUseCase, BrandUseCase, ClusterUseCase, CollectionUseCase, DesignerUseCase, GenerationUseCase,
    LogUseCase, MonitoringUseCase, RecommendationUseCase, SearchUseCase, WorkerUseCase,
)
from fashion.application.services.analytics import ShardMapReduceService
from fashion.application.services.catalog import (
    BrandInformationService, CollectionInformationService, DesignerInformationService,
    GarmentInformationService,
)
from fashion.application.services.generation import DataGenerationService
from fashion.application.services.logs import LogService
from fashion.application.services.monitoring import ClusterStatusService, MonitoringService
from fashion.application.services.relations import BrandRecommendationService, CollaborationService
from fashion.application.services.search import (
    FullTextSearchService, SearchCacheService, SearchStatisticsService,
)


def _unavailable(**sections) -> list[str]:
    """Розділи картки, які сервіс повернув як None (допоміжне сховище недоступне)."""
    return [name for name, value in sections.items() if value is None]


class DesignerFacade(DesignerUseCase):
    def __init__(self, information: DesignerInformationService,
                 collaboration: CollaborationService):
        self._information = information
        self._collaboration = collaboration

    def create_designer(self, dto: DesignerCreateDto) -> DesignerDto:
        return self._information.create(dto)

    def get_designer(self, designer_id: UUID) -> DesignerDetailsDto:
        collaborations = self._collaboration.get_collaborations(designer_id)
        return DesignerDetailsDto(
            designer=self._information.get_by_id(designer_id),
            collections=self._collaboration.get_collections(designer_id),
            collaborations=collaborations or [],
            unavailable=_unavailable(collaborations=collaborations),
        )

    def list_designers(self, page: int, size: int, order: str = "new") -> list[DesignerCardDto]:
        return self._information.get_all(page, size, order)

    def update_designer(self, designer_id: UUID, dto: DesignerCreateDto,
                   expected_version: int | None = None) -> DesignerDto:
        return self._information.update(designer_id, dto, expected_version)

    def delete_designer(self, designer_id: UUID, expected_version: int | None = None) -> None:
        self._information.delete(designer_id, expected_version)


class BrandFacade(BrandUseCase):
    def __init__(self, information: BrandInformationService,
                 collaboration: CollaborationService,
                 collections: CollectionInformationService):
        self._information = information
        self._collaboration = collaboration
        self._collections = collections

    def create_brand(self, dto: BrandCreateDto) -> BrandDto:
        return self._information.create(dto)

    def get_brand(self, brand_id: UUID) -> BrandDetailsDto:
        brand = self._information.get_by_id(brand_id)
        collaborations = self._collaboration.get_collaborations(brand.head_designer_id)
        return BrandDetailsDto(
            brand=brand,
            head_designer=self._collaboration.get_head_designer(brand.head_designer_id),
            collaborations=collaborations or [],
            collections=self._collections.get_by_brand(brand_id),
            unavailable=_unavailable(collaborations=collaborations),
        )

    def list_brands(self, page: int, size: int, order: str = "new") -> list[BrandDto]:
        return self._information.get_all(page, size, order)

    def update_brand(self, brand_id: UUID, dto: BrandCreateDto,
                   expected_version: int | None = None) -> BrandDto:
        return self._information.update(brand_id, dto, expected_version)

    def delete_brand(self, brand_id: UUID, expected_version: int | None = None) -> None:
        self._information.delete(brand_id, expected_version)


class CollectionFacade(CollectionUseCase):
    def __init__(self, information: CollectionInformationService,
                 garments: GarmentInformationService,
                 brands: BrandInformationService,
                 designers: DesignerInformationService):
        self._information = information
        self._garments = garments
        self._brands = brands
        self._designers = designers

    def create_collection(self, dto: CollectionCreateDto) -> CollectionDto:
        return self._information.create(dto)

    def get_collection(self, collection_id: UUID) -> CollectionDetailsDto:
        collection = self._information.get_by_id(collection_id)
        return CollectionDetailsDto(
            collection=collection,
            brand=self._brands.get_by_id(collection.brand_id),
            designers=self._designers.get_by_ids(collection.designer_ids),
            garments=self._garments.get_by_collection(collection_id),
        )

    def filter_collections(self, f: CollectionFilterDto) -> list[CollectionDto]:
        return self._information.filter(f)

    def update_collection(self, collection_id: UUID, dto: CollectionCreateDto,
                   expected_version: int | None = None) -> CollectionDto:
        return self._information.update(collection_id, dto, expected_version)

    def delete_collection(self, collection_id: UUID, expected_version: int | None = None) -> None:
        # Каскад: колекція і всі її моделі одягу видаляються однією транзакцією
        self._information.delete(collection_id, expected_version)

    def add_garment(self, dto: GarmentCreateDto) -> GarmentDto:
        return self._garments.create(dto)

    def delete_garment(self, garment_id: UUID, expected_version: int | None = None) -> None:
        self._garments.delete(garment_id, expected_version)

    def sample_collection_ids(self, count: int) -> list[UUID]:
        return self._information.sample_ids(count)


class SearchFacade(SearchUseCase):
    """Пошук: Redis (нормалізований ключ) -> при промаху Elasticsearch -> запис у кеш і в статистику."""
    def __init__(self, search: FullTextSearchService, cache: SearchCacheService | None = None,
                 statistics: SearchStatisticsService | None = None):
        self._search = search
        self._cache = cache
        self._statistics = statistics

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        if not request.query.strip():
            return SearchResultDto(total=0)
        started = time.perf_counter()
        result = self._cache.get_cached(request) if self._cache else None
        if result is None:
            result = self._search.search(request)
            if self._cache:
                self._cache.put_cached(request, result)
                result.cache_key = self._cache.key(request)
        result.took_ms = round((time.perf_counter() - started) * 1000, 2)
        if self._statistics:
            self._statistics.record(request, result)
        return result


class AnalyticsFacade(AnalyticsUseCase):
    def __init__(self, map_reduce: ShardMapReduceService):
        self._map_reduce = map_reduce

    def garment_material_statistics(self) -> MapReduceResultDto:
        return self._map_reduce.garment_material_statistics()

    def shard_distribution(self) -> list[ShardDistributionDto]:
        return self._map_reduce.shard_distribution()


class RecommendationFacade(RecommendationUseCase):
    def __init__(self, recommendation: BrandRecommendationService,
                 brands: BrandInformationService,
                 collections: CollectionInformationService,
                 garments: GarmentInformationService):
        self._recommendation = recommendation
        self._brands = brands
        self._collections = collections
        self._garments = garments

    def recommend_for_brand(self, brand_id: UUID) -> RecommendationDto:
        self._brands.get_by_id(brand_id)  # 404, якщо бренду немає
        # Повністю спирається на Neo4j: при його відмові — 200 з позначкою «тимчасово недоступно»
        similar = self._recommendation.similar_brands(brand_id)
        return RecommendationDto(similar_brands=similar or [], unavailable=_unavailable(similar_brands=similar))

    def garment_card(self, garment_id: UUID) -> GarmentDetailsDto:
        garment = self._garments.get_by_id(garment_id)
        collection = self._collections.get_by_id(garment.collection_id)
        similar = self._recommendation.similar_brands(collection.brand_id)
        return GarmentDetailsDto(
            garment=garment,
            collection=collection,
            brand=self._brands.get_by_id(collection.brand_id),
            recommendations=RecommendationDto(
                similar_brands=similar or [],
                same_collection_garments=self._recommendation.same_collection_garments(
                    collection.id, exclude_id=garment.id),
                unavailable=_unavailable(similar_brands=similar),
            ),
        )


class GenerationFacade(GenerationUseCase):
    def __init__(self, generation: DataGenerationService):
        self._generation = generation

    def save_batch(self, batch: GenerationBatchDto) -> int:
        return self._generation.save_batch(batch)


class MonitoringFacade(MonitoringUseCase, WorkerUseCase):
    """Панель керування (UI) і фонові воркери працюють з тим самим станом у Redis."""
    def __init__(self, monitoring: MonitoringService):
        self._monitoring = monitoring

    def stats(self) -> MonitorStatsDto:
        return self._monitoring.stats()

    def get_rates(self) -> WorkerRatesDto:
        return self._monitoring.get_rates()

    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto:
        return self._monitoring.set_rates(generator, reader)

    def target_rate(self, worker: str) -> float | None:
        return self._monitoring.target_rate(worker)

    def report(self, worker: str, counters: dict[str, int],
               latencies_ms: list[float] | None = None) -> None:
        self._monitoring.report(worker, counters, latencies_ms)


class ClusterFacade(ClusterUseCase):
    def __init__(self, cluster: ClusterStatusService):
        self._cluster = cluster

    def cluster_status(self) -> ClusterStatusDto:
        return self._cluster.status()


class LogFacade(LogUseCase):
    def __init__(self, logs: LogService):
        self._logs = logs

    def search_logs(self, query: LogQueryDto) -> LogSearchResultDto:
        return self._logs.search(query)

    def log_settings(self) -> LogSettingsDto:
        return self._logs.settings()

    def set_log_level(self, level: LogLevelDto) -> LogSettingsDto:
        return self._logs.set_level(level)

    def reset_log_level(self, logger: str, service: str = "*") -> LogSettingsDto:
        return self._logs.reset_level(logger, service)
