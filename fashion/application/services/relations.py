"""Зв'язки з графа Neo4j: колаборації дизайнерів і схожі бренди."""
import logging
from uuid import UUID

from fashion.application.dto import CollaborationDto, CollectionDto, DesignerDto, GarmentDto, SimilarBrandDto
from fashion.application.errors import DependencyUnavailableError
from fashion.application.mappers import BrandMapper, CollectionMapper, DesignerMapper, GarmentMapper
from fashion.application.ports_out import (
    BrandRepository, CollectionRepository, DesignerRepository, GarmentRepository,
    RecommendationGraphRepository, RelationGraphRepository,
)
from fashion.application.services.common import require


log = logging.getLogger("fashion.services")


class CollaborationService:
    """Головний дизайнер бренду (MongoDB), його колекції (MongoDB) і колаборації (граф Neo4j)."""
    def __init__(self, designer_repository: DesignerRepository,
                 collection_repository: CollectionRepository,
                 relation_repository: RelationGraphRepository | None = None):
        self._designers = designer_repository
        self._collections = collection_repository
        self._relations = relation_repository

    def get_head_designer(self, head_designer_id: UUID) -> DesignerDto:
        designer = require(self._designers.get_by_id(head_designer_id), "Designer", head_designer_id)
        return DesignerMapper.to_dto(designer)

    def get_collections(self, designer_id: UUID) -> list[CollectionDto]:
        return [CollectionMapper.to_dto(c) for c in self._collections.find_by_designer_id(designer_id)]

    def get_collaborations(self, designer_id: UUID) -> list[CollaborationDto] | None:
        """None — Neo4j недоступний: картка відкривається з даними MongoDB, а замість
        колаборацій користувач бачить «інформація тимчасово недоступна» (не «немає колаборацій»)."""
        if self._relations is None:
            return []
        try:
            return self._relations.find_collaborations(designer_id)
        except DependencyUnavailableError as error:
            log.debug("Колаборації недоступні: %s", error)
            return None


class BrandRecommendationService:
    """Схожі бренди за стилістикою та спільними дизайнерами (Neo4j) і речі з тієї ж колекції (MongoDB)."""
    def __init__(self, graph_repository: RecommendationGraphRepository | None,
                 brand_repository: BrandRepository,
                 garment_repository: GarmentRepository):
        self._graph = graph_repository
        self._brands = brand_repository
        self._garments = garment_repository

    def similar_brands(self, brand_id: UUID, limit: int = 6) -> list[SimilarBrandDto] | None:
        """None — Neo4j недоступний (рекомендації повністю спираються на граф)."""
        if self._graph is None:
            return []
        try:
            links = self._graph.find_similar_brands(brand_id, limit)
        except DependencyUnavailableError as error:
            log.debug("Рекомендації брендів недоступні: %s", error)
            return None
        brands = {b.id: b for b in self._brands.get_by_ids([link.brand_id for link in links])}
        return [SimilarBrandDto(BrandMapper.to_dto(brands[link.brand_id]), link.shared_designers,
                                link.same_style)
                for link in links if link.brand_id in brands]

    def same_collection_garments(self, collection_id: UUID, exclude_id: UUID | None = None,
                                 limit: int = 12) -> list[GarmentDto]:
        garments = self._garments.find_by_collection_id(collection_id)
        return [GarmentMapper.to_dto(g) for g in garments if g.id != exclude_id][:limit]
