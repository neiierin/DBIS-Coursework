"""Проєкції (CQRS): після запису в MongoDB зміни розходяться в Elasticsearch, Neo4j і кеш Redis."""
import logging
import queue
import threading
import time
from uuid import UUID, uuid4

from fashion.application.dto import OutboxEntryDto
from fashion.application.errors import DependencyUnavailableError
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, CollectionRepository, DesignerRepository, ProjectionOutboxRepository,
    RelationGraphRepository, SearchIndexRepository,
)
from fashion.application.services.common import SEARCH_CACHE_PREFIX
from fashion.domain.models import Brand, Collection, Designer


log = logging.getLogger("fashion.services")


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
        """Після збою сховище BREAKER_SECONDS не викликається з запитів користувачів: зміна
        одразу лишається в outbox. strict=True (відновлення, reindex) викликає його завжди."""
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
        Elasticsearch/Neo4j не зупиняє запис, а лише збільшує затримку пошуку."""
        if self._background is None:
            with self._background_lock:
                if self._background is None:
                    self._background = queue.Queue(maxsize=self.BACKGROUND_QUEUE)
                    threading.Thread(target=self._background_loop, name="projector", daemon=True).start()
        try:
            self._background.put_nowait((designers, brands, collections, entry_id))
        except queue.Full:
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


NO_PROJECTION = ReadModelProjector()
