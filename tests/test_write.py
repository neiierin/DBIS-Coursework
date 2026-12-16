"""Тест на запис у БД: об'єкт коректно серіалізується, проходить через ключ шардування
і записується у відповідний шард без втрати даних."""
from uuid import UUID, uuid4

import pytest
from bson.binary import Binary, UuidRepresentation

from fashion.adapters.storage.migrations import MONGO_SHARD_KEYS
from fashion.adapters.storage.mongo import mongo_client
from fashion.application.dto import BrandCreateDto, CollectionFilterDto


def _shard_clients(app) -> dict:
    shards = {}
    for shard in app.client.admin.command("listShards")["shards"]:
        replica_set, hosts = shard["host"].split("/", 1)
        shards[shard["_id"]] = mongo_client(f"mongodb://{hosts}/?replicaSet={replica_set}",
                                            serverSelectionTimeoutMS=10_000)
    return shards


def _target_shards(app, collection: str, query: dict) -> list[str]:
    """Які шарди mongos опитає для запиту — за планом виконання (explain)."""
    plan = app.db.command("explain", {"find": collection, "filter": query}, verbosity="queryPlanner",
                          codec_options=app.db.codec_options)  # UUID у фільтрі -> binary subtype 4
    return [s["shardName"] for s in plan["queryPlanner"]["winningPlan"]["shards"]]


@pytest.fixture()
def sharded(app):
    if not app.sharded:
        pytest.skip("MongoDB не шардована (окремий mongod)")
    clients = _shard_clients(app)
    yield clients
    for client in clients.values():
        client.close()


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


def test_garments_go_to_one_shard_by_shard_key(app, sharded, batch_factory):
    assert MONGO_SHARD_KEYS["garments"] == [("collection_id", "hashed")]
    batch = batch_factory(garments=25)
    app.generation_facade.save_batch(batch)
    collection_id: UUID = batch.collections[0].id

    targets = _target_shards(app, "garments", {"collection_id": collection_id})
    assert len(targets) == 1, f"запит за ключем шардування має йти на один шард, а не {targets}"
    target = targets[0]

    # Фізично документи лежать лише на цьому шарді
    per_shard = {name: client[app.db.name]["garments"].count_documents({"collection_id": collection_id})
                 for name, client in sharded.items()}
    assert per_shard[target] == 25
    assert sum(per_shard.values()) == 25, per_shard


def test_collection_routed_by_hashed_id(app, sharded, batch_factory):
    batch = batch_factory(garments=0)
    app.generation_facade.save_batch(batch)
    collection_id = batch.collections[0].id

    [target] = _target_shards(app, "collections", {"_id": collection_id})
    holders = [name for name, client in sharded.items()
               if client[app.db.name]["collections"].find_one({"_id": collection_id})]
    assert holders == [target]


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
