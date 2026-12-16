"""MongoDB: репозиторії дизайнерів, брендів, колекцій, моделей одягу і черги проєкцій."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import UUID

import mongoengine
from pymongo import ReturnDocument
from pymongo.client_session import ClientSession
from pymongo.errors import BulkWriteError, DuplicateKeyError, PyMongoError

from fashion.adapters.storage import orm
from fashion.adapters.storage.mongo import SESSION
from fashion.application.dto import CollectionFilterDto, OutboxEntryDto
from fashion.application.errors import (
    ConcurrentModificationError, DuplicateIdError, NotFoundError, ValidationFailedError,
)
from fashion.application.ports_out import (
    BrandRepository, CollectionRepository, DesignerRepository, GarmentRepository, ProjectionOutboxRepository,
)
from fashion.domain.models import Brand, Collection, Designer, Garment


DUPLICATE_KEY = 11000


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
        return SESSION.get()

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

    def find_by_filter(self, f: CollectionFilterDto) -> list[Collection]:
        queryset = self.document.objects
        if f.style:
            queryset = queryset.filter(brand_style=f.style)
        if f.season:
            queryset = queryset.filter(season=f.season)
        if f.year is not None:
            queryset = queryset.filter(year=f.year)
        return self._list(queryset, f.page, f.size)

    def set_brand_style(self, brand_id: UUID, style: str) -> int:
        result = self._collection.update_many({"brand_id": brand_id, "brand_style": {"$ne": style}},
                                              {"$set": {"brand_style": style}}, session=self._session())
        return result.modified_count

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
        }, session=SESSION.get())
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
