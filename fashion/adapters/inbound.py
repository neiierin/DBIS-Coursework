# Вхідні адаптери
import logging
import random
import time
from collections import Counter
from uuid import UUID

from fashion.application.dto import *  # noqa: F401,F403
from fashion.application.ports_in import (
    AnalyticsUseCase, BrandUseCase, CollectionUseCase, DesignerUseCase, GenerationUseCase,
    RecommendationUseCase, SearchUseCase,
)
from fashion.domain.models import SEASONS


#REST-контролери
# Маршрути HTTP прив'язує fashion/adapters/web.py; контролери не залежать від вебфреймворку.
class BrandController:
    def __init__(self, facade: BrandUseCase):
        self._facade = facade

    def create(self, dto: BrandCreateDto) -> BrandDto:                      # POST   /api/brands
        return self._facade.create_brand(dto)

    def get(self, brand_id: UUID) -> BrandDetailsDto:                       # GET    /api/brands/{id}
        return self._facade.get_brand(brand_id)

    def list(self, page: int = 0, size: int = 20) -> list[BrandDto]:        # GET    /api/brands
        return self._facade.list_brands(page, size)

    def update(self, brand_id: UUID, dto: BrandCreateDto) -> BrandDto:      # PUT    /api/brands/{id}
        return self._facade.update_brand(brand_id, dto)

    def delete(self, brand_id: UUID) -> None:                               # DELETE /api/brands/{id}
        self._facade.delete_brand(brand_id)


class DesignerController:
    def __init__(self, facade: DesignerUseCase):
        self._facade = facade

    def create(self, dto: DesignerCreateDto) -> DesignerDto:                # POST   /api/designers
        return self._facade.create_designer(dto)

    def get(self, designer_id: UUID) -> DesignerDetailsDto:                 # GET    /api/designers/{id}
        return self._facade.get_designer(designer_id)

    def list(self, page: int = 0, size: int = 20) -> list[DesignerDto]:     # GET    /api/designers
        return self._facade.list_designers(page, size)

    def update(self, designer_id: UUID, dto: DesignerCreateDto) -> DesignerDto:  # PUT /api/designers/{id}
        return self._facade.update_designer(designer_id, dto)

    def delete(self, designer_id: UUID) -> None:                            # DELETE /api/designers/{id}
        self._facade.delete_designer(designer_id)


class CollectionController:
    def __init__(self, facade: CollectionUseCase):
        self._facade = facade

    def create(self, dto: CollectionCreateDto) -> CollectionDto:            # POST   /api/collections
        return self._facade.create_collection(dto)

    def get(self, collection_id: UUID) -> CollectionDetailsDto:             # GET    /api/collections/{id}
        return self._facade.get_collection(collection_id)

    def filter(self, season: str | None = None, year: int | None = None,    # GET    /api/collections
               style: str | None = None, page: int = 0, size: int = 20) -> list[CollectionDto]:
        return self._facade.filter_collections(
            CollectionFilterDto(season=season or None, year=year, style=style or None,
                                page=page, size=size))

    def update(self, collection_id: UUID, dto: CollectionCreateDto) -> CollectionDto:
        return self._facade.update_collection(collection_id, dto)          # PUT    /api/collections/{id}

    def delete(self, collection_id: UUID) -> None:                          # DELETE /api/collections/{id}
        self._facade.delete_collection(collection_id)

    def add_garment(self, collection_id: UUID, dto: GarmentCreateDto) -> GarmentDto:
        # POST /api/collections/{id}/garments: колекцію визначає шлях запиту, а не тіло
        dto.collection_id = collection_id
        return self._facade.add_garment(dto)

    def delete_garment(self, collection_id: UUID, garment_id: UUID) -> None:
        self._facade.delete_garment(garment_id)                             # DELETE .../garments/{gid}


class SearchController:
    def __init__(self, facade: SearchUseCase):
        self._facade = facade

    def search(self, q: str, page: int = 0, size: int = 20,                 # GET /api/search?q=
               entity_types: list[str] | None = None) -> SearchResultDto:
        return self._facade.search(SearchRequestDto(
            query=q, entity_types=entity_types or ["collection", "designer"], page=page, size=size))


