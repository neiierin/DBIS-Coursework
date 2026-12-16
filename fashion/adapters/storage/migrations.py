"""Версіоновані міграції схеми.

Кожна міграція — функція з унікальним id ("001_initial_schema"). Застосовані міграції
записуються в колекцію schema_migrations тієї ж бази: id, опис, час, тривалість, результат.
Запуск — `python -m fashion.main migrate` або автоматично під час старту застосунку
(build_application): застосовуються лише ті, яких ще немає в журналі.

Правила:
  * міграції лише «вперед» і сумісні з попередньою версією коду (expand -> migrate -> contract):
    спершу додаємо поле/індекс, потім заповнюємо дані, і лише в наступному релізі прибираємо
    старе. Тому під час розгортання старий і новий код можуть працювати одночасно;
  * кожна міграція ідемпотентна: повторний запуск після збою посередині безпечний;
  * одночасно мігрує лише один процес: блокування з орендою в schema_migrations
    (документ _id="lock"); якщо процес-власник упав, оренда спливає і блокування бере інший.
"""
import logging
import os
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from bson import Int64, MinKey
from pymongo import ASCENDING, DESCENDING, HASHED, IndexModel, MongoClient
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure

from fashion.domain.models import SEASONS

log = logging.getLogger("fashion.migrations")


#Схема документів ($jsonSchema), індекси і ключі шардування
_UUID = {"bsonType": "binData"}
_TEXT = {"bsonType": "string"}
_NAME = {"bsonType": "string", "minLength": 1}
_VERSION = {"bsonType": ["int", "long"], "minimum": 1}

MONGO_SCHEMAS: dict[str, dict] = {
    "designers": {
        "bsonType": "object",
        "required": ["_id", "name", "biography", "style"],
        "properties": {"_id": _UUID, "name": _NAME, "biography": _TEXT, "style": _NAME},
    },
    "brands": {
        "bsonType": "object",
        "required": ["_id", "name", "head_designer_id", "style_category"],
        "properties": {"_id": _UUID, "name": _NAME, "head_designer_id": _UUID,
                       "style_category": _NAME},
    },
    "collections": {
        "bsonType": "object",
        "required": ["_id", "title", "season", "year", "concept_description", "press_release",
                     "video_url", "brand_id", "designer_ids"],
        "properties": {
            "_id": _UUID,
            "title": _NAME,
            "season": {"enum": list(SEASONS)},
            "year": {"bsonType": ["int", "long"], "minimum": 1900, "maximum": 2100},
            "concept_description": _TEXT,
            "press_release": _TEXT,
            "video_url": {"bsonType": "string", "pattern": "^https?://"},
            "brand_id": _UUID,
            "designer_ids": {"bsonType": "array", "items": _UUID},
            "critic_review": _TEXT,
            "brand_style": _TEXT,
        },
    },
    "garments": {
        "bsonType": "object",
        "required": ["_id", "collection_id", "type", "name", "material"],
        "properties": {"_id": _UUID, "collection_id": _UUID, "type": _NAME, "name": _NAME,
                       "material": _NAME},
    },
}

_BRAND_STYLE_INDEXES = [
    IndexModel([("brand_style", ASCENDING), ("year", DESCENDING), ("_id", ASCENDING)], name="style_year_id"),
    IndexModel([("brand_style", ASCENDING), ("season", ASCENDING), ("year", DESCENDING), ("_id", ASCENDING)],
               name="style_season_year_id"),
]

MONGO_INDEXES: dict[str, list[IndexModel]] = {
    "designers": [IndexModel([("name", ASCENDING)], name="name")],
    "brands": [
        IndexModel([("style_category", ASCENDING), ("name", ASCENDING)], name="style_category_name"),
        IndexModel([("head_designer_id", ASCENDING)], name="head_designer_id"),
        IndexModel([("name", ASCENDING)], name="name"),
    ],
    "collections": [
        IndexModel([("season", ASCENDING), ("year", DESCENDING), ("title", ASCENDING)],
                   name="season_year_title"),
        IndexModel([("year", DESCENDING), ("title", ASCENDING)], name="year_title"),
        IndexModel([("brand_id", ASCENDING), ("year", DESCENDING), ("title", ASCENDING)],
                   name="brand_year_title"),
        IndexModel([("designer_ids", ASCENDING)], name="designer_ids"),
        *_BRAND_STYLE_INDEXES,
    ],
    "garments": [IndexModel([("collection_id", ASCENDING), ("name", ASCENDING)],
                            name="collection_name")],
}

