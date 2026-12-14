# Вихідні адаптери
import html
import json
import logging
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields, replace
from uuid import UUID

import redis
from elasticsearch import BadRequestError as EsBadRequestError
from elasticsearch import Elasticsearch
from elasticsearch import NotFoundError as EsNotFoundError
from elasticsearch.helpers import bulk as es_bulk
from neo4j import Driver as Neo4jDriver
from neo4j import RoutingControl
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from pymongo import ASCENDING, DESCENDING, HASHED, IndexModel, MongoClient, monitoring
from pymongo.errors import BulkWriteError, CollectionInvalid, OperationFailure

from fashion.application.dto import (
    BrandSimilarityDto, CollaborationDto, CollectionFilterDto, SearchHitDto, SearchLogEntryDto,
    SearchRequestDto, SearchResultDto, ShardDistributionDto, ShardMapResultDto,
)
from fashion.application.errors import DependencyUnavailableError
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, CollectionRepository, DesignerRepository,
    GarmentRepository, RecommendationGraphRepository, RelationGraphRepository,
    SearchIndexRepository, SearchLogRepository, ShardQueryRepository, StorageStatsRepository,
    WorkerControlRepository,
)
from fashion.domain.models import SEASONS, Brand, Collection, Designer, Garment

DUPLICATE_KEY = 11000


#MongoDB
# Клієнт MongoDB треба створювати з uuidRepresentation="standard", щоб UUID зберігались як _id.
class _MongoRepository:
    """Спільна реалізація CrudRepository для MongoDB.

    _id документа = UUID сутності; решта полів документа збігається з полями dataclass-сутності.
    """
    collection_name: str
    entity_type: type
    default_sort: list[tuple[str, int]]

    def __init__(self, db):
        self._collection = db[self.collection_name]

    def _to_document(self, entity) -> dict:
        document = asdict(entity)
        document["_id"] = document.pop("id")
        return document

    def _to_entity(self, document: dict):
        values = {f.name: document[f.name] for f in fields(self.entity_type) if f.name != "id"}
        return self.entity_type(id=document["_id"], **values)

    def _find(self, query: dict, page: int = 0, size: int | None = None) -> list:
        cursor = self._collection.find(query).sort(self.default_sort)
        if size:
            cursor = cursor.skip(page * size).limit(size)
        return [self._to_entity(document) for document in cursor]

    def create(self, entity):
        self._collection.insert_one(self._to_document(entity))
        return entity

    def create_many(self, entities: list) -> int:
        # ordered=False: mongos розсилає частини пакета на шарди паралельно, а дублікат _id
        # (повтор пакета після збою) не зупиняє запис решти документів
        try:
            return len(self._collection.insert_many([self._to_document(e) for e in entities],
                                                    ordered=False).inserted_ids)
        except BulkWriteError as error:
            if any(e.get("code") != DUPLICATE_KEY for e in error.details.get("writeErrors", [])) \
                    or error.details.get("writeConcernErrors"):
                raise
            return error.details.get("nInserted", 0)

    def get_by_id(self, id: UUID):
        document = self._collection.find_one({"_id": id})
        return self._to_entity(document) if document else None

    def get_by_ids(self, ids: list[UUID]) -> list:
        return self._find({"_id": {"$in": list(ids)}})

    def get_all(self, page: int = 0, size: int = 20) -> list:
        return self._find({}, page, size)

    def update(self, id: UUID, entity):
        updated = replace(entity, id=id)
        result = self._collection.replace_one({"_id": id}, self._to_document(updated))
        if result.matched_count == 0:
            raise LookupError(f"{self.entity_type.__name__} {id} not found")
        return updated

    def delete(self, id: UUID) -> None:
        self._collection.delete_one({"_id": id})


class MongoDesignerRepository(_MongoRepository, DesignerRepository):
    collection_name = "designers"
    entity_type = Designer
    default_sort = [("name", ASCENDING)]


