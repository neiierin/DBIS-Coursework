import time
from collections import defaultdict
from uuid import UUID

from fashion.application.dto import (
    BrandCreateDto, BrandDto, CollaborationDto, CollectionCreateDto, CollectionDto,
    CollectionFilterDto, DesignerCreateDto, DesignerDto, GarmentCreateDto, GarmentDto,
    MapReduceResultDto, MaterialStatDto, SearchRequestDto, SearchResultDto,
    ShardDistributionDto, ShardMapResultDto, ShardSummaryDto,
)
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.application.mappers import (
    BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper,
)
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, CollectionRepository, DesignerRepository,
    GarmentRepository, RecommendationGraphRepository, RelationGraphRepository,
    SearchIndexRepository, ShardQueryRepository,
)

SEARCH_CACHE_PREFIX = "search:"


def _require(entity, name: str, entity_id: UUID):
    if entity is None:
        raise NotFoundError(name, entity_id)
    return entity


def _require_all(found: list, ids: list[UUID], name: str) -> None:
    missing = set(ids) - {e.id for e in found}
    if missing:
        raise NotFoundError(name, next(iter(missing)))


#CRUD
# MongoDB не має зовнішніх ключів, тому посилання між сутностями перевіряють сервіси.
class BrandInformationService:
    """CRUD брендів."""
    def __init__(self, brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository):
        self._brands = brand_repository
        self._designers = designer_repository
        self._collections = collection_repository

    def create(self, dto: BrandCreateDto) -> BrandDto:
        _require(self._designers.get_by_id(dto.head_designer_id), "Designer", dto.head_designer_id)
        return BrandMapper.to_dto(self._brands.create(BrandMapper.to_entity(dto)))

    def get_by_id(self, brand_id: UUID) -> BrandDto:
        return BrandMapper.to_dto(_require(self._brands.get_by_id(brand_id), "Brand", brand_id))

    def get_all(self, page: int, size: int) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.get_all(page, size)]

    def find_by_style(self, style_category: str) -> list[BrandDto]:
        return [BrandMapper.to_dto(b) for b in self._brands.find_by_style_category(style_category)]

    def update(self, brand_id: UUID, dto: BrandCreateDto) -> BrandDto:
        _require(self._brands.get_by_id(brand_id), "Brand", brand_id)
        _require(self._designers.get_by_id(dto.head_designer_id), "Designer", dto.head_designer_id)
        return BrandMapper.to_dto(self._brands.update(brand_id, BrandMapper.to_entity(dto, brand_id)))

    def delete(self, brand_id: UUID) -> None:
        if self._collections.find_by_brand_id(brand_id):
            raise IntegrityViolationError(f"Brand {brand_id} має колекції — спершу видаліть їх")
        self._brands.delete(brand_id)


class DesignerInformationService:
    """CRUD дизайнерів. Якщо передано search_index, біографії синхронізуються з пошуковим індексом."""
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 search_index: SearchIndexRepository | None = None):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._search_index = search_index

    def create(self, dto: DesignerCreateDto) -> DesignerDto:
        designer = self._designers.create(DesignerMapper.to_entity(dto))
        if self._search_index:
            self._search_index.index_designer(designer)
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
        if self._search_index:
            self._search_index.index_designer(designer)
        return DesignerMapper.to_dto(designer)

    def delete(self, designer_id: UUID) -> None:
        if self._brands.find_by_head_designer_id(designer_id):
            raise IntegrityViolationError(f"Designer {designer_id} є головним дизайнером бренду")
        if self._collections.find_by_designer_id(designer_id):
            raise IntegrityViolationError(f"Designer {designer_id} є автором колекцій")
        self._designers.delete(designer_id)
        if self._search_index:
            self._search_index.delete_from_index("designer", designer_id)