# Ключі шардування
# collections — хешований _id: картка колекції (get_by_id) іде на один шард, дані рівномірні.
# garments    — хешований collection_id: усі моделі колекції на одному шарді,
#               тому find_by_collection_id не опитує всі шарди.
# designers, brands — хешований _id: картка й оновлення йдуть на один шард, а список
#               за стилем чи головним дизайнером опитує всі шарди (scatter-gather) — плата за
#               рівномірність: жоден шард не тримає всі бренди сам.
MONGO_SHARD_KEYS: dict[str, list[tuple[str, str]]] = {
    "collections": [("_id", HASHED)],
    "garments": [("collection_id", HASHED)],
    "designers": [("_id", HASHED)],
    "brands": [("_id", HASHED)],
}


def is_sharded_cluster(client: MongoClient) -> bool:
    return client.admin.command("hello").get("msg") == "isdbgrid"


def _set_validator(db, name: str, schema: dict) -> None:
    validator = {"$jsonSchema": schema}
    if name in db.list_collection_names():
        db.command("collMod", name, validator=validator)
    else:
        try:
            db.create_collection(name, validator=validator)
        except CollectionInvalid:  # паралельно створив інший процес
            db.command("collMod", name, validator=validator)


def init_mongo_schema(db) -> None:
    """Створює колекції з валідатором схеми та індекси; повторний виклик безпечний."""
    for name, schema in MONGO_SCHEMAS.items():
        _set_validator(db, name, schema)
        db[name].create_indexes(MONGO_INDEXES[name])


def init_mongo_sharding(client: MongoClient, db_name: str) -> bool:
    """Шардує колекції з MONGO_SHARD_KEYS, якщо підключення йде через mongos.

    Шардувати треба, поки колекції порожні: тоді MongoDB одразу розкладає діапазони
    хешованого ключа по всіх шардах і дані з першого запису пишуться рівномірно.
    """
    if not is_sharded_cluster(client):
        return False
    db = client[db_name]
    try:
        client.admin.command("enableSharding", db_name)
    except OperationFailure:
        pass  # уже ввімкнено
    for name, key in MONGO_SHARD_KEYS.items():
        namespace = f"{db_name}.{name}"
        if client.config.collections.find_one({"_id": namespace}):
            continue
        db[name].create_index(key, name="shard_key")
        try:
            client.admin.command("shardCollection", namespace, key=dict(key))
        except OperationFailure:
            if not client.config.collections.find_one({"_id": namespace}):
                raise  # паралельний процес не встиг — справжня помилка
    return True


def spread_hashed_chunks(client: MongoClient, namespace: str, field: str = "_id") -> list[str]:
    """Ділить простір хешів на рівні діапазони і віддає кожен своєму шарду.

    Непорожню колекцію shardCollection лишає одним діапазоном на первинному шарді,
    а балансувальник рушить дані лише після ~3 діапазонів різниці — для малих колекцій ніколи.
    """
    shards = [s["_id"] for s in client.config.shards.find().sort("_id", ASCENDING)]
    step = 2 ** 64 // len(shards)
    points = [Int64(-2 ** 63 + step * i) for i in range(1, len(shards))]
    for point in points:
        try:
            client.admin.command("split", namespace, middle={field: point})
        except OperationFailure:
            pass  # точка поділу вже є
    uuid = client.config.collections.find_one({"_id": namespace})["uuid"]
    for chunk in list(client.config.chunks.find({"uuid": uuid})):
        low = chunk["min"][field]
        # Шард діапазону — за тим, у яку третину простору хешів потрапляє його початок
        target = shards[sum(1 for p in points if not isinstance(low, MinKey) and low >= p)]
        if chunk["shard"] != target:
            client.admin.command("moveChunk", namespace, bounds=[chunk["min"], chunk["max"]],
                                 to=target, _secondaryThrottle=True, writeConcern={"w": "majority"})
    return shards


#Контекст і самі міграції
@dataclass
class MigrationContext:
    client: MongoClient
    db_name: str
    search_index: object | None = None      # ElasticsearchSearchRepository
    designers: object | None = None         # репозиторії — джерело даних для перенесення індексу
    collections: object | None = None

    @property
    def db(self):
        return self.client[self.db_name]


@dataclass
class Migration:
    id: str
    description: str
    apply: Callable[[MigrationContext], str]   # повертає короткий підсумок для журналу


