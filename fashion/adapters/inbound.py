# Вхідні адаптери
import logging
import random
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from fashion.application.dto import (
    DesignerCardDto, BrandCreateDto, BrandDetailsDto, BrandDto, ClusterStatusDto, CollectionCreateDto,
    CollectionDetailsDto, CollectionDto, CollectionFilterDto, DesignerCreateDto,
    DesignerDetailsDto, DesignerDto, GarmentCreateDto, GarmentDetailsDto, GarmentDto,
    GenerationBatchDto, LogLevelDto, LogQueryDto, LogSearchResultDto, LogSettingsDto,
    MapReduceResultDto, MonitorStatsDto, RecommendationDto, SearchRequestDto, SearchResultDto,
    ShardDistributionDto, WorkerRatesDto,
)
from fashion.application.errors import NotFoundError, ValidationFailedError
from fashion.application.ports_in import (
    AnalyticsUseCase, BrandUseCase, ClusterUseCase, CollectionUseCase, DesignerUseCase, GenerationUseCase,
    LogUseCase, MonitoringUseCase, RecommendationUseCase, SearchUseCase, WorkerUseCase,
)
from fashion.domain.models import SEASON_LABELS, SEASONS


#REST-контролери
# Маршрути HTTP прив'язує fashion/adapters/web.py; контролери не залежать від вебфреймворку.
class BrandController:
    def __init__(self, facade: BrandUseCase):
        self._facade = facade

    def create(self, dto: BrandCreateDto) -> BrandDto:                      # POST   /api/brands
        return self._facade.create_brand(dto)

    def get(self, brand_id: UUID) -> BrandDetailsDto:                       # GET    /api/brands/{id}
        return self._facade.get_brand(brand_id)

    def list(self, page: int = 0, size: int = 20, order: str = "new") -> list[BrandDto]:  # GET /api/brands
        return self._facade.list_brands(page, size, order)

    # PUT /api/brands/{id}; version — із заголовка If-Match (оптимістичне блокування)
    def update(self, brand_id: UUID, dto: BrandCreateDto, version: int | None = None) -> BrandDto:
        return self._facade.update_brand(brand_id, dto, version)

    def delete(self, brand_id: UUID, version: int | None = None) -> None:   # DELETE /api/brands/{id}
        self._facade.delete_brand(brand_id, version)


class DesignerController:
    def __init__(self, facade: DesignerUseCase):
        self._facade = facade

    def create(self, dto: DesignerCreateDto) -> DesignerDto:                # POST   /api/designers
        return self._facade.create_designer(dto)

    def get(self, designer_id: UUID) -> DesignerDetailsDto:                 # GET    /api/designers/{id}
        return self._facade.get_designer(designer_id)

    def list(self, page: int = 0, size: int = 20, order: str = "new") -> list[DesignerCardDto]:
        return self._facade.list_designers(page, size, order)

    def update(self, designer_id: UUID, dto: DesignerCreateDto,            # PUT /api/designers/{id}
               version: int | None = None) -> DesignerDto:
        return self._facade.update_designer(designer_id, dto, version)

    def delete(self, designer_id: UUID, version: int | None = None) -> None:  # DELETE /api/designers/{id}
        self._facade.delete_designer(designer_id, version)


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

    def update(self, collection_id: UUID, dto: CollectionCreateDto,
               version: int | None = None) -> CollectionDto:               # PUT    /api/collections/{id}
        return self._facade.update_collection(collection_id, dto, version)

    def delete(self, collection_id: UUID, version: int | None = None) -> None:  # DELETE /api/collections/{id}
        self._facade.delete_collection(collection_id, version)              # разом з моделями одягу

    def add_garment(self, collection_id: UUID, dto: GarmentCreateDto) -> GarmentDto:
        # POST /api/collections/{id}/garments: колекцію визначає шлях запиту, а не тіло
        dto.collection_id = collection_id
        return self._facade.add_garment(dto)

    def delete_garment(self, collection_id: UUID, garment_id: UUID,       # DELETE .../garments/{gid}
                       version: int | None = None) -> None:
        self._facade.delete_garment(garment_id, version)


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
    def __init__(self, facade: RecommendationUseCase):
        self._facade = facade

    def for_brand(self, brand_id: UUID) -> RecommendationDto:               # GET /api/brands/{id}/recommendations
        return self._facade.recommend_for_brand(brand_id)

    def garment(self, garment_id: UUID) -> GarmentDetailsDto:               # GET /api/garments/{id}
        return self._facade.garment_card(garment_id)


