import logging
import os
import queue
import re
import socket
import statistics
import threading
import time
from collections import defaultdict, deque
from uuid import UUID, uuid4

from fashion.application.dto import (
    BrandCreateDto, BrandDto, ClusterComponentDto, ClusterStatusDto, CollaborationDto,
    CollectionCreateDto, CollectionDto, CollectionFilterDto, DesignerCreateDto, DesignerDto,
    GarmentCreateDto, GarmentDto, GenerationBatchDto, LogEntryDto, LogLevelDto, LogQueryDto,
    LogSearchResultDto, LogServiceDto, LogSettingsDto, MapReduceResultDto, MaterialStatDto,
    MonitorStatsDto, OutboxEntryDto, RateSampleDto, SearchHitDto, SearchLogEntryDto,
    SearchRequestDto, SearchResultDto, ShardDistributionDto, ShardMapResultDto, ShardSummaryDto,
    SimilarBrandDto, WorkerRatesDto,
)
from fashion.application.errors import (
    DependencyUnavailableError, DuplicateIdError, IntegrityViolationError, NotFoundError,
)
from fashion.application.mappers import (
    BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper,
)
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, ClusterStatusRepository, CollectionRepository,
    DesignerRepository, GarmentRepository, LogStoreRepository, ProjectionOutboxRepository,
    RecommendationGraphRepository, RelationGraphRepository, SearchIndexRepository,
    SearchLogRepository, ShardQueryRepository, StorageStatsRepository, UnitOfWork,
    WorkerControlRepository,
)
from fashion.domain.models import Brand, Collection, Designer

SEARCH_CACHE_PREFIX = "search:"

log = logging.getLogger("fashion.services")


def _require(entity, name: str, entity_id: UUID):
    if entity is None:
        raise NotFoundError(name, entity_id)
    return entity


def _require_touched(repository, ids: list[UUID], name: str) -> None:
    """Фіксує посилання в транзакції і перевіряє, що всі цілі існують (аналог FOREIGN KEY)."""
    unique = list(dict.fromkeys(ids))
    if unique and repository.touch(unique) != len(unique):
        found = {e.id for e in repository.get_by_ids(unique)}
        raise NotFoundError(name, next(i for i in unique if i not in found))


class _DirectUnitOfWork(UnitOfWork):
    """Без транзакцій: для тестів з підмінними репозиторіями та окремого mongod."""
    def run(self, work):
        return work()

    @property
    def transactional(self) -> bool:
        return False


_NO_TRANSACTION = _DirectUnitOfWork()