class MongoBrandRepository(_MongoRepository, BrandRepository):
    collection_name = "brands"
    entity_type = Brand
    default_sort = [("name", ASCENDING)]

    def find_by_style_category(self, style_category: str) -> list[Brand]:
        return self._find({"style_category": style_category})

    def find_by_head_designer_id(self, designer_id: UUID) -> list[Brand]:
        return self._find({"head_designer_id": designer_id})


class MongoCollectionRepository(_MongoRepository, CollectionRepository):
    collection_name = "collections"
    entity_type = Collection
    default_sort = [("year", DESCENDING), ("title", ASCENDING)]

    def find_by_filter(self, f: CollectionFilterDto,
                       brand_ids: list[UUID] | None = None) -> list[Collection]:
        query: dict = {}
        if f.season:
            query["season"] = f.season
        if f.year is not None:
            query["year"] = f.year
        if brand_ids is not None:
            query["brand_id"] = {"$in": brand_ids}
        return self._find(query, f.page, f.size)

    def find_by_brand_id(self, brand_id: UUID) -> list[Collection]:
        return self._find({"brand_id": brand_id})

    def find_by_designer_id(self, designer_id: UUID) -> list[Collection]:
        # designer_ids — масив: умова збігається, якщо дизайнер є серед його елементів
        return self._find({"designer_ids": designer_id})

    def sample_ids(self, count: int) -> list[UUID]:
        return [d["_id"] for d in self._collection.aggregate([{"$sample": {"size": count}},
                                                              {"$project": {"_id": 1}}])]


class MongoGarmentRepository(_MongoRepository, GarmentRepository):
    collection_name = "garments"
    entity_type = Garment
    default_sort = [("name", ASCENDING)]

    def find_by_collection_id(self, collection_id: UUID) -> list[Garment]:
        return self._find({"collection_id": collection_id})


class MongoStorageStatsRepository(StorageStatsRepository):
    """estimatedDocumentCount: лічильник з метаданих кожного шарду, без сканування документів."""
    COLLECTIONS = ("designers", "brands", "collections", "garments")

    def __init__(self, db):
        self._db = db

    def document_counts(self) -> dict[str, int]:
        return {name: self._db[name].estimated_document_count() for name in self.COLLECTIONS}


class MongoCommandLogger(monitoring.CommandListener):
    """DEBUG-трасування: кожна команда MongoDB, вузол, що відповів, і час відповіді."""
    def __init__(self):
        self._log = logging.getLogger("fashion.db.mongo")
        self._targets: dict[int, str] = {}   # request_id -> база.колекція (є лише в started)

    def started(self, event):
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


def mongo_client(uri: str, **options) -> MongoClient:
    """Клієнт MongoDB: UUID зберігаються як _id (standard), трасування — лише на рівні DEBUG."""
    listeners = [MongoCommandLogger()] if logging.getLogger("fashion.db.mongo").isEnabledFor(logging.DEBUG) else []
    return MongoClient(uri, uuidRepresentation="standard", event_listeners=listeners, **options)


# Схема документів ($jsonSchema) та індекси MongoDB
_UUID = {"bsonType": "binData"}
_TEXT = {"bsonType": "string"}
_NAME = {"bsonType": "string", "minLength": 1}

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
        },
    },
    "garments": {
        "bsonType": "object",
        "required": ["_id", "collection_id", "type", "name", "material"],
        "properties": {"_id": _UUID, "collection_id": _UUID, "type": _NAME, "name": _NAME,
                       "material": _NAME},
    },
}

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
    ],
    "garments": [IndexModel([("collection_id", ASCENDING), ("name", ASCENDING)],
                            name="collection_name")],
}


# Ключі шардування: див. розділ «Шардинг» у docs/report.md
# collections — хешований _id: картка колекції (get_by_id) іде на один шард, дані рівномірні.
# garments    — хешований collection_id: усі моделі колекції на одному шарді,
#               тому find_by_collection_id не опитує всі шарди.
# designers, brands — малі довідники, не шардуються (живуть на первинному шарді бази).
MONGO_SHARD_KEYS: dict[str, list[tuple[str, str]]] = {
    "collections": [("_id", HASHED)],
    "garments": [("collection_id", HASHED)],
}


