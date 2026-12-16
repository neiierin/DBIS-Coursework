#вихідні порти
from abc import ABC, abstractmethod
from typing import Callable, Generic, Iterator, TypeVar
from uuid import UUID

from fashion.domain.models import Brand, Collection, Designer, Garment
from fashion.application.dto import (
    BrandSimilarityDto, ClusterComponentDto, CollectionFilterDto, CollaborationDto, LogEntryDto,
    LogLevelDto, OutboxEntryDto, SearchLogEntryDto, SearchRequestDto, SearchResultDto, ShardDistributionDto,
    ShardMapResultDto,
)

T = TypeVar("T")
R = TypeVar("R")


# Транзакції
class UnitOfWork(ABC):
    """Межа транзакції. Усі виклики репозиторіїв усередині work() виконуються атомарно:
    або всі зміни видно, або жодної. Тимчасові конфлікти (WriteConflict, вибори первинного
    вузла) — повтор усього work(), тому work() має бути ідемпотентною функцією."""
    @abstractmethod
    def run(self, work: Callable[[], R]) -> R: ...
    @property
    @abstractmethod
    def transactional(self) -> bool:
        """False — сховище не підтримує транзакцій (окремий mongod): work() виконується як є."""


# Базовий CRUD-порт
class CrudRepository(ABC, Generic[T]):
    """Базовий CRUD-порт для всіх документних репозиторіїв."""
    @abstractmethod
    def create(self, entity: T) -> T:
        """DuplicateIdError — документ із таким id уже є."""
    @abstractmethod
    def create_many(self, entities: list[T]) -> int:
        """Пакетний запис. Поза транзакцією ідемпотентний: повторний запис того самого id не є
        помилкою, тому пакет після збою можна надіслати ще раз. У транзакції дублікат — DuplicateIdError
        (уся транзакція відкочується). Повертає кількість нових документів."""
    @abstractmethod
    def get_by_id(self, id: UUID) -> T | None: ...
    @abstractmethod
    def get_by_ids(self, ids: list[UUID]) -> list[T]: ...
    @abstractmethod
    def get_all(self, page: int = 0, size: int = 20, order: str | None = None) -> list[T]:
        """order: None — типовий порядок репозиторію; "new" — спершу нові; "name" — за абеткою (укр.)."""
    @abstractmethod
    def iterate_all(self, batch_size: int = 1000) -> Iterator[list[T]]:
        """Усі документи пакетами за зростанням id (keyset-пагінація: без skip)."""
    @abstractmethod
    def update(self, id: UUID, entity: T, expected_version: int | None = None) -> T:
        """Атомарно замінює поля і збільшує version. expected_version задано і не збігається —
        ConcurrentModificationError; документа немає — NotFoundError."""
    @abstractmethod
    def delete(self, id: UUID, expected_version: int | None = None) -> bool: ...
    @abstractmethod
    def touch(self, ids: list[UUID]) -> int:
        """Фіксує посилання на документи в поточній транзакції (запис службового лічильника).
        Дві транзакції, що торкаються одного документа, не можуть обидві зафіксуватися —
        так створення посилання і видалення цілі впорядковуються. Повертає кількість знайдених."""


#MongoDB
class DesignerRepository(CrudRepository[Designer], ABC):
    pass


class BrandRepository(CrudRepository[Brand], ABC):
    @abstractmethod
    def find_by_style_category(self, style_category: str) -> list[Brand]: ...
    @abstractmethod
    def find_by_head_designer_id(self, designer_id: UUID) -> list[Brand]: ...
    @abstractmethod
    def exists_by_head_designer_id(self, designer_id: UUID) -> bool: ...


class CollectionRepository(CrudRepository[Collection], ABC):
    @abstractmethod
    def find_by_filter(self, f: CollectionFilterDto) -> list[Collection]:
        """Сезон, рік і стиль бренду (поле brand_style колекції)."""
    @abstractmethod
    def set_brand_style(self, brand_id: UUID, style: str) -> int:
        """Оновлює копію стилю в усіх колекціях бренду."""
    @abstractmethod
    def find_by_brand_id(self, brand_id: UUID) -> list[Collection]: ...
    @abstractmethod
    def find_by_designer_id(self, designer_id: UUID) -> list[Collection]: ...
    @abstractmethod
    def find_by_designer_ids(self, designer_ids: list[UUID]) -> list[Collection]: ...
    @abstractmethod
    def exists_by_brand_id(self, brand_id: UUID) -> bool: ...
    @abstractmethod
    def exists_by_designer_id(self, designer_id: UUID) -> bool: ...
    @abstractmethod
    def sample_ids(self, count: int) -> list[UUID]:
        """Випадкові id колекцій — для фонового читача."""


