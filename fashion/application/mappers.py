from dataclasses import asdict
from uuid import UUID, uuid4

from fashion.domain import models as m
from fashion.application import dto as d

# Поля DTO та сутностей збігаються, тому мапінг зводиться до asdict.
# UUID генерується тут, до першого запису, щоб той самий id потрапив у всі сховища.


#DesignerMapper
class DesignerMapper:
    @staticmethod
    def to_dto(entity: m.Designer) -> d.DesignerDto:
        return d.DesignerDto(**asdict(entity))

    @staticmethod
    def to_entity(dto: d.DesignerCreateDto, id: UUID | None = None) -> m.Designer:
        return m.Designer(id=id or uuid4(), **asdict(dto))

    @staticmethod
    def from_dto(dto: d.DesignerDto) -> m.Designer:
        """DTO з уже призначеним id (пакетний запис генератора)."""
        return m.Designer(**asdict(dto))

#BrandMapper
class BrandMapper:
    @staticmethod
    def to_dto(entity: m.Brand) -> d.BrandDto:
        return d.BrandDto(**asdict(entity))

    @staticmethod
    def to_entity(dto: d.BrandCreateDto, id: UUID | None = None) -> m.Brand:
        return m.Brand(id=id or uuid4(), **asdict(dto))

    @staticmethod
    def from_dto(dto: d.BrandDto) -> m.Brand:
        return m.Brand(**asdict(dto))

#CollectionMapper
class CollectionMapper:
    @staticmethod
    def to_dto(entity: m.Collection) -> d.CollectionDto:
        return d.CollectionDto(**asdict(entity))

    @staticmethod
    def to_entity(dto: d.CollectionCreateDto, id: UUID | None = None,
                  brand_style: str = "") -> m.Collection:
        return m.Collection(id=id or uuid4(), brand_style=brand_style, **asdict(dto))

    @staticmethod
    def from_dto(dto: d.CollectionDto) -> m.Collection:
        return m.Collection(**asdict(dto))

#GarmentMapper
class GarmentMapper:
    @staticmethod
    def to_dto(entity: m.Garment) -> d.GarmentDto:
        return d.GarmentDto(**asdict(entity))

    @staticmethod
    def to_entity(dto: d.GarmentCreateDto, id: UUID | None = None) -> m.Garment:
        return m.Garment(id=id or uuid4(), **asdict(dto))

    @staticmethod
    def from_dto(dto: d.GarmentDto) -> m.Garment:
        return m.Garment(**asdict(dto))
