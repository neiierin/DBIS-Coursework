# Вихідні адаптери
import html
import json
import logging
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urlparse
from uuid import UUID

import mongoengine
import redis
from elasticsearch import BadRequestError as EsBadRequestError
from elasticsearch import Elasticsearch
from elasticsearch import NotFoundError as EsNotFoundError
from elasticsearch.helpers import bulk as es_bulk
from neo4j import Driver as Neo4jDriver
from neo4j import RoutingControl
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from pymongo import MongoClient, ReadPreference, ReturnDocument, monitoring
from pymongo.client_session import ClientSession
from pymongo.errors import BulkWriteError, DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from redis.sentinel import Sentinel

from fashion.adapters import orm
from fashion.application.dto import (
    BrandSimilarityDto, ClusterComponentDto, CollaborationDto, CollectionFilterDto,
    LogEntryDto, LogLevelDto, OutboxEntryDto, ReplicaMemberDto, SearchHitDto, SearchLogEntryDto, SearchRequestDto,
    SearchResultDto, ShardDistributionDto, ShardMapResultDto,
)
from fashion.application.errors import (
    ConcurrentModificationError, DependencyUnavailableError, DuplicateIdError, NotFoundError,
    ValidationFailedError,
)
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, ClusterStatusRepository, CollectionRepository,
    DesignerRepository, GarmentRepository, LogStoreRepository, ProjectionOutboxRepository,
    RecommendationGraphRepository, RelationGraphRepository, SearchIndexRepository,
    SearchLogRepository, ShardQueryRepository, StorageStatsRepository, UnitOfWork,
    WorkerControlRepository,
)
from fashion.domain.models import Brand, Collection, Designer, Garment

DUPLICATE_KEY = 11000

# Розміщення контейнерів по «серверах» — для сторінки стану кластера (те саме, що мітки
# fashion.node у docker-compose.yml)
_TOPOLOGY = json.loads(
    (Path(__file__).resolve().parent.parent / "config" / "topology.json").read_text(encoding="utf-8"))
TOPOLOGY: dict[str, str] = _TOPOLOGY["nodes"]
ADDRESSES: dict[str, str] = _TOPOLOGY["addresses"]   # фіксовані IP (Redis, Sentinel) -> ім'я


def host_name(host: str) -> str:
    """'172.28.10.11' -> 'redis'; імена лишаються як є."""
    return ADDRESSES.get(host, host)


def node_of(host: str) -> str:
    return TOPOLOGY.get(host_name(host.split(":")[0]), "")


#MongoDB: клієнт, транзакції
_SESSION: ContextVar[ClientSession | None] = ContextVar("mongo_session", default=None)


class MongoCommandLogger(monitoring.CommandListener):
    """DEBUG-трасування: кожна команда MongoDB, вузол, що відповів, і час відповіді."""
    def __init__(self):
        self._log = logging.getLogger("fashion.db.mongo")
        self._targets: dict[int, str] = {}   # request_id -> база.колекція (є лише в started)

    def started(self, event):
        if not self._log.isEnabledFor(logging.DEBUG):
            return
        target = event.command.get(event.command_name)
        self._targets[event.request_id] = (f"{event.database_name}.{target}" if isinstance(target, str)
                                           else event.database_name)

    def succeeded(self, event):
        host, port = event.connection_id
        self._log.debug("%s %s -> %s:%s %.2f мс", event.command_name,
                        self._targets.pop(event.request_id, event.database_name),
                        host, port, event.duration_micros / 1000)

    def failed(self, event):
        host, port = event.connection_id
        self._log.warning("%s %s -> %s:%s ПОМИЛКА за %.2f мс: %s", event.command_name,
                          self._targets.pop(event.request_id, event.database_name), host, port,
                          event.duration_micros / 1000, event.failure)


def _listeners() -> list:
    # Слухач підключено завжди: рівень DEBUG можна ввімкнути зі сторінки «Логи» без перезапуску,
    # а невдалі команди (WARNING) потрібні і на рівні INFO. Вимкнений DEBUG коштує одну перевірку рівня.
    return [MongoCommandLogger()]


def mongo_client(uri: str, **options) -> MongoClient:
    """Окремий клієнт драйвера (шарди напряму, сервер-ціль міграції). UUID зберігаються як _id."""
    return MongoClient(uri, uuidRepresentation="standard", event_listeners=_listeners(), **options)


def connect_orm(uri: str, db_name: str, **options) -> MongoClient:
    """Підключення ORM (MongoEngine); повертає його MongoClient для міграцій і транзакцій."""
    return orm.connect(uri, db_name, event_listeners=_listeners(), **options)


def is_sharded_cluster(client: MongoClient) -> bool:
    return client.admin.command("hello").get("msg") == "isdbgrid"


def supports_transactions(client: MongoClient) -> bool:
    """Транзакції є в наборі реплік і в шардованому кластері (MongoDB 4.2+), але не в окремому mongod."""
    hello = client.admin.command("hello")
    return hello.get("msg") == "isdbgrid" or "setName" in hello


class MongoUnitOfWork(UnitOfWork):
    """Транзакція MongoDB (на кількох шардах — двофазна фіксація через mongos).

    readConcern "snapshot": усі читання транзакції бачать один знімок даних.
    writeConcern "majority": фіксація підтверджується, лише коли зміни є на більшості членів
    кожного набору реплік — після падіння первинного вузла вони не відкотяться.
    Тимчасові помилки (WriteConflict, вибори первинного вузла, LockTimeout) мають мітку
    TransientTransactionError: with_transaction повторює всю транзакцію до 120 с.
    Сесія зберігається в ContextVar — репозиторії беруть її самі, сервіси про неї не знають.
    """
    def __init__(self, client: MongoClient, enabled: bool = True):
        self._client = client
        self._enabled = enabled and supports_transactions(client)
        self._log = logging.getLogger("fashion.db.mongo")
        self.retries = 0

    @property
    def transactional(self) -> bool:
        return self._enabled

    def run(self, work: Callable):
        if not self._enabled or _SESSION.get() is not None:   # вкладений виклик — у тій самій транзакції
            return work()
        attempts = 0

        def callback(_session):
            nonlocal attempts
            attempts += 1
            return work()
        with self._client.start_session() as session:
            token = _SESSION.set(session)
            try:
                result = session.with_transaction(
                    callback, read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority", wtimeout=15_000),
                    read_preference=ReadPreference.PRIMARY)
            finally:
                _SESSION.reset(token)
        if attempts > 1:
            self.retries += attempts - 1
            self._log.warning("Транзакцію повторено %d раз(и) через тимчасовий конфлікт", attempts - 1)
        return result


