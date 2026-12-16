"""Швидкість запису в MongoDB: один шард проти кількох.

Три сценарії, однакові документи (як у колекції garments):
  1. напряму в набір реплік одного шарду, в обхід mongos — «наче інших шардів немає»;
  2. через mongos у незашардовану колекцію — усі дані лягають на один (первинний) шард;
  3. через mongos у колекцію, зашардовану за {collection_id: "hashed"} на всі шарди.
Кожен сценарій — у двох режимах: пакетний insert_many і поодинокий insert_one.
Результат — у лог і в $LOG_DIR/benchmark.json.
"""
import json
import logging
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from pymongo import MongoClient
from pymongo.collection import Collection

from fashion.adapters.storage.mongo import is_sharded_cluster


log = logging.getLogger("fashion.benchmark")

BENCH_DB = "fashion_bench"
DIRECT_DB = "fashion_bench_direct"
SHARD_KEY = {"collection_id": "hashed"}
BATCH_SIZE, BATCH_WORKERS = 1000, 8
_TYPES = ["сукня", "пальто", "жакет", "штани", "спідниця", "сорочка", "светр", "тренч"]
_MATERIALS = ["бавовна", "льон", "вовна", "шовк", "кашемір", "денім", "шкіра", "віскоза"]


def _make_documents(count: int, seed: int) -> list[dict]:
    rnd = random.Random(seed)
    collection_ids = [uuid4() for _ in range(500)]
    return [{"_id": uuid4(), "collection_id": rnd.choice(collection_ids), "type": rnd.choice(_TYPES),
             "name": f"Модель {i}", "material": rnd.choice(_MATERIALS)} for i in range(count)]


def _insert_batches(collection: Collection, documents: list[dict]) -> None:
    batches = [documents[i:i + BATCH_SIZE] for i in range(0, len(documents), BATCH_SIZE)]
    with ThreadPoolExecutor(BATCH_WORKERS) as pool:
        list(pool.map(lambda batch: collection.insert_many(batch, ordered=False), batches))


def _insert_single(workers: int):
    def insert(collection: Collection, documents: list[dict]) -> None:
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(collection.insert_one, documents))
    return insert


def _prepare(router: MongoClient, collection: Collection, shard_key: dict | None) -> None:
    collection.drop()
    if shard_key:  # шардуємо порожню колекцію: діапазони хешів одразу розкладаються по шардах
        router.admin.command("shardCollection", collection.full_name, key=shard_key)


def _distribution(collection: Collection) -> dict[str, int]:
    stats = collection.aggregate([{"$collStats": {"count": {}}}])
    return {row.get("shard", "без mongos"): row["count"] for row in stats}


def run_benchmark(mongo_uri: str, log_dir: Path, documents: int, repeats: int) -> list[dict]:
    router = MongoClient(mongo_uri, uuidRepresentation="standard")
    if not is_sharded_cluster(router):
        log.error("Бенчмарк потребує шардованого кластера: MONGO_URI має вказувати на mongos")
        return []
    shards = router.admin.command("listShards")["shards"]
    replica_set, hosts = shards[0]["host"].split("/", 1)
    direct = MongoClient(f"mongodb://{hosts}/?replicaSet={replica_set}", uuidRepresentation="standard")

    scenarios = [
        (f"1 шард напряму ({shards[0]['_id']}, без mongos)", direct, direct[DIRECT_DB]["garments"], None),
        ("1 шард через mongos (колекція не шардована)", router, router[BENCH_DB]["garments_single"], None),
        (f"{len(shards)} шарди через mongos (collection_id: hashed)", router,
         router[BENCH_DB]["garments_sharded"], SHARD_KEY),
    ]
    modes = [
        (f"insert_many по {BATCH_SIZE}, {BATCH_WORKERS} потоків", documents, _insert_batches),
        ("insert_one, 8 потоків", max(documents // 10, 100), _insert_single(8)),
        ("insert_one, 32 потоки", max(documents // 10, 100), _insert_single(32)),
    ]
    log.info("Шардів у кластері: %d (%s); повторів: %d", len(shards),
             ", ".join(s["_id"] for s in shards), repeats)

    results = []
    for mode, count, insert in modes:
        docs = _make_documents(count, seed=count)
        for scenario, client, collection, shard_key in scenarios:
            timings = []
            for _ in range(repeats):
                _prepare(router, collection, shard_key)
                started = time.perf_counter()
                insert(collection, docs)
                timings.append(time.perf_counter() - started)
            median = statistics.median(timings)
            result = {"mode": mode, "scenario": scenario, "documents": count,
                      "runs_s": [round(t, 3) for t in timings], "median_s": round(median, 3),
                      "docs_per_s": round(count / median), "distribution": _distribution(collection)}
            results.append(result)
            log.info("%-42s | %-48s | %6d док. | медіана %.3f с | %7d док./с | %s",
                     mode, scenario, count, median, result["docs_per_s"], result["distribution"])

    for _, _, collection, _ in scenarios:
        collection.drop()
    (log_dir / "benchmark.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
    direct.close()
    router.close()
    return results