def is_sharded_cluster(client: MongoClient) -> bool:
    return client.admin.command("hello").get("msg") == "isdbgrid"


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


class MongoShardQueryRepository(ShardQueryRepository):
    """Запити безпосередньо до кожного шарду (в обхід mongos) — map-фаза map-reduce."""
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
                                                    serverSelectionTimeoutMS=10_000)
                        shards.append((shard["_id"], hosts, shard_client))
                    self._shard_clients = shards
                else:  # окремий mongod: увесь набір даних — один «шард»
                    host, port = self._client.address
                    self._shard_clients = [("standalone", f"{host}:{port}", self._client)]
            return self._shard_clients

    def _map_on_shard(self, shard: str, host: str, client: MongoClient) -> ShardMapResultDto:
        started = time.perf_counter()
        counts: dict[str, dict[str, int]] = defaultdict(dict)
        documents = 0
        for row in client[self._db_name]["garments"].aggregate(self.MAP_PIPELINE):
            counts[row["_id"]["material"]][row["_id"]["type"]] = row["count"]
            documents += row["count"]
        elapsed_ms = (time.perf_counter() - started) * 1000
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


def init_mongo_schema(db) -> None:
    """Створює колекції з валідатором схеми та індекси; повторний виклик безпечний."""
    existing = set(db.list_collection_names())
    for name, schema in MONGO_SCHEMAS.items():
        validator = {"$jsonSchema": schema}
        if name in existing:
            db.command("collMod", name, validator=validator)
        else:
            try:
                db.create_collection(name, validator=validator)
            except CollectionInvalid:  # паралельно створив інший процес
                db.command("collMod", name, validator=validator)
        db[name].create_indexes(MONGO_INDEXES[name])


#Neo4j
# Вузли зберігають лише id і поля, потрібні для обходу та підписів; повні картки — у MongoDB.
NEO4J_SCHEMA = [
    "CREATE CONSTRAINT designer_id IF NOT EXISTS FOR (d:Designer) REQUIRE d.id IS UNIQUE",
    "CREATE CONSTRAINT brand_id IF NOT EXISTS FOR (b:Brand) REQUIRE b.id IS UNIQUE",
    "CREATE CONSTRAINT collection_id IF NOT EXISTS FOR (c:Collection) REQUIRE c.id IS UNIQUE",
    "CREATE INDEX brand_style IF NOT EXISTS FOR (b:Brand) ON (b.style_category)",
]
NEO4J_LABELS = {"designer": "Designer", "brand": "Brand", "collection": "Collection"}