# ---------- Проєкції (CQRS) ----------
class ReadModelProjector:
    """Команди пишуть у MongoDB (джерело істини), а проєктор оновлює моделі читання:
    індекс Elasticsearch (пошук) і граф Neo4j (зв'язки, рекомендації), та скидає кеш пошуку.

    Transactional outbox: record() викликається всередині транзакції запису й додає в MongoDB
    запис «ці id змінено». Після фіксації транзакції project() оновлює моделі читання і видаляє
    запис. Якщо Elasticsearch/Neo4j недоступні або процес упав між фіксацією і проєкцією, запис
    лишається, і replay() (фонова задача) повторить проєкцію, щойно сховище повернеться.
    Повтор бере поточний стан документів з MongoDB, тож порядок записів у черзі не важливий,
    а версії документів не дають старішому стану перезаписати новіший.

    strict=True (reindex): помилка проєкції піднімається одразу.
    """
    def __init__(self, search_index: SearchIndexRepository | None = None,
                 graph: RelationGraphRepository | None = None,
                 cache: CacheRepository | None = None,
                 outbox: ProjectionOutboxRepository | None = None,
                 designers: DesignerRepository | None = None,
                 brands: BrandRepository | None = None,
                 collections: CollectionRepository | None = None):
        self._search_index = search_index
        self._graph = graph
        self._cache = cache
        self._outbox = outbox
        self._designers = designers
        self._brands = brands
        self._collections = collections
        self._background: queue.Queue | None = None
        self._background_lock = threading.Lock()
        self.deferred = 0      # пакетів, переданих відновленню з outbox через переповнену чергу
        self._stopped = threading.Event()
        self._open_until: dict[str, float] = {}   # сховище -> до якого моменту запобіжник відкрито

    BACKGROUND_QUEUE = 20          # пакетів у черзі фонової проєкції (≈2 с запису генератора)
    RECOVERY_MIN_AGE_S = 15.0      # outbox-записи молодші за це ще може обробляти фонова проєкція

    @property
    def enabled(self) -> bool:
        return bool(self._search_index or self._graph)

    def record(self, designers: list[Designer] = (), brands: list[Brand] = (),
               collections: list[Collection] = (),
               removed: list[tuple[str, UUID]] = ()) -> UUID | None:
        """Викликати всередині транзакції запису: запис outbox фіксується разом з даними."""
        if self._outbox is None or not self.enabled:
            return None
        return self._outbox.add(OutboxEntryDto(
            id=uuid4(), designer_ids=[d.id for d in designers], brand_ids=[b.id for b in brands],
            collection_ids=[c.id for c in collections], removed=list(removed)), self.RECOVERY_MIN_AGE_S)

    def project(self, designers: list[Designer] = (), brands: list[Brand] = (),
                collections: list[Collection] = (), entry_id: UUID | None = None,
                strict: bool = False, invalidate_cache: bool = True,
                wait_for_search: bool = False) -> bool:
        ok = True
        try:
            if self._search_index and (designers or collections):
                self._guarded("elasticsearch", strict, lambda: self._search_index.index_many(
                    list(designers), list(collections), wait_for_search))
            if self._graph:
                self._guarded("neo4j", strict, lambda: self._graph.save_graph(
                    list(designers), list(brands), list(collections)))
        except Exception as error:  # noqa: BLE001 — будь-який збій моделі читання
            if strict:
                raise
            ok = False
            if isinstance(error, DependencyUnavailableError):
                log.debug("Проєкцію відкладено (черга outbox %s): %s", entry_id, error)
            elif entry_id:
                log.warning("Проєкцію відкладено (черга outbox %s): %s", entry_id, error)
            else:
                log.error("Проєкцію в Elasticsearch/Neo4j не оновлено: %s", error)
        if ok and entry_id:
            self._ack(entry_id)
        if invalidate_cache:
            self.invalidate_search_cache()
        return ok

    BREAKER_SECONDS = 15.0   # стільки після збою сховище не викликається з шляху запиту

    def _guarded(self, store: str, strict: bool, call) -> None:
        """Запобіжник (circuit breaker): після збою сховища запити користувачів BREAKER_SECONDS
        його не чекають — проєкція одразу лишається в outbox. Без цього кожен запис через API
        під час відмови Neo4j тривав ≈8 с (тайм-аут з'єднання + повтори драйвера), а одразу
        після його старту — до 19 с. strict=True (фонове відновлення, reindex) викликає
        сховище завжди: так перевіряється, чи воно повернулося, і запобіжник знімається."""
        if not strict and time.monotonic() < self._open_until.get(store, 0.0):
            raise DependencyUnavailableError(f"{store}: запобіжник відкрито після недавнього збою")
        try:
            call()
        except Exception:
            if store not in self._open_until or time.monotonic() >= self._open_until[store]:
                log.warning("%s недоступний: проєкції %.0f с ідуть лише через outbox", store, self.BREAKER_SECONDS)
            self._open_until[store] = time.monotonic() + self.BREAKER_SECONDS
            raise
        if self._open_until.pop(store, None) is not None:
            log.info("%s знову доступний: проєкції знову виконуються одразу", store)

    def remove(self, entity_type: str, entity_id: UUID, entry_id: UUID | None = None) -> bool:
        ok = True
        try:
            self._remove(entity_type, entity_id, strict=False)
        except Exception as error:  # noqa: BLE001
            ok = False
            (log.debug if isinstance(error, DependencyUnavailableError) else log.warning)(
                "Видалення %s %s з моделей читання відкладено: %s", entity_type, entity_id, error)
        if ok and entry_id:
            self._ack(entry_id)
        self.invalidate_search_cache()
        return ok

    def _remove(self, entity_type: str, entity_id: UUID, strict: bool = True) -> None:
        if self._search_index and entity_type in ("designer", "collection"):
            self._guarded("elasticsearch", strict,
                          lambda: self._search_index.delete_from_index(entity_type, entity_id))
        if self._graph:
            self._guarded("neo4j", strict, lambda: self._graph.delete_node(entity_type, entity_id))

    def _ack(self, entry_id: UUID) -> None:
        try:
            self._outbox.ack(entry_id)
        except Exception as error:  # noqa: BLE001 — запис лишиться і буде повторений (ідемпотентно)
            log.warning("Запис outbox %s не видалено: %s", entry_id, error)

    def replay(self, limit: int = 100) -> int:
        """Повторює відкладені проєкції. Повертає кількість успішно оброблених записів;
        на першій помилці зупиняється (сховище ще недоступне) — записи лишаються в черзі."""
        if self._outbox is None:
            return 0
        done = 0
        for entry in self._outbox.claim(limit, lease_s=30):
            try:
                designers = self._designers.get_by_ids(entry.designer_ids) if entry.designer_ids else []
                brands = self._brands.get_by_ids(entry.brand_ids) if entry.brand_ids else []
                collections = (self._collections.get_by_ids(entry.collection_ids)
                               if entry.collection_ids else [])
                self.project(designers, brands, collections, strict=True, invalidate_cache=False)
                for entity_type, entity_id in entry.removed:
                    self._remove(entity_type, entity_id)
            except Exception as error:  # noqa: BLE001
                log.warning("Відкладена проєкція %s (спроба %d) не вдалася: %s", entry.id,
                            entry.attempts, error)
                break
            self._outbox.ack(entry.id)
            done += 1
        if done:
            self.invalidate_search_cache()
            log.info("Відкладені проєкції застосовано: %d", done)
        return done

    def project_in_background(self, designers: list[Designer], brands: list[Brand],
                              collections: list[Collection], entry_id: UUID | None) -> None:
        """Проєкція в окремому потоці: запис у MongoDB не чекає на Elasticsearch і Neo4j.
        Черга обмежена (BACKGROUND_QUEUE пакетів), і запис у неї не блокується: якщо моделі
        читання не встигають або недоступні, пакет у чергу не ставиться — його проєкцію
        пізніше виконає відновлення з outbox (запис уже лежить у MongoDB). Так відмова
        Elasticsearch/Neo4j не зупиняє запис, а лише збільшує затримку пошуку (розділ 12.6)."""
        if self._background is None:
            with self._background_lock:
                if self._background is None:
                    self._background = queue.Queue(maxsize=self.BACKGROUND_QUEUE)
                    threading.Thread(target=self._background_loop, name="projector", daemon=True).start()
        try:
            self._background.put_nowait((designers, brands, collections, entry_id))
        except queue.Full:
            self.deferred += 1
            if entry_id is None:
                log.warning("Черга проєкцій переповнена, а outbox немає: пакет не потрапить у пошук")

    def _background_loop(self) -> None:
        while True:
            designers, brands, collections, entry_id = self._background.get()
            started = time.perf_counter()
            self.project(designers, brands, collections, entry_id=entry_id, invalidate_cache=False)
            log.debug("Фонова проєкція %d сутностей: %.1f мс",
                      len(designers) + len(brands) + len(collections), (time.perf_counter() - started) * 1000)

    def pending(self) -> int:
        try:
            return self._outbox.size() if self._outbox else 0
        except Exception:  # noqa: BLE001
            return -1

    def start_recovery(self, interval_seconds: float = 2.0) -> threading.Thread:
        """Фонова задача: доки є відкладені проєкції, повторює їх кожні interval_seconds."""
        def loop():
            while not self._stopped.is_set():
                try:
                    while self.replay() == 100 and not self._stopped.is_set():
                        pass
                except Exception as error:  # noqa: BLE001 — MongoDB недоступна: наступна спроба
                    if not self._stopped.is_set():   # під час зупинки процесу клієнт уже закрито
                        log.warning("Черга проєкцій недоступна: %s", error)
                self._stopped.wait(interval_seconds)
        thread = threading.Thread(target=loop, name="outbox-recovery", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        """Зупинка процесу: фонове відновлення завершується до закриття клієнтів БД."""
        self._stopped.set()

    def invalidate_search_cache(self) -> None:
        if self._cache:
            self._cache.invalidate(SEARCH_CACHE_PREFIX)


_NO_PROJECTION = ReadModelProjector()


#CRUD
# MongoDB не має зовнішніх ключів, тому посилання між сутностями перевіряють сервіси, а від
# гонок «створення посилання / видалення цілі» захищають транзакції (див. CrudRepository.touch).
class BrandInformationService:
    """CRUD брендів."""
    def __init__(self, brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository,
                 projector: ReadModelProjector | None = None,
                 unit_of_work: UnitOfWork | None = None):
        self._brands = brand_repository
        self._designers = designer_repository
        self._collections = collection_repository
        self._projector = projector or _NO_PROJECTION
        self._uow = unit_of_work or _NO_TRANSACTION

    def create(self, dto: BrandCreateDto) -> BrandDto:
        brand = BrandMapper.to_entity(dto)

        def work():
            _require_touched(self._designers, [dto.head_designer_id], "Designer")
            self._brands.create(brand)
            return self._projector.record(brands=[brand])
        entry = self._uow.run(work)
        self._projector.project(brands=[brand], entry_id=entry)
        return BrandMapper.to_dto(brand)

    def get_by_id(self, brand_id: UUID) -> BrandDto:
        return BrandMapper.to_dto(_require(self._brands.get_by_id(brand_id), "Brand", brand_id))

    def get_by_ids(self, brand_ids: list[UUID]) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_by_ids(brand_ids)]

    def get_all(self, page: int, size: int) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_all(page, size)]

    def find_by_style(self, style_category: str) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.find_by_style_category(style_category)]

    def update(self, brand_id: UUID, dto: BrandCreateDto, expected_version: int | None = None) -> BrandDto:
        def work():
            _require_touched(self._designers, [dto.head_designer_id], "Designer")
            updated = self._brands.update(brand_id, BrandMapper.to_entity(dto, brand_id), expected_version)
            return updated, self._projector.record(brands=[updated])
        brand, entry = self._uow.run(work)
        self._projector.project(brands=[brand], entry_id=entry)
        return BrandMapper.to_dto(brand)

    def delete(self, brand_id: UUID, expected_version: int | None = None) -> None:
        def work():
            # Спершу видалення (знімок транзакції), потім перевірка: паралельне створення колекції
            # цього бренду теж пише в документ бренду (touch) — одна з транзакцій отримає WriteConflict
            if not self._brands.delete(brand_id, expected_version):
                raise NotFoundError("Brand", brand_id)
            if self._collections.exists_by_brand_id(brand_id):
                raise IntegrityViolationError(f"Brand {brand_id} має колекції — спершу видаліть їх")
            return self._projector.record(removed=[("brand", brand_id)])
        entry = self._uow.run(work)
        self._projector.remove("brand", brand_id, entry_id=entry)


