from abc import ABC, abstractmethod
from uuid import UUID

from fashion.application.dto import (
    DesignerCardDto, BrandCreateDto, BrandDetailsDto, BrandDto, ClusterStatusDto, CollectionCreateDto,
    CollectionDetailsDto, CollectionDto, CollectionFilterDto, DesignerCreateDto,
    DesignerDetailsDto, DesignerDto, GarmentCreateDto, GarmentDetailsDto, GarmentDto,
    GenerationBatchDto, LogLevelDto, LogQueryDto, LogSearchResultDto, LogSettingsDto,
    MapReduceResultDto, MonitorStatsDto, RecommendationDto, SearchRequestDto, SearchResultDto,
    ShardDistributionDto, WorkerRatesDto,
)


class DesignerUseCase(ABC):
    @abstractmethod
    def create_designer(self, dto: DesignerCreateDto) -> DesignerDto: ...
    @abstractmethod
    def get_designer(self, designer_id: UUID) -> DesignerDetailsDto: ...
    @abstractmethod
    def list_designers(self, page: int, size: int, order: str = "new") -> list[DesignerCardDto]: ...
    @abstractmethod
    def update_designer(self, designer_id: UUID, dto: DesignerCreateDto,
                   expected_version: int | None = None) -> DesignerDto: ...
    @abstractmethod
    def delete_designer(self, designer_id: UUID, expected_version: int | None = None) -> None: ...


class BrandUseCase(ABC):
    @abstractmethod
    def create_brand(self, dto: BrandCreateDto) -> BrandDto: ...
    @abstractmethod
    def get_brand(self, brand_id: UUID) -> BrandDetailsDto: ...
    @abstractmethod
    def list_brands(self, page: int, size: int, order: str = "new") -> list[BrandDto]: ...
    @abstractmethod
    def update_brand(self, brand_id: UUID, dto: BrandCreateDto,
                   expected_version: int | None = None) -> BrandDto: ...
    @abstractmethod
    def delete_brand(self, brand_id: UUID, expected_version: int | None = None) -> None: ...


class CollectionUseCase(ABC):
    @abstractmethod
    def create_collection(self, dto: CollectionCreateDto) -> CollectionDto: ...
    @abstractmethod
    def get_collection(self, collection_id: UUID) -> CollectionDetailsDto: ...
    @abstractmethod
    def filter_collections(self, f: CollectionFilterDto) -> list[CollectionDto]: ...
    @abstractmethod
    def update_collection(self, collection_id: UUID, dto: CollectionCreateDto,
                   expected_version: int | None = None) -> CollectionDto: ...
    @abstractmethod
    def delete_collection(self, collection_id: UUID, expected_version: int | None = None) -> None: ...
    @abstractmethod
    def add_garment(self, dto: GarmentCreateDto) -> GarmentDto: ...
    @abstractmethod
    def delete_garment(self, garment_id: UUID, expected_version: int | None = None) -> None: ...
    @abstractmethod
    def sample_collection_ids(self, count: int) -> list[UUID]: ...


class SearchUseCase(ABC):
    @abstractmethod
    def search(self, request: SearchRequestDto) -> SearchResultDto: ...


class RecommendationUseCase(ABC):
    @abstractmethod
    def recommend_for_brand(self, brand_id: UUID) -> RecommendationDto:
        """Схожі бренди за стилістикою і спільними дизайнерами."""
    @abstractmethod
    def garment_card(self, garment_id: UUID) -> GarmentDetailsDto:
        """Модель одягу + речі з тієї ж колекції + схожі бренди."""


class AnalyticsUseCase(ABC):
    """Аналітичні запити, що збирають дані з усіх шардів."""
    @abstractmethod
    def garment_material_statistics(self) -> MapReduceResultDto: ...
    @abstractmethod
    def shard_distribution(self) -> list[ShardDistributionDto]: ...


class GenerationUseCase(ABC):
    """Запис даних від генератора."""
    @abstractmethod
    def save_batch(self, batch: GenerationBatchDto) -> int:
        """Пакет -> MongoDB, Elasticsearch, Neo4j. Повертає кількість записаних сутностей."""


class MonitoringUseCase(ABC):
    """Панель керування: швидкості генератора і фонового читача, статистика в реальному часі."""
    @abstractmethod
    def stats(self) -> MonitorStatsDto: ...
    @abstractmethod
    def get_rates(self) -> WorkerRatesDto: ...
    @abstractmethod
    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto: ...


class WorkerUseCase(ABC):
    """Порт для фонових воркерів (генератор, читач): цільова швидкість і звіт про роботу."""
    @abstractmethod
    def target_rate(self, worker: str) -> float | None: ...
    @abstractmethod
    def report(self, worker: str, counters: dict[str, int],
               latencies_ms: list[float] | None = None) -> None: ...


class ClusterUseCase(ABC):
    """Стан реплік усіх сховищ — для сторінки «Кластер» і демонстрації відмовостійкості."""
    @abstractmethod
    def cluster_status(self) -> ClusterStatusDto: ...


class LogUseCase(ABC):
    """Сервісне вікно логів: пошук, живе оновлення, керування рівнями без перезапуску."""
    @abstractmethod
    def search_logs(self, query: LogQueryDto) -> LogSearchResultDto: ...
    @abstractmethod
    def log_settings(self) -> LogSettingsDto: ...
    @abstractmethod
    def set_log_level(self, level: LogLevelDto) -> LogSettingsDto: ...
    @abstractmethod
    def reset_log_level(self, logger: str, service: str = "*") -> LogSettingsDto: ...
