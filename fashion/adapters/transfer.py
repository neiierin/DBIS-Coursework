"""Онлайн-перенесення бази MongoDB на інший сервер або в іншу базу (розділ 13 звіту).

    python -m fashion.main transfer --target-uri mongodb://mongo-target:27017 [--target-db fashion]

Кроки (система-джерело весь час працює, генератор може писати):
  1. Відкриваємо потік змін (change stream) бази-джерела і запам'ятовуємо точку початку.
     Усе, що зміниться після цієї точки, потрапить у потік.
  2. Схема на цільовому сервері — тими самими міграціями (колекції, $jsonSchema, індекси).
  3. Копіювання наявних документів: чотири колекції паралельно, пакетами за зростанням _id.
     Пакет вставляється insert_many; документи, що вже є на цілі (повторний запуск після
     перерваного перенесення), перезаписуються ReplaceOne — повтор не створює дублікатів
     і не лишає застарілих версій.
  4. Застосування накопичених змін з потоку (insert/update/replace -> повний документ,
     delete -> видалення) пакетами до 1000 у порядку потоку, і далі «наздоганяння»,
     доки потік не замовкне на --idle секунд.
     Документ, скопійований на кроці 3 і змінений пізніше, буде перезаписаний свіжою версією.
  5. Перевірка: точна кількість документів у кожній колекції і порівняння вибірки документів.
Після перевірки застосунок перемикають на нову адресу (MONGO_URI) — це і є момент cutover.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from pymongo import DeleteOne, MongoClient, ReplaceOne
from pymongo.errors import BulkWriteError

from fashion.adapters.migrations import MigrationContext, MigrationRunner

log = logging.getLogger("fashion.transfer")

ENTITY_COLLECTIONS = ("designers", "brands", "collections", "garments")


@dataclass
class TransferReport:
    copied: dict[str, int] = field(default_factory=dict)
    copy_seconds: float = 0.0
    replaced_existing: int = 0
    changes_applied: int = 0
    catch_up_seconds: float = 0.0
    source_counts: dict[str, int] = field(default_factory=dict)
    target_counts: dict[str, int] = field(default_factory=dict)
    sample_checked: int = 0
    sample_mismatches: int = 0

    @property
    def ok(self) -> bool:
        return self.source_counts == self.target_counts and self.sample_mismatches == 0


def _operation(change: dict):
    """Зміна з потоку -> операція bulk_write (None — змін для цілі немає)."""
    key = change["documentKey"]["_id"]
    if change["operationType"] == "delete":
        return DeleteOne({"_id": key})
    if change.get("fullDocument") is not None:
        return ReplaceOne({"_id": key}, change["fullDocument"], upsert=True)
    return None   # документ уже видалено — видалення прийде окремою зміною


def _apply(target_db, changes: list[dict]) -> None:
    """Пакет змін у порядку потоку: ordered=True зберігає послідовність змін одного документа."""
    by_collection: dict[str, list] = {}
    for change in changes:
        operation = _operation(change)
        if operation is not None and change["ns"]["coll"] in ENTITY_COLLECTIONS:
            by_collection.setdefault(change["ns"]["coll"], []).append(operation)
    for name, operations in by_collection.items():
        target_db[name].bulk_write(operations, ordered=True)


def _copy_collection(src, dst, name: str, batch_size: int) -> tuple[int, int]:
    """Копіює колекцію за зростанням _id. Повертає (скопійовано, перезаписано наявних)."""
    copied, replaced, last = 0, 0, None
    while True:
        query = {"_id": {"$gt": last}} if last is not None else {}
        documents = list(src[name].find(query).sort("_id", 1).limit(batch_size))
        if not documents:
            return copied, replaced
        try:
            dst[name].insert_many(documents, ordered=False)
        except BulkWriteError as error:
            duplicates = [e["index"] for e in error.details["writeErrors"] if e["code"] == 11000]
            if len(duplicates) != len(error.details["writeErrors"]):
                raise
            # Документ уже скопійовано попереднім (перерваним) запуском — замінюємо свіжою версією
            dst[name].bulk_write([ReplaceOne({"_id": documents[i]["_id"]}, documents[i], upsert=True)
                                  for i in duplicates], ordered=False)
            replaced += len(duplicates)
        copied += len(documents)
        last = documents[-1]["_id"]
        if copied % 100_000 < batch_size:
            log.info("%s: скопійовано %d", name, copied)


def transfer(source: MongoClient, source_db: str, target: MongoClient, target_db: str,
             batch_size: int = 5000, idle_seconds: float = 5.0, max_follow_seconds: float = 600,
             sample_size: int = 300) -> TransferReport:
    report = TransferReport()
    src = source[source_db]
    dst = target[target_db]

    # 1. Потік змін відкривається ДО копіювання: жодна зміна не пройде повз
    stream = src.watch(full_document="updateLookup", max_await_time_ms=500,
                       pipeline=[{"$match": {"ns.coll": {"$in": list(ENTITY_COLLECTIONS)}}}])
    log.info("Потік змін відкрито, точка відновлення: %s", stream.resume_token)

    # 2. Схема на цільовому сервері
    applied = MigrationRunner(MigrationContext(target, target_db)).migrate()
    log.info("Схема на цілі: застосовано міграції %s", applied or "— (уже актуальна)")

    # 3. Початкове копіювання: колекції паралельно, keyset-пагінація за _id
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(ENTITY_COLLECTIONS)) as pool:
        results = dict(zip(ENTITY_COLLECTIONS, pool.map(
            lambda name: _copy_collection(src, dst, name, batch_size), ENTITY_COLLECTIONS)))
    for name, (copied, replaced) in results.items():
        report.copied[name] = copied
        report.replaced_existing += replaced
        log.info("Скопійовано %s: %d (з них уже були на цілі: %d)", name, copied, replaced)
    report.copy_seconds = round(time.perf_counter() - started, 1)

    # 4. Наздоганяння змін, що сталися під час копіювання і після нього
    started = time.perf_counter()
    quiet_since = time.monotonic()
    while time.monotonic() - quiet_since < idle_seconds and time.perf_counter() - started < max_follow_seconds:
        changes = []
        while len(changes) < 1000 and (change := stream.try_next()) is not None:
            changes.append(change)
        if not changes:
            continue
        _apply(dst, changes)
        before = report.changes_applied
        report.changes_applied += len(changes)
        quiet_since = time.monotonic()
        if report.changes_applied // 50_000 != before // 50_000:
            log.info("Застосовано змін: %d", report.changes_applied)
    stream.close()
    report.catch_up_seconds = round(time.perf_counter() - started, 1)
    log.info("Змін із потоку застосовано: %d за %.1f с", report.changes_applied, report.catch_up_seconds)

    # 5. Перевірка
    for name in ENTITY_COLLECTIONS:
        report.source_counts[name] = src[name].count_documents({})
        report.target_counts[name] = dst[name].count_documents({})
    for name in ENTITY_COLLECTIONS:
        for document in src[name].aggregate([{"$sample": {"size": sample_size // len(ENTITY_COLLECTIONS)}}]):
            report.sample_checked += 1
            copy = dst[name].find_one({"_id": document["_id"]})
            if copy != document:
                report.sample_mismatches += 1
    log.info("Кількість документів: джерело %s, ціль %s; вибірка %d, розбіжностей %d — %s",
             report.source_counts, report.target_counts, report.sample_checked, report.sample_mismatches,
             "ПЕРЕНЕСЕННЯ УСПІШНЕ" if report.ok else "Є РОЗБІЖНОСТІ (запис іще триває?)")
    return report
