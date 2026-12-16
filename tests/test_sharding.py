"""Тест на шардування: документ проходить через ключ шардування і лежить рівно на тому шарді,
куди mongos маршрутизує запит; дизайнери й бренди розкладені по всіх шардах."""
from uuid import UUID

import pytest

from fashion.adapters.storage.migrations import MONGO_SHARD_KEYS
from fashion.adapters.storage.mongo import mongo_client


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


def test_designers_and_brands_spread_over_shards(app, sharded, batch_factory):
    batch = batch_factory(garments=0, designers=30)
    app.generation_facade.save_batch(batch)
    for name, items in (("designers", batch.designers), ("brands", batch.brands)):
        item = items[0]
        [target] = _target_shards(app, name, {"_id": item.id})
        holders = [shard for shard, client in sharded.items()
                   if client[app.db.name][name].find_one({"_id": item.id})]
        assert holders == [target]
    used = {shard for shard, client in sharded.items()
            if client[app.db.name]["designers"].count_documents({"_id": {"$in": [d.id for d in batch.designers]}})}
    assert len(used) > 1


def test_every_shard_owns_part_of_reference_data(app, sharded):
    """Діапазони хешованого _id дизайнерів і брендів є на кожному шарді, а не лише на первинному."""
    for name in ("designers", "brands"):
        assert MONGO_SHARD_KEYS[name] == [("_id", "hashed")]
        uuid = app.client.config.collections.find_one({"_id": f"{app.db.name}.{name}"})["uuid"]
        owners = set(app.client.config.chunks.distinct("shard", {"uuid": uuid}))
        assert owners == set(sharded), (name, owners)
