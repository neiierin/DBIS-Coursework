"""Запис пакетів, які створює генератор даних."""
import logging
import time
from dataclasses import replace

from fashion.application.dto import GenerationBatchDto
from fashion.application.errors import DuplicateIdError, NotFoundError
from fashion.application.mappers import BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper
from fashion.application.ports_out import (
    BrandRepository, CollectionRepository, DesignerRepository, GarmentRepository, UnitOfWork,
)
from fashion.application.services.common import NO_TRANSACTION, require_touched
from fashion.application.services.projection import NO_PROJECTION, ReadModelProjector


log = logging.getLogger("fashion.services")


class DataGenerationService:
    """Запис пакета генератора, два режими.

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
       на 60–90 с (виміряно), тому цей режим лишено для API й невеликих швидкостей.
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
        self._projector = projector or NO_PROJECTION
        self._uow = unit_of_work or NO_TRANSACTION
        self._background_projection = background_projection

    def _with_brand_styles(self, collections: list, brands: list) -> list:
        """Копія стилю бренду в колекціях, де генератор її не заповнив."""
        styles = {b.id: b.style_category for b in brands}
        missing = list({c.brand_id for c in collections if not c.brand_style and c.brand_id not in styles})
        if missing:
            styles.update({b.id: b.style_category for b in self._brands.get_by_ids(missing)})
        return [c if c.brand_style else replace(c, brand_style=styles.get(c.brand_id, "")) for c in collections]

    def save_batch(self, batch: GenerationBatchDto) -> int:
        designers = [DesignerMapper.from_dto(d) for d in batch.designers]
        brands = [BrandMapper.from_dto(b) for b in batch.brands]
        collections = self._with_brand_styles([CollectionMapper.from_dto(c) for c in batch.collections], brands)
        garments = [GarmentMapper.from_dto(g) for g in batch.garments]

        def touch_references():
            # Посилання на сутності з попередніх пакетів. У транзакції паралельне видалення цілі
            # через API конфліктує з нею (WriteConflict → повтор). Без транзакції touch() іде
            # ПІСЛЯ вставки: або видалення вже бачить нові документи і відмовляє (посилання є),
            # або touch не знаходить ціль — тоді пакет відкочується
            new_designers = {d.id for d in designers}
            new_brands = {b.id for b in brands}
            new_collections = {c.id for c in collections}
            require_touched(self._designers, [i for i in
                             [b.head_designer_id for b in brands] +
                             [i for c in collections for i in c.designer_ids]
                             if i not in new_designers], "Designer")
            require_touched(self._brands, [c.brand_id for c in collections
                                            if c.brand_id not in new_brands], "Brand")
            require_touched(self._collections, [g.collection_id for g in garments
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