def _m001_initial_schema(ctx: MigrationContext) -> str:
    init_mongo_schema(ctx.db)
    sharded = init_mongo_sharding(ctx.client, ctx.db_name)
    return f"4 колекції з $jsonSchema та індексами; шардування: {'так' if sharded else 'ні (не mongos)'}"


def _versioned(schema: dict) -> dict:
    return {**schema, "required": schema["required"] + ["version"],
            "properties": {**schema["properties"], "version": _VERSION}}


def _m002_document_version(ctx: MigrationContext) -> str:
    """Оптимістичне блокування: поле version у кожному документі (expand + backfill)."""
    updated = {}
    for name in MONGO_SCHEMAS:
        # Документам без версії — version: 1 (пачками на сервері; повтор безпечний: $exists)
        result = ctx.db[name].update_many({"version": {"$exists": False}}, {"$set": {"version": 1}})
        updated[name] = result.modified_count
    for name, schema in MONGO_SCHEMAS.items():
        _set_validator(ctx.db, name, _versioned(schema))
    return "version: 1 для " + ", ".join(f"{n} {c}" for n, c in updated.items())


def _m003_projection_outbox(ctx: MigrationContext) -> str:
    """Черга проєкцій (transactional outbox) і індекс для вибору найстаріших записів."""
    if "projection_outbox" not in ctx.db.list_collection_names():
        try:
            ctx.db.create_collection("projection_outbox")
        except CollectionInvalid:
            pass
    ctx.db["projection_outbox"].create_index([("claimed_until", ASCENDING), ("created_at", ASCENDING)],
                                             name="claimed_created")
    return "колекція projection_outbox, індекс claimed_created"


def _m004_search_index_versions(ctx: MigrationContext) -> str:
    """Elasticsearch: індекси старого формату -> <аліас>_v2 (репліки, зовнішні версії документів)."""
    index = ctx.search_index
    if index is None:
        return "Elasticsearch не налаштовано — пропущено"
    if not index.needs_migration():
        return "індекси вже версіоновані (аліаси)"

    def pages():
        designer_pages = ctx.designers.iterate_all(2000)
        collection_pages = ctx.collections.iterate_all(2000)
        for designers in designer_pages:
            yield designers, []
        for collections in collection_pages:
            yield [], collections
    counts = index.migrate_to_versioned(pages)
    return "перенесено в нові індекси: " + ", ".join(f"{n} {c}" for n, c in counts.items())


def _m005_list_order(ctx: MigrationContext) -> str:
    # created_at є лише в нових документах: старі (null) ідуть після них, між собою — за _id
    for name in ("designers", "brands"):
        ctx.db[name].create_indexes([
            IndexModel([("created_at", DESCENDING), ("_id", ASCENDING)], name="created_desc"),
            IndexModel([("name", ASCENDING)], name="name_uk", collation={"locale": "uk"}),
        ])
    return "designers, brands: індекси created_desc і name_uk (collation uk)"


def _m006_collection_order(ctx: MigrationContext) -> str:
    ctx.db.collections.create_indexes([
        IndexModel([("year", DESCENDING), ("_id", ASCENDING)], name="year_id"),
        IndexModel([("season", ASCENDING), ("year", DESCENDING), ("_id", ASCENDING)], name="season_year_id"),
    ])
    return "collections: індекси year_id і season_year_id"


def _m007_critic_review(ctx: MigrationContext) -> str:
    """Нове необов'язкове поле collections.critic_review (expand). Старі колекції заповнює
    команда critic-reviews: 1,7 млн документів не варто переписувати під час старту застосунку."""
    _set_validator(ctx.db, "collections", _versioned(MONGO_SCHEMAS["collections"]))
    return "collections: поле critic_review у $jsonSchema"


def _m008_brand_style(ctx: MigrationContext) -> str:
    """Копія стилю бренду в колекції + індекси для фільтра «стиль бренду». Раніше фільтр
    підставляв у $in десятки тисяч id брендів (≈1,4 с). Старі колекції заповнює команда brand-styles."""
    _set_validator(ctx.db, "collections", _versioned(MONGO_SCHEMAS["collections"]))
    ctx.db.collections.create_indexes(_BRAND_STYLE_INDEXES)
    return "collections: поле brand_style, індекси style_year_id і style_season_year_id"