class CollectionInformationService:
    """CRUD колекцій + фільтрація за сезоном, роком, стилем; синхронізація з пошуковим індексом."""
    def __init__(self, collection_repository: CollectionRepository,
                 brand_repository: BrandRepository,
                 designer_repository: DesignerRepository,
                 search_index: SearchIndexRepository | None = None):
        self._collections = collection_repository
        self._brands = brand_repository
        self._designers = designer_repository
        self._search_index = search_index

    def _check_references(self, dto: CollectionCreateDto) -> None:
        _require(self._brands.get_by_id(dto.brand_id), "Brand", dto.brand_id)
        _require_all(self._designers.get_by_ids(dto.designer_ids), dto.designer_ids, "Designer")

    def create(self, dto: CollectionCreateDto) -> CollectionDto:
        self._check_references(dto)
        collection = self._collections.create(CollectionMapper.to_entity(dto))
        if self._search_index:
            self._search_index.index_collection(collection)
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

    def update(self, collection_id: UUID, dto: CollectionCreateDto) -> CollectionDto:
        _require(self._collections.get_by_id(collection_id), "Collection", collection_id)
        self._check_references(dto)
        entity = CollectionMapper.to_entity(dto, collection_id)
        collection = self._collections.update(collection_id, entity)
        if self._search_index:
            self._search_index.index_collection(collection)
        return CollectionMapper.to_dto(collection)

    def delete(self, collection_id: UUID) -> None:
        self._collections.delete(collection_id)
        if self._search_index:
            self._search_index.delete_from_index("collection", collection_id)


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
    """Головний дизайнер бренду, колекції та колаборації дизайнера (Neo4j)."""
    def __init__(self, designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository,
                 relation_repository: RelationGraphRepository | None = None):
        self._designers = designer_repository
        self._collections = collection_repository
        self._relations = relation_repository  # None, доки Neo4j не підключено

    def get_head_designer(self, head_designer_id: UUID) -> DesignerDto:
        designer = _require(self._designers.get_by_id(head_designer_id), "Designer", head_designer_id)
        return DesignerMapper.to_dto(designer)

    def get_collections(self, designer_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_designer_id(designer_id)]

    def get_collaborations(self, designer_id: UUID) -> list[CollaborationDto]:
        if self._relations is None:
            return []
        return self._relations.find_collaborations(designer_id)


class BrandRecommendationService:
    """Схожі бренди за стилістикою та речі з тієї ж колекції."""
    def __init__(self, graph_repository: RecommendationGraphRepository,
                 brand_repository: BrandRepository,
                 garment_repository: GarmentRepository):
        self._graph = graph_repository
        self._brands = brand_repository
        self._garments = garment_repository

    def similar_brands(self, brand_id: UUID, limit: int = 5) -> list[BrandDto]: ...  # Neo4j — наступний етап

    def same_collection_garments(self, collection_id: UUID) -> list[GarmentDto]:
        return [GarmentMapper.to_dto(g) for g in self._garments.find_by_collection_id(collection_id)]


class FullTextSearchService:
    """Повнотекстовий пошук: концепції, прес-релізи, біографії."""
    def __init__(self, search_index: SearchIndexRepository):
        self._search_index = search_index

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        if not request.query.strip():
            return SearchResultDto(total=0)
        return self._search_index.search(request)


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


class SearchCacheService:
    """Кешування пошукових запитів."""
    def __init__(self, cache: CacheRepository): ...
    def get_cached(self, request: SearchRequestDto) -> SearchResultDto | None: ...
    def put_cached(self, request: SearchRequestDto, result: SearchResultDto) -> None: ...
    def invalidate(self) -> None: ...


#Запис згенерованих даних
class DataGenerationService:
    """Запис у MongoDB, потім оновлення Elasticsearch і Neo4j та скидання кешу.

    Поки адаптери Elasticsearch, Neo4j і Redis не реалізовані, відповідні параметри = None
    і дані пишуться лише в MongoDB.
    """
    def __init__(self, designer_repository: DesignerRepository,
                 brand_repository: BrandRepository,
                 collection_repository: CollectionRepository,
                 garment_repository: GarmentRepository,
                 search_index: SearchIndexRepository | None = None,
                 relation_repository: RelationGraphRepository | None = None,
                 cache: CacheRepository | None = None):
        self._designers = designer_repository
        self._brands = brand_repository
        self._collections = collection_repository
        self._garments = garment_repository
        self._search_index = search_index
        self._relations = relation_repository
        self._cache = cache

    def _invalidate_search_cache(self) -> None:
        if self._cache:
            self._cache.invalidate(SEARCH_CACHE_PREFIX)

    def save_designer(self, dto: DesignerCreateDto) -> DesignerDto:
        designer = self._designers.create(DesignerMapper.to_entity(dto))
        if self._search_index:
            self._search_index.index_designer(designer)
        self._invalidate_search_cache()
        return DesignerMapper.to_dto(designer)

    def save_brand(self, dto: BrandCreateDto) -> BrandDto:
        return BrandMapper.to_dto(self._brands.create(BrandMapper.to_entity(dto)))

    def save_collection(self, dto: CollectionCreateDto) -> CollectionDto:
        collection = self._collections.create(CollectionMapper.to_entity(dto))
        if self._search_index:
            self._search_index.index_collection(collection)
        if self._relations:
            for designer_id in collection.designer_ids:
                self._relations.link_designer_to_collection(designer_id, collection.id)
            self._relations.link_collection_to_brand(collection.id, collection.brand_id)
        self._invalidate_search_cache()
        return CollectionMapper.to_dto(collection)

    def save_garment(self, dto: GarmentCreateDto) -> GarmentDto:
        return GarmentMapper.to_dto(self._garments.create(GarmentMapper.to_entity(dto)))
