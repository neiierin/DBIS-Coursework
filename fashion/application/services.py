import logging
import re
import statistics
import threading
import time
from collections import defaultdict, deque
from uuid import UUID

from fashion.application.dto import (
    BrandCreateDto, BrandDto, CollaborationDto, CollectionCreateDto, CollectionDto,
    CollectionFilterDto, DesignerCreateDto, DesignerDto, GarmentCreateDto, GarmentDto,
    GenerationBatchDto, MapReduceResultDto, MaterialStatDto, MonitorStatsDto, RateSampleDto,
    SearchHitDto, SearchLogEntryDto, SearchRequestDto, SearchResultDto, ShardDistributionDto,
    ShardMapResultDto, ShardSummaryDto, SimilarBrandDto, WorkerRatesDto,
)
from fashion.application.errors import (
    DependencyUnavailableError, IntegrityViolationError, NotFoundError,
)
from fashion.application.mappers import (
    BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper,
)
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, CollectionRepository, DesignerRepository,
    GarmentRepository, RecommendationGraphRepository, RelationGraphRepository,
    SearchIndexRepository, SearchLogRepository, ShardQueryRepository, StorageStatsRepository,
    WorkerControlRepository,
)
from fashion.domain.models import Brand, Collection, Designer

SEARCH_CACHE_PREFIX = "search:"

log = logging.getLogger("fashion.services")


def _require(entity, name: str, entity_id: UUID):
    if entity is None:
        raise NotFoundError(name, entity_id)
    return entity


def _require_all(found: list, ids: list[UUID], name: str) -> None:
    missing = set(ids) - {e.id for e in found}
    if missing:
        raise NotFoundError(name, next(iter(missing)))


# ---------- Проєкції (CQRS) ----------
class ReadModelProjector:
    """Команди пишуть у MongoDB (джерело істини), а проєктор оновлює моделі читання:
    індекс Elasticsearch (пошук) і граф Neo4j (зв'язки, рекомендації), та скидає кеш пошуку.

    strict=True (генератор): помилка проєкції піднімається, і генератор повторює весь пакет —
    записи ідемпотентні. strict=False (ручні зміни через API): помилка пишеться в лог ERROR,
    відповідь користувачу успішна; моделі читання вирівнює команда `reindex`.
    """
    def __init__(self, search_index: SearchIndexRepository | None = None,
                 graph: RelationGraphRepository | None = None,
                 cache: CacheRepository | None = None):
        self._search_index = search_index
        self._graph = graph
        self._cache = cache

    def project(self, designers: list[Designer] = (), brands: list[Brand] = (),
                collections: list[Collection] = (), strict: bool = False,
                invalidate_cache: bool = True) -> None:
        try:
            if self._search_index and (designers or collections):
                self._search_index.index_many(list(designers), list(collections))
            if self._graph:
                self._graph.save_graph(list(designers), list(brands), list(collections))
        except Exception as error:  # noqa: BLE001 — будь-який збій моделі читання
            if strict:
                raise
            log.error("Проєкцію в Elasticsearch/Neo4j не оновлено: %s", error)
        if invalidate_cache:
            self.invalidate_search_cache()

    def remove(self, entity_type: str, entity_id: UUID) -> None:
        try:
            if self._search_index and entity_type in ("designer", "collection"):
                self._search_index.delete_from_index(entity_type, entity_id)
            if self._graph:
                self._graph.delete_node(entity_type, entity_id)
        except Exception as error:  # noqa: BLE001
            log.error("Видалення %s %s з моделей читання не вдалося: %s", entity_type, entity_id, error)
        self.invalidate_search_cache()

    def invalidate_search_cache(self) -> None:
        if self._cache:
            self._cache.invalidate(SEARCH_CACHE_PREFIX)


_NO_PROJECTION = ReadModelProjector()