#MongoDB: репозиторії на ORM
class _OrmRepository:
    """Спільна реалізація CrudRepository через ORM (MongoEngine).

    Читання — QuerySet ORM (документ -> сутність). Запис — документ ORM перевіряє дані (validate)
    і перетворює їх у BSON (to_mongo), а виконує драйвер з сесією поточної транзакції,
    бо MongoEngine 0.29 сесій не підтримує. Поле version росте при кожному оновленні
    (оптимістичне блокування).
    """
    document: type[mongoengine.Document]
    entity_type: type
    order_by: tuple[str, ...]
    shard_key: str | None = None    # поле ключа шардування, якщо це не _id

    def __init__(self, db=None):    # db — для сумісності; підключення реєструє orm.connect
        pass

    @property
    def _collection(self):
        return self.document._get_collection()

    @property
    def _name(self) -> str:
        return self.entity_type.__name__

    @staticmethod
    def _session() -> ClientSession | None:
        return _SESSION.get()

    def _entity(self, document):
        return orm.to_entity(document, self.entity_type)

    def _from_raw(self, raw: dict):
        return self._entity(self.document._from_son(raw))

    def _validated(self, entity) -> dict:
        document = orm.to_document(entity)
        try:
            document.validate()
        except mongoengine.ValidationError as error:
            raise ValidationFailedError(f"{self._name}: {error}") from error
        return document.to_mongo().to_dict()

    def _list(self, queryset, page: int = 0, size: int | None = None) -> list:
        queryset = queryset.order_by(*self.order_by)
        if size:
            queryset = queryset.skip(page * size).limit(size)
        return [self._entity(document) for document in queryset]

    def _exists(self, query: dict) -> bool:
        return self._collection.find_one(query, {"_id": 1}, session=self._session()) is not None

    def create(self, entity):
        try:
            self._collection.insert_one(self._validated(entity), session=self._session())
        except DuplicateKeyError as error:
            raise DuplicateIdError(f"{self._name} {entity.id} уже існує") from error
        return entity

    def create_many(self, entities: list) -> int:
        documents = [self._validated(e) for e in entities]
        session = self._session()
        try:
            # ordered=False: mongos розсилає частини пакета на шарди паралельно
            return len(self._collection.insert_many(documents, ordered=False, session=session).inserted_ids)
        except BulkWriteError as error:
            errors = error.details.get("writeErrors", [])
            only_duplicates = bool(errors) and all(e.get("code") == DUPLICATE_KEY for e in errors)
            if not only_duplicates or error.details.get("writeConcernErrors"):
                raise
            if session is not None:   # у транзакції дублікат відкочує все: вирішує сервіс
                raise DuplicateIdError(f"{self._name}: пакет уже записано") from error
            return error.details.get("nInserted", 0)   # поза транзакцією повтор пакета ідемпотентний

    def get_by_id(self, id: UUID):
        if self._session() is not None:
            raw = self._collection.find_one({"_id": id}, session=self._session())
            return self._from_raw(raw) if raw else None
        document = self.document.objects(id=id).first()
        return self._entity(document) if document else None

    def get_by_ids(self, ids: list[UUID]) -> list:
        return self._list(self.document.objects(id__in=list(ids)))

    # Порядки списку: "new" — спершу нові (created_at; старі документи без поля — після нових,
    # за _id, тобто вперемішку); "name" — за українською абеткою (індекс із тією ж collation).
    orders: dict[str, tuple[str, ...]] = {}

    def get_all(self, page: int = 0, size: int = 20, order: str | None = None) -> list:
        fields = self.orders.get(order or "")
        if not fields:
            return self._list(self.document.objects, page, size)
        queryset = self.document.objects.order_by(*fields)
        if fields[0].lstrip("-") == "name":
            queryset = queryset.collation(orm.UK_COLLATION)
        if size:
            queryset = queryset.skip(page * size).limit(size)
        return [self._entity(document) for document in queryset]

    def iterate_all(self, batch_size: int = 1000) -> Iterator[list]:
        last = None
        while True:
            queryset = self.document.objects(id__gt=last) if last else self.document.objects
            batch = [self._entity(d) for d in queryset.order_by("id").limit(batch_size)]
            if not batch:
                return
            yield batch
            last = batch[-1].id

    def _target(self, id: UUID, expected_version: int | None) -> dict:
        query: dict = {"_id": id}
        if self.shard_key:   # findAndModify на шардованій колекції потребує ключа шардування
            current = self._collection.find_one({"_id": id}, {self.shard_key: 1}, session=self._session())
            if current is None:
                raise NotFoundError(self._name, id)
            query[self.shard_key] = current[self.shard_key]
        if expected_version is not None:
            query["version"] = expected_version
        return query

    def _raise_missing(self, id: UUID, expected_version: int | None):
        current = self._collection.find_one({"_id": id}, {"version": 1}, session=self._session())
        if current is None:
            raise NotFoundError(self._name, id)
        raise ConcurrentModificationError(self._name, id, expected_version, current.get("version", 1))

    def update(self, id: UUID, entity, expected_version: int | None = None):
        values = self._validated(replace(entity, id=id))
        values.pop("_id")
        values.pop("version", None)
        values.pop("created_at", None)   # час створення не змінюється при оновленні
        # Одна атомарна операція: перевірка версії + заміна полів + version+1
        raw = self._collection.find_one_and_update(
            self._target(id, expected_version), {"$set": values, "$inc": {"version": 1}},
            return_document=ReturnDocument.AFTER, session=self._session())
        if raw is None:
            self._raise_missing(id, expected_version)
        return self._from_raw(raw)

    def delete(self, id: UUID, expected_version: int | None = None) -> bool:
        query: dict = {"_id": id}
        if expected_version is not None:
            query["version"] = expected_version
        deleted = self._collection.delete_one(query, session=self._session()).deleted_count
        if not deleted and expected_version is not None:
            self._raise_missing(id, expected_version)
        return bool(deleted)

    def touch(self, ids: list[UUID]) -> int:
        if not ids:
            return 0
        return self._collection.update_many({"_id": {"$in": list(ids)}}, {"$inc": {"_ref_writes": 1}},
                                            session=self._session()).matched_count


class MongoDesignerRepository(_OrmRepository, DesignerRepository):
    document = orm.DesignerDocument
    entity_type = Designer
    order_by = ("name",)
    orders = {"new": ("-created_at", "id"), "name": ("name",)}


class MongoBrandRepository(_OrmRepository, BrandRepository):
    document = orm.BrandDocument
    entity_type = Brand
    order_by = ("name",)
    orders = {"new": ("-created_at", "id"), "name": ("name",)}

    def find_by_style_category(self, style_category: str) -> list[Brand]:
        return self._list(self.document.objects(style_category=style_category))

    def find_by_head_designer_id(self, designer_id: UUID) -> list[Brand]:
        return self._list(self.document.objects(head_designer_id=designer_id))

    def exists_by_head_designer_id(self, designer_id: UUID) -> bool:
        return self._exists({"head_designer_id": designer_id})