class DesignerInformationService:
    """CRUD дизайнерів; зміни потрапляють у пошуковий індекс і граф через проєктор."""
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 projector: ReadModelProjector | None = None,
                 unit_of_work: UnitOfWork | None = None):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._projector = projector or _NO_PROJECTION
        self._uow = unit_of_work or _NO_TRANSACTION

    def create(self, dto: DesignerCreateDto) -> DesignerDto:
        designer = DesignerMapper.to_entity(dto)

        def work():
            self._designers.create(designer)
            return self._projector.record(designers=[designer])
        entry = self._uow.run(work)
        self._projector.project(designers=[designer], entry_id=entry, wait_for_search=True)
        return DesignerMapper.to_dto(designer)

    def get_by_id(self, designer_id: UUID) -> DesignerDto:
        designer = _require(self._designers.get_by_id(designer_id), "Designer", designer_id)
        return DesignerMapper.to_dto(designer)

    def get_by_ids(self, designer_ids: list[UUID]) -> list[DesignerDto]:
        return [DesignerMapper.to_dto(d) for d in self._designers.get_by_ids(designer_ids)]

    def get_all(self, page: int, size: int) -> list[DesignerDto]:
        return [DesignerMapper.to_dto(d) for d in self._designers.get_all(page, size)]

    def update(self, designer_id: UUID, dto: DesignerCreateDto,
               expected_version: int | None = None) -> DesignerDto:
        def work():
            updated = self._designers.update(designer_id, DesignerMapper.to_entity(dto, designer_id),
                                             expected_version)
            return updated, self._projector.record(designers=[updated])
        designer, entry = self._uow.run(work)
        self._projector.project(designers=[designer], entry_id=entry, wait_for_search=True)
        return DesignerMapper.to_dto(designer)

    def delete(self, designer_id: UUID, expected_version: int | None = None) -> None:
        def work():
            if not self._designers.delete(designer_id, expected_version):
                raise NotFoundError("Designer", designer_id)
            if self._brands.exists_by_head_designer_id(designer_id):
                raise IntegrityViolationError(f"Designer {designer_id} є головним дизайнером бренду")
            if self._collections.exists_by_designer_id(designer_id):
                raise IntegrityViolationError(f"Designer {designer_id} є автором колекцій")
            return self._projector.record(removed=[("designer", designer_id)])
        entry = self._uow.run(work)
        self._projector.remove("designer", designer_id, entry_id=entry)