#CRUD
# MongoDB не має зовнішніх ключів, тому посилання між сутностями перевіряють сервіси.
class BrandInformationService:
    """CRUD брендів."""
    def __init__(self, brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository,
                 projector: ReadModelProjector | None = None):
        self._brands = brand_repository
        self._designers = designer_repository
        self._collections = collection_repository
        self._projector = projector or _NO_PROJECTION

    def create(self, dto: BrandCreateDto) -> BrandDto:
        _require(self._designers.get_by_id(dto.head_designer_id), "Designer", dto.head_designer_id)
        brand = self._brands.create(BrandMapper.to_entity(dto))
        self._projector.project(brands=[brand])
        return BrandMapper.to_dto(brand)

    def get_by_id(self, brand_id: UUID) -> BrandDto:
        return BrandMapper.to_dto(_require(self._brands.get_by_id(brand_id), "Brand", brand_id))

    def get_by_ids(self, brand_ids: list[UUID]) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_by_ids(brand_ids)]

    def get_all(self, page: int, size: int) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_all(page, size)]

    def find_by_style(self, style_category: str) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.find_by_style_category(style_category)]

    def update(self, brand_id: UUID, dto: BrandCreateDto) -> BrandDto:
        _require(self._brands.get_by_id(brand_id), "Brand", brand_id)
        _require(self._designers.get_by_id(dto.head_designer_id), "Designer", dto.head_designer_id)
        brand = self._brands.update(brand_id, BrandMapper.to_entity(dto, brand_id))
        self._projector.project(brands=[brand])
        return BrandMapper.to_dto(brand)

    def delete(self, brand_id: UUID) -> None:
        if self._collections.find_by_brand_id(brand_id):
            raise IntegrityViolationError(f"Brand {brand_id} має колекції — спершу видаліть їх")
        self._brands.delete(brand_id)
        self._projector.remove("brand", brand_id)


class DesignerInformationService:
    """CRUD дизайнерів; зміни потрапляють у пошуковий індекс і граф через проєктор."""
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 projector: ReadModelProjector | None = None):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._projector = projector or _NO_PROJECTION

    def create(self, dto: DesignerCreateDto) -> DesignerDto:
        designer = self._designers.create(DesignerMapper.to_entity(dto))
        self._projector.project(designers=[designer])
        return DesignerMapper.to_dto(designer)

    def get_by_id(self, designer_id: UUID) -> DesignerDto:
        designer = _require(self._designers.get_by_id(designer_id), "Designer", designer_id)
        return DesignerMapper.to_dto(designer)

    def get_by_ids(self, designer_ids: list[UUID]) -> list[DesignerDto]:
        return [DesignerMapper.to_dto(d) for d in self._designers.get_by_ids(designer_ids)]

    def get_all(self, page: int, size: int) -> list[DesignerDto]:
        return [DesignerMapper.to_dto(d) for d in self._designers.get_all(page, size)]

    def update(self, designer_id: UUID, dto: DesignerCreateDto) -> DesignerDto:
        _require(self._designers.get_by_id(designer_id), "Designer", designer_id)
        designer = self._designers.update(designer_id, DesignerMapper.to_entity(dto, designer_id))
        self._projector.project(designers=[designer])
        return DesignerMapper.to_dto(designer)

    def delete(self, designer_id: UUID) -> None:
        if self._brands.find_by_head_designer_id(designer_id):
            raise IntegrityViolationError(f"Designer {designer_id} є головним дизайнером бренду")
        if self._collections.find_by_designer_id(designer_id):
            raise IntegrityViolationError(f"Designer {designer_id} є автором колекцій")
        self._designers.delete(designer_id)
        self._projector.remove("designer", designer_id)


class CollectionInformationService:
    """CRUD колекцій + фільтрація за сезоном, роком, стилем."""
    def __init__(self, collection_repository: CollectionRepository,
                 brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 projector: ReadModelProjector | None = None):
        self._collections = collection_repository
        self._brands = brand_repository
        self._designers = designer_repository
        self._projector = projector or _NO_PROJECTION

    def _check_references(self, dto: CollectionCreateDto) -> None:
        _require(self._brands.get_by_id(dto.brand_id), "Brand", dto.brand_id)
        _require_all(self._designers.get_by_ids(dto.designer_ids), dto.designer_ids, "Designer")

    def create(self, dto: CollectionCreateDto) -> CollectionDto:
        self._check_references(dto)
        collection = self._collections.create(CollectionMapper.to_entity(dto))
        self._projector.project(collections=[collection])
        return CollectionMapper.to_dto(collection)

    def get_by_id(self, collection_id: UUID) -> CollectionDto:
        collection = _require(self._collections.get_by_id(collection_id), "Collection", collection_id)
        return CollectionMapper.to_dto(collection)

    def filter(self, f: CollectionFilterDto) -> list[CollectionDto]:
        brand_ids = None
        if f.style:
            # Стиль належить бренду: спершу знаходимо бренди цього стилю
            brand_ids = [b.id for b in self._brands.find_by_style_category(f.style)]
            if not brand_ids:
                return []
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_filter(f, brand_ids)]

    def get_by_brand(self, brand_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_brand_id(brand_id)]

    def get_by_designer(self, designer_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_designer_id(designer_id)]

    def sample_ids(self, count: int) -> list[UUID]:
        return self._collections.sample_ids(count)

    def update(self, collection_id: UUID, dto: CollectionCreateDto) -> CollectionDto:
        _require(self._collections.get_by_id(collection_id), "Collection", collection_id)
        self._check_references(dto)
        entity = CollectionMapper.to_entity(dto, collection_id)
        collection = self._collections.update(collection_id, entity)
        self._projector.project(collections=[collection])
        return CollectionMapper.to_dto(collection)

    def delete(self, collection_id: UUID) -> None:
        _require(self._collections.get_by_id(collection_id), "Collection", collection_id)
        self._collections.delete(collection_id)
        self._projector.remove("collection", collection_id)


