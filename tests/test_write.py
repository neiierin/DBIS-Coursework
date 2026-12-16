"""Тест на запис у БД: об'єкт коректно серіалізується, записується без втрати даних,
проєкція в граф і копія стилю бренду. Розподіл по шардах — test_sharding.py."""
from uuid import uuid4

import pytest
from bson.binary import Binary, UuidRepresentation

from fashion.application.dto import BrandCreateDto, CollectionFilterDto


def test_document_is_serialized_correctly(app, batch_factory):
    batch = batch_factory(garments=1)
    app.generation_facade.save_batch(batch)

    collection = batch.collections[0]
    raw = app.db.get_collection("collections", codec_options=app.db.codec_options.with_options(
        uuid_representation=UuidRepresentation.UNSPECIFIED)).find_one(
        {"_id": Binary.from_uuid(collection.id)})
    # UUID зберігається як BSON binary subtype 4 (стандартне представлення), а не рядок
    assert isinstance(raw["_id"], Binary) and raw["_id"].subtype == 4
    assert raw["_id"].as_uuid() == collection.id
    assert [b.as_uuid() for b in raw["designer_ids"]] == collection.designer_ids
    assert raw["season"] == "SS" and raw["year"] == 2026 and isinstance(raw["year"], int)

    # Зворотне читання через репозиторій дає той самий об'єкт
    restored = app.collection_repository.get_by_id(collection.id)
    assert restored.id == collection.id
    assert restored.title == collection.title
    assert restored.designer_ids == collection.designer_ids


def test_no_data_loss_and_idempotent_retry(app, batch_factory):
    batch = batch_factory(garments=200)
    app.generation_facade.save_batch(batch)
    # Генератор повторює пакет після збою: повтор не дублює і не губить документи
    app.generation_facade.save_batch(batch)

    collection_id = batch.collections[0].id
    stored = app.garment_repository.find_by_collection_id(collection_id)
    assert len(stored) == 200
    assert {g.id for g in stored} == {g.id for g in batch.garments}
    by_id = {g.id: g for g in batch.garments}
    assert all(g.name == by_id[g.id].name and g.material == by_id[g.id].material for g in stored)


def test_graph_projection_written(app, batch_factory):
    if app.graph is None:
        pytest.skip("Neo4j не підключено")
    batch = batch_factory(garments=0, designers=2)
    app.generation_facade.save_batch(batch)
    first, second = batch.designers
    collaborations = app.graph.find_collaborations(first.id)
    assert [c.partner_id for c in collaborations] == [second.id]
    assert collaborations[0].collection_id == batch.collections[0].id


def test_style_filter_uses_brand_style_copy(app, batch_factory):
    """Стиль бренду копіюється в колекцію; зміна стилю бренду оновлює копію в його колекціях."""
    batch = batch_factory(garments=0)
    app.generation_facade.save_batch(batch)
    brand, collection = batch.brands[0], batch.collections[0]
    assert app.collection_repository.get_by_id(collection.id).brand_style == "мінімалізм"

    style = f"тест-стиль {uuid4().hex[:8]}"
    app.brands.update(brand.id, BrandCreateDto(brand.name, brand.head_designer_id, style))
    found = app.collections.filter(CollectionFilterDto(style=style, season="SS", year=2026))
    assert [c.id for c in found] == [collection.id]
    assert app.collections.filter(CollectionFilterDto(style=style, season="FW")) == []
