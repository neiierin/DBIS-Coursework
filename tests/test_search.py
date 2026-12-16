"""Тест на пошук: позитивний (документ з унікальним маркером знаходиться) і негативний
(неіснуючий маркер -> порожній результат, а не помилка 500 чи випадкові дані)."""
import pytest
from fastapi.testclient import TestClient

from fashion.application.dto import SearchRequestDto


@pytest.fixture()
def search(app):
    if app.search_facade is None:
        pytest.skip("Elasticsearch не підключено")
    return app.search_facade


@pytest.fixture()
def http(app):
    from fashion.adapters.web.routes import Controllers, create_app
    web = create_app(Controllers(
        designers=app.designer_controller, brands=app.brand_controller,
        collections=app.collection_controller, search=app.search_controller,
        analytics=app.analytics_controller, recommendations=app.recommendation_controller,
        monitor=app.monitor_controller))
    return TestClient(web)


def test_positive_marker_is_found(app, search, batch_factory, marker):
    batch = batch_factory(garments=0, text=marker)
    app.generation_facade.save_batch(batch)
    app.search_index.refresh()

    result = search.search(SearchRequestDto(query=marker))
    found = {(h.entity_type, h.entity_id) for h in result.hits}
    assert ("collection", batch.collections[0].id) in found
    assert {("designer", d.id) for d in batch.designers} <= found
    assert all(marker in h.highlight for h in result.hits)   # підсвічування знайденого слова


def test_positive_marker_via_http(app, search, http, batch_factory, marker):
    batch = batch_factory(garments=0, text=marker)
    app.generation_facade.save_batch(batch)
    app.search_index.refresh()

    response = http.get("/api/search", params={"q": marker, "type": "collection"})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["hits"][0]["entity_id"] == str(batch.collections[0].id)


def test_negative_unknown_marker_returns_empty(search, marker):
    result = search.search(SearchRequestDto(query=marker))
    assert result.total == 0
    assert result.hits == []


def test_negative_via_http_is_not_500(http, search, marker):
    response = http.get("/api/search", params={"q": marker})
    assert response.status_code == 200
    assert response.json()["total"] == 0 and response.json()["hits"] == []

    empty = http.get("/api/search", params={"q": "   "})
    assert empty.status_code == 200 and empty.json()["total"] == 0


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


def test_whole_sentence_is_found(app, search, batch_factory, marker):
    """Ціле речення з коментаря критика: у лапках — лише дослівний збіг, без лапок — він першим."""
    batch = batch_factory(garments=0, text=marker)
    sentence = f"Палітра {marker} тримає увесь показ"
    batch.collections[0].critic_review = f"«Тест». {sentence}. Оцінка: 9 з 10."
    other = batch_factory(garments=0, text="")   # ті самі слова, інший порядок
    other.collections[0].critic_review = f"Увесь показ тримає {marker} палітра."
    app.generation_facade.save_batch(batch)
    app.generation_facade.save_batch(other)
    app.search_index.refresh()

    exact = search.search(SearchRequestDto(query=f'"{sentence}"', entity_types=["collection"]))
    assert [h.entity_id for h in exact.hits] == [batch.collections[0].id]
    assert f"<mark>{sentence}</mark>" in exact.hits[0].highlight   # речення підсвічене цілим

    loose = search.search(SearchRequestDto(query=sentence, entity_types=["collection"]))
    assert loose.hits[0].entity_id == batch.collections[0].id
    assert other.collections[0].id in {h.entity_id for h in loose.hits}