class GarmentInformationService:
    """CRUD моделей одягу."""
    def __init__(self, garment_repository: GarmentRepository,
                 collection_repository: CollectionRepository):
        self._garments = garment_repository
        self._collections = collection_repository

    def create(self, dto: GarmentCreateDto) -> GarmentDto:
        _require(self._collections.get_by_id(dto.collection_id), "Collection", dto.collection_id)
        return GarmentMapper.to_dto(self._garments.create(GarmentMapper.to_entity(dto)))

    def get_by_id(self, garment_id: UUID) -> GarmentDto:
        return GarmentMapper.to_dto(_require(self._garments.get_by_id(garment_id), "Garment", garment_id))

    def get_by_collection(self, collection_id: UUID) -> list[GarmentDto]:
        return [GarmentMapper.to_dto(g) for g in self._garments.find_by_collection_id(collection_id)]

    def update(self, garment_id: UUID, dto: GarmentCreateDto) -> GarmentDto:
        _require(self._garments.get_by_id(garment_id), "Garment", garment_id)
        _require(self._collections.get_by_id(dto.collection_id), "Collection", dto.collection_id)
        entity = GarmentMapper.to_entity(dto, garment_id)
        return GarmentMapper.to_dto(self._garments.update(garment_id, entity))

    def delete(self, garment_id: UUID) -> None:
        self._garments.delete(garment_id)


# ---------- Зв'язки, рекомендації, пошук ----------
class CollaborationService:
    """Головний дизайнер бренду (MongoDB), його колекції (MongoDB) і колаборації (граф Neo4j)."""
    def __init__(self, designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository,
                 relation_repository: RelationGraphRepository | None = None):
        self._designers = designer_repository
        self._collections = collection_repository
        self._relations = relation_repository

    def get_head_designer(self, head_designer_id: UUID) -> DesignerDto:
        designer = _require(self._designers.get_by_id(head_designer_id), "Designer", head_designer_id)
        return DesignerMapper.to_dto(designer)

    def get_collections(self, designer_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_designer_id(designer_id)]

    def get_collaborations(self, designer_id: UUID) -> list[CollaborationDto]:
        if self._relations is None:
            return []
        try:
            return self._relations.find_collaborations(designer_id)
        except DependencyUnavailableError as error:
            # Neo4j недоступний: картка відкривається, лише без колаборацій
            log.warning("Колаборації недоступні: %s", error)
            return []


class BrandRecommendationService:
    """Схожі бренди за стилістикою та спільними дизайнерами (Neo4j) і речі з тієї ж колекції (MongoDB)."""
    def __init__(self, graph_repository: RecommendationGraphRepository | None,
                 brand_repository: BrandRepository,
                 garment_repository: GarmentRepository):
        self._graph = graph_repository
        self._brands = brand_repository
        self._garments = garment_repository

    def similar_brands(self, brand_id: UUID, limit: int = 6) -> list[SimilarBrandDto]:
        if self._graph is None:
            return []
        try:
            links = self._graph.find_similar_brands(brand_id, limit)
        except DependencyUnavailableError as error:
            log.warning("Рекомендації брендів недоступні: %s", error)
            return []
        brands = {b.id: b for b in self._brands.get_by_ids([link.brand_id for link in links])}
        return [SimilarBrandDto(BrandMapper.to_dto(brands[link.brand_id]), link.shared_designers,
                                link.same_style)
                for link in links if link.brand_id in brands]

    def same_collection_garments(self, collection_id: UUID, exclude_id: UUID | None = None,
                                 limit: int = 12) -> list[GarmentDto]:
        garments = self._garments.find_by_collection_id(collection_id)
        return [GarmentMapper.to_dto(g) for g in garments if g.id != exclude_id][:limit]