class MongoCollectionRepository(_OrmRepository, CollectionRepository):
    document = orm.CollectionDocument
    entity_type = Collection
    order_by = ("-year", "id")   # у межах року — за id, щоб однакові назви не йшли підряд

    def find_by_filter(self, f: CollectionFilterDto,
                       brand_ids: list[UUID] | None = None) -> list[Collection]:
        queryset = self.document.objects
        if f.season:
            queryset = queryset.filter(season=f.season)
        if f.year is not None:
            queryset = queryset.filter(year=f.year)
        if brand_ids is not None:
            queryset = queryset.filter(brand_id__in=brand_ids)
        return self._list(queryset, f.page, f.size)

    def find_by_brand_id(self, brand_id: UUID) -> list[Collection]:
        return self._list(self.document.objects(brand_id=brand_id))

    def find_by_designer_id(self, designer_id: UUID) -> list[Collection]:
        # designer_ids — масив: умова збігається, якщо дизайнер є серед його елементів
        return self._list(self.document.objects(designer_ids=designer_id))

    def find_by_designer_ids(self, designer_ids: list[UUID]) -> list[Collection]:
        return self._list(self.document.objects(designer_ids__in=list(designer_ids)))

    def exists_by_brand_id(self, brand_id: UUID) -> bool:
        return self._exists({"brand_id": brand_id})

    def exists_by_designer_id(self, designer_id: UUID) -> bool:
        return self._exists({"designer_ids": designer_id})

    def sample_ids(self, count: int) -> list[UUID]:
        return [d["_id"] for d in self.document.objects.aggregate([{"$sample": {"size": count}},
                                                                   {"$project": {"_id": 1}}])]


class MongoGarmentRepository(_OrmRepository, GarmentRepository):
    document = orm.GarmentDocument
    entity_type = Garment
    order_by = ("name",)
    shard_key = "collection_id"

    def find_by_collection_id(self, collection_id: UUID) -> list[Garment]:
        return self._list(self.document.objects(collection_id=collection_id))

    def delete_by_collection_id(self, collection_id: UUID) -> int:
        return self._collection.delete_many({"collection_id": collection_id},
                                            session=self._session()).deleted_count


class MongoStorageStatsRepository(StorageStatsRepository):
    """estimatedDocumentCount: лічильник з метаданих кожного шарду, без сканування документів."""
    COLLECTIONS = ("designers", "brands", "collections", "garments")

    def __init__(self, db):
        self._db = db

    def document_counts(self) -> dict[str, int]:
        return {name: self._db[name].estimated_document_count() for name in self.COLLECTIONS}


class MongoProjectionOutboxRepository(ProjectionOutboxRepository):
    """Колекція projection_outbox (не шардована, живе на первинному шарді бази)."""
    COLLECTION = "projection_outbox"

    def __init__(self, db):
        self._collection = db[self.COLLECTION]

    def add(self, entry: OutboxEntryDto, available_after_s: float) -> UUID:
        now = datetime.now(timezone.utc)
        # claimed_until у майбутньому: свіжий запис (ще в незафіксованій розподіленій транзакції,
        # стан prepared) лежить поза діапазоном індексу, який сканує claim(). Інакше claim
        # натрапляв би на prepared-документ і чекав на фіксацію (prepare conflict) — під
        # навантаженням 5000 записів/с це зупиняло запис на shard2 на десятки секунд.
        self._collection.insert_one({
            "_id": entry.id, "designer_ids": entry.designer_ids, "brand_ids": entry.brand_ids,
            "collection_ids": entry.collection_ids,
            "removed": [{"type": t, "id": i} for t, i in entry.removed],
            "attempts": 0, "created_at": now, "claimed_until": now + timedelta(seconds=available_after_s),
        }, session=_SESSION.get())
        return entry.id

    def claim(self, limit: int, lease_s: float) -> list[OutboxEntryDto]:
        now = datetime.now(timezone.utc)
        claimed = []
        for _ in range(limit):
            raw = self._collection.find_one_and_update(
                {"claimed_until": {"$lte": now}},
                {"$set": {"claimed_until": now + timedelta(seconds=lease_s)}, "$inc": {"attempts": 1}},
                sort=[("claimed_until", 1)], return_document=ReturnDocument.AFTER, maxTimeMS=2_000)
            if raw is None:
                break
            claimed.append(OutboxEntryDto(
                id=raw["_id"], designer_ids=raw["designer_ids"], brand_ids=raw["brand_ids"],
                collection_ids=raw["collection_ids"],
                removed=[(r["type"], r["id"]) for r in raw.get("removed", [])], attempts=raw["attempts"]))
        return claimed

    def ack(self, entry_id: UUID) -> None:
        self._collection.delete_one({"_id": entry_id})

    def size(self) -> int:
        # Точний підрахунок, а не estimated_document_count(): швидкий лічильник береться з метаданих
        # колекції і після аварійних зупинок вузлів (docker stop -t 2) розходиться з реальністю —
        # сторінка «Кластер» показувала сотні «змін у черзі» при порожній колекції. Черга зазвичай
        # мала; якщо вона виросла під час тривалої відмови, підрахунок обмежено 1 с.
        try:
            return self._collection.count_documents({}, maxTimeMS=1_000)
        except PyMongoError:
            return self._collection.estimated_document_count()


class MongoShardQueryRepository(ShardQueryRepository):
    """Запити безпосередньо до кожного шарду (в обхід mongos) — map-фаза map-reduce.
    Читання йде з вторинних членів набору (secondaryPreferred): аналітика не навантажує
    первинні вузли, що приймають запис."""
    MAP_PIPELINE = [{"$group": {"_id": {"material": "$material", "type": "$type"},
                                "count": {"$sum": 1}}}]
    ROUTER_PIPELINE = [{"$group": {"_id": "$material", "count": {"$sum": 1}}}]
    COLLECTIONS = ("designers", "brands", "collections", "garments")

    def __init__(self, client: MongoClient, db_name: str):
        self._client = client
        self._db_name = db_name
        self._shard_clients: list[tuple[str, str, MongoClient]] | None = None
        self._lock = threading.Lock()

    def _shards(self) -> list[tuple[str, str, MongoClient]]:
        with self._lock:
            if self._shard_clients is None:
                if is_sharded_cluster(self._client):
                    shards = []
                    for shard in self._client.admin.command("listShards")["shards"]:
                        replica_set, hosts = shard["host"].split("/", 1)
                        shard_client = mongo_client(f"mongodb://{hosts}/?replicaSet={replica_set}",
                                                    serverSelectionTimeoutMS=10_000,
                                                    readPreference="secondaryPreferred")
                        shards.append((shard["_id"], hosts, shard_client))
                    self._shard_clients = shards
                else:  # окремий mongod: увесь набір даних — один «шард»
                    host, port = self._client.address
                    self._shard_clients = [("standalone", f"{host}:{port}", self._client)]
            return self._shard_clients

    def _map_on_shard(self, shard: str, hosts: str, client: MongoClient) -> ShardMapResultDto:
        started = time.perf_counter()
        counts: dict[str, dict[str, int]] = defaultdict(dict)
        documents = 0
        cursor = client[self._db_name]["garments"].aggregate(self.MAP_PIPELINE)
        for row in cursor:
            counts[row["_id"]["material"]][row["_id"]["type"]] = row["count"]
            documents += row["count"]
        elapsed_ms = (time.perf_counter() - started) * 1000
        address = cursor.address if hasattr(cursor, "address") and cursor.address else None
        host = f"{address[0]}:{address[1]}" if address else hosts
        return ShardMapResultDto(shard, host, dict(counts), documents, round(elapsed_ms, 2))

    def map_garment_materials(self) -> list[ShardMapResultDto]:
        shards = self._shards()
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:  # шарди опитуються паралельно
            return list(pool.map(lambda shard: self._map_on_shard(*shard), shards))

    def aggregate_garment_materials_via_router(self) -> dict[str, int]:
        rows = self._client[self._db_name]["garments"].aggregate(self.ROUTER_PIPELINE)
        return {row["_id"]: row["count"] for row in rows}

    def document_distribution(self) -> list[ShardDistributionDto]:
        return [ShardDistributionDto(shard, host, {name: client[self._db_name][name].count_documents({})
                                                   for name in self.COLLECTIONS})
                for shard, host, client in self._shards()]