class CollectionInformationService:
    """CRUD колекцій + фільтрація за сезоном, роком, стилем."""
    def __init__(self, collection_repository: CollectionRepository,
                 brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 projector: ReadModelProjector | None = None,
                 unit_of_work: UnitOfWork | None = None,
                 garment_repository: GarmentRepository | None = None):
        self._collections = collection_repository
        self._brands = brand_repository
        self._designers = designer_repository
        self._projector = projector or _NO_PROJECTION
        self._uow = unit_of_work or _NO_TRANSACTION
        self._garments = garment_repository

    def _touch_references(self, dto: CollectionCreateDto) -> None:
        _require_touched(self._brands, [dto.brand_id], "Brand")
        _require_touched(self._designers, dto.designer_ids, "Designer")

    def create(self, dto: CollectionCreateDto) -> CollectionDto:
        collection = CollectionMapper.to_entity(dto)

        def work():
            self._touch_references(dto)
            self._collections.create(collection)
            return self._projector.record(collections=[collection])
        entry = self._uow.run(work)
        self._projector.project(collections=[collection], entry_id=entry, wait_for_search=True)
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

    def update(self, collection_id: UUID, dto: CollectionCreateDto,
               expected_version: int | None = None) -> CollectionDto:
        def work():
            self._touch_references(dto)
            updated = self._collections.update(collection_id, CollectionMapper.to_entity(dto, collection_id),
                                               expected_version)
            return updated, self._projector.record(collections=[updated])
        collection, entry = self._uow.run(work)
        self._projector.project(collections=[collection], entry_id=entry, wait_for_search=True)
        return CollectionMapper.to_dto(collection)

    def delete(self, collection_id: UUID, expected_version: int | None = None) -> int:
        """Каскадне видалення колекції та її моделей одягу однією транзакцією (на кількох шардах).
        Повертає кількість видалених моделей одягу."""
        def work():
            if not self._collections.delete(collection_id, expected_version):
                raise NotFoundError("Collection", collection_id)
            garments = self._garments.delete_by_collection_id(collection_id) if self._garments else 0
            return garments, self._projector.record(removed=[("collection", collection_id)])
        garments, entry = self._uow.run(work)
        self._projector.remove("collection", collection_id, entry_id=entry)
        return garments


