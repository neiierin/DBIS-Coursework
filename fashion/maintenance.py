"""Разові службові команди: перебудова індексів, заповнення нових полів у старих даних, запити."""
import logging
import random
from dataclasses import replace

from pymongo import UpdateOne

from fashion.adapters.workers.fake_data import critic_review
from fashion.application.dto import BrandCreateDto, CollectionFilterDto, DesignerCreateDto
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.bootstrap import Application


log = logging.getLogger("fashion.main")


def reindex(app: Application) -> None:
    """Перебудовує моделі читання (Elasticsearch, Neo4j) з MongoDB — джерела істини."""
    if app.search_index is None and app.graph is None:
        log.error("ES_URL і NEO4J_URI не задано — перебудовувати нічого")
        return
    totals = {"designers": 0, "brands": 0, "collections": 0}
    for name, repository in (("designers", app.designer_repository), ("brands", app.brand_repository),
                             ("collections", app.collection_repository)):
        for batch in repository.iterate_all(1000):   # keyset-пагінація: без skip
            app.projector.project(**{name: batch}, strict=True, invalidate_cache=False)
            totals[name] += len(batch)
        log.info("Перебудовано %s: %d", name, totals[name])
    app.projector.invalidate_search_cache()


DATA_COLLECTIONS = ("garments", "collections", "brands", "designers", "projection_outbox")


def clear_data(app: Application) -> None:
    """Видаляє всі дані з MongoDB, Elasticsearch, Neo4j і кешу Redis. Схема лишається:
    шардування, індекси, аліаси ES і журнал міграцій."""
    for name in DATA_COLLECTIONS:
        log.info("MongoDB %s: видалено %d", name, app.db[name].delete_many({}).deleted_count)
    if app.search_index is not None:
        log.info("Elasticsearch: видалено %d", app.search_index.clear())
    if app.graph is not None:
        log.info("Neo4j: видалено вузлів %d", app.graph.clear())
    app.projector.invalidate_search_cache()
    log.info("Базу очищено")


def add_critic_reviews(app: Application, workers: int = 4) -> None:
    """Колекціям, створеним до появи поля, — коментар критика в MongoDB і Elasticsearch.
    Текст залежить лише від id, тож повторний запуск після збою дає той самий результат.
    Версія документа не змінюється: Elasticsearch приймає ту саму версію (external_gte)."""
    from concurrent.futures import ThreadPoolExecutor

    def write(batch: list) -> int:
        app.db.collections.bulk_write([UpdateOne({"_id": c.id, "critic_review": {"$exists": False}},
                                                 {"$set": {"critic_review": c.critic_review}}) for c in batch],
                                      ordered=False)
        if app.search_index is not None:
            app.search_index.index_many([], batch)
        return len(batch)

    total, pending = 0, []
    with ThreadPoolExecutor(workers) as pool:
        for batch in app.collection_repository.iterate_all(1000):
            batch = [replace(c, critic_review=critic_review(random.Random(c.id.int), c.title, c.season, c.year))
                     for c in batch if not c.critic_review]
            if batch:
                pending.append(pool.submit(write, batch))
            while len(pending) >= workers * 2 or (pending and pending[0].done()):
                total += pending.pop(0).result()
                if total % 50_000 < 1000:
                    log.info("Коментарі критиків: %d", total)
        for future in pending:
            total += future.result()
    log.info("Коментарі критиків додано: %d колекцій", total)
    app.projector.invalidate_search_cache()


def add_brand_styles(app: Application, workers: int = 4) -> None:
    """Колекціям, створеним до міграції 008, — копія стилю бренду (brand_style).
    Повторний запуск продовжує з того місця, де зупинився: беруться лише колекції без поля."""
    from concurrent.futures import ThreadPoolExecutor

    styles = {b["_id"]: b["style_category"] for b in app.db.brands.find({}, {"style_category": 1})}

    def write(batch: list) -> int:
        app.db.collections.bulk_write([UpdateOne({"_id": c["_id"]},
                                                 {"$set": {"brand_style": styles.get(c["brand_id"], "")}})
                                       for c in batch], ordered=False)
        return len(batch)

    total, pending, batch = 0, [], []
    with ThreadPoolExecutor(workers) as pool:
        for document in app.db.collections.find({"brand_style": {"$exists": False}}, {"brand_id": 1}):
            batch.append(document)
            if len(batch) == 1000:
                pending.append(pool.submit(write, batch))
                batch = []
            while len(pending) >= workers * 2 or (pending and pending[0].done()):
                total += pending.pop(0).result()
                if total % 100_000 < 1000:
                    log.info("Стиль бренду: %d колекцій", total)
        if batch:
            pending.append(pool.submit(write, batch))
        for future in pending:
            total += future.result()
    log.info("Стиль бренду додано: %d колекцій", total)
    app.projector.invalidate_search_cache()


