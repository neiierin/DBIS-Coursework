"""Тести гарантій запису (розділ 15 звіту): повторний запис з тим самим id, одночасний запис
з однаковим і різними id, оптимістичне блокування, каскадне видалення в транзакції,
перевірка посилань, валідація ORM, черга проєкцій (outbox) і ідемпотентність міграцій."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from fashion.application.dto import DesignerCreateDto, OutboxEntryDto
from fashion.application.errors import (
    ConcurrentModificationError, DuplicateIdError, IntegrityViolationError, ValidationFailedError,
)
from fashion.domain.models import Collection, Designer

THREADS = 8


@pytest.fixture()
def http(app):
    from fashion.adapters.web import Controllers, create_app
    return TestClient(create_app(Controllers(
        designers=app.designer_controller, brands=app.brand_controller,
        collections=app.collection_controller, search=app.search_controller,
        analytics=app.analytics_controller, recommendations=app.recommendation_controller,
        monitor=app.monitor_controller)))


@pytest.fixture()
def designer(app):
    created = app.designers.create(DesignerCreateDto("Тест Версія", "Біографія", "мінімалізм"))
    yield created
    app.designer_repository.delete(created.id)
    app.projector.remove("designer", created.id)


def _run_concurrently(task, count=THREADS):
    """Запускає task(i) у count потоках одночасно; повертає результати або винятки."""
    def safe(i):
        try:
            return task(i)
        except Exception as error:  # noqa: BLE001
            return error
    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(safe, range(count)))


# ---------- Повторний і одночасний запис з тим самим id ----------
def test_repeated_create_with_same_id_is_rejected(app):
    entity = Designer(uuid4(), "Дубль", "Біографія", "стиль")
    app.designer_repository.create(entity)
    try:
        with pytest.raises(DuplicateIdError):
            app.designer_repository.create(Designer(entity.id, "Інший", "Інша", "інший"))
        # Перший запис не перезаписано
        assert app.designer_repository.get_by_id(entity.id).name == "Дубль"
    finally:
        app.designer_repository.delete(entity.id)


def test_concurrent_create_with_same_id_exactly_one_wins(app):
    entity_id = uuid4()
    results = _run_concurrently(lambda i: app.designer_repository.create(
        Designer(entity_id, f"Потік {i}", "Біографія", "стиль")))
    try:
        errors = [r for r in results if isinstance(r, Exception)]
        assert len(errors) == THREADS - 1 and all(isinstance(e, DuplicateIdError) for e in errors)
        assert app.db.designers.count_documents({"_id": entity_id}) == 1
    finally:
        app.designer_repository.delete(entity_id)


def test_concurrent_create_with_different_ids_all_succeed(app):
    ids = [uuid4() for _ in range(THREADS)]
    results = _run_concurrently(lambda i: app.designer_repository.create(
        Designer(ids[i], f"Потік {i}", "Біографія", "стиль")))
    try:
        assert not [r for r in results if isinstance(r, Exception)]
        assert app.db.designers.count_documents({"_id": {"$in": ids}}) == THREADS
    finally:
        for entity_id in ids:
            app.designer_repository.delete(entity_id)


def test_generator_batch_retry_is_idempotent(app, batch_factory):
    batch = batch_factory(garments=10)
    app.generation_facade.save_batch(batch)
    app.generation_facade.save_batch(batch)   # відповідь «загубилась», генератор повторює
    assert app.db.garments.count_documents({"collection_id": batch.collections[0].id}) == 10
    assert app.db.designers.count_documents({"_id": {"$in": [d.id for d in batch.designers]}}) == 2


# ---------- Оптимістичне блокування ----------
def test_concurrent_updates_of_same_version_exactly_one_wins(app, designer):
    results = _run_concurrently(lambda i: app.designers.update(
        designer.id, DesignerCreateDto(f"Потік {i}", "Біографія", "стиль"), expected_version=1))
    winners = [r for r in results if not isinstance(r, Exception)]
    losers = [r for r in results if isinstance(r, Exception)]
    assert len(winners) == 1 and winners[0].version == 2
    assert all(isinstance(e, ConcurrentModificationError) and e.actual == 2 for e in losers)
    assert app.designer_repository.get_by_id(designer.id).name == winners[0].name


def test_if_match_via_http(http, designer):
    url = f"/api/designers/{designer.id}"
    etag = http.get(url).headers["etag"]
    assert etag == '"1"'
    body = {"name": "Нова назва", "biography": "Біографія", "style": "стиль"}

    first = http.put(url, json=body, headers={"If-Match": etag})
    assert first.status_code == 200 and first.headers["etag"] == '"2"'
    # Другий клієнт прочитав версію 1 і пише поверх — отримує 412 і поточну версію
    stale = http.put(url, json={**body, "name": "Застаріла"}, headers={"If-Match": etag})
    assert stale.status_code == 412 and stale.json()["current_version"] == 2
    assert http.get(url).json()["designer"]["name"] == "Нова назва"


# ---------- Транзакції: посилання і каскад ----------
def test_delete_referenced_designer_is_rejected(app, batch_factory):
    batch = batch_factory(garments=0)
    app.generation_facade.save_batch(batch)
    with pytest.raises(IntegrityViolationError):
        app.designers.delete(batch.designers[0].id)
    # Транзакцію відкочено: дизайнер на місці
    assert app.designer_repository.get_by_id(batch.designers[0].id) is not None


def test_collection_delete_cascades_garments_atomically(app, batch_factory):
    batch = batch_factory(garments=30)
    app.generation_facade.save_batch(batch)
    collection_id = batch.collections[0].id
    assert app.collections.delete(collection_id) == 30
    assert app.collection_repository.get_by_id(collection_id) is None
    assert app.db.garments.count_documents({"collection_id": collection_id}) == 0


def test_orm_validation_rejects_invalid_document(app):
    invalid = Collection(uuid4(), "Колекція", "Зима", 2026, "Концепція", "Реліз",
                         "ftp://not-http", uuid4(), [])
    with pytest.raises(ValidationFailedError):
        app.collection_repository.create(invalid)
    assert app.collection_repository.get_by_id(invalid.id) is None


# ---------- Черга проєкцій (transactional outbox) ----------
def test_outbox_entry_is_replayed_and_acknowledged(app, batch_factory):
    if not app.projector.enabled:
        pytest.skip("Elasticsearch/Neo4j не підключено")
    batch = batch_factory(garments=0)
    app.generation_facade.save_batch(batch)
    outbox = app.projector._outbox
    entry = OutboxEntryDto(id=uuid4(), designer_ids=[d.id for d in batch.designers], brand_ids=[],
                           collection_ids=[c.id for c in batch.collections], removed=[])
    outbox.add(entry, 0)    # як після збою: проєкцію не підтверджено, запис уже доступний
    while app.projector.replay() == 100:
        pass
    assert app.db.projection_outbox.count_documents({"_id": entry.id}) == 0


# ---------- Міграції ----------
def test_migrations_are_applied_once(app):
    assert app.migrations.pending() == []
    assert app.migrations.migrate() == []        # повторний запуск нічого не робить
    applied = app.migrations.applied()
    assert {"001_initial_schema", "002_document_version", "003_projection_outbox"} <= set(applied)
