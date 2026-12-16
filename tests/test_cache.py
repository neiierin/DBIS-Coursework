"""Тест на кеш пошуку: нормалізований ключ (порядок слів, регістр, відмінки, розділові знаки)
і повторний запит, що береться з Redis, а не з Elasticsearch."""
import pytest

from fashion.application.dto import SearchRequestDto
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


def test_cache_normalized_key_hits(app, search, batch_factory, marker):
    if app.settings.redis_url is None:
        pytest.skip("Redis не підключено")
    batch = batch_factory(garments=0, text=marker)
    app.generation_facade.save_batch(batch)
    app.search_index.refresh()

    first = search.search(SearchRequestDto(query=f"колекція {marker}"))
    # Інший порядок слів, регістр і відмінок — той самий ключ кешу
    second = search.search(SearchRequestDto(query=f"{marker.upper()}  Колекції!"))
    assert not first.cached and second.cached
    assert first.cache_key == second.cache_key
    assert second.total == first.total and second.total > 0