class GarmentRepository(CrudRepository[Garment], ABC):
    @abstractmethod
    def find_by_collection_id(self, collection_id: UUID) -> list[Garment]: ...
    @abstractmethod
    def delete_by_collection_id(self, collection_id: UUID) -> int: ...


class StorageStatsRepository(ABC):
    """Кількість документів в основному сховищі — для статистики запису в реальному часі."""
    @abstractmethod
    def document_counts(self) -> dict[str, int]: ...


class ProjectionOutboxRepository(ABC):
    """Transactional outbox: запис додається в тій самій транзакції, що й зміна даних,
    і видаляється після успішної проєкції в Elasticsearch/Neo4j. Якщо процес упав або
    модель читання недоступна, запис лишається, і його повторює фонова відновлювальна задача."""
    @abstractmethod
    def add(self, entry: OutboxEntryDto, available_after_s: float) -> UUID:
        """Запис стає доступним для повтору через available_after_s секунд: до того його
        обробляє сам процес, що записав (пряма або фонова проєкція)."""
    @abstractmethod
    def claim(self, limit: int, lease_s: float) -> list[OutboxEntryDto]:
        """Забирає до limit доступних записів на lease_s секунд (інші процеси їх не беруть)."""
    @abstractmethod
    def ack(self, entry_id: UUID) -> None: ...
    @abstractmethod
    def size(self) -> int: ...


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


class ClusterStatusRepository(ABC):
    """Стан реплік однієї технології (набори реплік MongoDB, кластер Elasticsearch, Redis Sentinel…)."""
    @abstractmethod
    def status(self) -> list[ClusterComponentDto]: ...


#Neo4j
class RelationGraphRepository(ABC):
    """(Дизайнер)-[:РОЗРОБИВ]->(Колекція)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(Бренд),
    (Дизайнер)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(Бренд)."""
    @abstractmethod
    def save_graph(self, designers: list[Designer], brands: list[Brand],
                   collections: list[Collection]) -> None:
        """Ідемпотентно створює/оновлює вузли та ребра (MERGE). Старіша версія сутності
        не перезаписує новішу."""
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
    def index_many(self, designers: list[Designer], collections: list[Collection],
                   wait_for_search: bool = False) -> None:
        """Пакетна індексація (bulk API). Версія документа — версія сутності: старіша не
        перезаписує новішу. wait_for_search — повернутися, коли документи вже видно пошуку."""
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


class MemoryProbe(ABC):
    """Вільна оперативна пам'ять (МБ) і межі паузи запису: нижче pause_below_mb генератор
    зупиняється, продовжує лише вище resume_above_mb (запас, щоб не смикатися біля межі)."""
    pause_below_mb: float
    resume_above_mb: float

    @abstractmethod
    def available_mb(self) -> float | None:
        """None — платформа не повідомляє (тоді пауз немає)."""


class LogStoreRepository(ABC):
    """Спільний журнал подій усіх процесів (вебвузли, генератор, читач) і рівні логерів,
    задані з інтерфейсу. Кожен процес пише сюди свої записи і раз на кілька секунд читає рівні."""
    @abstractmethod
    def append(self, service: str, records: list[dict]) -> None:
        """records: {at, level, logger, message}; заодно — сигнал «процес живий»."""
    @abstractmethod
    def read(self, newer_than: str | None = None, older_than: str | None = None,
             since_ms: int | None = None, count: int = 1000,
             newest_first: bool = True) -> list[LogEntryDto]: ...
    @abstractmethod
    def last_id(self) -> str | None: ...
    @abstractmethod
    def length(self) -> int: ...
    @abstractmethod
    def capacity(self) -> int: ...
    @abstractmethod
    def levels(self) -> list[LogLevelDto]: ...
    @abstractmethod
    def set_level(self, level: LogLevelDto) -> None: ...
    @abstractmethod
    def clear_level(self, logger: str, service: str = "*") -> None: ...
    @abstractmethod
    def services(self) -> dict[str, float]:
        """процес -> час останнього сигналу."""