class GarmentInformationService:
    """CRUD моделей одягу."""
    def __init__(self, garment_repository: GarmentRepository,
                 collection_repository: CollectionRepository,
                 unit_of_work: UnitOfWork | None = None):
        self._garments = garment_repository
        self._collections = collection_repository
        self._uow = unit_of_work or _NO_TRANSACTION

    def create(self, dto: GarmentCreateDto) -> GarmentDto:
        garment = GarmentMapper.to_entity(dto)

        def work():
            _require_touched(self._collections, [dto.collection_id], "Collection")
            return self._garments.create(garment)
        return GarmentMapper.to_dto(self._uow.run(work))

    def get_by_id(self, garment_id: UUID) -> GarmentDto:
        return GarmentMapper.to_dto(_require(self._garments.get_by_id(garment_id), "Garment", garment_id))

    def get_by_collection(self, collection_id: UUID) -> list[GarmentDto]:
        return [GarmentMapper.to_dto(g) for g in self._garments.find_by_collection_id(collection_id)]

    def update(self, garment_id: UUID, dto: GarmentCreateDto,
               expected_version: int | None = None) -> GarmentDto:
        def work():
            _require_touched(self._collections, [dto.collection_id], "Collection")
            return self._garments.update(garment_id, GarmentMapper.to_entity(dto, garment_id),
                                         expected_version)
        return GarmentMapper.to_dto(self._uow.run(work))

    def delete(self, garment_id: UUID, expected_version: int | None = None) -> None:
        if not self._garments.delete(garment_id, expected_version):
            raise NotFoundError("Garment", garment_id)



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
    """Запис пакета генератора, два режими (розділ 15 звіту).

    1. Без транзакцій (за замовчуванням, GENERATOR_TRANSACTIONS=0) — ідемпотентний запис
       «принаймні один раз»: спершу запис outbox (щоб проєкція не загубилась, якщо процес
       упаде посеред пакета), далі батьківські сутності раніше за дочірні (дизайнери → бренди →
       колекції → моделі одягу), тож посилання ніколи не ведуть «у нікуди». id призначає
       генератор, дублікати _id ігноруються, тож повтор пакета після збою безпечний.
       Після вставки посилання на сутності з попередніх пакетів фіксуються touch(): якщо ціль
       саме видалили через API, пакет відкочується компенсуючим видаленням.
       Можливий тимчасовий «неповний» пакет (колекція вже є, моделей ще немає) — до повтору.
    2. У транзакції (GENERATOR_TRANSACTIONS=1): пакет атомарний, але при тисячах розподілених
       транзакцій за секунду координатор двофазної фіксації періодично зупиняє запис
       на 60–90 с (виміряно, розділ 15), тому цей режим лишено для API й невеликих швидкостей.
    """
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 garment_repository: GarmentRepository,
                 projector: ReadModelProjector | None = None,
                 unit_of_work: UnitOfWork | None = None,
                 background_projection: bool = True):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._garments = garment_repository
        self._projector = projector or _NO_PROJECTION
        self._uow = unit_of_work or _NO_TRANSACTION
        self._background_projection = background_projection

    def save_batch(self, batch: GenerationBatchDto) -> int:
        designers = [DesignerMapper.from_dto(d) for d in batch.designers]
        brands = [BrandMapper.from_dto(b) for b in batch.brands]
        collections = [CollectionMapper.from_dto(c) for c in batch.collections]
        garments = [GarmentMapper.from_dto(g) for g in batch.garments]

        def touch_references():
            # Посилання на сутності з попередніх пакетів. У транзакції паралельне видалення цілі
            # через API конфліктує з нею (WriteConflict → повтор). Без транзакції touch() іде
            # ПІСЛЯ вставки: або видалення вже бачить нові документи і відмовляє (посилання є),
            # або touch не знаходить ціль — тоді пакет відкочується
            new_designers = {d.id for d in designers}
            new_brands = {b.id for b in brands}
            new_collections = {c.id for c in collections}
            _require_touched(self._designers, [i for i in
                             [b.head_designer_id for b in brands] +
                             [i for c in collections for i in c.designer_ids]
                             if i not in new_designers], "Designer")
            _require_touched(self._brands, [c.brand_id for c in collections
                                            if c.brand_id not in new_brands], "Brand")
            _require_touched(self._collections, [g.collection_id for g in garments
                                                 if g.collection_id not in new_collections],
                             "Collection")

        def insert():
            # Порядок важливий: посилання ведуть лише на вже записані сутності
            return sum(repository.create_many(entities) for repository, entities in (
                (self._designers, designers), (self._brands, brands),
                (self._collections, collections), (self._garments, garments)) if entities)

        def work():
            inserted = insert()
            touch_references()
            return inserted, self._projector.record(designers, brands, collections)

        def work_without_transaction():
            entry = self._projector.record(designers, brands, collections)
            inserted = insert()
            try:
                touch_references()
            except NotFoundError:
                self._compensate(designers, brands, collections, garments)
                raise
            return inserted, entry

        started = time.perf_counter()
        try:
            inserted, entry = (self._uow.run(work) if self._uow.transactional
                               else work_without_transaction())
        except DuplicateIdError:
            # Попередня спроба цього ж пакета вже зафіксована (транзакція атомарна: або все, або нічого)
            log.info("Пакет %d уже записано попередньою спробою", batch.size())
            return batch.size()
        mongo_ms = (time.perf_counter() - started) * 1000

        # Проєкція — у фоновому потоці (наступний пакет уже пишеться в MongoDB); кеш пошуку
        # генератор не скидає (TTL), щоб при тисячах записів за секунду кеш працював
        if self._background_projection:
            self._projector.project_in_background(designers, brands, collections, entry)
        else:
            self._projector.project(designers, brands, collections, entry_id=entry, invalidate_cache=False)
        log.debug("Пакет %d (нових %d): MongoDB %.1f мс", batch.size(), inserted, mongo_ms)
        return batch.size()

    def _compensate(self, designers, brands, collections, garments) -> None:
        """Компенсуюча дія замість відкату транзакції: видаляє пакет у зворотному порядку
        (дочірні раніше за батьківські). У моделі читання пакет ще не потрапив; запис outbox
        відновлення обробить як порожній (документів у MongoDB уже немає)."""
        log.warning("Пакет відкочено: ціль посилання видалено паралельно")
        for repository, entities in ((self._garments, garments), (self._collections, collections),
                                     (self._brands, brands), (self._designers, designers)):
            for entity in entities:
                repository.delete(entity.id)