class MongoClusterStatusRepository(ClusterStatusRepository):
    """Стан наборів реплік (config-сервери і шарди) та маршрутизаторів mongos.
    replSetGetStatus виконується на будь-якому доступному члені (readPreference nearest),
    тож стан видно й тоді, коли первинного вузла немає."""
    def __init__(self, client: MongoClient, mongos_hosts: list[str]):
        self._client = client
        self._mongos_hosts = mongos_hosts
        self._clients: dict[str, MongoClient] = {}
        self._lock = threading.Lock()

    def _client_for(self, key: str, uri: str) -> MongoClient:
        with self._lock:
            if key not in self._clients:
                self._clients[key] = MongoClient(uri, serverSelectionTimeoutMS=2_000, connectTimeoutMS=1_000,
                                                 socketTimeoutMS=3_000, uuidRepresentation="standard")
            return self._clients[key]

    def _replica_set(self, name: str, connection: str) -> ClusterComponentDto:
        replica_set, hosts = connection.split("/", 1)
        client = self._client_for(name, f"mongodb://{hosts}/?replicaSet={replica_set}&readPreference=nearest")
        try:
            status = client.admin.command("replSetGetStatus", read_preference=ReadPreference.NEAREST)
        except PyMongoError as error:
            members = [ReplicaMemberDto(h, node_of(h), "DOWN", False) for h in hosts.split(",")]
            return ClusterComponentDto(name, "mongo-rs", "down", f"жоден член не відповідає: {error}"[:200], members)
        primary = next((m for m in status["members"] if m["stateStr"] == "PRIMARY"), None)
        members = []
        for m in status["members"]:
            healthy = m.get("health", 0) == 1 and m["stateStr"] in ("PRIMARY", "SECONDARY")
            lag = None
            if primary and healthy and m.get("optimeDate") and primary.get("optimeDate"):
                lag = round(max(0.0, (primary["optimeDate"] - m["optimeDate"]).total_seconds()), 1)
            state = m["stateStr"] if m.get("health", 0) == 1 else "DOWN"
            members.append(ReplicaMemberDto(m["name"], node_of(m["name"]), state, healthy, lag,
                                            detail=f"синхронізується з {m['syncSourceHost']}" if m.get("syncSourceHost") else ""))
        alive = sum(m.healthy for m in members)
        status_name = "down" if primary is None else ("ok" if alive == len(members) else "degraded")
        detail = (f"первинний: {primary['name']}, живих {alive} з {len(members)}" if primary
                  else f"немає первинного вузла (живих {alive} з {len(members)}): запис неможливий")
        return ClusterComponentDto(name, "mongo-rs", status_name, detail, members)

    def _mongos(self) -> ClusterComponentDto:
        members = []
        for host in self._mongos_hosts:
            client = self._client_for(f"mongos:{host}", f"mongodb://{host}/?directConnection=true")
            try:
                client.admin.command("ping")
                members.append(ReplicaMemberDto(host, node_of(host), "UP", True))
            except PyMongoError:
                members.append(ReplicaMemberDto(host, node_of(host), "DOWN", False))
        alive = sum(m.healthy for m in members)
        return ClusterComponentDto("mongos", "mongos", "ok" if alive == len(members) else
                                   ("degraded" if alive else "down"),
                                   f"маршрутизаторів доступно {alive} з {len(members)}", members)

    def status(self) -> list[ClusterComponentDto]:
        shard_map = self._client.admin.command("getShardMap")["map"]
        sets = [("cfgrs", shard_map["config"])] + sorted(
            (name, conn) for name, conn in shard_map.items() if name != "config" and "/" in conn
            and name == conn.split("/", 1)[0])
        with ThreadPoolExecutor(max_workers=len(sets)) as pool:
            components = list(pool.map(lambda item: self._replica_set(*item), sets))
        return [self._mongos()] + components


#Neo4j
# Вузли зберігають лише id і поля, потрібні для обходу та підписів; повні картки — у MongoDB.
NEO4J_SCHEMA = {
    "designer_id": "CREATE CONSTRAINT designer_id IF NOT EXISTS FOR (d:Designer) REQUIRE d.id IS UNIQUE",
    "brand_id": "CREATE CONSTRAINT brand_id IF NOT EXISTS FOR (b:Brand) REQUIRE b.id IS UNIQUE",
    "collection_id": "CREATE CONSTRAINT collection_id IF NOT EXISTS FOR (c:Collection) REQUIRE c.id IS UNIQUE",
    "brand_style": "CREATE INDEX brand_style IF NOT EXISTS FOR (b:Brand) ON (b.style_category)",
}
NEO4J_LABELS = {"designer": "Designer", "brand": "Brand", "collection": "Collection"}

# WHERE coalesce(x.version, 0) <= row.version: старіша версія сутності (запізніла проєкція)
# не перезаписує новішу; вузли-заглушки, створені через MERGE з інших запитів, версії не мають.
_SAVE_DESIGNERS = """
UNWIND $rows AS row
MERGE (d:Designer {id: row.id})
WITH d, row WHERE coalesce(d.version, 0) <= row.version
SET d.name = row.name, d.style = row.style, d.version = row.version
"""
_SAVE_BRANDS = """
UNWIND $rows AS row
MERGE (b:Brand {id: row.id})
WITH b, row WHERE coalesce(b.version, 0) <= row.version
SET b.name = row.name, b.style_category = row.style_category, b.version = row.version
WITH b, row
OPTIONAL MATCH (:Designer)-[old:ГОЛОВНИЙ_ДИЗАЙНЕР]->(b)
DELETE old
WITH DISTINCT b, row
MERGE (h:Designer {id: row.head_designer_id})
MERGE (h)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(b)
"""
_SAVE_COLLECTIONS = """
UNWIND $rows AS row
MERGE (c:Collection {id: row.id})
WITH c, row WHERE coalesce(c.version, 0) <= row.version
SET c.title = row.title, c.season = row.season, c.year = row.year, c.version = row.version
WITH c, row
OPTIONAL MATCH (c)-[old:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(:Brand)
DELETE old
WITH DISTINCT c, row
OPTIONAL MATCH (:Designer)-[old:РОЗРОБИВ]->(c)
DELETE old
WITH DISTINCT c, row
MERGE (b:Brand {id: row.brand_id})
MERGE (c)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(b)
WITH c, row
UNWIND row.designer_ids AS designer_id
MERGE (d:Designer {id: designer_id})
MERGE (d)-[:РОЗРОБИВ]->(c)
"""
# Колаборації: інші дизайнери, що працювали над тими самими колекціями
_COLLABORATIONS = """
MATCH (d:Designer {id: $id})-[:РОЗРОБИВ]->(c:Collection)<-[:РОЗРОБИВ]-(p:Designer)
WHERE p <> d
RETURN p.id AS partner_id, p.name AS partner_name, c.id AS collection_id,
       c.title AS collection_title, c.year AS year
ORDER BY c.year DESC, c.title, p.name
LIMIT $limit
"""
# Схожі бренди: та сама стилістика і/або спільні дизайнери (бренд -> колекції -> дизайнери ->
# їхні колекції -> інші бренди). Спершу бренди того ж стилю, далі — за кількістю спільних дизайнерів.
_SIMILAR_BY_DESIGNERS = """
MATCH (b:Brand {id: $id})<-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]-(:Collection)<-[:РОЗРОБИВ]-(d:Designer)
      -[:РОЗРОБИВ]->(:Collection)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(o:Brand)
WHERE o <> b
WITH b, o, count(DISTINCT d) AS shared
RETURN o.id AS id, shared, o.style_category = b.style_category AS same_style
ORDER BY same_style DESC, shared DESC, o.name
LIMIT $limit
"""
_SIMILAR_BY_STYLE = """
MATCH (b:Brand {id: $id})
MATCH (o:Brand {style_category: b.style_category})
WHERE o <> b AND NOT o.id IN $exclude
RETURN o.id AS id, 0 AS shared, true AS same_style
ORDER BY o.name
LIMIT $limit
"""


