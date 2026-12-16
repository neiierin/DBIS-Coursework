"""Спільні фікстури. Інтеграційні тести працюють із живим кластером із docker-compose.yml
(окрема база MongoDB `fashion_test`, після тестів видаляється); запуск:

    docker compose run --rm tests
"""
import os
import random
import string
from uuid import uuid4

import pytest

from fashion.application.dto import BrandDto, CollectionDto, DesignerDto, GarmentDto, GenerationBatchDto


@pytest.fixture(scope="session")
def app():
    from fashion.bootstrap import build_application
    from fashion.settings import Settings
    settings = Settings.from_env()
    settings.mongo_db = os.getenv("TEST_MONGO_DB", "fashion_test")
    settings.background_projection = False   # тести перевіряють ES/Neo4j одразу після save_batch
    if settings.mongo_db == "fashion":
        pytest.exit("Тести не запускаються на робочій базі fashion")
    try:
        application = build_application(settings)
    except Exception as error:  # noqa: BLE001
        pytest.skip(f"Кластер недоступний: {error}")
    yield application
    application.client.drop_database(settings.mongo_db)
    application.close()


@pytest.fixture()
def marker() -> str:
    """Унікальне «слово», якого точно немає в згенерованих текстах."""
    return "zq" + "".join(random.choices(string.ascii_lowercase, k=14))


@pytest.fixture()
def batch_factory(app):
    """Створює зв'язаний пакет (дизайнери -> бренд -> колекція -> моделі одягу) і прибирає його
    з усіх сховищ після тесту."""
    created: list[GenerationBatchDto] = []

    def make(garments: int = 5, designers: int = 2, text: str = "") -> GenerationBatchDto:
        designer_dtos = [DesignerDto(uuid4(), f"Тест Дизайнер {i}", f"Біографія {text}", "мінімалізм")
                         for i in range(designers)]
        brand = BrandDto(uuid4(), "Тестовий бренд", designer_dtos[0].id, "мінімалізм")
        collection = CollectionDto(uuid4(), f"Тестова колекція {text}", "SS", 2026,
                                   f"Концепція {text}", f"Прес-реліз {text}",
                                   "https://video.example.com/test", brand.id,
                                   [d.id for d in designer_dtos])
        garment_dtos = [GarmentDto(uuid4(), collection.id, "сукня", f"Сукня {i}", "льон")
                        for i in range(garments)]
        batch = GenerationBatchDto(designer_dtos, [brand], [collection], garment_dtos)
        created.append(batch)
        return batch

    yield make

    for batch in created:
        for garment in batch.garments:
            app.garment_repository.delete(garment.id)
        for collection in batch.collections:
            app.collection_repository.delete(collection.id)
            app.projector.remove("collection", collection.id)
        for brand in batch.brands:
            app.brand_repository.delete(brand.id)
            app.projector.remove("brand", brand.id)
        for designer in batch.designers:
            app.designer_repository.delete(designer.id)
            app.projector.remove("designer", designer.id)


@pytest.fixture()
def search(app):
    if app.search_facade is None:
        pytest.skip("Elasticsearch не підключено")
    return app.search_facade


@pytest.fixture()
def http(app):
    from fastapi.testclient import TestClient

    from fashion.adapters.web.routes import Controllers, create_app
    web = create_app(Controllers(
        designers=app.designer_controller, brands=app.brand_controller,
        collections=app.collection_controller, search=app.search_controller,
        analytics=app.analytics_controller, recommendations=app.recommendation_controller,
        monitor=app.monitor_controller))
    return TestClient(web)