class FullTextSearchService:
    """Повнотекстовий пошук: концепції, прес-релізи, біографії."""
    def __init__(self, search_index: SearchIndexRepository):
        self._search_index = search_index

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        if not request.query.strip():
            return SearchResultDto(total=0)
        request.stems = normalize_query(request.query).split()
        return self._search_index.search(request)


# Нормалізація пошукових запитів для ключа кешу
_WORD_RE = re.compile(r"[^\W_]+(?:['’ʼ][^\W_]+)*")
_CYRILLIC_RE = re.compile(r"[а-яіїєґ]")
# Закінчення іменників і прикметників, від найдовших до найкоротших (легкий стемінг)
_UA_ENDINGS = sorted({
    "ами", "ями", "ові", "еві", "ого", "ому", "ими", "іми", "ій", "ої", "ою", "ею", "єю", "ях",
    "ах", "ам", "ям", "ом", "ем", "ів", "їв", "ей", "ий", "их", "ім", "им", "ою", "ую", "юю",
    "ая", "яя", "ее", "а", "я", "о", "е", "є", "у", "ю", "і", "и", "ї", "ь",
}, key=len, reverse=True)


def stem_word(word: str) -> str:
    """Відкидає відмінкове закінчення українського слова: «вишивки», «вишивкою» -> «вишивк».
    Основа має лишитися не коротшою за 3 літери; латиниця не змінюється."""
    if not _CYRILLIC_RE.search(word) or len(word) <= 3:
        return word
    for ending in _UA_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def normalize_query(query: str) -> str:
    """Нижній регістр, без розділових знаків, основи слів, без повторів, за алфавітом:
    «Народна вишивка» і «вишивки народної» дають однаковий рядок «вишивк народн»."""
    words = (w.replace("’", "'").replace("ʼ", "'") for w in _WORD_RE.findall(query.lower()))
    return " ".join(sorted({stem_word(w) for w in words}))


class SearchCacheService:
    """Кеш результатів пошуку в Redis за нормалізованим ключем.

    Генератор кеш не скидає: результат живе TTL_SECONDS (узгодженість «з часом»),
    інакше при записі тисяч документів за секунду кеш не влучав би ніколи.
    Ручні зміни через API скидають кеш одразу (ReadModelProjector).
    """
    TTL_SECONDS = 60

    def __init__(self, cache: CacheRepository):
        self._cache = cache

    @staticmethod
    def key(request: SearchRequestDto) -> str:
        types = ",".join(sorted(set(request.entity_types)))
        return f"{SEARCH_CACHE_PREFIX}{types}:{request.page}:{request.size}:{normalize_query(request.query)}"

    def get_cached(self, request: SearchRequestDto) -> SearchResultDto | None:
        key = self.key(request)
        data = self._cache.get(key)
        if data is None:
            return None
        return SearchResultDto(
            total=data["total"],
            hits=[SearchHitDto(h["entity_type"], UUID(h["entity_id"]), h["title"], h["highlight"],
                               h["score"]) for h in data["hits"]],
            cached=True, cache_key=key,
        )

    def put_cached(self, request: SearchRequestDto, result: SearchResultDto) -> None:
        self._cache.put(self.key(request), {
            "total": result.total,
            "hits": [{"entity_type": h.entity_type, "entity_id": str(h.entity_id), "title": h.title,
                      "highlight": h.highlight, "score": h.score} for h in result.hits],
        }, self.TTL_SECONDS)

    def invalidate(self) -> None:
        self._cache.invalidate(SEARCH_CACHE_PREFIX)


class SearchStatisticsService:
    """Останні пошукові запити користувачів зі статусом «Знайдено» / «Пусто»."""
    FOUND, EMPTY = "Знайдено", "Пусто"

    def __init__(self, search_log: SearchLogRepository | None):
        self._log = search_log

    def record(self, request: SearchRequestDto, result: SearchResultDto) -> None:
        status = self.FOUND if result.total else self.EMPTY
        log.info("Пошук «%s» [%s]: %s (%d), %.1f мс, кеш: %s", request.query, result.cache_key,
                 status, result.total, result.took_ms, "так" if result.cached else "ні")
        if self._log:
            self._log.record(SearchLogEntryDto(
                query=request.query, cache_key=result.cache_key, total=result.total, status=status,
                cached=result.cached, took_ms=round(result.took_ms, 2), at=time.time()))

    def recent(self, limit: int = 15) -> list[SearchLogEntryDto]:
        return self._log.recent(limit) if self._log else []