def init_neo4j_schema(driver: Neo4jDriver) -> None:
    """Створює лише відсутні обмеження та індекси. «CREATE … IF NOT EXISTS» з кількох процесів
    одночасно бере схемні блокування і може дати DeadlockDetected — тому спершу перевірка."""
    records, _, _ = driver.execute_query("SHOW INDEXES YIELD name")
    existing = {r["name"] for r in records}
    for name, statement in NEO4J_SCHEMA.items():
        if name not in existing:
            driver.execute_query(statement)


class _Neo4jRepository:
    def __init__(self, driver: Neo4jDriver):
        self._driver = driver
        self._log = logging.getLogger("fashion.db.neo4j")

    def _query(self, name: str, cypher: str, write: bool = False, **params) -> list:
        try:
            records, summary, _ = self._driver.execute_query(
                cypher, params, routing_=RoutingControl.WRITE if write else RoutingControl.READ)
        except (ServiceUnavailable, SessionExpired) as error:
            raise DependencyUnavailableError(f"Neo4j: {error}") from error
        if self._log.isEnabledFor(logging.DEBUG):
            self._log.debug("%s -> %s %d мс (перший рядок %d мс)", name, summary.server.address,
                            (summary.result_available_after or 0) + (summary.result_consumed_after or 0),
                            summary.result_available_after or 0)
        return records


class Neo4jRelationRepository(_Neo4jRepository, RelationGraphRepository):
    """Рядки пакета сортуються за id: паралельні транзакції беруть блокування вузлів в одному
    порядку, що зменшує ймовірність взаємоблокування (DeadlockDetected). Якщо воно все ж
    трапилося, драйвер (execute_query) повторює транзакцію: це тимчасова помилка."""
    def save_graph(self, designers: list[Designer], brands: list[Brand],
                   collections: list[Collection]) -> None:
        if designers:
            self._query("save designers", _SAVE_DESIGNERS, write=True, rows=sorted((
                {"id": str(d.id), "name": d.name, "style": d.style, "version": d.version}
                for d in designers), key=lambda r: r["id"]))
        if brands:
            self._query("save brands", _SAVE_BRANDS, write=True, rows=sorted((
                {"id": str(b.id), "name": b.name, "style_category": b.style_category,
                 "head_designer_id": str(b.head_designer_id), "version": b.version}
                for b in brands), key=lambda r: r["id"]))
        if collections:
            self._query("save collections", _SAVE_COLLECTIONS, write=True, rows=sorted((
                {"id": str(c.id), "title": c.title, "season": c.season, "year": c.year,
                 "brand_id": str(c.brand_id), "designer_ids": sorted(str(i) for i in c.designer_ids),
                 "version": c.version}
                for c in collections), key=lambda r: r["id"]))

    def find_collaborations(self, designer_id: UUID, limit: int = 20) -> list[CollaborationDto]:
        return [CollaborationDto(UUID(r["partner_id"]), r["partner_name"] or "", UUID(r["collection_id"]),
                                 r["collection_title"] or "", r["year"] or 0)
                for r in self._query("collaborations", _COLLABORATIONS, id=str(designer_id), limit=limit)]

    def delete_node(self, entity_type: str, entity_id: UUID) -> None:
        label = NEO4J_LABELS[entity_type]
        self._query("delete node", f"MATCH (n:{label} {{id: $id}}) DETACH DELETE n", write=True,
                    id=str(entity_id))


class Neo4jRecommendationRepository(_Neo4jRepository, RecommendationGraphRepository):
    def find_similar_brands(self, brand_id: UUID, limit: int = 5) -> list[BrandSimilarityDto]:
        rows = self._query("similar brands (designers)", _SIMILAR_BY_DESIGNERS, id=str(brand_id),
                           limit=limit)
        if len(rows) < limit:  # доповнюємо брендами тієї ж стилістики
            rows += self._query("similar brands (style)", _SIMILAR_BY_STYLE, id=str(brand_id),
                                exclude=[r["id"] for r in rows], limit=limit - len(rows))
        return [BrandSimilarityDto(UUID(r["id"]), r["shared"], bool(r["same_style"])) for r in rows]


class Neo4jClusterStatusRepository(ClusterStatusRepository):
    """Neo4j Community — один сервер без реплік: показуємо лише, чи він доступний."""
    def __init__(self, driver: Neo4jDriver, host: str):
        self._driver = driver
        self._host = host

    def status(self) -> list[ClusterComponentDto]:
        try:
            self._driver.execute_query("RETURN 1", routing_=RoutingControl.READ)
            member = ReplicaMemberDto(self._host, node_of(self._host), "UP", True)
            return [ClusterComponentDto("neo4j", "neo4j", "ok", "один сервер (Community: без кластера)",
                                        [member])]
        except Exception as error:  # noqa: BLE001
            member = ReplicaMemberDto(self._host, node_of(self._host), "DOWN", False)
            return [ClusterComponentDto("neo4j", "neo4j", "down",
                                        f"недоступний; зміни чекають у черзі проєкцій ({type(error).__name__})",
                                        [member])]