class MonitorController:
    def __init__(self, facade: MonitoringUseCase):
        self._facade = facade

    def stats(self) -> MonitorStatsDto:                                     # GET /api/monitor/stats
        return self._facade.stats()

    def get_rates(self) -> WorkerRatesDto:                                  # GET /api/monitor/rates
        return self._facade.get_rates()

    def set_rates(self, generator: float | None, reader: float | None) -> WorkerRatesDto:
        return self._facade.set_rates(generator, reader)                    # PUT /api/monitor/rates


class ClusterController:
    def __init__(self, facade: ClusterUseCase):
        self._facade = facade

    def status(self) -> ClusterStatusDto:                                   # GET /api/cluster
        return self._facade.cluster_status()


class LogController:
    def __init__(self, facade: LogUseCase):
        self._facade = facade

    def search(self, query: LogQueryDto) -> LogSearchResultDto:            # GET /api/logs
        return self._facade.search_logs(query)

    def settings(self) -> LogSettingsDto:                                   # GET /api/logs/settings
        return self._facade.log_settings()

    def set_level(self, level: LogLevelDto) -> LogSettingsDto:              # PUT /api/logs/levels
        return self._facade.set_log_level(level)

    def reset_level(self, logger: str, service: str = "*") -> LogSettingsDto:  # DELETE /api/logs/levels
        return self._facade.reset_log_level(logger, service)


#Генератор даних
# Ім'я + по батькові + прізвище: 2 × 40 × 30 × 82 ≈ 197 000 різних поєднань
# (раніше 22 × 18 = 396 — на 300 тис. дизайнерів кожне ім'я повторювалось ≈800 разів)
_FEMALE_NAMES = ["Олена", "Марта", "Софія", "Ірина", "Анна", "Дарина", "Ліна", "Вероніка", "Христина",
                 "Уляна", "Зоряна", "Оксана", "Наталія", "Тетяна", "Юлія", "Катерина", "Ольга", "Мар'яна",
                 "Галина", "Людмила", "Соломія", "Ярина", "Злата", "Мирослава", "Богдана", "Леся",
                 "Василина", "Надія", "Віра", "Любов", "Олеся", "Аліна", "Діана", "Єва", "Інна", "Лілія",
                 "Поліна", "Таїсія", "Устина", "Емілія"]
_MALE_NAMES = ["Андрій", "Іван", "Тарас", "Богдан", "Максим", "Остап", "Назар", "Роман", "Данило",
               "Ярослав", "Мирон", "Олег", "Петро", "Микола", "Василь", "Сергій", "Олександр", "Юрій",
               "Віктор", "Володимир", "Михайло", "Степан", "Дмитро", "Павло", "Олексій", "Євген", "Ігор",
               "Антон", "Артем", "Захар", "Святослав", "Орест", "Лук'ян", "Марко", "Тимофій", "Кирило",
               "Всеволод", "Гліб", "Ілля", "Нестор"]
_PATRONYMICS = [("Іванович", "Іванівна"), ("Петрович", "Петрівна"), ("Андрійович", "Андріївна"),   # (ч., ж.)
                ("Олегович", "Олегівна"), ("Миколайович", "Миколаївна"), ("Васильович", "Василівна"),
                ("Сергійович", "Сергіївна"), ("Олександрович", "Олександрівна"), ("Юрійович", "Юріївна"),
                ("Вікторович", "Вікторівна"), ("Володимирович", "Володимирівна"),
                ("Михайлович", "Михайлівна"), ("Степанович", "Степанівна"), ("Богданович", "Богданівна"),
                ("Тарасович", "Тарасівна"), ("Романович", "Романівна"), ("Ярославович", "Ярославівна"),
                ("Дмитрович", "Дмитрівна"), ("Григорович", "Григорівна"), ("Остапович", "Остапівна"),
                ("Павлович", "Павлівна"), ("Олексійович", "Олексіївна"), ("Євгенович", "Євгенівна"),
                ("Ігорович", "Ігорівна"), ("Максимович", "Максимівна"), ("Антонович", "Антонівна"),
                ("Леонідович", "Леонідівна"), ("Анатолійович", "Анатоліївна"),
                ("Валерійович", "Валеріївна"), ("Федорович", "Федорівна")]