# ---------- Стан кластера (реплікація) ----------
class ClusterStatusService:
    """Зводить стан реплік усіх сховищ: який член набору первинний, хто відстає, хто недоступний,
    і скільки змін чекає в черзі проєкцій. Опитування — паралельне, з короткими тайм-аутами:
    сторінка стану має відкриватися саме тоді, коли частина кластера лежить."""
    def __init__(self, sources: list[ClusterStatusRepository], projector: ReadModelProjector):
        self._sources = sources
        self._projector = projector

    def status(self) -> ClusterStatusDto:
        from concurrent.futures import ThreadPoolExecutor
        started = time.perf_counter()

        def collect(source: ClusterStatusRepository) -> list[ClusterComponentDto]:
            try:
                return source.status()
            except Exception as error:  # noqa: BLE001
                return [ClusterComponentDto(type(source).__name__, "unknown", "down", str(error)[:200])]
        with ThreadPoolExecutor(max_workers=max(1, len(self._sources))) as pool:
            components = [c for part in pool.map(collect, self._sources) for c in part]
        nodes = sorted({m.node for c in components for m in c.members if m.node})
        return ClusterStatusDto(
            components=components, nodes=nodes, outbox_pending=self._projector.pending(),
            served_by=os.getenv("HOSTNAME") or socket.gethostname(),
            took_ms=round((time.perf_counter() - started) * 1000, 1))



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
                 search_statistics: SearchStatisticsService,
                 projector: ReadModelProjector | None = None):
        self._control = control
        self._storage = storage
        self._search_statistics = search_statistics
        self._projector = projector or _NO_PROJECTION
        self._lock = threading.Lock()
        self._previous: tuple[float, int, int, int] | None = None  # час, у БД, згенеровано, прочитано
        self._history: deque[RateSampleDto] = deque(maxlen=self.HISTORY_SIZE)
        self._sampler: threading.Thread | None = None
        self._snapshot: tuple | None = None   # останні виміряні значення (counts, ms, лічильники)
        self._stopped = threading.Event()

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
            while not self._stopped.is_set():
                try:
                    self._sample()
                except Exception as error:  # noqa: BLE001 — БД недоступна: пробуємо наступної секунди
                    if not self._stopped.is_set():
                        log.warning("Статистику не оновлено: %s", error)
                self._stopped.wait(interval_seconds)
        thread = threading.Thread(target=loop, name="monitor-sampler", daemon=True)
        thread.start()
        self._sampler = thread
        return thread

    def stop(self) -> None:
        """Зупинка процесу: фоновий вимір завершується до закриття клієнтів БД."""
        self._stopped.set()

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
            outbox_pending=self._projector.pending(),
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