#Elasticsearch
ES_INDICES = {"collection": "collections", "designer": "designers"}
ES_INDEX_VERSION = 2   # версія мапінгу/налаштувань; фізичний індекс <аліас>_v2, запити йдуть через аліас
ES_MAPPINGS = {
    "collections": {"properties": {
        "title": {"type": "text", "fields": {"raw": {"type": "keyword"}}},
        "concept_description": {"type": "text"},
        "press_release": {"type": "text"},
        "season": {"type": "keyword"},
        "year": {"type": "integer"},
        "brand_id": {"type": "keyword"},
    }},
    "designers": {"properties": {
        "name": {"type": "text", "fields": {"raw": {"type": "keyword"}}},
        "biography": {"type": "text"},
        "style": {"type": "text"},
    }},
}
ES_SEARCH_FIELDS = ["title^3", "name^3", "style^2", "concept_description", "press_release", "biography"]
ES_HIGHLIGHT_FIELDS = ("title", "name", "style", "concept_description", "press_release", "biography")


def elasticsearch_client(urls: str) -> Elasticsearch:
    """Кілька адрес вузлів через кому: клієнт розподіляє запити і обходить недоступний вузол."""
    hosts = [u.strip() for u in urls.split(",") if u.strip()]
    return Elasticsearch(hosts, request_timeout=30, max_retries=3, retry_on_timeout=True)