class ShardMapReduceService:
    """Статистика матеріалів моделей одягу: map на кожному шарді, reduce тут."""
    QUERY = "Кількість моделей одягу за матеріалом і найпоширеніший тип для кожного матеріалу"

    def __init__(self, shard_repository: ShardQueryRepository):
        self._shards = shard_repository

    def garment_material_statistics(self) -> MapReduceResultDto:
        started = time.perf_counter()
        partials = self._shards.map_garment_materials()          # map + combine на шардах
        map_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        rows = self._reduce(partials)                             # reduce
        reduce_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        via_router = self._shards.aggregate_garment_materials_via_router()
        router_ms = (time.perf_counter() - started) * 1000

        return MapReduceResultDto(
            query=self.QUERY,
            total_documents=sum(p.documents for p in partials),
            rows=rows,
            shards=[ShardSummaryDto(p.shard, p.host, p.documents,
                                    sum(len(types) for types in p.counts.values()), p.elapsed_ms)
                    for p in partials],
            map_ms=round(map_ms, 2),
            reduce_ms=round(reduce_ms, 3),
            router_ms=round(router_ms, 2),
            router_check_ok={r.material: r.total for r in rows} == via_router,
        )

    @staticmethod
    def _reduce(partials: list[ShardMapResultDto]) -> list[MaterialStatDto]:
        totals: dict[str, int] = defaultdict(int)
        by_shard: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        by_type: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for partial in partials:
            for material, types in partial.counts.items():
                for garment_type, count in types.items():
                    totals[material] += count
                    by_shard[material][partial.shard] += count
                    by_type[material][garment_type] += count
        rows = []
        for material, total in sorted(totals.items(), key=lambda item: (-item[1], item[0])):
            top_type, top_count = max(by_type[material].items(), key=lambda item: (item[1], item[0]))
            rows.append(MaterialStatDto(material, total, dict(by_shard[material]), top_type, top_count))
        return rows

    def shard_distribution(self) -> list[ShardDistributionDto]:
        return self._shards.document_distribution()


#Запис згенерованих даних
class DataGenerationService:
    """Пакет генератора: insert_many у MongoDB, потім проєкції в Elasticsearch і Neo4j.

    Запис ідемпотентний (id призначає генератор, дублікати _id ігноруються), тому після збою
    генератор повторює той самий пакет і нічого не губиться і не дублюється.
    """
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 garment_repository: GarmentRepository,
                 projector: ReadModelProjector | None = None):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._garments = garment_repository
        self._projector = projector or _NO_PROJECTION

    def save_batch(self, batch: GenerationBatchDto) -> int:
        designers = [DesignerMapper.from_dto(d) for d in batch.designers]
        brands = [BrandMapper.from_dto(b) for b in batch.brands]
        collections = [CollectionMapper.from_dto(c) for c in batch.collections]
        garments = [GarmentMapper.from_dto(g) for g in batch.garments]

        started = time.perf_counter()
        # Порядок важливий: посилання ведуть лише на вже записані сутності
        inserted = sum(repository.create_many(entities) for repository, entities in (
            (self._designers, designers), (self._brands, brands),
            (self._collections, collections), (self._garments, garments)) if entities)
        mongo_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        self._projector.project(designers, brands, collections, strict=True, invalidate_cache=False)
        projection_ms = (time.perf_counter() - started) * 1000
        log.debug("Пакет %d (нових %d): MongoDB %.1f мс, Elasticsearch+Neo4j %.1f мс",
                  batch.size(), inserted, mongo_ms, projection_ms)
        return batch.size()