_SAVE_DESIGNERS = """
UNWIND $rows AS row
MERGE (d:Designer {id: row.id})
SET d.name = row.name, d.style = row.style
"""
_SAVE_BRANDS = """
UNWIND $rows AS row
MERGE (b:Brand {id: row.id})
SET b.name = row.name, b.style_category = row.style_category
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
SET c.title = row.title, c.season = row.season, c.year = row.year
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
    for statement in NEO4J_SCHEMA:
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
    def save_graph(self, designers: list[Designer], brands: list[Brand],
                   collections: list[Collection]) -> None:
        if designers:
            self._query("save designers", _SAVE_DESIGNERS, write=True, rows=[
                {"id": str(d.id), "name": d.name, "style": d.style} for d in designers])
        if brands:
            self._query("save brands", _SAVE_BRANDS, write=True, rows=[
                {"id": str(b.id), "name": b.name, "style_category": b.style_category,
                 "head_designer_id": str(b.head_designer_id)} for b in brands])
        if collections:
            self._query("save collections", _SAVE_COLLECTIONS, write=True, rows=[
                {"id": str(c.id), "title": c.title, "season": c.season, "year": c.year,
                 "brand_id": str(c.brand_id), "designer_ids": [str(i) for i in c.designer_ids]}
                for c in collections])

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


#Elasticsearch
ES_INDICES = {"collection": "collections", "designer": "designers"}
ES_SETTINGS = {"number_of_shards": 3, "number_of_replicas": 0}  # один вузол: репліки ніде розмістити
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


class ElasticsearchSearchRepository(SearchIndexRepository):
    def __init__(self, client: Elasticsearch):
        self._es = client
        for index, mappings in ES_MAPPINGS.items():
            if not self._es.indices.exists(index=index):
                try:
                    self._es.indices.create(index=index, settings=ES_SETTINGS, mappings=mappings)
                except EsBadRequestError:  # створив паралельний процес
                    pass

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

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        indices = [ES_INDICES[t] for t in request.entity_types if t in ES_INDICES] or list(ES_MAPPINGS)
        response = self._es.search(
            index=",".join(indices),
            # prefix_length=1: перша літера має збігтися — у рази менше варіантів для нечіткого пошуку
            query={"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS,
                                   "fuzziness": "AUTO", "prefix_length": 1, "max_expansions": 20}},
            highlight={"encoder": "html", "pre_tags": ["<mark>"], "post_tags": ["</mark>"],
                       "number_of_fragments": 2, "fragment_size": 160,
                       "fields": {name: {} for name in ES_HIGHLIGHT_FIELDS},
                       "highlight_query": self._highlight_query(request)},
            from_=request.page * request.size, size=request.size, track_total_hits=True,
        )
        log = logging.getLogger("fashion.db.elasticsearch")
        if log.isEnabledFor(logging.DEBUG):
            log.debug("search %r -> %s:%s took %d мс, шардів %d", request.query, response.meta.node.host,
                      response.meta.node.port, response["took"], response["_shards"]["total"])
        entity_types = {index: entity_type for entity_type, index in ES_INDICES.items()}
        hits = []
        for hit in response["hits"]["hits"]:
            source = hit["_source"]
            fragments = [f for name in ES_HIGHLIGHT_FIELDS for f in hit.get("highlight", {}).get(name, [])]
            fallback = source.get("concept_description") or source.get("biography") or ""
            hits.append(SearchHitDto(
                entity_type=entity_types[hit["_index"]],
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

    def index_collection(self, collection: Collection) -> None:
        self._es.index(index="collections", id=str(collection.id),
                       document=self._collection_document(collection))

    def index_designer(self, designer: Designer) -> None:
        self._es.index(index="designers", id=str(designer.id),
                       document=self._designer_document(designer))

    def index_many(self, designers: list[Designer], collections: list[Collection]) -> None:
        actions = [{"_index": "designers", "_id": str(d.id), "_source": self._designer_document(d)}
                   for d in designers]
        actions += [{"_index": "collections", "_id": str(c.id), "_source": self._collection_document(c)}
                    for c in collections]
        if actions:
            es_bulk(self._es, actions)  # помилка будь-якого документа -> виняток -> повтор пакета

    def refresh(self) -> None:
        """Робить щойно проіндексовані документи видимими для пошуку (для тестів)."""
        self._es.indices.refresh(index=",".join(ES_MAPPINGS))

    def delete_from_index(self, entity_type: str, entity_id: UUID) -> None:
        try:
            self._es.delete(index=ES_INDICES[entity_type], id=str(entity_id))
        except EsNotFoundError:
            pass


#Redis
def redis_client(url: str) -> redis.Redis:
    # Короткі тайм-аути: недоступний кеш не має гальмувати пошук
    return redis.Redis.from_url(url, decode_responses=True, socket_timeout=1.0,
                                socket_connect_timeout=1.0, health_check_interval=30)


class _RedisRepository:
    def __init__(self, client: redis.Redis):
        self._redis = client
        self._log = logging.getLogger("fashion.db.redis")

    def _timed(self, name: str, started: float) -> None:
        if self._log.isEnabledFor(logging.DEBUG):
            self._log.debug("%s -> %s %.2f мс", name,
                            self._redis.connection_pool.connection_kwargs.get("host"),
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
