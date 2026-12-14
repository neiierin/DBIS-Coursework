"""HTTP-адаптер: FastAPI-маршрути -> REST-контролери; статичний фронтенд з web_static/.

Повний шлях запиту: браузер -> маршрут FastAPI -> *Controller -> *Facade (UseCase)
-> *Service -> *Repository (порт) -> Mongo*/Elasticsearch-адаптер -> БД і назад.
"""
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from fashion.adapters.inbound import (
    AnalyticsController, BrandController, CollectionController, DesignerController,
    SearchController,
)
from fashion.application.dto import (
    BrandCreateDto, CollectionCreateDto, DesignerCreateDto, GarmentCreateDto,
)
from fashion.application.errors import IntegrityViolationError, NotFoundError
from fashion.domain.models import SEASONS

STATIC_DIR = Path(__file__).parent / "web_static"


def create_app(designers: DesignerController, brands: BrandController,
               collections: CollectionController, search: SearchController | None,
               analytics: AnalyticsController) -> FastAPI:
    app = FastAPI(title="Fashion DBIS", description="Дизайнери, бренди, колекції, моделі одягу")

    @app.exception_handler(NotFoundError)
    async def not_found(_: Request, error: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(IntegrityViolationError)
    async def conflict(_: Request, error: IntegrityViolationError):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.get("/api/meta", response_model=None)
    def meta():
        return {"seasons": list(SEASONS), "search_enabled": search is not None}

    # Дизайнери
    @app.get("/api/designers", response_model=None)
    def list_designers(page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100)):
        return designers.list(page, size)

    @app.get("/api/designers/{designer_id}", response_model=None)
    def get_designer(designer_id: UUID):
        return designers.get(designer_id)

    @app.post("/api/designers", status_code=201, response_model=None)
    def create_designer(dto: DesignerCreateDto):
        return designers.create(dto)

    @app.put("/api/designers/{designer_id}", response_model=None)
    def update_designer(designer_id: UUID, dto: DesignerCreateDto):
        return designers.update(designer_id, dto)

    @app.delete("/api/designers/{designer_id}", status_code=204, response_model=None)
    def delete_designer(designer_id: UUID):
        designers.delete(designer_id)

    # Бренди
    @app.get("/api/brands", response_model=None)
    def list_brands(page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100)):
        return brands.list(page, size)

    @app.get("/api/brands/{brand_id}", response_model=None)
    def get_brand(brand_id: UUID):
        return brands.get(brand_id)

    @app.post("/api/brands", status_code=201, response_model=None)
    def create_brand(dto: BrandCreateDto):
        return brands.create(dto)

    @app.put("/api/brands/{brand_id}", response_model=None)
    def update_brand(brand_id: UUID, dto: BrandCreateDto):
        return brands.update(brand_id, dto)

    @app.delete("/api/brands/{brand_id}", status_code=204, response_model=None)
    def delete_brand(brand_id: UUID):
        brands.delete(brand_id)

    # Колекції та моделі одягу
    @app.get("/api/collections", response_model=None)
    def filter_collections(season: str | None = None, year: int | None = None,
                           style: str | None = None, page: int = Query(0, ge=0),
                           size: int = Query(20, ge=1, le=100)):
        return collections.filter(season, year, style, page, size)

    @app.get("/api/collections/{collection_id}", response_model=None)
    def get_collection(collection_id: UUID):
        return collections.get(collection_id)

    @app.post("/api/collections", status_code=201, response_model=None)
    def create_collection(dto: CollectionCreateDto):
        return collections.create(dto)

    @app.put("/api/collections/{collection_id}", response_model=None)
    def update_collection(collection_id: UUID, dto: CollectionCreateDto):
        return collections.update(collection_id, dto)

    @app.delete("/api/collections/{collection_id}", status_code=204, response_model=None)
    def delete_collection(collection_id: UUID):
        collections.delete(collection_id)

    @app.post("/api/collections/{collection_id}/garments", status_code=201, response_model=None)
    def add_garment(collection_id: UUID, dto: GarmentCreateDto):
        return collections.add_garment(collection_id, dto)

    @app.delete("/api/collections/{collection_id}/garments/{garment_id}", status_code=204,
                response_model=None)
    def delete_garment(collection_id: UUID, garment_id: UUID):
        collections.delete_garment(collection_id, garment_id)

    # Повнотекстовий пошук (Elasticsearch)
    @app.get("/api/search", response_model=None)
    def full_text_search(q: str, page: int = Query(0, ge=0), size: int = Query(20, ge=1, le=100),
                         type: list[str] | None = Query(None)):
        if search is None:
            return JSONResponse(status_code=503, content={"detail": "Elasticsearch не підключено"})
        return search.search(q, page, size, type)

    # Аналітика з усіх шардів (map-reduce)
    @app.get("/api/analytics/materials", response_model=None)
    def material_statistics():
        return analytics.materials()

    @app.get("/api/analytics/distribution", response_model=None)
    def shard_distribution():
        return analytics.distribution()

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
    return app
