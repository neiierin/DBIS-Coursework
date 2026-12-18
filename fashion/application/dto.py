# DTO
from dataclasses import dataclass, field
from uuid import UUID


#Designer
@dataclass
class DesignerCreateDto:
    name: str
    biography: str
    style: str


@dataclass
class DesignerDto:
    id: UUID
    name: str
    biography: str
    style: str
    version: int = 1   # для If-Match: оновлення зі старою версією відхиляється (412)


@dataclass
class CollaborationDto:
    """Колаборація: інший дизайнер, з яким разом розроблено колекцію (обхід графа Neo4j)."""
    partner_id: UUID
    partner_name: str
    collection_id: UUID
    collection_title: str
    year: int


GRAPH_UNAVAILABLE = "Інформація тимчасово недоступна, але ми робимо все, щоб це виправити"


@dataclass
class DesignerDetailsDto:
    designer: DesignerDto
    collections: list["CollectionDto"] = field(default_factory=list)
    collaborations: list[CollaborationDto] = field(default_factory=list)
    # Розділи, які зараз не вдалося отримати (Neo4j недоступний), напр. ["collaborations"]:
    # картка все одно відкривається з даними MongoDB, а замість розділу — повідомлення
    unavailable: list[str] = field(default_factory=list)
    unavailable_message: str = GRAPH_UNAVAILABLE


@dataclass
class DesignerCardDto:   # рядок списку дизайнерів: дизайнер і його колекції
    designer: DesignerDto
    collections: list["CollectionDto"] = field(default_factory=list)


#Brand
@dataclass
class BrandCreateDto:
    name: str
    head_designer_id: UUID
    style_category: str


@dataclass
class BrandDto:
    id: UUID
    name: str
    head_designer_id: UUID
    style_category: str
    version: int = 1


@dataclass
class BrandDetailsDto:
    """Картка бренду: бренд -> головний дизайнер -> його колаборації; колекції бренду."""
    brand: BrandDto
    head_designer: DesignerDto
    collaborations: list[CollaborationDto] = field(default_factory=list)
    collections: list["CollectionDto"] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    unavailable_message: str = GRAPH_UNAVAILABLE


#Collection / Garment
@dataclass
class CollectionCreateDto:
    title: str
    season: str
    year: int
    concept_description: str
    press_release: str
    video_url: str
    brand_id: UUID
    designer_ids: list[UUID]
    critic_review: str = ""   # коментар модного критика


@dataclass
class CollectionDto:
    id: UUID
    title: str
    season: str
    year: int
    concept_description: str
    press_release: str
    video_url: str
    brand_id: UUID
    designer_ids: list[UUID]
    critic_review: str = ""
    brand_style: str = ""
    version: int = 1


@dataclass
class CollectionFilterDto:
    season: str | None = None
    year: int | None = None
    style: str | None = None
    page: int = 0
    size: int = 20


@dataclass
class GarmentCreateDto:
    collection_id: UUID
    type: str
    name: str
    material: str


@dataclass
class GarmentDto:
    id: UUID
    collection_id: UUID
    type: str
    name: str
    material: str
    version: int = 1


@dataclass
class CollectionDetailsDto:
    collection: CollectionDto
    brand: BrandDto
    designers: list[DesignerDto]
    garments: list[GarmentDto]


@dataclass
class GenerationBatchDto:
    """Пакет від генератора: id призначені заздалегідь, посилання ведуть на вже записані
    сутності або на сутності з цього ж пакета (записуються в порядку designers → garments)."""
    designers: list[DesignerDto] = field(default_factory=list)
    brands: list[BrandDto] = field(default_factory=list)
    collections: list[CollectionDto] = field(default_factory=list)
    garments: list[GarmentDto] = field(default_factory=list)

    def size(self) -> int:
        return len(self.designers) + len(self.brands) + len(self.collections) + len(self.garments)


#Search
@dataclass
class SearchRequestDto:
    query: str
    entity_types: list[str] = field(default_factory=lambda: ["collection", "designer"])
    page: int = 0
    size: int = 20
    stems: list[str] = field(default_factory=list)   # основи слів запиту — для підсвічування форм слова
    phrases: list[str] = field(default_factory=list)  # фрази в лапках — шукаються дослівно


