from uuid import UUID

from fashion.application.dto import *  # noqa: F401,F403
from fashion.application.ports_in import (
    BrandUseCase, CollectionUseCase, DesignerUseCase, GenerationUseCase,
    RecommendationUseCase, SearchUseCase,
)
from fashion.application.services import (
    BrandInformationService, BrandRecommendationService, CollaborationService,
    CollectionInformationService, DataGenerationService, DesignerInformationService,
    FullTextSearchService, GarmentInformationService, SearchCacheService,
)


class DesignerFacade(DesignerUseCase):
    def __init__(self, information: DesignerInformationService,
                 collaboration: CollaborationService): ...
    def create_designer(self, dto: DesignerCreateDto) -> DesignerDto: ...
    def get_designer(self, designer_id: UUID) -> DesignerDetailsDto: ...
    def list_designers(self, page: int, size: int) -> list[DesignerDto]: ...
    def update_designer(self, designer_id: UUID, dto: DesignerCreateDto) -> DesignerDto: ...
    def delete_designer(self, designer_id: UUID) -> None: ...


class BrandFacade(BrandUseCase):
    def __init__(self, information: BrandInformationService,
                 collaboration: CollaborationService): ...
    def create_brand(self, dto: BrandCreateDto) -> BrandDto: ...
    def get_brand(self, brand_id: UUID) -> BrandDetailsDto: ...   
    def list_brands(self, page: int, size: int) -> list[BrandDto]: ...
    def update_brand(self, brand_id: UUID, dto: BrandCreateDto) -> BrandDto: ...
    def delete_brand(self, brand_id: UUID) -> None: ...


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
    def __init__(self, search: FullTextSearchService, cache: SearchCacheService): ...
    def search(self, request: SearchRequestDto) -> SearchResultDto: ...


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