# ---------- Моніторинг ----------
class MonitoringService:
    """Цільові швидкості воркерів (через Redis) і статистика в реальному часі.

    Швидкість запису рахується з кількості документів у MongoDB (запит до БД),
    а не зі слів генератора: так видно, що дані справді доходять до сховища.
    """
    WORKERS = ("generator", "reader")
    MAX_RATES = {"generator": 5000.0, "reader": 2000.0}
    HISTORY_SIZE = 120
    MIN_SAMPLE_SECONDS = 0.5

    def __init__(self, control: WorkerControlRepository, storage: StorageStatsRepository,
                 search_statistics: SearchStatisticsService):
        self._control = control
        self._storage = storage
        self._search_statistics = search_statistics
        self._lock = threading.Lock()
        self._previous: tuple[float, int, int, int] | None = None  # час, у БД, згенеровано, прочитано
        self._history: deque[RateSampleDto] = deque(maxlen=self.HISTORY_SIZE)
        self._sampler: threading.Thread | None = None
        self._snapshot: tuple | None = None   # останні виміряні значення (counts, ms, лічильники)

    def get_rates(self) -> WorkerRatesDto:
        return WorkerRatesDto(**{w: self._control.get_rate(w) or 0.0 for w in self.WORKERS})

    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto:
        for worker, rate in (("generator", generator), ("reader", reader)):
            if rate is None:
                continue
            if not 0 <= rate <= self.MAX_RATES[worker]:
                raise ValueError(f"{worker}: швидкість має бути від 0 до {self.MAX_RATES[worker]:.0f}")
            self._control.set_rate(worker, float(rate))
            log.info("Нова цільова швидкість %s: %s/с", worker, rate)
        return self.get_rates()

    def start_sampler(self, interval_seconds: float = 1.0) -> threading.Thread:
        """Фоновий потік: раз на секунду запитує кількість документів у MongoDB і лічильники
        воркерів. Історія швидкостей є одразу, а скільки б вкладок не було відкрито,
        до БД іде один запит кількості за секунду."""
        def loop():
            while True:
                try:
                    self._sample()
                except Exception as error:  # noqa: BLE001 — БД недоступна: пробуємо наступної секунди
                    log.warning("Статистику не оновлено: %s", error)
                time.sleep(interval_seconds)
        thread = threading.Thread(target=loop, name="monitor-sampler", daemon=True)
        thread.start()
        self._sampler = thread
        return thread

    def _sample(self) -> tuple:
        started = time.perf_counter()
        counts = self._storage.document_counts()
        count_ms = (time.perf_counter() - started) * 1000
        generator = self._control.counters("generator")
        reader = self._control.counters("reader")
        now = time.time()
        with self._lock:
            current = (now, sum(counts.values()), generator.get("generated", 0), reader.get("reads", 0))
            if self._previous is None:
                self._previous = current
            elif now - self._previous[0] >= self.MIN_SAMPLE_SECONDS:
                elapsed = now - self._previous[0]
                rates = [max(0.0, (c - p) / elapsed) for c, p in zip(current[1:], self._previous[1:])]
                self._history.append(RateSampleDto(at=round(now, 3), write_rate=round(rates[0], 1),
                                                   generated_rate=round(rates[1], 1),
                                                   read_rate=round(rates[2], 1)))
                self._previous = current
            self._snapshot = (counts, count_ms, generator, reader)
        log.debug("Статистика: у БД %d документів (запит %.1f мс)", current[1], count_ms)
        return self._snapshot

    def stats(self) -> MonitorStatsDto:
        if self._sampler is None or self._snapshot is None:
            self._sample()   # без фонового потоку — вимір на запит
        with self._lock:
            counts, count_ms, generator, reader = self._snapshot
            now = time.time()
            last = self._history[-1] if self._history else RateSampleDto(now, 0.0, 0.0, 0.0)
            history = list(self._history)
        saved_total = sum(counts.values())

        reads = reader.get("reads", 0)
        return MonitorStatsDto(
            rates=self.get_rates(),
            generated_total=generator.get("generated", 0),
            generator_failed=generator.get("failed", 0),
            saved_total=saved_total,
            saved_by_collection=dict(counts),
            count_ms=round(count_ms, 2),
            write_rate=last.write_rate,
            generated_rate=last.generated_rate,
            reads_total=reads,
            read_rate=last.read_rate,
            read_errors=reader.get("errors", 0),
            read_skipped=reader.get("skipped", 0),
            read_repeat_share=round(reader.get("repeats", 0) / reads, 3) if reads else 0.0,
            read_latency_ms=self._latency_summary(self._control.latencies("reader")),
            history=history,
            recent_searches=self._search_statistics.recent(15),
        )

    @staticmethod
    def _latency_summary(values: list[float]) -> dict[str, float]:
        if not values:
            return {"avg": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
        ordered = sorted(values)
        return {
            "avg": round(statistics.fmean(ordered), 2),
            "p50": round(ordered[len(ordered) // 2], 2),
            "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
            "max": round(ordered[-1], 2),
        }

    def target_rate(self, worker: str) -> float | None:
        return self._control.get_rate(worker)

    def report(self, worker: str, counters: dict[str, int], latencies_ms: list[float] | None = None) -> None:
        if counters:
            self._control.add_counters(worker, counters)
        if latencies_ms:
            self._control.add_latencies(worker, latencies_ms)