# ---------- Журнал подій ----------
class LogService:
    """Пошук по спільному журналу всіх процесів і керування рівнями логерів.

    Рівні, задані тут, зберігаються в Redis; кожен процес перечитує їх раз на 2 с і застосовує
    до своїх логерів (LogLevelWatcher), тож зміна діє без перезапуску на всіх вузлах.
    Пошук іде від нових записів до старих частинами по SCAN_CHUNK і зупиняється, щойно
    знайдено limit збігів, — так пошук рідкісної помилки не тягне весь журнал за раз.
    """
    LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
    LOGGERS = ("fashion", "fashion.db", "fashion.db.mongo", "fashion.db.elasticsearch", "fashion.db.neo4j",
               "fashion.db.redis", "fashion.web", "fashion.services", "fashion.generator", "fashion.reader",
               "fashion.migrations", "fashion.main", "uvicorn.access", "uvicorn.error")
    SCAN_CHUNK = 2000
    MAX_LIMIT = 1000
    ALIVE_SECONDS = 15

    def __init__(self, store: LogStoreRepository, defaults: dict[str, str] | None = None):
        self._store = store
        self._defaults = defaults or {}

    def search(self, query: LogQueryDto) -> LogSearchResultDto:
        started = time.perf_counter()
        match = self._matcher(query)
        limit = max(1, min(query.limit, self.MAX_LIMIT))
        since_ms = int((time.time() - query.since_seconds) * 1000) if query.since_seconds else None
        found: list[LogEntryDto] = []
        scanned = 0
        exhausted = False
        if query.after_id:
            # живе оновлення: усе нове після after_id (від старих до нових), відповідь — від нових
            cursor = query.after_id
            while True:
                chunk = self._store.read(newer_than=cursor, count=self.SCAN_CHUNK, newest_first=False)
                scanned += len(chunk)
                found.extend(e for e in chunk if match(e))
                if len(chunk) < self.SCAN_CHUNK:
                    break
                cursor = chunk[-1].id
            found = found[-limit:][::-1]
            exhausted = True
        else:
            cursor = query.before_id
            while len(found) < limit:
                chunk = self._store.read(older_than=cursor, since_ms=since_ms, count=self.SCAN_CHUNK)
                scanned += len(chunk)
                found.extend(e for e in chunk if match(e))
                if len(chunk) < self.SCAN_CHUNK:
                    exhausted = True
                    break
                cursor = chunk[-1].id
            found = found[:limit]
        last_id = self._store.last_id()
        return LogSearchResultDto(entries=found, scanned=scanned, exhausted=exhausted,
                                  last_id=last_id, took_ms=round((time.perf_counter() - started) * 1000, 1))

    def _matcher(self, query: LogQueryDto):
        levels = {lvl.upper() for lvl in query.levels}
        if "ERROR" in levels:
            levels.add("CRITICAL")
        services = set(query.services)
        logger = query.logger.strip()
        text = query.text.strip()
        if text and query.regex:
            try:
                pattern = re.compile(text, re.IGNORECASE)
            except re.error as error:
                raise ValueError(f"Неправильний регулярний вираз: {error}") from None
            contains = lambda s: pattern.search(s) is not None  # noqa: E731
        else:
            needle = text.casefold()
            contains = lambda s: needle in s.casefold()  # noqa: E731

        def match(entry: LogEntryDto) -> bool:
            if levels and entry.level not in levels:
                return False
            if services and entry.service not in services:
                return False
            if logger and not (entry.logger == logger or entry.logger.startswith(logger + ".")):
                return False
            return not text or contains(entry.message) or contains(entry.logger)
        return match

    def settings(self) -> LogSettingsDto:
        now = time.time()
        services = [LogServiceDto(name, round(seen, 3), now - seen < self.ALIVE_SECONDS)
                    for name, seen in sorted(self._store.services().items())]
        return LogSettingsDto(loggers=list(self.LOGGERS), defaults=dict(self._defaults),
                              overrides=sorted(self._store.levels(), key=lambda o: (o.logger, o.service)),
                              services=services, stream_length=self._store.length(),
                              stream_capacity=self._store.capacity())

    def set_level(self, level: LogLevelDto) -> LogSettingsDto:
        name = level.level.upper()
        if name not in self.LEVELS:
            raise ValueError(f"Рівень має бути одним із {', '.join(self.LEVELS)}")
        if not re.fullmatch(r"[A-Za-z0-9_.]+", level.logger or ""):
            raise ValueError("Ім'я логера: латиниця, цифри, крапки (наприклад fashion.db.mongo)")
        if not re.fullmatch(r"\*|[A-Za-z0-9_.-]+", level.service or ""):
            raise ValueError("Процес: «*» (усі) або ім'я процесу, наприклад web-2")
        self._store.set_level(LogLevelDto(level.logger, name, level.service))
        log.info("Рівень логера %s у %s змінено на %s", level.logger,
                    "усіх процесах" if level.service == "*" else f"процесі {level.service}", name)
        return self.settings()

    def reset_level(self, logger: str, service: str = "*") -> LogSettingsDto:
        self._store.clear_level(logger, service)
        log.info("Рівень логера %s (%s) повернуто до значення з конфігурації", logger, service)
        return self.settings()