class AnalyticsController:
    def __init__(self, facade: AnalyticsUseCase):
        self._facade = facade

    def materials(self) -> MapReduceResultDto:                              # GET /api/analytics/materials
        return self._facade.garment_material_statistics()

    def distribution(self) -> list[ShardDistributionDto]:                   # GET /api/analytics/distribution
        return self._facade.shard_distribution()


class RecommendationController:
    def __init__(self, facade: RecommendationUseCase): ...
    def for_brand(self, brand_id: UUID) -> RecommendationDto: ...         # GET /api/recommendations/brand/{id}
    def for_collection(self, collection_id: UUID) -> RecommendationDto: ...


#Генератор даних
_FIRST_NAMES = ["Олена", "Андрій", "Марта", "Іван", "Софія", "Тарас", "Ірина", "Богдан", "Анна",
                "Максим", "Дарина", "Остап", "Ліна", "Назар", "Вероніка", "Роман"]
_LAST_NAMES = ["Коваль", "Мельник", "Бондар", "Ткачук", "Шевчук", "Кравець", "Олійник", "Лисенко",
               "Гончар", "Савчук", "Литвин", "Мороз", "Руденко", "Ярош"]
_STYLES = ["мінімалізм", "авангард", "стрітвір", "класика", "бохо", "романтичний", "спортивний",
           "гранж", "футуризм", "етно", "екостиль", "преп"]
_SCHOOLS = ["КНУТД", "Central Saint Martins", "Королівська академія мистецтв в Антверпені",
            "Istituto Marangoni", "Parsons School of Design", "Львівська національна академія мистецтв"]
_CITIES = ["Києві", "Львові", "Харкові", "Одесі", "Парижі", "Мілані", "Лондоні", "Антверпені", "Токіо"]
_THEMES = ["пам'ять про дім", "міська ніч", "морське узбережжя", "архітектура модернізму",
           "народна вишивка", "космос", "тиша гір", "індустріальна спадщина", "сад після дощу",
           "цифровий світ"]
_PALETTES = ["пісочна", "чорно-біла", "пастельна", "землиста", "неонова", "монохромна синя",
             "теплі осінні відтінки", "холодна сіра"]
_BRAND_PREFIXES = ["Atelier", "Maison", "Studio", "House of", "Casa", "Bureau"]
_BRAND_WORDS = ["Lumen", "Verba", "Nord", "Siver", "Kalyna", "Sol", "Ora", "Tysa", "Zoria", "Vesna",
                "Polyn", "Dnipro", "Mlyn", "Hata"]
_TITLE_ADJECTIVES = ["Тихий", "Північний", "Світлий", "Нічний", "Земний", "Срібний", "Вільний",
                     "Кам'яний", "Морський", "Ранковий"]
_TITLE_NOUNS = ["горизонт", "сад", "берег", "вітер", "дім", "ритм", "пейзаж", "простір", "слід",
                "світанок"]
_GARMENT_TYPES = ["сукня", "пальто", "жакет", "штани", "спідниця", "сорочка", "светр", "тренч",
                  "джинси", "топ", "куртка", "костюм"]
_GARMENT_NAMES = ["Аврора", "Ліра", "Мрія", "Віра", "Злата", "Ніка", "Яра", "Дана", "Орест", "Світ"]
_MATERIALS = ["бавовна", "льон", "вовна", "шовк", "кашемір", "денім", "шкіра", "віскоза",
              "перероблений поліестер", "мохер"]

log = logging.getLogger("fashion.generator")


