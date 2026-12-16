"""ORM-шар (MongoEngine): класи-документи, які описують схему колекцій MongoDB у коді.

Що дає ORM у цьому проєкті:
  * схема й перевірка даних у Python — тип, обов'язковість, мінімальна довжина, перелік сезонів,
    формат URL — ще до запиту в БД (ValidationError -> HTTP 422);
  * побудова запитів через QuerySet (`CollectionDocument.objects(season="SS").order_by("-year")`)
    замість ручних словників фільтрів;
  * перетворення документ <-> об'єкт (UUID, списки, значення за замовчуванням).

Чого ORM не робить, і чому:
  * індекси та $jsonSchema створюють міграції (fashion/adapters/storage/migrations.py), а не ORM
    (auto_create_index=False): побудова індексу на сотнях тисяч документів не повинна
    запускатися неявно при першому запиті;
  * MongoEngine 0.29 не підтримує сесій, тож запис усередині транзакцій (і пакетний запис
    генератора) іде через колекцію драйвера: документ перевіряє ORM (validate), перетворює
    в BSON теж ORM (to_mongo), а виконує драйвер — з сесією транзакції.

Доменні сутності (fashion/domain/models.py) від ORM не залежать: мапінг сутність <-> документ
живе тут, в адаптері, як і належить гексагональній архітектурі.
"""
from dataclasses import fields
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import mongoengine
from mongoengine import DateTimeField, Document, IntField, ListField, StringField, UUIDField

from fashion.domain.models import SEASONS, Brand, Collection, Designer, Garment

ALIAS = "default"

UK_COLLATION = {"locale": "uk"}   # сортування імен за українською абеткою (І після И, а не перед А)


def _now() -> datetime:
    return datetime.now(timezone.utc)


_COMMON_META = {
    "strict": False,              # службові поля (_ref_writes) і поля з майбутніх версій схеми не заважають
    "auto_create_index": False,   # індекси — у міграціях
}


class DesignerDocument(Document):
    meta = {**_COMMON_META, "collection": "designers"}
    id = UUIDField(primary_key=True, binary=True)
    name = StringField(required=True, min_length=1)
    biography = StringField(required=True)
    style = StringField(required=True, min_length=1)
    version = IntField(min_value=1, default=1)
    created_at = DateTimeField(default=_now)   # лише в БД (порядок «спершу нові»), не в домені


class BrandDocument(Document):
    meta = {**_COMMON_META, "collection": "brands"}
    id = UUIDField(primary_key=True, binary=True)
    name = StringField(required=True, min_length=1)
    head_designer_id = UUIDField(required=True, binary=True)
    style_category = StringField(required=True, min_length=1)
    version = IntField(min_value=1, default=1)
    created_at = DateTimeField(default=_now)


class CollectionDocument(Document):
    meta = {**_COMMON_META, "collection": "collections"}
    id = UUIDField(primary_key=True, binary=True)
    title = StringField(required=True, min_length=1)
    season = StringField(required=True, choices=SEASONS)
    year = IntField(required=True, min_value=1900, max_value=2100)
    concept_description = StringField(required=True)
    press_release = StringField(required=True)
    video_url = StringField(required=True, regex=r"^https?://")
    brand_id = UUIDField(required=True, binary=True)
    designer_ids = ListField(UUIDField(binary=True), required=True)
    critic_review = StringField(default="")
    brand_style = StringField(default="")
    version = IntField(min_value=1, default=1)


class GarmentDocument(Document):
    meta = {**_COMMON_META, "collection": "garments"}
    id = UUIDField(primary_key=True, binary=True)
    collection_id = UUIDField(required=True, binary=True)
    type = StringField(required=True, min_length=1)
    name = StringField(required=True, min_length=1)
    material = StringField(required=True, min_length=1)
    version = IntField(min_value=1, default=1)


DOCUMENTS: dict[type, type[Document]] = {
    Designer: DesignerDocument,
    Brand: BrandDocument,
    Collection: CollectionDocument,
    Garment: GarmentDocument,
}


def to_document(entity) -> Document:
    """Сутність -> документ ORM (ще не збережений)."""
    document_class = DOCUMENTS[type(entity)]
    return document_class(**{f.name: getattr(entity, f.name) for f in fields(entity)})


def to_entity(document: Document, entity_type: type):
    """Документ ORM -> доменна сутність. Списки ORM (BaseList стежить за змінами документа)
    перетворюються на звичайні list: сутність не залежить від ORM, а dataclasses.asdict
    не вміє створювати BaseList."""
    values = {}
    for f in fields(entity_type):
        value = getattr(document, f.name)
        values[f.name] = list(value) if isinstance(value, list) else value
    return entity_type(**values)


def connect(uri: str, db_name: str, **client_options):
    """Реєструє підключення ORM і повертає його MongoClient — той самий клієнт використовують
    міграції, транзакції та адміністративні запити (один пул з'єднань на процес)."""
    mongoengine.disconnect(ALIAS)
    options = dict(client_options)
    # MongoEngine за замовчуванням ставить read_preference=PRIMARY і так перекриває параметр
    # readPreference з URI. Передаємо явно те, що задано в URI.
    query = parse_qs(urlparse(uri).query)
    if "readPreference" in query and "readPreference" not in options:
        options["readPreference"] = query["readPreference"][0]
    if "readPreference" in options:
        from pymongo.read_preferences import read_pref_mode_from_name, make_read_preference
        options["read_preference"] = make_read_preference(
            read_pref_mode_from_name(options.pop("readPreference")), None)
    mongoengine.connect(db=db_name, alias=ALIAS, host=uri, uuidRepresentation="standard", **options)
    return mongoengine.get_connection(ALIAS)
