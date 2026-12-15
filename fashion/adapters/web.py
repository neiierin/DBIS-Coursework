"""HTTP-адаптер: FastAPI-маршрути -> REST-контролери; статичний фронтенд з web_static/.

Повний шлях запиту: браузер -> маршрут FastAPI -> *Controller -> *Facade (UseCase)
-> *Service -> *Repository (порт) -> адаптер MongoDB / Elasticsearch / Neo4j / Redis -> БД і назад.
"""
import logging
import os
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from elastic_transport import ConnectionError as EsConnectionError
from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pymongo.errors import ConnectionFailure, PyMongoError
from redis import RedisError

from fashion.adapters.inbound import (
    AnalyticsController, BrandController, ClusterController, CollectionController,
    DesignerController, LogController, MonitorController, RecommendationController, SearchController,
)
from fashion.application.dto import (
    BrandCreateDto, CollectionCreateDto, DesignerCreateDto, GarmentCreateDto, LogLevelDto, LogQueryDto,
)
from fashion.application.errors import (
    ConcurrentModificationError, DependencyUnavailableError, IntegrityViolationError, NotFoundError,
    ValidationFailedError,
)
from fashion.domain.models import SEASON_LABELS

STATIC_DIR = Path(__file__).parent / "web_static"
log = logging.getLogger("fashion.web")

DOCUMENT_VALIDATION_FAILURE = 121
SLOW_REQUEST_MS = 2000   # повільніші запити — попередження в журналі
# HostUnreachable, HostNotFound, ShutdownInProgress, NetworkTimeout, NotWritablePrimary,
# FailedToSatisfyReadPreference, PrimarySteppedDown, NotPrimaryNoSecondaryOk, ...
MONGO_UNAVAILABLE_CODES = {6, 7, 89, 91, 133, 189, 262, 9001, 10107, 11600, 11602, 13435, 13436}


@dataclass
class Controllers:
    designers: DesignerController
    brands: BrandController
    collections: CollectionController
    search: SearchController | None
    analytics: AnalyticsController
    recommendations: RecommendationController
    monitor: MonitorController | None
    cluster: ClusterController | None = None
    logs: LogController | None = None


def _version(if_match: str | None) -> int | None:
    """If-Match: "3" або W/"3" -> 3. Без заголовка — оновлення без перевірки версії."""
    if not if_match or if_match.strip() == "*":
        return None
    match = re.fullmatch(r'\s*(?:W/)?"?(\d+)"?\s*', if_match)
    if not match:
        raise ValueError("If-Match має містити версію документа, наприклад \"3\"")
    return int(match.group(1))


def _etag(response: Response, version: int):
    response.headers["ETag"] = f'"{version}"'


class RatesRequest(BaseModel):
    generator: float | None = None
    reader: float | None = None


class LogLevelBody(BaseModel):
    logger: str
    level: str
    service: str = "*"


