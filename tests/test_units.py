"""Модульні тести без БД: нормалізація пошукових запитів, reduce, мапери."""
import random
from uuid import uuid4

from fashion.adapters.workers.fake_data import critic_review, make_brand_name, person_name
from fashion.application.dto import CollectionDto, SearchRequestDto, ShardMapResultDto
from fashion.application.mappers import CollectionMapper
from fashion.application.services.analytics import ShardMapReduceService
from fashion.application.services.search import SearchCacheService, normalize_query, quoted_phrases, stem_word


def test_normalize_word_order_and_case():
    assert normalize_query("Народна Вишивка") == normalize_query("вишивка народна")


def test_normalize_case_forms():
    forms = ["вишивка", "вишивки", "вишивкою", "вишивку"]
    assert {stem_word(f) for f in forms} == {"вишивк"}
    assert normalize_query("народна вишивка") == normalize_query("вишивки народної")


def test_normalize_punctuation_duplicates_and_latin():
    assert normalize_query("  морське, узбережжя!!  морське ") == normalize_query("узбережжя морське")
    assert normalize_query("Central Saint Martins") == "central martins saint"
    assert normalize_query("пам'ять") == normalize_query("пам’ять")


def test_different_queries_have_different_keys():
    assert normalize_query("шовк") != normalize_query("льон")
    a = SearchCacheService.key(SearchRequestDto("шовк", ["collection"]))
    b = SearchCacheService.key(SearchRequestDto("шовк", ["designer"]))
    c = SearchCacheService.key(SearchRequestDto("шовк", ["collection"], page=1))
    assert len({a, b, c}) == 3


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


def test_quoted_phrases():
    assert quoted_phrases('вовна "тримає  увесь показ"') == ["тримає увесь показ"]
    assert quoted_phrases("«Тихий сад» і “нічний ритм”") == ["Тихий сад", "нічний ритм"]
    assert quoted_phrases("без лапок") == [] and quoted_phrases('""') == []


def test_phrase_order_changes_cache_key():
    # без лапок порядок слів не важливий, у фразі — важливий
    plain = [SearchCacheService.key(SearchRequestDto(query=q)) for q in ("увесь показ", "показ увесь")]
    quoted = [SearchCacheService.key(SearchRequestDto(query=q)) for q in ('"увесь показ"', '"показ увесь"')]
    assert plain[0] == plain[1]
    assert quoted[0] != quoted[1]


def test_critic_review_is_deterministic_and_varied():
    one = critic_review(random.Random(7), "Тихий сад", "SS", 2024)
    assert one == critic_review(random.Random(7), "Тихий сад", "SS", 2024)
    assert one.startswith("«Тихий сад» — ") and "сезону «весна-літо» 2024 року" in one
    r = random.Random(1)
    assert len({critic_review(r, "Тихий сад", "FW", 2020) for _ in range(2000)}) > 1990