def run_queries(app: Application) -> None:
    """Виконує кожен запит до MongoDB на наявних даних і пише результат у лог."""
    log.info("=== Кількість документів ===")
    for name in ("designers", "brands", "collections", "garments"):
        log.info("%s: %d", name, app.db[name].count_documents({}))

    collection = next(iter(app.collection_repository.get_all(page=0, size=1)), None)
    if collection is None:
        log.warning("Колекцій немає: спершу запустіть generate")
        return
    brand = app.brand_repository.get_by_id(collection.brand_id)
    designer_id = collection.designer_ids[0]

    log.info("=== Пошук ===")
    log.info("designers.get_all(page=0, size=5): %s",
             [d.name for d in app.designer_repository.get_all(page=0, size=5)])
    log.info("designers.get_by_id(%s): %s", designer_id, app.designer_repository.get_by_id(designer_id))
    log.info("designers.get_by_ids(designer_ids колекції): %s",
             [d.name for d in app.designer_repository.get_by_ids(collection.designer_ids)])
    log.info("brands.find_by_style_category(%r): %d брендів",
             brand.style_category, len(app.brand_repository.find_by_style_category(brand.style_category)))
    log.info("brands.find_by_head_designer_id(%s): %s", brand.head_designer_id,
             [b.name for b in app.brand_repository.find_by_head_designer_id(brand.head_designer_id)])

    by_season_year = CollectionFilterDto(season=collection.season, year=collection.year, size=50)
    log.info("collections.find_by_filter(season=%s, year=%d): %d колекцій", collection.season,
             collection.year, len(app.collection_repository.find_by_filter(by_season_year)))
    by_style = CollectionFilterDto(style=brand.style_category, size=50)
    log.info("collections.find_by_filter(brand_style=%r): %d колекцій",
             brand.style_category, len(app.collections.filter(by_style)))
    log.info("collections.find_by_brand_id(%s): %d колекцій", brand.id,
             len(app.collection_repository.find_by_brand_id(brand.id)))
    log.info("collections.find_by_designer_id(%s): %d колекцій", designer_id,
             len(app.collection_repository.find_by_designer_id(designer_id)))
    log.info("garments.find_by_collection_id(%s): %s", collection.id,
             [g.name for g in app.garment_repository.find_by_collection_id(collection.id)])

    details = app.collection_facade.get_collection(collection.id)
    log.info("CollectionFacade.get_collection: «%s» %s %d, бренд %s, дизайнери %s, моделей одягу %d",
             details.collection.title, details.collection.season, details.collection.year,
             details.brand.name, [d.name for d in details.designers], len(details.garments))

    log.info("=== Запис: створення, оновлення, видалення ===")
    created = app.designers.create(DesignerCreateDto(name="Тимчасовий Дизайнер",
                                                     biography="Запис для перевірки CRUD.",
                                                     style="мінімалізм"))
    log.info("create: %s", created)
    updated = app.designers.update(created.id, DesignerCreateDto(name="Тимчасовий Дизайнер",
                                                                 biography="Біографію оновлено.",
                                                                 style="авангард"))
    log.info("update: %s", updated)
    app.designers.delete(created.id)
    log.info("delete: після видалення get_by_id -> %s", app.designer_repository.get_by_id(created.id))

    log.info("=== Перевірка посилань ===")
    try:
        app.designers.delete(brand.head_designer_id)
    except IntegrityViolationError as error:
        log.info("Видалення головного дизайнера відхилено: %s", error)
    try:
        app.brands.create(BrandCreateDto(name="Без дизайнера", head_designer_id=created.id,
                                         style_category="класика"))
    except NotFoundError as error:
        log.info("Бренд із неіснуючим головним дизайнером відхилено: %s", error)
