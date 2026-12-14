# Вихідні адаптери
import html
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields, replace
from uuid import UUID

from elasticsearch import BadRequestError as EsBadRequestError
from elasticsearch import Elasticsearch
from elasticsearch import NotFoundError as EsNotFoundError
from pymongo import ASCENDING, DESCENDING, HASHED, IndexModel, MongoClient
from pymongo.errors import CollectionInvalid, OperationFailure

from fashion.application.dto import (
    CollaborationDto, CollectionFilterDto, SearchHitDto, SearchRequestDto, SearchResultDto,
    ShardDistributionDto, ShardMapResultDto,
)
from fashion.application.ports_out import (
    BrandRepository, CacheRepository, CollectionRepository, DesignerRepository,
    GarmentRepository, RecommendationGraphRepository, RelationGraphRepository,
    SearchIndexRepository, ShardQueryRepository,
)
from fashion.domain.models import SEASONS, Brand, Collection, Designer, Garment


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


class MongoGarmentRepository(_MongoRepository, GarmentRepository):
    collection_name = "garments"
    entity_type = Garment
    default_sort = [("name", ASCENDING)]

    def find_by_collection_id(self, collection_id: UUID) -> list[Garment]:
        return self._find({"collection_id": collection_id})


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
                        shard_client = MongoClient(f"mongodb://{hosts}/?replicaSet={replica_set}",
                                                   uuidRepresentation="standard",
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
class Neo4jRelationRepository(RelationGraphRepository):
    def __init__(self, driver): ...
    def link_designer_to_collection(self, designer_id: UUID, collection_id: UUID) -> None: ...  # :РОЗРОБИВ
    def link_collection_to_brand(self, collection_id: UUID, brand_id: UUID) -> None: ...        # :ПРЕДСТАВЛЕНА_БРЕНДОМ
    def find_collaborations(self, designer_id: UUID) -> list[CollaborationDto]: ...
    def delete_node(self, entity_id: UUID) -> None: ...


class Neo4jRecommendationRepository(RecommendationGraphRepository):
    def __init__(self, driver): ...
    def find_similar_brand_ids(self, brand_id: UUID, limit: int = 5) -> list[UUID]: ...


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

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        indices = [ES_INDICES[t] for t in request.entity_types if t in ES_INDICES] or list(ES_MAPPINGS)
        response = self._es.search(
            index=",".join(indices),
            query={"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS,
                                   "fuzziness": "AUTO"}},
            highlight={"encoder": "html", "pre_tags": ["<mark>"], "post_tags": ["</mark>"],
                       "number_of_fragments": 2, "fragment_size": 160,
                       "fields": {name: {} for name in ES_HIGHLIGHT_FIELDS}},
            from_=request.page * request.size, size=request.size, track_total_hits=True,
        )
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

    def index_collection(self, collection: Collection) -> None:
        self._es.index(index="collections", id=str(collection.id), document={
            "title": collection.title, "concept_description": collection.concept_description,
            "press_release": collection.press_release, "season": collection.season,
            "year": collection.year, "brand_id": str(collection.brand_id),
        })

    def index_designer(self, designer: Designer) -> None:
        self._es.index(index="designers", id=str(designer.id), document={
            "name": designer.name, "biography": designer.biography, "style": designer.style,
        })

    def delete_from_index(self, entity_type: str, entity_id: UUID) -> None:
        try:
            self._es.delete(index=ES_INDICES[entity_type], id=str(entity_id))
        except EsNotFoundError:
            pass


#Redis
class RedisCacheRepository(CacheRepository):
    def __init__(self, client): ...
    def get(self, key: str) -> object | None: ...
    def put(self, key: str, value: object, ttl_seconds: int = 300) -> None: ...
    def invalidate(self, prefix: str) -> None: ...