class ElasticsearchSearchRepository(SearchIndexRepository):
    """Індекси через аліаси: <префікс>collections -> <префікс>collections_v2.
    Зміна мапінгу = новий фізичний індекс, переіндексація і атомарне перемикання аліаса
    (міграція 004), пошук весь цей час працює зі старим індексом.
    Версія документа ES — версія сутності (version_type=external_gte): запізніла проєкція
    старішої версії відхиляється з 409 і ігнорується."""
    def __init__(self, client: Elasticsearch, prefix: str = "", replicas: int = 0):
        self._es = client
        self._prefix = prefix
        self._replicas = replicas
        self._log = logging.getLogger("fashion.db.elasticsearch")
        self._ensure_indices()

    def alias(self, name: str) -> str:
        return f"{self._prefix}{name}"

    def physical(self, name: str) -> str:
        return f"{self._prefix}{name}_v{ES_INDEX_VERSION}"

    def _settings(self) -> dict:
        return {"number_of_shards": 3, "number_of_replicas": self._replicas}

    def _ensure_indices(self) -> None:
        for name, mappings in ES_MAPPINGS.items():
            alias = self.alias(name)
            if self._es.indices.exists_alias(name=alias):
                self._es.indices.put_settings(index=alias, settings={"number_of_replicas": self._replicas})
            elif not self._es.indices.exists(index=alias):   # нова установка
                try:
                    self._es.indices.create(index=self.physical(name), settings=self._settings(),
                                            mappings=mappings, aliases={alias: {}})
                except EsBadRequestError:  # створив паралельний процес
                    pass
            # інакше — індекс старого формату з іменем аліаса: його переносить міграція 004

    def needs_migration(self) -> bool:
        return any(not self._es.indices.exists_alias(name=self.alias(name)) for name in ES_MAPPINGS)

    def migrate_to_versioned(self, pages: Callable[[], Iterator[tuple[list[Designer], list[Collection]]]]) -> dict:
        """Індекс старого формату -> <аліас>_v2 з перемиканням аліаса. Дані беруться з MongoDB."""
        targets = {}
        for name, mappings in ES_MAPPINGS.items():
            if self._es.indices.exists_alias(name=self.alias(name)):
                continue
            target = self.physical(name)
            if self._es.indices.exists(index=target):   # залишок перерваної спроби
                self._es.indices.delete(index=target)
            self._es.indices.create(index=target, settings={**self._settings(), "refresh_interval": "-1"},
                                    mappings=mappings)
            targets[name] = target
        if not targets:
            return {}
        counts = {name: 0 for name in targets}
        for designers, collections in pages():
            self._bulk(designers if "designers" in targets else [],
                       collections if "collections" in targets else [], targets)
            counts["designers"] = counts.get("designers", 0) + (len(designers) if "designers" in targets else 0)
            counts["collections"] = counts.get("collections", 0) + (len(collections) if "collections" in targets else 0)
        for name, target in targets.items():
            self._es.indices.put_settings(index=target, settings={"refresh_interval": "1s"})
            self._es.indices.refresh(index=target)
            actions = [{"add": {"index": target, "alias": self.alias(name)}}]
            if self._es.indices.exists(index=self.alias(name)):
                actions.append({"remove_index": {"index": self.alias(name)}})   # атомарно з add
            self._es.indices.update_aliases(actions=actions)
        return {name: counts.get(name, 0) for name in targets}

    @staticmethod
    def _highlight_query(request: SearchRequestDto) -> dict:
        """Підсвічування без нечіткого пошуку: для кожного документа fuzzy-терміни розгорталися б
        заново (p95 ~500 мс). Точні слова + префікси основ («вишивк*») дають p95 ~60 мс
        і так само підсвічують інші відмінки."""
        should = [{"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS}}]
        should += [{"multi_match": {"query": stem, "type": "phrase_prefix", "fields": ES_SEARCH_FIELDS,
                                    "max_expansions": 20}}
                   for stem in request.stems if len(stem) >= 4]
        return {"bool": {"should": should}}

    def _entity_type(self, index: str) -> str:
        for entity_type, name in ES_INDICES.items():
            if index == self.alias(name) or index.startswith(self.alias(name) + "_v"):
                return entity_type
        return "collection"

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        names = [ES_INDICES[t] for t in request.entity_types if t in ES_INDICES] or list(ES_MAPPINGS)
        response = self._es.search(
            index=",".join(self.alias(n) for n in names),
            # prefix_length=1: перша літера має збігтися — у рази менше варіантів для нечіткого пошуку
            query={"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS,
                                   "fuzziness": "AUTO", "prefix_length": 1, "max_expansions": 20}},
            highlight={"encoder": "html", "pre_tags": ["<mark>"], "post_tags": ["</mark>"],
                       "number_of_fragments": 2, "fragment_size": 160,
                       "fields": {name: {} for name in ES_HIGHLIGHT_FIELDS},
                       "highlight_query": self._highlight_query(request)},
            from_=request.page * request.size, size=request.size, track_total_hits=True,
        )
        if self._log.isEnabledFor(logging.DEBUG):
            self._log.debug("search %r -> %s:%s took %d мс, шардів %d", request.query, response.meta.node.host,
                            response.meta.node.port, response["took"], response["_shards"]["total"])
        hits = []
        for hit in response["hits"]["hits"]:
            source = hit["_source"]
            fragments = [f for name in ES_HIGHLIGHT_FIELDS for f in hit.get("highlight", {}).get(name, [])]
            fallback = source.get("concept_description") or source.get("biography") or ""
            hits.append(SearchHitDto(
                entity_type=self._entity_type(hit["_index"]),
                entity_id=UUID(hit["_id"]),
                title=source.get("title") or source.get("name") or "",
                highlight=" … ".join(fragments) if fragments else html.escape(fallback[:160]),
                score=round(hit["_score"], 3),
            ))
        return SearchResultDto(total=response["hits"]["total"]["value"], hits=hits)

    @staticmethod
    def _collection_document(collection: Collection) -> dict:
        return {"title": collection.title, "concept_description": collection.concept_description,
                "press_release": collection.press_release, "season": collection.season,
                "year": collection.year, "brand_id": str(collection.brand_id)}

    @staticmethod
    def _designer_document(designer: Designer) -> dict:
        return {"name": designer.name, "biography": designer.biography, "style": designer.style}

    def _bulk(self, designers: list[Designer], collections: list[Collection],
              indices: dict[str, str] | None = None, refresh: bool = False) -> None:
        indices = indices or {name: self.alias(name) for name in ES_MAPPINGS}
        actions = [{"_index": indices["designers"], "_id": str(d.id), "_version": d.version,
                    "_version_type": "external_gte", "_source": self._designer_document(d)}
                   for d in designers]
        actions += [{"_index": indices["collections"], "_id": str(c.id), "_version": c.version,
                     "_version_type": "external_gte", "_source": self._collection_document(c)}
                    for c in collections]
        if not actions:
            return
        _, errors = es_bulk(self._es, actions, raise_on_error=False, refresh="wait_for" if refresh else False)
        failed = [e for e in errors if e.get("index", {}).get("status") != 409]   # 409: є новіша версія
        if failed:
            raise RuntimeError(f"Elasticsearch bulk: {len(failed)} помилок, перша: {failed[0]}")

    def index_collection(self, collection: Collection) -> None:
        self._bulk([], [collection])

    def index_designer(self, designer: Designer) -> None:
        self._bulk([designer], [])

    def index_many(self, designers: list[Designer], collections: list[Collection],
                   wait_for_search: bool = False) -> None:
        self._bulk(designers, collections, refresh=wait_for_search)

    def refresh(self) -> None:
        """Робить щойно проіндексовані документи видимими для пошуку (для тестів)."""
        self._es.indices.refresh(index=",".join(self.alias(n) for n in ES_MAPPINGS))

    def delete_from_index(self, entity_type: str, entity_id: UUID) -> None:
        try:
            self._es.delete(index=self.alias(ES_INDICES[entity_type]), id=str(entity_id))
        except EsNotFoundError:
            pass


class ElasticsearchClusterStatusRepository(ClusterStatusRepository):
    """Вузли кластера ES і скільки первинних шардів / реплік індексу на кожному."""
    def __init__(self, client: Elasticsearch, expected_nodes: list[str]):
        # Повтори — на інших вузлах: клієнт ходить по вузлах по колу, і без повторів кожен
        # запит, що потрапив на вимкнений вузол, показував увесь кластер «недоступним»
        self._es = client.options(request_timeout=3, max_retries=max(1, len(expected_nodes) - 1))
        self._expected = expected_nodes

    def status(self) -> list[ClusterComponentDto]:
        try:
            health = self._es.cluster.health()
            nodes = self._es.cat.nodes(format="json", h="name,master,heap.percent")
            shards = self._es.cat.shards(format="json", h="index,shard,prirep,state,node")
        except Exception as error:  # noqa: BLE001
            members = [ReplicaMemberDto(n, node_of(n), "DOWN", False) for n in self._expected]
            return [ClusterComponentDto("elasticsearch", "elasticsearch", "down",
                                        f"кластер не відповідає: {type(error).__name__}", members)]
        per_node: dict[str, dict[str, int]] = defaultdict(lambda: {"p": 0, "r": 0})
        for s in shards:
            if s.get("node") and s["state"] == "STARTED" and not s["index"].startswith("."):
                per_node[s["node"]][s["prirep"]] += 1
        alive = {n["name"]: n for n in nodes}
        members = []
        for name in sorted(set(self._expected) | set(alive)):
            if name in alive:
                counts = per_node[name]
                members.append(ReplicaMemberDto(
                    name, node_of(name), "MASTER" if alive[name]["master"] == "*" else "DATA", True,
                    detail=f"первинних шардів {counts['p']}, реплік {counts['r']}, heap {alive[name]['heap.percent']}%"))
            else:
                members.append(ReplicaMemberDto(name, node_of(name), "DOWN", False))
        color = health["status"]
        status = {"green": "ok", "yellow": "degraded"}.get(color, "down")
        detail = (f"стан {color}: вузлів {health['number_of_nodes']}, активних шардів {health['active_shards']}, "
                  f"непризначених {health['unassigned_shards']}")
        return [ClusterComponentDto("elasticsearch", "elasticsearch", status, detail, members)]


#Redis
def _parse_sentinel_url(url: str) -> tuple[list[tuple[str, int]], str, int]:
    """sentinel://host1:26379,host2:26379/<ім'я master>/<номер БД>"""
    parsed = urlparse(url)
    hosts = []
    for item in parsed.netloc.split(","):
        host, _, port = item.partition(":")
        hosts.append((host, int(port or 26379)))
    parts = [p for p in parsed.path.split("/") if p]
    return hosts, (parts[0] if parts else "mymaster"), int(parts[1]) if len(parts) > 1 else 0


def redis_sentinel(url: str) -> Sentinel | None:
    if not url.startswith("sentinel://"):
        return None
    hosts, _, _ = _parse_sentinel_url(url)
    return Sentinel(hosts, socket_timeout=1.0, sentinel_kwargs={"socket_timeout": 1.0,
                                                                 "socket_connect_timeout": 1.0})


def redis_client(url: str, sentinel: Sentinel | None = None) -> redis.Redis:
    # Короткі тайм-аути: недоступний кеш не має гальмувати пошук
    options = dict(decode_responses=True, socket_timeout=1.0, socket_connect_timeout=1.0,
                   health_check_interval=30)
    if url.startswith("sentinel://"):
        # Адреса master береться в сентинелів при кожному новому з'єднанні: після failover
        # клієнт сам переходить на нового master
        _, master, db = _parse_sentinel_url(url)
        return (sentinel or redis_sentinel(url)).master_for(master, db=db, **options)
    return redis.Redis.from_url(url, **options)


class _RedisRepository:
    def __init__(self, client: redis.Redis):
        self._redis = client
        self._log = logging.getLogger("fashion.db.redis")

    def _timed(self, name: str, started: float) -> None:
        if self._log.isEnabledFor(logging.DEBUG):
            pool = self._redis.connection_pool
            self._log.debug("%s -> %s %.2f мс", name,
                            getattr(pool, "service_name", None) or pool.connection_kwargs.get("host"),
                            (time.perf_counter() - started) * 1000)


class RedisCacheRepository(_RedisRepository, CacheRepository):
    """Кеш не критичний: якщо Redis недоступний, get повертає промах, put нічого не робить."""
    def get(self, key: str) -> dict | None:
        started = time.perf_counter()
        try:
            raw = self._redis.get(key)
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, кеш пропущено: %s", error)
            return None
        self._timed(f"GET {key} ({'hit' if raw else 'miss'})", started)
        return json.loads(raw) if raw else None

    def put(self, key: str, value: dict, ttl_seconds: int = 60) -> None:
        started = time.perf_counter()
        try:
            self._redis.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ttl_seconds)
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, результат не закешовано: %s", error)
            return
        self._timed(f"SET {key}", started)

    def invalidate(self, prefix: str) -> None:
        try:
            keys = list(self._redis.scan_iter(match=f"{prefix}*", count=1000))
            for start in range(0, len(keys), 500):
                self._redis.unlink(*keys[start:start + 500])
        except redis.RedisError as error:
            self._log.warning("Redis недоступний, кеш не скинуто (застаріє за TTL): %s", error)