@dataclass
class SearchHitDto:
    entity_type: str      # collection | designer
    entity_id: UUID
    title: str
    highlight: str
    score: float


@dataclass
class SearchResultDto:
    total: int
    hits: list[SearchHitDto] = field(default_factory=list)
    cached: bool = False          # відповідь узято з Redis
    cache_key: str = ""           # нормалізований ключ кешу
    took_ms: float = 0.0


@dataclass
class SearchLogEntryDto:
    """Рядок статистики пошуку: останні запити користувачів і їхній статус."""
    query: str
    cache_key: str
    total: int
    status: str                   # «Знайдено» | «Пусто»
    cached: bool
    took_ms: float
    at: float                     # unix-час


#Шарди та map-reduce
@dataclass
class ShardMapResultDto:
    """Результат map-фази на одному шарді: локально згруповані лічильники."""
    shard: str
    host: str
    counts: dict[str, dict[str, int]]  # матеріал -> тип -> кількість
    documents: int
    elapsed_ms: float
    available: bool = True        # False — жоден член набору реплік шарду не відповідає
    error: str = ""


@dataclass
class ShardSummaryDto:
    shard: str
    host: str
    documents: int
    groups: int
    elapsed_ms: float
    available: bool = True
    error: str = ""


@dataclass
class MaterialStatDto:
    material: str
    total: int
    by_shard: dict[str, int]
    top_type: str
    top_type_count: int


@dataclass
class MapReduceResultDto:
    query: str
    total_documents: int
    rows: list[MaterialStatDto]
    shards: list[ShardSummaryDto]
    map_ms: float
    reduce_ms: float
    router_ms: float
    router_check_ok: bool | None   # None — перевірку через mongos не виконано (шард недоступний)
    router_error: str = ""         # чому перевірку пропущено
    # Шарди, з яких не вдалося прочитати жодного члена набору реплік: результат частковий
    # (без їхніх документів), але сторінка працює. Порожній список — результат повний.
    unavailable_shards: list[str] = field(default_factory=list)


@dataclass
class ShardDistributionDto:
    shard: str
    host: str
    counts: dict[str, int]  # колекція MongoDB -> кількість документів на шарді
    available: bool = True
    error: str = ""


#Рекомендації
@dataclass
class BrandSimilarityDto:
    """Результат графового запиту: чим бренд схожий на заданий."""
    brand_id: UUID
    shared_designers: int         # дизайнери, що працювали на обидва бренди
    same_style: bool              # та сама стилістика (style_category)


@dataclass
class SimilarBrandDto:
    brand: BrandDto
    shared_designers: int
    same_style: bool


@dataclass
class RecommendationDto:
    similar_brands: list[SimilarBrandDto] = field(default_factory=list)
    same_collection_garments: list[GarmentDto] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)   # ["similar_brands"], якщо Neo4j недоступний
    unavailable_message: str = GRAPH_UNAVAILABLE


@dataclass
class GarmentDetailsDto:
    """Картка моделі одягу: колекція, бренд і рекомендації (речі з тієї ж колекції, схожі бренди)."""
    garment: GarmentDto
    collection: CollectionDto
    brand: BrandDto
    recommendations: RecommendationDto


#Моніторинг генератора і фонового читання
@dataclass
class WorkerRatesDto:
    generator: float              # цільова швидкість запису, записів/с
    reader: float                 # цільова швидкість фонового читання, читань/с


@dataclass
class RateSampleDto:
    at: float
    write_rate: float             # док/с за лічильником MongoDB
    generated_rate: float         # записів/с за лічильником генератора
    read_rate: float              # читань/с фонового читача


@dataclass
class MonitorStatsDto:
    rates: WorkerRatesDto
    generated_total: int          # скільки записів згенеровано («переглянуто ресурсів»)
    generator_failed: int         # записів у пакетах, які не вдалося записати з першої спроби
    saved_total: int              # документів у MongoDB (запит до БД)
    saved_by_collection: dict[str, int]
    count_ms: float               # скільки тривав запит кількості документів
    write_rate: float
    generated_rate: float
    reads_total: int
    read_rate: float
    read_errors: int
    read_skipped: int             # читання, пропущені через перевантаження (БД не встигає)
    read_repeat_share: float      # частка повторних читань (≤ 0.2)
    read_latency_ms: dict[str, float]
    history: list[RateSampleDto] = field(default_factory=list)
    recent_searches: list[SearchLogEntryDto] = field(default_factory=list)
    outbox_pending: int = 0       # зміни, що чекають проєкції в Elasticsearch/Neo4j
    memory_available_mb: float | None = None   # вільна оперативна пам'ять
    memory_pause_below_mb: float | None = None  # нижче — генератор призупиняє запис
    generator_memory_pauses: int = 0           # скільки разів запис ставав на паузу через пам'ять