def create_app(c: Controllers) -> FastAPI:
    app = FastAPI(title="МОДА11", description="Модні бренди та дизайнери: колекції, моделі одягу")
    served_by = os.getenv("HOSTNAME") or socket.gethostname()

    @app.middleware("http")
    async def served_by_header(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Served-By"] = served_by   # який вебвузол відповів (за балансувальником)
        path = request.url.path
        if path.startswith("/api/") and not path.startswith("/api/logs"):   # опитування журналу не логуємо
            ms = (time.perf_counter() - started) * 1000
            line = ("%s %s -> %d за %.0f мс", request.method, path, response.status_code, ms)
            if response.status_code >= 500:
                log.error(*line)
            elif ms > SLOW_REQUEST_MS:
                log.warning(line[0] + " (повільно)", *line[1:])
            elif response.status_code >= 400:
                log.info(*line)
            else:
                log.debug(*line)
        return response

    @app.exception_handler(ConcurrentModificationError)
    async def precondition_failed(_: Request, error: ConcurrentModificationError):
        return JSONResponse(status_code=412, content={"detail": str(error), "current_version": error.actual})

    @app.exception_handler(ValidationFailedError)
    async def invalid(_: Request, error: ValidationFailedError):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(NotFoundError)
    async def not_found(_: Request, error: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(IntegrityViolationError)
    async def conflict(_: Request, error: IntegrityViolationError):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(DependencyUnavailableError)
    async def unavailable(_: Request, error: DependencyUnavailableError):
        return JSONResponse(status_code=503, content={"detail": str(error)})

    # Збої сховищ: недоступний шард / вузол -> 503 (спробуйте пізніше), а не «внутрішня помилка» 500
    @app.exception_handler(PyMongoError)
    async def mongo_error(_: Request, error: PyMongoError):
        code = getattr(error, "code", None)
        if code == DOCUMENT_VALIDATION_FAILURE:
            return JSONResponse(status_code=422, content={"detail": f"Документ не пройшов $jsonSchema: {error}"})
        if isinstance(error, ConnectionFailure) or code in MONGO_UNAVAILABLE_CODES:
            log.error("MongoDB недоступна: %s", error)
            return JSONResponse(status_code=503, content={"detail": "Частина сховища MongoDB тимчасово "
                                                                    f"недоступна (шард/вузол): {error}"})
        log.exception("Помилка MongoDB")
        return JSONResponse(status_code=500, content={"detail": str(error)})

    @app.exception_handler(EsConnectionError)
    async def es_error(_: Request, error: EsConnectionError):
        log.error("Elasticsearch недоступний: %s", error)
        return JSONResponse(status_code=503, content={"detail": "Пошук тимчасово недоступний"})

    @app.exception_handler(RedisError)
    async def redis_error(_: Request, error: RedisError):
        log.error("Redis недоступний: %s", error)
        return JSONResponse(status_code=503, content={"detail": "Панель керування тимчасово недоступна (Redis)"})

    @app.get("/api/meta", response_model=None)
    def meta():
        return {"seasons": list(SEASON_LABELS), "season_labels": SEASON_LABELS,
                "search_enabled": c.search is not None, "monitor_enabled": c.monitor is not None,
                "logs_enabled": c.logs is not None, "served_by": served_by}

    # Дизайнери
    @app.get("/api/designers", response_model=None)
    def list_designers(page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100),
                       order: str = Query("new", pattern="^(new|name)$")):
        return c.designers.list(page, size, order)

    @app.get("/api/designers/{designer_id}", response_model=None)
    def get_designer(designer_id: UUID, response: Response):
        details = c.designers.get(designer_id)
        _etag(response, details.designer.version)
        return details

    @app.post("/api/designers", status_code=201, response_model=None)
    def create_designer(dto: DesignerCreateDto):
        return c.designers.create(dto)

    @app.put("/api/designers/{designer_id}", response_model=None)
    def update_designer(designer_id: UUID, dto: DesignerCreateDto, response: Response,
                        if_match: str | None = Header(None)):
        updated = c.designers.update(designer_id, dto, _version(if_match))
        _etag(response, updated.version)
        return updated

    @app.delete("/api/designers/{designer_id}", status_code=204, response_model=None)
    def delete_designer(designer_id: UUID, if_match: str | None = Header(None)):
        c.designers.delete(designer_id, _version(if_match))

    # Бренди
    @app.get("/api/brands", response_model=None)
    def list_brands(page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100),
                    order: str = Query("new", pattern="^(new|name)$")):
        return c.brands.list(page, size, order)

    @app.get("/api/brands/{brand_id}", response_model=None)
    def get_brand(brand_id: UUID, response: Response):
        details = c.brands.get(brand_id)
        _etag(response, details.brand.version)
        return details

    @app.get("/api/brands/{brand_id}/recommendations", response_model=None)
    def brand_recommendations(brand_id: UUID):
        return c.recommendations.for_brand(brand_id)

    @app.post("/api/brands", status_code=201, response_model=None)
    def create_brand(dto: BrandCreateDto):
        return c.brands.create(dto)

    @app.put("/api/brands/{brand_id}", response_model=None)
    def update_brand(brand_id: UUID, dto: BrandCreateDto, response: Response,
                     if_match: str | None = Header(None)):
        updated = c.brands.update(brand_id, dto, _version(if_match))
        _etag(response, updated.version)
        return updated

    @app.delete("/api/brands/{brand_id}", status_code=204, response_model=None)
    def delete_brand(brand_id: UUID, if_match: str | None = Header(None)):
        c.brands.delete(brand_id, _version(if_match))

    # Колекції та моделі одягу
    @app.get("/api/collections", response_model=None)
    def filter_collections(season: str | None = None, year: int | None = None,
                           style: str | None = None, page: int = Query(0, ge=0),
                           size: int = Query(20, ge=1, le=100)):
        return c.collections.filter(season, year, style, page, size)

    @app.get("/api/collections/{collection_id}", response_model=None)
    def get_collection(collection_id: UUID, response: Response):
        details = c.collections.get(collection_id)
        _etag(response, details.collection.version)
        return details

    @app.post("/api/collections", status_code=201, response_model=None)
    def create_collection(dto: CollectionCreateDto):
        return c.collections.create(dto)

    @app.put("/api/collections/{collection_id}", response_model=None)
    def update_collection(collection_id: UUID, dto: CollectionCreateDto, response: Response,
                          if_match: str | None = Header(None)):
        updated = c.collections.update(collection_id, dto, _version(if_match))
        _etag(response, updated.version)
        return updated

    @app.delete("/api/collections/{collection_id}", status_code=204, response_model=None)
    def delete_collection(collection_id: UUID, if_match: str | None = Header(None)):
        c.collections.delete(collection_id, _version(if_match))

    @app.post("/api/collections/{collection_id}/garments", status_code=201, response_model=None)
    def add_garment(collection_id: UUID, dto: GarmentCreateDto):
        return c.collections.add_garment(collection_id, dto)

    @app.delete("/api/collections/{collection_id}/garments/{garment_id}", status_code=204,
                response_model=None)
    def delete_garment(collection_id: UUID, garment_id: UUID, if_match: str | None = Header(None)):
        c.collections.delete_garment(collection_id, garment_id, _version(if_match))

    @app.get("/api/garments/{garment_id}", response_model=None)
    def get_garment(garment_id: UUID):
        return c.recommendations.garment(garment_id)

    # Повнотекстовий пошук (Redis -> Elasticsearch)
    @app.get("/api/search", response_model=None)
    def full_text_search(q: str = "", page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100),
                         type: list[str] | None = Query(None)):
        if c.search is None:
            return JSONResponse(status_code=503, content={"detail": "Elasticsearch не підключено"})
        return c.search.search(q, page, size, type)

    # Аналітика з усіх шардів (map-reduce)
    @app.get("/api/analytics/materials", response_model=None)
    def material_statistics():
        return c.analytics.materials()

    @app.get("/api/analytics/distribution", response_model=None)
    def shard_distribution():
        return c.analytics.distribution()

    # Панель керування: швидкості генератора і фонового читання, статистика
    def monitor_or_503():
        if c.monitor is None:
            return JSONResponse(status_code=503, content={"detail": "Redis не підключено"})
        return None

    @app.get("/api/monitor/stats", response_model=None)
    def monitor_stats():
        return monitor_or_503() or c.monitor.stats()

    @app.get("/api/monitor/rates", response_model=None)
    def get_rates():
        return monitor_or_503() or c.monitor.get_rates()

    @app.put("/api/monitor/rates", response_model=None)
    def set_rates(body: RatesRequest):
        if (unavailable_response := monitor_or_503()) is not None:
            return unavailable_response
        try:
            return c.monitor.set_rates(body.generator, body.reader)
        except ValueError as error:
            return JSONResponse(status_code=422, content={"detail": str(error)})

    # Стан реплік усіх сховищ
    @app.get("/api/cluster", response_model=None)
    def cluster_status():
        if c.cluster is None:
            return JSONResponse(status_code=503, content={"detail": "Стан кластера недоступний"})
        return c.cluster.status()

    # Журнал подій усіх процесів: пошук, живе оновлення (after=<id>), рівні логерів
    def logs_or_503():
        if c.logs is None:
            return JSONResponse(status_code=503, content={"detail": "Журнал недоступний: Redis не підключено"})
        return None

    @app.get("/api/logs", response_model=None)
    def search_logs(q: str = "", regex: bool = False, level: list[str] | None = Query(None),
                    service: list[str] | None = Query(None), logger: str = "",
                    since: float | None = Query(None, gt=0), after: str | None = None,
                    before: str | None = None, limit: int = Query(200, ge=1, le=1000)):
        if (unavailable_response := logs_or_503()) is not None:
            return unavailable_response
        for stream_id in (after, before):
            if stream_id and not re.fullmatch(r"\d+-\d+", stream_id):
                raise ValueError("after/before — id запису журналу виду 1734250000000-0")
        return c.logs.search(LogQueryDto(text=q, regex=regex, levels=level or [], services=service or [],
                                         logger=logger, since_seconds=since, after_id=after,
                                         before_id=before, limit=limit))

    @app.get("/api/logs/settings", response_model=None)
    def log_settings():
        return logs_or_503() or c.logs.settings()

    @app.put("/api/logs/levels", response_model=None)
    def set_log_level(body: LogLevelBody):
        return logs_or_503() or c.logs.set_level(LogLevelDto(body.logger, body.level, body.service))

    @app.delete("/api/logs/levels", response_model=None)
    def reset_log_level(logger: str, service: str = "*"):
        return logs_or_503() or c.logs.reset_level(logger, service)

    @app.exception_handler(ValueError)
    async def bad_value(_: Request, error: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(error)})

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
    return app
