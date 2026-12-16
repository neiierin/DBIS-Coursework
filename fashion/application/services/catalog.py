"""Каталог: бренди, дизайнери, колекції, моделі одягу (читання, створення, зміна, видалення)."""
from collections import defaultdict
from uuid import UUID

from fashion.application.dto import (
    BrandCreateDto, BrandDto, CollectionCreateDto, CollectionDto, CollectionFilterDto, DesignerCardDto,
    DesignerCreateDto, DesignerDto, GarmentCreateDto, GarmentDto,
)
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.mappers import BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper
from fashion.application.ports_out import (
    BrandRepository, CollectionRepository, DesignerRepository, GarmentRepository, UnitOfWork,
)
from fashion.application.services.common import NO_TRANSACTION, require, require_touched
from fashion.application.services.projection import NO_PROJECTION, ReadModelProjector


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
        self._projector = projector or NO_PROJECTION
        self._uow = unit_of_work or NO_TRANSACTION

    def create(self, dto: BrandCreateDto) -> BrandDto:
        brand = BrandMapper.to_entity(dto)

        def work():
            require_touched(self._designers, [dto.head_designer_id], "Designer")
            self._brands.create(brand)
            return self._projector.record(brands=[brand])
        entry = self._uow.run(work)
        self._projector.project(brands=[brand], entry_id=entry)
        return BrandMapper.to_dto(brand)

    def get_by_id(self, brand_id: UUID) -> BrandDto:
        return BrandMapper.to_dto(require(self._brands.get_by_id(brand_id), "Brand", brand_id))

    def get_by_ids(self, brand_ids: list[UUID]) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_by_ids(brand_ids)]

    def get_all(self, page: int, size: int, order: str | None = None) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_all(page, size, order)]

    def update(self, brand_id: UUID, dto: BrandCreateDto, expected_version: int | None = None) -> BrandDto:
        def work():
            require_touched(self._designers, [dto.head_designer_id], "Designer")
            updated = self._brands.update(brand_id, BrandMapper.to_entity(dto, brand_id), expected_version)
            self._collections.set_brand_style(brand_id, updated.style_category)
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
        self._projector = projector or NO_PROJECTION
        self._uow = unit_of_work or NO_TRANSACTION

    def create(self, dto: DesignerCreateDto) -> DesignerDto:
        designer = DesignerMapper.to_entity(dto)

        def work():
            self._designers.create(designer)
            return self._projector.record(designers=[designer])
        entry = self._uow.run(work)
        self._projector.project(designers=[designer], entry_id=entry, wait_for_search=True)
        return DesignerMapper.to_dto(designer)

    def get_by_id(self, designer_id: UUID) -> DesignerDto:
        designer = require(self._designers.get_by_id(designer_id), "Designer", designer_id)
        return DesignerMapper.to_dto(designer)

    def get_by_ids(self, designer_ids: list[UUID]) -> list[DesignerDto]:
        return [DesignerMapper.to_dto(d) for d in self._designers.get_by_ids(designer_ids)]

    def get_all(self, page: int, size: int, order: str | None = None) -> list[DesignerCardDto]:
        designers = self._designers.get_all(page, size, order)
        by_designer = defaultdict(list)
        for c in self._collections.find_by_designer_ids([d.id for d in designers]):
            for designer_id in c.designer_ids:
                by_designer[designer_id].append(CollectionMapper.to_dto(c))
        return [DesignerCardDto(DesignerMapper.to_dto(d), by_designer[d.id]) for d in designers]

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
        self._projector = projector or NO_PROJECTION
        self._uow = unit_of_work or NO_TRANSACTION
        self._garments = garment_repository

    def _touch_references(self, dto: CollectionCreateDto) -> str:
        """Перевіряє посилання і повертає стиль бренду — його копія зберігається в колекції."""
        require_touched(self._brands, [dto.brand_id], "Brand")
        require_touched(self._designers, dto.designer_ids, "Designer")
        return require(self._brands.get_by_id(dto.brand_id), "Brand", dto.brand_id).style_category

    def create(self, dto: CollectionCreateDto) -> CollectionDto:
        def work():
            collection = CollectionMapper.to_entity(dto, brand_style=self._touch_references(dto))
            self._collections.create(collection)
            return collection, self._projector.record(collections=[collection])
        collection, entry = self._uow.run(work)
        self._projector.project(collections=[collection], entry_id=entry, wait_for_search=True)
        return CollectionMapper.to_dto(collection)

    def get_by_id(self, collection_id: UUID) -> CollectionDto:
        collection = require(self._collections.get_by_id(collection_id), "Collection", collection_id)
        return CollectionMapper.to_dto(collection)

    def filter(self, f: CollectionFilterDto) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_filter(f)]

    def get_by_brand(self, brand_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_brand_id(brand_id)]

    def sample_ids(self, count: int) -> list[UUID]:
        return self._collections.sample_ids(count)

    def update(self, collection_id: UUID, dto: CollectionCreateDto,
               expected_version: int | None = None) -> CollectionDto:
        def work():
            style = self._touch_references(dto)
            updated = self._collections.update(collection_id, CollectionMapper.to_entity(dto, collection_id, style),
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
        self._uow = unit_of_work or NO_TRANSACTION

    def create(self, dto: GarmentCreateDto) -> GarmentDto:
        garment = GarmentMapper.to_entity(dto)

        def work():
            require_touched(self._collections, [dto.collection_id], "Collection")
            return self._garments.create(garment)
        return GarmentMapper.to_dto(self._uow.run(work))

    def get_by_id(self, garment_id: UUID) -> GarmentDto:
        return GarmentMapper.to_dto(require(self._garments.get_by_id(garment_id), "Garment", garment_id))

    def get_by_collection(self, collection_id: UUID) -> list[GarmentDto]:
        return [GarmentMapper.to_dto(g) for g in self._garments.find_by_collection_id(collection_id)]

    def update(self, garment_id: UUID, dto: GarmentCreateDto,
               expected_version: int | None = None) -> GarmentDto:
        def work():
            require_touched(self._collections, [dto.collection_id], "Collection")
            return self._garments.update(garment_id, GarmentMapper.to_entity(dto, garment_id),
                                         expected_version)
        return GarmentMapper.to_dto(self._uow.run(work))

    def delete(self, garment_id: UUID, expected_version: int | None = None) -> None:
        if not self._garments.delete(garment_id, expected_version):
            raise NotFoundError("Garment", garment_id)
