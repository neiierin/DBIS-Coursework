#вихідні порти
from abc import ABC, abstractmethod
from typing import Generic, TypeVar
from uuid import UUID

from fashion.domain.models import Brand, Collection, Designer, Garment
from fashion.application.dto import (
    BrandSimilarityDto, CollectionFilterDto, CollaborationDto, SearchLogEntryDto,
    SearchRequestDto, SearchResultDto, ShardDistributionDto, ShardMapResultDto,
)

T = TypeVar("T")

# Базовий CRUD-порт
class CrudRepository(ABC, Generic[T]):
    """Базовий CRUD-порт для всіх документних репозиторіїв."""
    @abstractmethod
    def create(self, entity: T) -> T: ...
    @abstractmethod
    def create_many(self, entities: list[T]) -> int:
        """Пакетний запис. Ідемпотентний: повторний запис того самого id не є помилкою,
        тому пакет після збою можна безпечно надіслати ще раз. Повертає кількість нових документів."""
    @abstractmethod
    def get_by_id(self, id: UUID) -> T | None: ...
    @abstractmethod
    def get_by_ids(self, ids: list[UUID]) -> list[T]: ...
    @abstractmethod
    def get_all(self, page: int = 0, size: int = 20) -> list[T]: ...
    @abstractmethod
    def update(self, id: UUID, entity: T) -> T: ...
    @abstractmethod
    def delete(self, id: UUID) -> None: ...


#MongoDB
class DesignerRepository(CrudRepository[Designer], ABC):
    pass


class BrandRepository(CrudRepository[Brand], ABC):
    @abstractmethod
    def find_by_style_category(self, style_category: str) -> list[Brand]: ...
    @abstractmethod
    def find_by_head_designer_id(self, designer_id: UUID) -> list[Brand]: ...


class CollectionRepository(CrudRepository[Collection], ABC):
    @abstractmethod
    def find_by_filter(self, f: CollectionFilterDto,
                       brand_ids: list[UUID] | None = None) -> list[Collection]:
        """Сезон і рік беруться з f; стиль сервіс заздалегідь перетворює на brand_ids."""
    @abstractmethod
    def find_by_brand_id(self, brand_id: UUID) -> list[Collection]: ...
    @abstractmethod
    def find_by_designer_id(self, designer_id: UUID) -> list[Collection]: ...
    @abstractmethod
    def sample_ids(self, count: int) -> list[UUID]:
        """Випадкові id колекцій — для фонового читача."""


class GarmentRepository(CrudRepository[Garment], ABC):
    @abstractmethod
    def find_by_collection_id(self, collection_id: UUID) -> list[Garment]: ...


class StorageStatsRepository(ABC):
    """Кількість документів в основному сховищі — для статистики запису в реальному часі."""
    @abstractmethod
    def document_counts(self) -> dict[str, int]: ...


#MongoDB: запити безпосередньо до шардів
class ShardQueryRepository(ABC):
    """Map-фаза виконується на кожному шарді окремо; reduce — у прикладному сервісі."""
    @abstractmethod
    def map_garment_materials(self) -> list[ShardMapResultDto]: ...
    @abstractmethod
    def aggregate_garment_materials_via_router(self) -> dict[str, int]:
        """Той самий підсумок однією агрегацією через mongos — для перевірки reduce."""
    @abstractmethod
    def document_distribution(self) -> list[ShardDistributionDto]: ...


#Neo4j
class RelationGraphRepository(ABC):
    """(Дизайнер)-[:РОЗРОБИВ]->(Колекція)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(Бренд),
    (Дизайнер)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(Бренд)."""
    @abstractmethod
    def save_graph(self, designers: list[Designer], brands: list[Brand],
                   collections: list[Collection]) -> None:
        """Ідемпотентно створює/оновлює вузли та ребра (MERGE)."""
    @abstractmethod
    def find_collaborations(self, designer_id: UUID, limit: int = 20) -> list[CollaborationDto]: ...
    @abstractmethod
    def delete_node(self, entity_type: str, entity_id: UUID) -> None: ...


class RecommendationGraphRepository(ABC):
    @abstractmethod
    def find_similar_brands(self, brand_id: UUID, limit: int = 5) -> list[BrandSimilarityDto]: ...


#Elasticsearch
class SearchIndexRepository(ABC):
    @abstractmethod
    def search(self, request: SearchRequestDto) -> SearchResultDto: ...
    @abstractmethod
    def index_collection(self, collection: Collection) -> None: ...
    @abstractmethod
    def index_designer(self, designer: Designer) -> None: ...
    @abstractmethod
    def index_many(self, designers: list[Designer], collections: list[Collection]) -> None:
        """Пакетна індексація (bulk API)."""
    @abstractmethod
    def delete_from_index(self, entity_type: str, entity_id: UUID) -> None: ...


#Redis
class CacheRepository(ABC):
    """Кеш «ключ → JSON-значення» з TTL. invalidate(prefix) робить застарілими всі ключі з префіксом."""
    @abstractmethod
    def get(self, key: str) -> dict | None: ...
    @abstractmethod
    def put(self, key: str, value: dict, ttl_seconds: int = 60) -> None: ...
    @abstractmethod
    def invalidate(self, prefix: str) -> None: ...


class SearchLogRepository(ABC):
    """Останні пошукові запити користувачів."""
    @abstractmethod
    def record(self, entry: SearchLogEntryDto) -> None: ...
    @abstractmethod
    def recent(self, limit: int = 20) -> list[SearchLogEntryDto]: ...


class WorkerControlRepository(ABC):
    """Спільний стан генератора, фонового читача і вебзастосунку:
    цільові швидкості (UI → воркер) та лічильники (воркер → UI)."""
    @abstractmethod
    def get_rate(self, worker: str) -> float | None: ...
    @abstractmethod
    def set_rate(self, worker: str, rate: float) -> None: ...
    @abstractmethod
    def add_counters(self, worker: str, values: dict[str, int]) -> None: ...
    @abstractmethod
    def counters(self, worker: str) -> dict[str, int]: ...
    @abstractmethod
    def add_latencies(self, worker: str, values_ms: list[float]) -> None: ...
    @abstractmethod
    def latencies(self, worker: str) -> list[float]: ...
