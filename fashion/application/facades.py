from uuid import UUID

from fashion.application.dto import *  # noqa: F401,F403
from fashion.application.ports_in import (
    AnalyticsUseCase, BrandUseCase, CollectionUseCase, DesignerUseCase, GenerationUseCase,
    RecommendationUseCase, SearchUseCase,
)
from fashion.application.services import (
    BrandInformationService, BrandRecommendationService, CollaborationService,
    CollectionInformationService, DataGenerationService, DesignerInformationService,
    FullTextSearchService, GarmentInformationService, SearchCacheService, ShardMapReduceService,
)


class DesignerFacade(DesignerUseCase):
    def __init__(self, information: DesignerInformationService,
                 collaboration: CollaborationService):
        self._information = information
        self._collaboration = collaboration

    def create_designer(self, dto: DesignerCreateDto) -> DesignerDto:
        return self._information.create(dto)

    def get_designer(self, designer_id: UUID) -> DesignerDetailsDto:
        return DesignerDetailsDto(
            designer=self._information.get_by_id(designer_id),
            collections=self._collaboration.get_collections(designer_id),
            collaborations=self._collaboration.get_collaborations(designer_id),
        )

    def list_designers(self, page: int, size: int) -> list[DesignerDto]:
        return self._information.get_all(page, size)

    def update_designer(self, designer_id: UUID, dto: DesignerCreateDto) -> DesignerDto:
        return self._information.update(designer_id, dto)

    def delete_designer(self, designer_id: UUID) -> None:
        self._information.delete(designer_id)


class BrandFacade(BrandUseCase):
    def __init__(self, information: BrandInformationService,
                 collaboration: CollaborationService,
                 collections: CollectionInformationService):
        self._information = information
        self._collaboration = collaboration
        self._collections = collections

    def create_brand(self, dto: BrandCreateDto) -> BrandDto:
        return self._information.create(dto)

    def get_brand(self, brand_id: UUID) -> BrandDetailsDto:
        brand = self._information.get_by_id(brand_id)
        return BrandDetailsDto(
            brand=brand,
            head_designer=self._collaboration.get_head_designer(brand.head_designer_id),
            collaborations=self._collaboration.get_collaborations(brand.head_designer_id),
            collections=self._collections.get_by_brand(brand_id),
        )

    def list_brands(self, page: int, size: int) -> list[BrandDto]:
        return self._information.get_all(page, size)

    def update_brand(self, brand_id: UUID, dto: BrandCreateDto) -> BrandDto:
        return self._information.update(brand_id, dto)

    def delete_brand(self, brand_id: UUID) -> None:
        self._information.delete(brand_id)


class CollectionFacade(CollectionUseCase):
    def __init__(self, information: CollectionInformationService,
                 garments: GarmentInformationService,
                 brands: BrandInformationService,
                 designers: DesignerInformationService):
        self._information = information
        self._garments = garments
        self._brands = brands
        self._designers = designers

    def create_collection(self, dto: CollectionCreateDto) -> CollectionDto:
        return self._information.create(dto)

    def get_collection(self, collection_id: UUID) -> CollectionDetailsDto:
        collection = self._information.get_by_id(collection_id)
        return CollectionDetailsDto(
            collection=collection,
            brand=self._brands.get_by_id(collection.brand_id),
            designers=self._designers.get_by_ids(collection.designer_ids),
            garments=self._garments.get_by_collection(collection_id),
        )

    def filter_collections(self, f: CollectionFilterDto) -> list[CollectionDto]:
        return self._information.filter(f)

    def update_collection(self, collection_id: UUID, dto: CollectionCreateDto) -> CollectionDto:
        return self._information.update(collection_id, dto)

    def delete_collection(self, collection_id: UUID) -> None:
        # Каскад: моделі одягу без колекції не мають сенсу
        for garment in self._garments.get_by_collection(collection_id):
            self._garments.delete(garment.id)
        self._information.delete(collection_id)

    def add_garment(self, dto: GarmentCreateDto) -> GarmentDto:
        return self._garments.create(dto)

    def delete_garment(self, garment_id: UUID) -> None:
        self._garments.delete(garment_id)


class SearchFacade(SearchUseCase):
    def __init__(self, search: FullTextSearchService, cache: SearchCacheService | None = None):
        self._search = search
        self._cache = cache  # None, доки Redis не підключено

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        if self._cache:
            cached = self._cache.get_cached(request)
            if cached is not None:
                return cached
        result = self._search.search(request)
        if self._cache:
            self._cache.put_cached(request, result)
        return result


class AnalyticsFacade(AnalyticsUseCase):
    def __init__(self, map_reduce: ShardMapReduceService):
        self._map_reduce = map_reduce

    def garment_material_statistics(self) -> MapReduceResultDto:
        return self._map_reduce.garment_material_statistics()

    def shard_distribution(self) -> list[ShardDistributionDto]:
        return self._map_reduce.shard_distribution()


class RecommendationFacade(RecommendationUseCase):
    def __init__(self, recommendation: BrandRecommendationService,
                 collections: CollectionInformationService): ...
    def recommend_for_brand(self, brand_id: UUID) -> RecommendationDto: ...
    def recommend_for_collection(self, collection_id: UUID) -> RecommendationDto: ...


class GenerationFacade(GenerationUseCase):
    def __init__(self, generation: DataGenerationService):
        self._generation = generation

    def save_designer(self, dto: DesignerCreateDto) -> DesignerDto:
        return self._generation.save_designer(dto)

    def save_brand(self, dto: BrandCreateDto) -> BrandDto:
        return self._generation.save_brand(dto)

    def save_collection(self, dto: CollectionCreateDto) -> CollectionDto:
        return self._generation.save_collection(dto)

    def save_garment(self, dto: GarmentCreateDto) -> GarmentDto:
        return self._generation.save_garment(dto)