_LAST_NAMES = ["Коваль", "Мельник", "Бондар", "Ткачук", "Шевчук", "Кравець", "Олійник", "Лисенко",   # не змінюються за родом
               "Гончар", "Савчук", "Литвин", "Мороз", "Руденко", "Ярош", "Кушнір", "Захарченко",
               "Павлюк", "Гнатюк", "Шевченко", "Бойко", "Ткаченко", "Кравченко", "Коваленко", "Бондаренко",
               "Олійченко", "Марченко", "Поліщук", "Левченко", "Клименко", "Петренко", "Мельничук",
               "Гаврилюк", "Кузьменко", "Пономаренко", "Вакуленко", "Демченко", "Костенко", "Лук'яненко",
               "Тимошенко", "Харченко", "Сидоренко", "Остапчук", "Романюк", "Семенюк", "Дячук", "Мартинюк",
               "Стасюк", "Федорук", "Юрчук", "Головко", "Довженко", "Зінченко", "Іваненко", "Карпенко",
               "Лозенко", "Мазур", "Назаренко", "Онищук", "Приходько", "Рибак", "Скрипник", "Тесля",
               "Усенко", "Филипчук", "Хоменко", "Цимбал", "Чорновол", "Шаповал", "Щербак", "Яковенко",
               "Білик", "Вовк", "Гуцул", "Дорош", "Жук", "Заєць", "Кобзар", "Лелека", "Нечай", "Сірко",
               "Верес", "Панчук"]


def person_name(r: random.Random) -> tuple[str, bool]:
    """Повне ім'я «Ім'я По батькові Прізвище» і чи це жінка (для «дизайнер»/«дизайнерка»)."""
    female = r.random() < 0.5
    first = r.choice(_FEMALE_NAMES if female else _MALE_NAMES)
    patronymic = r.choice(_PATRONYMICS)[1 if female else 0]
    return f"{first} {patronymic} {r.choice(_LAST_NAMES)}", female
_STYLES = ["мінімалізм", "авангард", "стрітвір", "класика", "бохо", "романтичний", "спортивний",
           "гранж", "футуризм", "етно", "екостиль", "преп"]
_SCHOOLS = ["КНУТД", "Central Saint Martins", "Королівська академія мистецтв в Антверпені",
            "Istituto Marangoni", "Parsons School of Design", "Львівська національна академія мистецтв"]
_CITIES = ["Києві", "Львові", "Харкові", "Одесі", "Парижі", "Мілані", "Лондоні", "Антверпені", "Токіо",
           "Копенгагені"]
_SHOWS = ["Ukrainian Fashion Week", "Paris Fashion Week", "Milan Fashion Week", "London Fashion Week",
          "Copenhagen Fashion Week", "Lviv Fashion Week"]
_THEMES = ["пам'ять про дім", "міська ніч", "морське узбережжя", "архітектура модернізму",
           "народна вишивка", "космос", "тиша гір", "індустріальна спадщина", "сад після дощу",
           "цифровий світ", "степ на світанку", "бабусина скриня", "вінтажний кінематограф",
           "карпатський фольклор"]
_PALETTES = ["пісочна", "чорно-біла", "пастельна", "землиста", "неонова", "монохромна синя",
             "теплі осінні відтінки", "холодна сіра", "оливково-рожева"]
_TECHNIQUES = ["ручна вишивка", "плісирування", "деконструкція крою", "печворк", "лазерна перфорація",
               "натуральне фарбування", "ткацтво на верстаті", "апсайклінг вінтажних тканин"]
_SILHOUETTES = ["оверсайз", "приталений силует", "А-силует", "багатошаровість", "чіткі плечі",
                "вільні драпування"]