class RedisSearchLogRepository(_RedisRepository, SearchLogRepository):
    KEY = "stats:searches"
    KEEP = 100

    def record(self, entry: SearchLogEntryDto) -> None:
        try:
            self._redis.pipeline().lpush(self.KEY, json.dumps(asdict(entry), ensure_ascii=False)) \
                .ltrim(self.KEY, 0, self.KEEP - 1).execute()
        except redis.RedisError as error:
            self._log.warning("Статистику пошуку не записано: %s", error)

    def recent(self, limit: int = 20) -> list[SearchLogEntryDto]:
        try:
            rows = self._redis.lrange(self.KEY, 0, limit - 1)
        except redis.RedisError as error:
            self._log.warning("Статистика пошуку недоступна: %s", error)
            return []
        return [SearchLogEntryDto(**json.loads(row)) for row in rows]


class RedisWorkerControlRepository(_RedisRepository, WorkerControlRepository):
    """control:<воркер>:rate — цільова швидкість; stats:<воркер> — лічильники (HINCRBY);
    stats:<воркер>:latency — останні 1000 затримок, мс."""
    LATENCY_KEEP = 1000

    def get_rate(self, worker: str) -> float | None:
        value = self._redis.get(f"control:{worker}:rate")
        return float(value) if value is not None else None

    def set_rate(self, worker: str, rate: float) -> None:
        self._redis.set(f"control:{worker}:rate", rate)

    def add_counters(self, worker: str, values: dict[str, int]) -> None:
        pipeline = self._redis.pipeline()
        for name, value in values.items():
            pipeline.hincrby(f"stats:{worker}", name, value)
        pipeline.execute()

    def counters(self, worker: str) -> dict[str, int]:
        return {k: int(v) for k, v in self._redis.hgetall(f"stats:{worker}").items()}

    def add_latencies(self, worker: str, values_ms: list[float]) -> None:
        key = f"stats:{worker}:latency"
        self._redis.pipeline().lpush(key, *[round(v, 3) for v in values_ms]) \
            .ltrim(key, 0, self.LATENCY_KEEP - 1).execute()

    def latencies(self, worker: str) -> list[float]:
        return [float(v) for v in self._redis.lrange(f"stats:{worker}:latency", 0, -1)]


class RedisClusterStatusRepository(ClusterStatusRepository):
    """Master і репліки — за даними Sentinel; сентинели — пінгом кожного."""
    def __init__(self, sentinel: Sentinel, master: str):
        self._sentinel = sentinel
        self._master = master

    def status(self) -> list[ClusterComponentDto]:
        sentinels = []
        for client in self._sentinel.sentinels:
            host = host_name(client.connection_pool.connection_kwargs.get("host", "?"))
            try:
                client.ping()
                sentinels.append(ReplicaMemberDto(host, node_of(host), "SENTINEL", True))
            except redis.RedisError:
                sentinels.append(ReplicaMemberDto(host, node_of(host), "DOWN", False))
        alive_sentinels = sum(s.healthy for s in sentinels)
        try:
            master_host, master_port = self._sentinel.discover_master(self._master)
            replicas = self._sentinel.discover_slaves(self._master)
        except redis.RedisError as error:
            return [ClusterComponentDto("redis", "redis", "down", f"master не визначено: {error}"[:200], sentinels)]
        master_host = host_name(master_host)
        members = [ReplicaMemberDto(f"{master_host}:{master_port}", node_of(master_host), "master", True)]
        members += [ReplicaMemberDto(f"{host_name(h)}:{p}", node_of(h), "replica", True) for h, p in replicas]
        known = {"redis", "redis-replica"} - {m.host.split(":")[0] for m in members}
        members += [ReplicaMemberDto(f"{h}:6379", node_of(h), "DOWN", False) for h in sorted(known)]
        healthy = all(m.healthy for m in members) and alive_sentinels == len(sentinels)
        detail = (f"master {master_host}, реплік {len(replicas)}, сентинелів {alive_sentinels} з {len(sentinels)} "
                  f"(кворум failover — 2)")
        return [ClusterComponentDto("redis", "redis", "ok" if healthy else "degraded", detail,
                                    members + sentinels)]


class RedisLogStoreRepository(LogStoreRepository):
    """logs:stream — журнал (останні CAPACITY записів), control:log-levels — рівні з інтерфейсу,
    logs:services — час останнього сигналу процесів. Сам не логує, щоб не зациклитись."""
    STREAM = "logs:stream"
    LEVELS = "control:log-levels"
    SERVICES = "logs:services"
    CAPACITY = 50_000

    def __init__(self, client: redis.Redis):
        self._redis = client

    def append(self, service: str, records: list[dict]) -> None:
        pipeline = self._redis.pipeline(transaction=False)
        for r in records:
            pipeline.xadd(self.STREAM, {"t": r["at"], "l": r["level"], "s": service, "n": r["logger"],
                                        "m": r["message"]},
                          maxlen=self.CAPACITY, approximate=True)
        pipeline.hset(self.SERVICES, service, time.time())
        pipeline.execute()

    @staticmethod
    def _entry(raw_id: str, f: dict) -> LogEntryDto:
        return LogEntryDto(id=raw_id, at=float(f.get("t", 0)), level=f.get("l", "INFO"),
                           service=f.get("s", "?"), logger=f.get("n", ""), message=f.get("m", ""))

    def read(self, newer_than: str | None = None, older_than: str | None = None,
             since_ms: int | None = None, count: int = 1000, newest_first: bool = True) -> list[LogEntryDto]:
        if newest_first:
            rows = self._redis.xrevrange(self.STREAM, max=f"({older_than}" if older_than else "+",
                                         min=str(since_ms) if since_ms else "-", count=count)
        else:
            rows = self._redis.xrange(self.STREAM, min=f"({newer_than}" if newer_than else "-",
                                      max="+", count=count)
        return [self._entry(i, f) for i, f in rows]

    def last_id(self) -> str | None:
        rows = self._redis.xrevrange(self.STREAM, count=1)
        return rows[0][0] if rows else None

    def length(self) -> int:
        return int(self._redis.xlen(self.STREAM))

    def capacity(self) -> int:
        return self.CAPACITY

    def levels(self) -> list[LogLevelDto]:
        result = []
        for key, level in self._redis.hgetall(self.LEVELS).items():
            service, _, logger = key.partition("|")
            result.append(LogLevelDto(logger=logger, level=level, service=service))
        return result

    def set_level(self, level: LogLevelDto) -> None:
        self._redis.hset(self.LEVELS, f"{level.service}|{level.logger}", level.level)

    def clear_level(self, logger: str, service: str = "*") -> None:
        self._redis.hdel(self.LEVELS, f"{service}|{logger}")

    def services(self) -> dict[str, float]:
        return {k: float(v) for k, v in self._redis.hgetall(self.SERVICES).items()}
