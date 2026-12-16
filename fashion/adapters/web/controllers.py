"""REST-контролери: приймають запит від маршруту і викликають фасад. Маршрути HTTP — у routes.py;
контролери не залежать від вебфреймворку."""
from uuid import UUID

from fashion.application.dto import (
    BrandCreateDto, BrandDetailsDto, BrandDto, ClusterStatusDto, CollectionCreateDto, CollectionDetailsDto,
    CollectionDto, CollectionFilterDto, DesignerCardDto, DesignerCreateDto, DesignerDetailsDto, DesignerDto,
    GarmentCreateDto, GarmentDetailsDto, GarmentDto, LogLevelDto, LogQueryDto, LogSearchResultDto,
    LogSettingsDto, MapReduceResultDto, MonitorStatsDto, RecommendationDto, SearchRequestDto, SearchResultDto,
    ShardDistributionDto, WorkerRatesDto,
)
from fashion.application.ports_in import (
    AnalyticsUseCase, BrandUseCase, ClusterUseCase, CollectionUseCase, DesignerUseCase, LogUseCase,
    MonitoringUseCase, RecommendationUseCase, SearchUseCase,
)


class BrandController:
    def __init__(self, facade: BrandUseCase):
        self._facade = facade

    def create(self, dto: BrandCreateDto) -> BrandDto:                      # POST   /api/brands
        return self._facade.create_brand(dto)

    def get(self, brand_id: UUID) -> BrandDetailsDto:                       # GET    /api/brands/{id}
        return self._facade.get_brand(brand_id)

    def list(self, page: int = 0, size: int = 20, order: str = "new") -> list[BrandDto]:  # GET /api/brands
        return self._facade.list_brands(page, size, order)

    # PUT /api/brands/{id}; version — із заголовка If-Match (оптимістичне блокування)
    def update(self, brand_id: UUID, dto: BrandCreateDto, version: int | None = None) -> BrandDto:
        return self._facade.update_brand(brand_id, dto, version)

    def delete(self, brand_id: UUID, version: int | None = None) -> None:   # DELETE /api/brands/{id}
        self._facade.delete_brand(brand_id, version)


class DesignerController:
    def __init__(self, facade: DesignerUseCase):
        self._facade = facade

    def create(self, dto: DesignerCreateDto) -> DesignerDto:                # POST   /api/designers
        return self._facade.create_designer(dto)

    def get(self, designer_id: UUID) -> DesignerDetailsDto:                 # GET    /api/designers/{id}
        return self._facade.get_designer(designer_id)

    def list(self, page: int = 0, size: int = 20, order: str = "new") -> list[DesignerCardDto]:
        return self._facade.list_designers(page, size, order)

    def update(self, designer_id: UUID, dto: DesignerCreateDto,            # PUT /api/designers/{id}
               version: int | None = None) -> DesignerDto:
        return self._facade.update_designer(designer_id, dto, version)

    def delete(self, designer_id: UUID, version: int | None = None) -> None:  # DELETE /api/designers/{id}
        self._facade.delete_designer(designer_id, version)


class CollectionController:
    def __init__(self, facade: CollectionUseCase):
        self._facade = facade

    def create(self, dto: CollectionCreateDto) -> CollectionDto:            # POST   /api/collections
        return self._facade.create_collection(dto)

    def get(self, collection_id: UUID) -> CollectionDetailsDto:             # GET    /api/collections/{id}
        return self._facade.get_collection(collection_id)

    def filter(self, season: str | None = None, year: int | None = None,    # GET    /api/collections
               style: str | None = None, page: int = 0, size: int = 20) -> list[CollectionDto]:
        return self._facade.filter_collections(
            CollectionFilterDto(season=season or None, year=year, style=style or None,
                                page=page, size=size))

    def update(self, collection_id: UUID, dto: CollectionCreateDto,
               version: int | None = None) -> CollectionDto:               # PUT    /api/collections/{id}
        return self._facade.update_collection(collection_id, dto, version)

    def delete(self, collection_id: UUID, version: int | None = None) -> None:  # DELETE /api/collections/{id}
        self._facade.delete_collection(collection_id, version)              # разом з моделями одягу

    def add_garment(self, collection_id: UUID, dto: GarmentCreateDto) -> GarmentDto:
        # POST /api/collections/{id}/garments: колекцію визначає шлях запиту, а не тіло
        dto.collection_id = collection_id
        return self._facade.add_garment(dto)

    def delete_garment(self, collection_id: UUID, garment_id: UUID,       # DELETE .../garments/{gid}
                       version: int | None = None) -> None:
        self._facade.delete_garment(garment_id, version)


class SearchController:
    def __init__(self, facade: SearchUseCase):
        self._facade = facade

    def search(self, q: str, page: int = 0, size: int = 20,                 # GET /api/search?q=
               entity_types: list[str] | None = None) -> SearchResultDto:
        return self._facade.search(SearchRequestDto(
            query=q, entity_types=entity_types or ["collection", "designer"], page=page, size=size))


class AnalyticsController:
    def __init__(self, facade: AnalyticsUseCase):
        self._facade = facade

    def materials(self) -> MapReduceResultDto:                              # GET /api/analytics/materials
        return self._facade.garment_material_statistics()

    def distribution(self) -> list[ShardDistributionDto]:                   # GET /api/analytics/distribution
        return self._facade.shard_distribution()


class RecommendationController:
    def __init__(self, facade: RecommendationUseCase):
        self._facade = facade

    def for_brand(self, brand_id: UUID) -> RecommendationDto:               # GET /api/brands/{id}/recommendations
        return self._facade.recommend_for_brand(brand_id)

    def garment(self, garment_id: UUID) -> GarmentDetailsDto:               # GET /api/garments/{id}
        return self._facade.garment_card(garment_id)


class MonitorController:
    def __init__(self, facade: MonitoringUseCase):
        self._facade = facade

    def stats(self) -> MonitorStatsDto:                                     # GET /api/monitor/stats
        return self._facade.stats()

    def get_rates(self) -> WorkerRatesDto:                                  # GET /api/monitor/rates
        return self._facade.get_rates()

    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto:
        return self._facade.set_rates(generator, reader)                    # PUT /api/monitor/rates


class ClusterController:
    def __init__(self, facade: ClusterUseCase):
        self._facade = facade

    def status(self) -> ClusterStatusDto:                                   # GET /api/cluster
        return self._facade.cluster_status()


class LogController:
    def __init__(self, facade: LogUseCase):
        self._facade = facade

    def search(self, query: LogQueryDto) -> LogSearchResultDto:            # GET /api/logs
        return self._facade.search_logs(query)

    def settings(self) -> LogSettingsDto:                                   # GET /api/logs/settings
        return self._facade.log_settings()

    def set_level(self, level: LogLevelDto) -> LogSettingsDto:              # PUT /api/logs/levels
        return self._facade.set_log_level(level)

    def reset_level(self, logger: str, service: str = "*") -> LogSettingsDto:  # DELETE /api/logs/levels
        return self._facade.reset_log_level(logger, service)