_AWARDS = ["Fashion Scout Ukraine", "LVMH Prize (півфінал)", "Best Young Designer UFW",
           "Woolmark Prize (номінація)", "Vogue Ukraine Talents"]
_BRAND_PREFIXES = ["Atelier", "Maison", "Studio", "House of", "Casa", "Bureau", "Label", "Workshop",
                   "Collective", "Projekt", "Edition", "Salon"]
_BRAND_WORDS = ["Lumen", "Verba", "Nord", "Siver", "Kalyna", "Sol", "Ora", "Tysa", "Zoria", "Vesna",
                "Polyn", "Dnipro", "Mlyn", "Hata", "Ruta", "Bereh", "Iskra", "Lada", "Hory", "Stepy",
                "Vyshnia", "Lelia", "Svit", "Dzvin", "Volia", "Mriia", "Krona", "Lys", "Topol", "Yasen",
                "Oliia", "Zlato", "Sriblo", "Pole", "Nebo", "Rika", "Hai", "Luh", "Sad",
                "Ozero", "Kvit", "Barva", "Rosa", "Inei", "Svitanok", "Pryboi", "Hrim", "Viter", "Lileia",
                "Dub", "Bilyi", "Holub", "Zhuravel", "Sokil", "Kalyta", "Mak", "Chaika", "Zhyto", "Kozak"]
_BRAND_SUFFIXES = ["Couture", "Studio", "Atelier", "& Co", "Lab", "Line", "Wear", "Kyiv", "Lviv",
                   "Odesa", "Paris", "Milano"]
_TRANSLIT = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ie",
                           "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l",
                           "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
                           "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "",
                           "ю": "iu", "я": "ia", "'": ""})


def make_brand_name(r: random.Random) -> str:
    """Назва бренду в одному з п'яти шаблонів: ≈6 800 різних (раніше 6 × 18 = 108)."""
    word, other = r.sample(_BRAND_WORDS, 2)
    surname = r.choice(_LAST_NAMES).lower().translate(_TRANSLIT).capitalize()
    return r.choice([
        f"{r.choice(_BRAND_PREFIXES)} {word}",            # Maison Kalyna
        f"{word} {r.choice(_BRAND_SUFFIXES)}",            # Kalyna Couture
        f"{word} {other}",                                # Nord Vesna
        f"{r.choice(_BRAND_PREFIXES)} {surname}",         # Atelier Kovalenko
        f"{surname} {r.choice(_BRAND_SUFFIXES)}",         # Kovalenko Studio
    ])
_TITLE_ADJECTIVES = ["Тихий", "Північний", "Світлий", "Нічний", "Земний", "Срібний", "Вільний",
                     "Кам'яний", "Морський", "Ранковий", "Лляний", "Степовий", "Оксамитовий",
                     "Туманний", "Золотий", "Міський", "Дикий", "Прозорий", "Глибокий", "Теплий",
                     "Весняний", "Гірський", "Сонячний", "Останній"]
_TITLE_NOUNS = ["горизонт", "сад", "берег", "вітер", "дім", "ритм", "пейзаж", "простір", "слід",
                "світанок", "орнамент", "силует", "сон", "острів", "маршрут", "архів", "кадр",
                "вогонь", "лабіринт", "сезон", "шепіт", "ландшафт", "контур", "спогад"]
_TITLE_TAILS = ["", "", "", "після дощу", "у місті", "на світанку", "№ 2", "№ 3", "без кордонів",
                "з минулого", "над морем", "на півночі", "у русі", "вдома", "серед степу", "і тиша"]
_GARMENT_TYPES = ["сукня", "пальто", "жакет", "штани", "спідниця", "сорочка", "светр", "тренч",
                  "джинси", "топ", "куртка", "костюм"]
_GARMENT_NAMES = ["Аврора", "Ліра", "Мрія", "Віра", "Злата", "Ніка", "Яра", "Дана", "Орест", "Світ",
                  "Мавка", "Леля"]
_MATERIALS = ["бавовна", "льон", "вовна", "шовк", "кашемір", "денім", "шкіра", "віскоза",
              "перероблений поліестер", "мохер"]

log = logging.getLogger("fashion.generator")