def _m009_shard_reference_data(ctx: MigrationContext) -> str:
    """designers і brands більше не лежать цілком на первинному шарді: хешований _id
    і рівний поділ простору хешів між усіма шардами."""
    if not is_sharded_cluster(ctx.client):
        return "не mongos — пропущено"
    init_mongo_sharding(ctx.client, ctx.db_name)
    for name in ("designers", "brands"):
        shards = spread_hashed_chunks(ctx.client, f"{ctx.db_name}.{name}")
    return f"designers, brands: хешований _id, діапазони на {', '.join(shards)}"


def _m010_search_lemmas(ctx: MigrationContext) -> str:
    """Лематизація в Elasticsearch: аналізатор ukrainian змінює мапінг, тому індекси
    переносяться в <аліас>_v3 з перемиканням аліаса."""
    if ctx.search_index is None:
        return "Elasticsearch не налаштовано — пропущено"
    counts = ctx.search_index.upgrade_to_current()
    if not counts:
        return "індекси вже з лематизацією"
    return "перенесено з лематизацією: " + ", ".join(f"{n} {c}" for n, c in counts.items())


MIGRATIONS: list[Migration] = [
    Migration("001_initial_schema", "Колекції, $jsonSchema, індекси, ключі шардування", _m001_initial_schema),
    Migration("002_document_version", "Поле version для оптимістичного блокування", _m002_document_version),
    Migration("003_projection_outbox", "Черга проєкцій (transactional outbox)", _m003_projection_outbox),
    Migration("004_search_index_versions", "Індекси Elasticsearch через аліаси, зовнішні версії",
              _m004_search_index_versions),
    Migration("005_list_order", "Порядок списків: спершу нові, за українською абеткою", _m005_list_order),
    Migration("006_collection_order", "Колекції в межах року — за id", _m006_collection_order),
    Migration("007_critic_review", "Коментар критика до колекції", _m007_critic_review),
    Migration("008_brand_style", "Стиль бренду в колекції для швидкого фільтра", _m008_brand_style),
    Migration("009_shard_reference_data", "Дизайнери й бренди розкладено по всіх шардах",
              _m009_shard_reference_data),
    Migration("010_search_lemmas", "Лематизація українських слів у повнотекстовому пошуку", _m010_search_lemmas),
]


class MigrationRunner:
    COLLECTION = "schema_migrations"
    LEASE = timedelta(minutes=10)

    def __init__(self, ctx: MigrationContext, migrations: list[Migration] | None = None):
        self._ctx = ctx
        self._migrations = migrations or MIGRATIONS
        self._journal = ctx.db[self.COLLECTION]
        self._owner = f"{socket.gethostname()}:{os.getpid()}"

    def applied(self) -> dict[str, dict]:
        return {d["_id"]: d for d in self._journal.find({"_id": {"$ne": "lock"}})}

    def status(self) -> list[tuple[str, str, dict | None]]:
        applied = self.applied()
        return [(m.id, m.description, applied.get(m.id)) for m in self._migrations]

    def pending(self) -> list[Migration]:
        applied = self.applied()
        return [m for m in self._migrations if m.id not in applied]

    def _acquire(self, wait_seconds: float = 600) -> None:
        deadline = time.monotonic() + wait_seconds
        while True:
            now = datetime.now(timezone.utc)
            try:
                # Вільне або прострочене блокування -> беремо (upsert); зайняте -> DuplicateKeyError
                self._journal.update_one({"_id": "lock", "expires_at": {"$lt": now}},
                                         {"$set": {"owner": self._owner, "expires_at": now + self.LEASE}},
                                         upsert=True)
                return
            except DuplicateKeyError:
                if time.monotonic() > deadline:
                    raise TimeoutError("міграції виконує інший процес надто довго")
                time.sleep(1)

    def _release(self) -> None:
        self._journal.delete_one({"_id": "lock", "owner": self._owner})

    def migrate(self) -> list[str]:
        if not self.pending():
            return []
        self._acquire()
        done = []
        try:
            for migration in self.pending():   # перечитуємо: інший процес міг уже застосувати
                started = time.perf_counter()
                log.info("Міграція %s: %s…", migration.id, migration.description)
                summary = migration.apply(self._ctx)
                elapsed = round((time.perf_counter() - started) * 1000, 1)
                self._journal.insert_one({"_id": migration.id, "description": migration.description,
                                          "applied_at": datetime.now(timezone.utc), "duration_ms": elapsed,
                                          "summary": summary, "by": self._owner})
                log.info("Міграція %s застосована за %.0f мс: %s", migration.id, elapsed, summary)
                done.append(migration.id)
        finally:
            self._release()
        return done