class DataGenerator:
    """Генерує правдоподібні дані й записує їх через GenerationUseCase.

    Бренд посилається на вже створеного дизайнера, колекція — на бренд і дизайнерів,
    модель одягу — на колекцію, тому спершу створюється по одній сутності кожного типу,
    а далі тип обирається випадково з вагами WEIGHTS.
    """
    WEIGHTS = {"designer": 0.10, "brand": 0.05, "collection": 0.25, "garment": 0.60}

    def __init__(self, facade: GenerationUseCase, rate_per_second: float = 5.0,
                 seed: int | None = None):
        self._facade = facade
        self._rate = rate_per_second
        self._random = random.Random(seed)
        self._designer_ids: list[UUID] = []
        self._brands: dict[UUID, str] = {}
        self._collection_ids: list[UUID] = []
        self.created: Counter[str] = Counter()

    def run(self, count: int | None = None) -> None:
        """Генерує count записів (None — без обмеження) з частотою rate_per_second."""
        delay = 1 / self._rate if self._rate > 0 else 0
        started = time.monotonic()
        log.info("Генерація: %s записів, %s записів/с",
                 count if count is not None else "∞", self._rate or "без обмеження")
        generated = 0
        try:
            while count is None or generated < count:
                getattr(self, f"generate_{self._next_kind()}")()
                generated += 1
                if generated % 100 == 0:
                    log.info("Згенеровано %d: %s", generated, dict(self.created))
                if delay:
                    time.sleep(delay)
        finally:
            elapsed = time.monotonic() - started
            log.info("Генерацію завершено: %d записів за %.1f с (%s)",
                     generated, elapsed, dict(self.created))

    def _next_kind(self) -> str:
        if not self._designer_ids:
            return "designer"
        if not self._brands:
            return "brand"
        if not self._collection_ids:
            return "collection"
        kinds, weights = zip(*self.WEIGHTS.items())
        return self._random.choices(kinds, weights)[0]

    def generate_designer(self) -> None:
        r = self._random
        name = f"{r.choice(_FIRST_NAMES)} {r.choice(_LAST_NAMES)}"
        style = r.choice(_STYLES)
        biography = (f"{name}. Стиль: {style}. Освіта: {r.choice(_SCHOOLS)}. "
                     f"Студія у {r.choice(_CITIES)}. Ключова тема робіт — {r.choice(_THEMES)}.")
        designer = self._facade.save_designer(DesignerCreateDto(name=name, biography=biography,
                                                                 style=style))
        self._designer_ids.append(designer.id)
        self.created["designer"] += 1
        log.debug("designer %s %s", designer.id, name)

    def generate_brand(self) -> None:
        r = self._random
        brand = self._facade.save_brand(BrandCreateDto(
            name=f"{r.choice(_BRAND_PREFIXES)} {r.choice(_BRAND_WORDS)}",
            head_designer_id=r.choice(self._designer_ids),
            style_category=r.choice(_STYLES),
        ))
        self._brands[brand.id] = brand.name
        self.created["brand"] += 1
        log.debug("brand %s %s", brand.id, brand.name)

    def generate_collection(self) -> None:
        r = self._random
        brand_id = r.choice(list(self._brands))
        title = f"{r.choice(_TITLE_ADJECTIVES)} {r.choice(_TITLE_NOUNS)}"
        season, year = r.choice(SEASONS), r.randint(2015, 2026)
        theme, style = r.choice(_THEMES), r.choice(_STYLES)
        materials = r.sample(_MATERIALS, 2)
        designer_ids = r.sample(self._designer_ids, r.randint(1, min(3, len(self._designer_ids))))
        collection = self._facade.save_collection(CollectionCreateDto(
            title=title, season=season, year=year,
            concept_description=(f"Колекція «{title}» досліджує тему «{theme}» через стиль «{style}». "
                                 f"Основні матеріали — {materials[0]} і {materials[1]}, "
                                 f"палітра — {r.choice(_PALETTES)}."),
            press_release=(f"{self._brands[brand_id]} представляє колекцію «{title}» сезону "
                           f"{season} {year}. Над колекцією працювали дизайнери: "
                           f"{len(designer_ids)}."),
            video_url=f"https://video.example.com/collections/{r.getrandbits(48):012x}",
            brand_id=brand_id,
            designer_ids=designer_ids,
        ))
        self._collection_ids.append(collection.id)
        self.created["collection"] += 1
        log.debug("collection %s %s", collection.id, title)

    def generate_garment(self) -> None:
        r = self._random
        garment_type = r.choice(_GARMENT_TYPES)
        garment = self._facade.save_garment(GarmentCreateDto(
            collection_id=r.choice(self._collection_ids),
            type=garment_type,
            name=f"{garment_type.capitalize()} «{r.choice(_GARMENT_NAMES)}»",
            material=r.choice(_MATERIALS),
        ))
        self.created["garment"] += 1
        log.debug("garment %s %s", garment.id, garment.name)