class _Recent:
    """Кільцевий буфер останніх id: генератор посилається лише на нещодавні сутності,
    тож пам'ять не росте навіть за години роботи на 5000 записів/с."""
    def __init__(self, size: int = 20_000):
        self._items: list = []
        self._size = size
        self._next = 0

    def add(self, item) -> None:
        if len(self._items) < self._size:
            self._items.append(item)
        else:
            self._items[self._next] = item
            self._next = (self._next + 1) % self._size

    def choice(self, r: random.Random):
        return self._items[r.randrange(len(self._items))]

    def sample(self, r: random.Random, k: int) -> list:
        return [self._items[i] for i in r.sample(range(len(self._items)), k)]

    def __len__(self) -> int:
        return len(self._items)


class DataGenerator:
    """Генерує правдоподібні дані за темою «Модні бренди та дизайнери» і пише їх пакетами.

    Швидкість (записів/с) — або фіксована (CLI `generate --rate`), або читається щопівсекунди
    з панелі керування (`generator`, через WorkerUseCase -> Redis), тож її можна міняти з UI
    від 10 до 5000 без перезапуску. Пакет, який не вдалося записати, повторюється до успіху:
    id призначаються тут, запис ідемпотентний, дані не губляться і не дублюються.
    """
    WEIGHTS = {"designer": 0.10, "brand": 0.05, "collection": 0.25, "garment": 0.60}
    TICK_SECONDS = 0.1
    MAX_BATCH = 2000
    UNLIMITED_BATCH = 500
    CONTROL_POLL_SECONDS = 0.5
    REPORT_SECONDS = 1.0

    def __init__(self, facade: GenerationUseCase, rate_per_second: float = 5.0,
                 seed: int | None = None, workers: WorkerUseCase | None = None):
        self._facade = facade
        self._rate = rate_per_second
        self._workers = workers
        self._random = random.Random(seed)
        self._designer_ids = _Recent()
        self._without_collections = deque(maxlen=20_000)   # нові дизайнери, ще без колекцій
        self._brands = _Recent()          # (id, назва)
        self._collection_ids = _Recent()
        self.created: Counter[str] = Counter()
        self._unreported: Counter[str] = Counter()

    # --- цикл генерації ---
    def run(self, count: int | None = None, controlled: bool = False,
            stop: threading.Event | None = None) -> int:
        """count=None — без обмеження. controlled=True — швидкість з панелі керування,
        0 = пауза; інакше rate_per_second, 0 = без затримки."""
        stop = stop or threading.Event()
        rate = self._current_rate(controlled)
        log.info("Генерація: %s записів, швидкість %s", count if count is not None else "∞",
                 "з панелі керування" if controlled else (f"{rate}/с" if rate else "без обмеження"))
        generated, produced = 0, 0
        window_start = last_poll = last_report = started = time.monotonic()
        try:
            while not stop.is_set() and (count is None or generated < count):
                now = time.monotonic()
                if controlled and now - last_poll >= self.CONTROL_POLL_SECONDS:
                    last_poll = now
                    new_rate = self._current_rate(controlled, rate)
                    if new_rate != rate:
                        log.info("Швидкість генератора: %s -> %s записів/с", rate, new_rate)
                        rate, window_start, produced = new_rate, now, 0
                if now - last_report >= self.REPORT_SECONDS:
                    last_report = now
                    self._report()

                if controlled and rate <= 0:          # пауза
                    stop.wait(self.CONTROL_POLL_SECONDS)
                    continue
                if rate <= 0:                         # без обмеження
                    n = self.UNLIMITED_BATCH
                else:
                    due = rate * (now - window_start) - produced
                    if due < 1:
                        stop.wait(min(self.TICK_SECONDS, (1 - due) / rate))
                        continue
                    n = min(int(due), self.MAX_BATCH)
                if count is not None:
                    n = min(n, count - generated)

                batch = self._build_batch(n)
                if not self._save_with_retry(batch, stop):
                    break
                generated += n
                produced += n
                if generated // 1000 != (generated - n) // 1000:
                    log.info("Згенеровано %d: %s", generated, dict(self.created))
                # Відстаємо більш ніж на секунду (БД не встигає) — не наздоганяємо сплеском
                if rate > 0 and rate * (time.monotonic() - window_start) - produced > rate:
                    window_start, produced = time.monotonic(), 0
        finally:
            self._report()
            elapsed = time.monotonic() - started
            log.info("Генерацію завершено: %d записів за %.1f с (%s)", generated, elapsed,
                     dict(self.created))
        return generated

    def _current_rate(self, controlled: bool, fallback: float | None = None) -> float:
        if not controlled:
            return self._rate
        try:
            rate = self._workers.target_rate("generator") if self._workers else None
        except Exception as error:  # noqa: BLE001 — Redis недоступний: лишаємо попередню швидкість
            log.warning("Швидкість з панелі керування недоступна: %s", error)
            return fallback if fallback is not None else 0.0
        if rate is None:
            return fallback if fallback is not None else self._rate
        return rate

    def _save_with_retry(self, batch: GenerationBatchDto, stop: threading.Event) -> bool:
        delay, attempt = 0.5, 0
        while True:
            try:
                self._facade.save_batch(batch)
                self._unreported["generated"] += batch.size()
                self._unreported["batches"] += 1
                if attempt:
                    log.info("Пакет із %d записів записано з %d-ї спроби", batch.size(), attempt + 1)
                return True
            except (NotFoundError, ValidationFailedError) as error:
                # Пакет посилається на сутність, яку щойно видалили через API (транзакція це
                # помітила й відкотилася), — повтор не допоможе: пакет відкидається цілком
                log.warning("Пакет із %d записів відхилено: %s", batch.size(), error)
                self._unreported["rejected"] += batch.size()
                return True
            except Exception as error:  # noqa: BLE001 — збій будь-якої БД: пакет не губимо
                attempt += 1
                if attempt == 1:
                    self._unreported["failed"] += batch.size()
                # Перші спроби — WARNING: вибори первинного вузла (≈10 с) — штатна ситуація, пакет
                # буде дописано. ERROR — коли повтори тривають довше (≈15 с+): це вже справжня відмова
                log.log(logging.ERROR if attempt > 4 else logging.WARNING,
                        "Пакет із %d записів не записано (спроба %d): %s. Повтор через %.1f с",
                        batch.size(), attempt, error, delay)
                self._report()
                if stop.wait(delay):
                    log.warning("Зупинка під час повтору: пакет із %d записів не записано", batch.size())
                    return False
                delay = min(delay * 2, 10.0)

    def _report(self) -> None:
        if not self._workers or not self._unreported:
            return
        try:
            self._workers.report("generator", dict(self._unreported))
            self._unreported.clear()
        except Exception as error:  # noqa: BLE001 — статистика не важливіша за запис
            log.warning("Статистику генератора не передано: %s", error)

    # --- побудова пакета ---
    def _build_batch(self, n: int) -> GenerationBatchDto:
        batch = GenerationBatchDto()
        for _ in range(n):
            getattr(self, f"_generate_{self._next_kind()}")(batch)
        return batch

    def _next_kind(self) -> str:
        if not self._designer_ids:
            return "designer"
        if not self._brands:
            return "brand"
        if not self._collection_ids:
            return "collection"
        kinds, weights = zip(*self.WEIGHTS.items())
        return self._random.choices(kinds, weights)[0]

    def _generate_designer(self, batch: GenerationBatchDto) -> None:
        r = self._random
        name, female = person_name(r)
        style = r.choice(_STYLES)
        biography = (
            f"{name} — {'дизайнерка' if female else 'дизайнер'} у стилі «{style}». Навчання: {r.choice(_SCHOOLS)}. "
            f"Власна студія у {r.choice(_CITIES)} з {r.randint(2005, 2024)} року. "
            f"Ключова тема робіт — {r.choice(_THEMES)}; улюблена техніка — {r.choice(_TECHNIQUES)}. "
            f"Покази на {r.choice(_SHOWS)}, відзнака {r.choice(_AWARDS)}."
        )
        designer = DesignerDto(id=uuid4(), name=name, biography=biography, style=style)
        batch.designers.append(designer)
        self._designer_ids.add(designer.id)
        self._without_collections.append(designer.id)
        self.created["designer"] += 1

    def _generate_brand(self, batch: GenerationBatchDto) -> None:
        r = self._random
        brand = BrandDto(id=uuid4(), name=make_brand_name(r),
                         head_designer_id=self._designer_ids.choice(r),
                         style_category=r.choice(_STYLES))
        batch.brands.append(brand)
        self._brands.add((brand.id, brand.name))
        self.created["brand"] += 1

    def _generate_collection(self, batch: GenerationBatchDto) -> None:
        r = self._random
        brand_id, brand_name = self._brands.choice(r)
        title = f"{r.choice(_TITLE_ADJECTIVES)} {r.choice(_TITLE_NOUNS)} {r.choice(_TITLE_TAILS)}".strip()
        season, year = r.choice(SEASONS), r.randint(2015, 2026)
        theme, style = r.choice(_THEMES), r.choice(_STYLES)
        materials = r.sample(_MATERIALS, 2)
        designer_ids = self._designer_ids.sample(r, r.randint(1, min(3, len(self._designer_ids))))
        if self._without_collections:   # кожен новий дизайнер отримує хоча б одну колекцію
            first = self._without_collections.popleft()
            designer_ids = [first] + [d for d in designer_ids if d != first][:2]
        concept = (
            f"Колекція «{title}» досліджує тему «{theme}» через стиль «{style}». "
            f"Основні матеріали — {materials[0]} і {materials[1]}, палітра — {r.choice(_PALETTES)}. "
            f"Силует: {r.choice(_SILHOUETTES)}; техніка: {r.choice(_TECHNIQUES)}."
        )
        press_release = (
            f"{brand_name} представляє колекцію «{title}» сезону {SEASON_LABELS[season]} {year} "
            f"на {r.choice(_SHOWS)}. Над колекцією працювали дизайнери: {len(designer_ids)}. "
            f"Покази відбулися в {r.choice(_CITIES)}."
        )
        collection = CollectionDto(
            id=uuid4(), title=title, season=season, year=year, concept_description=concept,
            press_release=press_release,
            video_url=f"https://video.example.com/shows/{r.getrandbits(48):012x}",
            brand_id=brand_id, designer_ids=designer_ids,
        )
        batch.collections.append(collection)
        self._collection_ids.add(collection.id)
        self.created["collection"] += 1

    def _generate_garment(self, batch: GenerationBatchDto) -> None:
        r = self._random
        garment_type = r.choice(_GARMENT_TYPES)
        batch.garments.append(GarmentDto(
            id=uuid4(), collection_id=self._collection_ids.choice(r), type=garment_type,
            name=f"{garment_type.capitalize()} «{r.choice(_GARMENT_NAMES)}»",
            material=r.choice(_MATERIALS),
        ))
        self.created["garment"] += 1


