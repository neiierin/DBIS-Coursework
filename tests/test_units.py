"""Модульні тести без БД: reduce, мапери, генератор правдоподібних даних."""
import random
from uuid import uuid4

from fashion.adapters.workers.fake_data import critic_review, make_brand_name, person_name
from fashion.application.dto import GRAPH_UNAVAILABLE, CollectionDto, ShardMapResultDto
from fashion.application.errors import DependencyUnavailableError
from fashion.application.facades import DesignerFacade, RecommendationFacade
from fashion.application.mappers import CollectionMapper
from fashion.application.services.analytics import ShardMapReduceService
from fashion.application.services.relations import BrandRecommendationService, CollaborationService
from fashion.domain.models import Brand, Designer


def test_reduce_merges_partial_results():
    partials = [
        ShardMapResultDto("s1", "h1", {"льон": {"сукня": 3, "сорочка": 1}}, 4, 1.0),
        ShardMapResultDto("s2", "h2", {"льон": {"сукня": 2}, "шовк": {"топ": 5}}, 7, 1.0),
    ]
    rows = ShardMapReduceService._reduce(partials)
    assert [(r.material, r.total) for r in rows] == [("льон", 6), ("шовк", 5)]
    assert rows[0].by_shard == {"s1": 4, "s2": 2}
    assert (rows[0].top_type, rows[0].top_type_count) == ("сукня", 5)


def test_mapper_roundtrip_keeps_ids():
    dto = CollectionDto(uuid4(), "Назва", "FW", 2024, "к", "п", "https://x", uuid4(), [uuid4()])
    entity = CollectionMapper.from_dto(dto)
    assert CollectionMapper.to_dto(entity) == dto


def test_generated_names_are_varied():
    r = random.Random(1)
    people = [person_name(r) for _ in range(5000)]
    assert len({name for name, _ in people}) > 4900
    for name, female in people:
        assert name.split()[1].endswith("вна" if female else "вич")
    assert len({make_brand_name(r) for _ in range(5000)}) > 2500


def test_critic_review_is_deterministic_and_varied():
    one = critic_review(random.Random(7), "Тихий сад", "SS", 2024)
    assert one == critic_review(random.Random(7), "Тихий сад", "SS", 2024)
    assert one.startswith("«Тихий сад» — ") and "сезону «весна-літо» 2024 року" in one
    r = random.Random(1)
    assert len({critic_review(r, "Тихий сад", "FW", 2020) for _ in range(2000)}) > 1990


class _FakeShards:
    """Шард s2 «вимкнено» повністю (усі 3 члени): map повертає його як недоступний."""
    def __init__(self):
        self.router_called = False

    def map_garment_materials(self):
        return [ShardMapResultDto("s1", "h1", {"льон": {"сукня": 3}}, 3, 1.0),
                ShardMapResultDto("s2", "h2", {}, 0, 1.0, available=False, error="no servers")]

    def aggregate_garment_materials_via_router(self):
        self.router_called = True
        raise AssertionError("mongos не дістане недоступний шард — перевірку треба пропустити")


def test_map_reduce_with_unavailable_shard_returns_partial_result():
    shards = _FakeShards()
    result = ShardMapReduceService(shards).garment_material_statistics()
    assert result.unavailable_shards == ["s2"]
    assert [(r.material, r.total) for r in result.rows] == [("льон", 3)]
    assert result.router_check_ok is None and not shards.router_called
    assert [s.available for s in result.shards] == [True, False]


class _DownGraph:
    def find_collaborations(self, designer_id):
        raise DependencyUnavailableError("Neo4j: вимкнено")

    def find_similar_brands(self, brand_id, limit):
        raise DependencyUnavailableError("Neo4j: вимкнено")


class _Repo:
    def __init__(self, items=()):
        self._items = {i.id: i for i in items}

    def get_by_id(self, item_id):
        return self._items.get(item_id)

    def get_by_ids(self, ids):
        return [self._items[i] for i in ids if i in self._items]

    def find_by_designer_id(self, designer_id):
        return []

    def find_by_collection_id(self, collection_id):
        return []


def test_neo4j_down_marks_sections_unavailable_instead_of_error():
    designer = Designer(id=uuid4(), name="Ім'я Прізвище", biography="біографія", style="мінімалізм")
    brand = Brand(id=uuid4(), name="Бренд", head_designer_id=designer.id, style_category="мінімалізм")
    collaboration = CollaborationService(_Repo([designer]), _Repo(), _DownGraph())
    assert collaboration.get_collaborations(designer.id) is None          # «недоступно», а не «немає»

    designers = DesignerFacade(_InfoStub(designer), collaboration)
    card = designers.get_designer(designer.id)
    assert card.designer.name == designer.name and card.collaborations == []
    assert card.unavailable == ["collaborations"] and card.unavailable_message == GRAPH_UNAVAILABLE

    recommendation = BrandRecommendationService(_DownGraph(), _Repo([brand]), _Repo())
    result = RecommendationFacade(recommendation, _InfoStub(brand), None, None).recommend_for_brand(brand.id)
    assert result.similar_brands == [] and result.unavailable == ["similar_brands"]


class _InfoStub:
    def __init__(self, entity):
        self._entity = entity

    def get_by_id(self, _):
        return self._entity