#Черга проєкцій (transactional outbox)
@dataclass
class OutboxEntryDto:
    """Запис черги: які сутності змінено в MongoDB і ще не перенесено в моделі читання.
    Зберігаються лише id — під час повтору проєкція бере поточний стан документа."""
    id: UUID
    designer_ids: list[UUID] = field(default_factory=list)
    brand_ids: list[UUID] = field(default_factory=list)
    collection_ids: list[UUID] = field(default_factory=list)
    removed: list[tuple[str, UUID]] = field(default_factory=list)   # (тип сутності, id)
    attempts: int = 0


#Стан кластера (реплікація)
@dataclass
class ReplicaMemberDto:
    host: str
    node: str                     # «сервер» (node1..node4), на якому живе член набору
    state: str                    # PRIMARY | SECONDARY | DOWN | master | replica | ...
    healthy: bool
    lag_s: float | None = None    # відставання від первинного вузла, с
    detail: str = ""


@dataclass
class ClusterComponentDto:
    name: str                     # cfgrs, shard1rs, elasticsearch, redis, neo4j, mongos
    kind: str                     # mongo-rs | mongos | elasticsearch | redis | neo4j
    status: str                   # ok | degraded | down
    detail: str
    members: list[ReplicaMemberDto] = field(default_factory=list)


@dataclass
class ClusterStatusDto:
    components: list[ClusterComponentDto]
    nodes: list[str]
    outbox_pending: int
    served_by: str                # який вебвузол відповів (за балансувальником)
    took_ms: float


#Журнал подій (логи всіх процесів у реальному часі)

@dataclass
class LogEntryDto:
    id: str                       # id запису в Redis Stream («<мс>-<n>»): за ним дочитуються нові
    at: float                     # час події, Unix-секунди
    level: str                    # DEBUG | INFO | WARNING | ERROR | CRITICAL
    service: str                  # процес-джерело: web, web-2, generator, reader, ...
    logger: str                   # fashion.db.mongo, fashion.web, ...
    message: str                  # текст разом із трасою винятку, якщо вона є


@dataclass
class LogQueryDto:
    text: str = ""                # підрядок (без урахування регістру) або регулярний вираз
    regex: bool = False
    levels: list[str] = field(default_factory=list)     # порожньо — усі рівні
    services: list[str] = field(default_factory=list)   # порожньо — усі процеси
    logger: str = ""              # префікс імені логера: «fashion.db» знайде і fashion.db.mongo
    since_seconds: float | None = None   # лише за останні N секунд
    after_id: str | None = None   # нові записи після цього id (живе оновлення)
    before_id: str | None = None  # старіші за цей id (кнопка «ще»)
    limit: int = 200


@dataclass
class LogSearchResultDto:
    entries: list[LogEntryDto]    # від нових до старих
    scanned: int                  # скільки записів переглянуто
    exhausted: bool               # переглянуто весь журнал (старіших збігів немає)
    last_id: str | None           # найновіший id журналу: з нього починати живе оновлення
    took_ms: float


@dataclass
class LogLevelDto:
    logger: str
    level: str                    # DEBUG | INFO | WARNING | ERROR
    service: str = "*"            # «*» — у всіх процесах, інакше лише в одному


@dataclass
class LogServiceDto:
    service: str
    last_seen: float              # останній сигнал процесу (раз на кілька секунд)
    alive: bool


@dataclass
class LogSettingsDto:
    loggers: list[str]            # логери, якими можна керувати
    defaults: dict[str, str]      # рівні з файлу конфігурації (LOG_CONFIG)
    overrides: list[LogLevelDto]  # рівні, задані з інтерфейсу (діють на всі процеси одразу)
    services: list[LogServiceDto]
    stream_length: int            # записів у журналі зараз
    stream_capacity: int          # скільки останніх записів зберігається