#Фонове («тіньове») читання
class ShadowReader:
    """Імітує відвідувачів: відкриває картки колекцій (MongoDB) і брендів (MongoDB + Neo4j)
    з частотою, яку задає панель керування. Повтори не перевищують ~10% (вимога — до 20%):
    нові id беруться випадковою вибіркою з БД, повтор — з уже прочитаних у цьому раунді."""
    TICK_SECONDS = 0.05
    CONTROL_POLL_SECONDS = 0.5
    REPORT_SECONDS = 1.0
    REPEAT_PROBABILITY = 0.10
    MAX_REPEAT_SHARE = 0.20
    BRAND_SHARE = 0.3
    SAMPLE_SIZE = 500

    def __init__(self, collections: CollectionUseCase, brands: BrandUseCase, workers: WorkerUseCase,
                 threads: int = 16, seed: int | None = None):
        self._collections = collections
        self._brands = brands
        self._workers = workers
        self._threads = threads
        self._random = random.Random(seed)
        self._lock = threading.Lock()
        self._fresh: list[UUID] = []
        self._seen: list[UUID] = []
        self._seen_set: set[UUID] = set()
        self._brand_ids: list[UUID] = []
        self._counters: Counter[str] = Counter()
        self._latencies: list[float] = []
        self._in_flight = 0
        self._log = logging.getLogger("fashion.reader")

    def run(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        pool = ThreadPoolExecutor(max_workers=self._threads, thread_name_prefix="reader")
        rate, done = 0.0, 0
        window_start = last_poll = last_report = time.monotonic() - self.CONTROL_POLL_SECONDS
        self._log.info("Фоновий читач запущено (%d потоків)", self._threads)
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now - last_poll >= self.CONTROL_POLL_SECONDS:
                    last_poll = now
                    new_rate = self._target_rate(rate)
                    if new_rate != rate:
                        self._log.info("Швидкість читання: %s -> %s читань/с", rate, new_rate)
                        rate, window_start, done = new_rate, now, 0
                if now - last_report >= self.REPORT_SECONDS:
                    last_report = now
                    self._report()
                if rate <= 0:
                    stop.wait(self.CONTROL_POLL_SECONDS)
                    continue
                due = int(rate * (now - window_start)) - done
                if due <= 0:
                    stop.wait(self.TICK_SECONDS)
                    continue
                for _ in range(due):
                    with self._lock:
                        if self._in_flight >= self._threads * 4:   # БД не встигає — не накопичуємо черги
                            self._counters["skipped"] += 1
                            continue
                        self._in_flight += 1
                    pool.submit(self._read_one)
                done += due
                if due > rate:  # відставання більше секунди — скидаємо вікно
                    window_start, done = time.monotonic(), 0
        finally:
            pool.shutdown(wait=True)
            self._report()
            self._log.info("Фоновий читач зупинено")

    def _target_rate(self, fallback: float) -> float:
        try:
            rate = self._workers.target_rate("reader")
        except Exception as error:  # noqa: BLE001
            self._log.warning("Швидкість читання з панелі керування недоступна: %s", error)
            return fallback
        return rate or 0.0

    def _next_id(self) -> tuple[UUID | None, bool]:
        with self._lock:
            reads = self._counters["reads"]
            can_repeat = self._seen and (self._counters["repeats"] + 1) / (reads + 1) <= self.MAX_REPEAT_SHARE
            if can_repeat and self._random.random() < self.REPEAT_PROBABILITY:
                return self._random.choice(self._seen), True
            if not self._fresh:
                sample = self._collections.sample_collection_ids(self.SAMPLE_SIZE)
                self._fresh = [i for i in sample if i not in self._seen_set]
                if not self._fresh and sample:   # усе вже прочитано — новий раунд
                    self._seen.clear()
                    self._seen_set.clear()
                    self._fresh = sample
            if not self._fresh:
                return None, False
            collection_id = self._fresh.pop()
            self._seen.append(collection_id)
            self._seen_set.add(collection_id)
            return collection_id, False

    def _read_one(self) -> None:
        started = time.perf_counter()
        try:
            if self._brand_ids and self._random.random() < self.BRAND_SHARE:
                with self._lock:
                    brand_id = self._random.choice(self._brand_ids)
                self._brands.get_brand(brand_id)            # MongoDB + граф Neo4j
                repeat = False
            else:
                collection_id, repeat = self._next_id()
                if collection_id is None:
                    return
                card = self._collections.get_collection(collection_id)  # MongoDB (кілька шардів)
                with self._lock:
                    if len(self._brand_ids) < 5000:
                        self._brand_ids.append(card.brand.id)
            elapsed_ms = (time.perf_counter() - started) * 1000
            with self._lock:
                self._counters["reads"] += 1
                self._counters["repeats"] += int(repeat)
                self._latencies.append(elapsed_ms)
        except Exception as error:  # noqa: BLE001 — помилка читання рахується, читач працює далі
            with self._lock:
                self._counters["errors"] += 1
            self._log.warning("Помилка читання: %s", error)
        finally:
            with self._lock:
                self._in_flight -= 1

    def _report(self) -> None:
        with self._lock:
            counters, latencies = dict(self._counters), self._latencies
            self._counters, self._latencies = Counter(), []
        if not counters and not latencies:
            return
        try:
            self._workers.report("reader", counters, latencies)
        except Exception as error:  # noqa: BLE001
            self._log.warning("Статистику читача не передано: %s", error)
            with self._lock:
                self._counters.update(counters)
