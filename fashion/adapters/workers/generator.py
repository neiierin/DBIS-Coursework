"""Генератор даних: створює дизайнерів, бренди, колекції і моделі одягу із заданою швидкістю."""
import logging
import random
import threading
import time
from collections import Counter, deque
from uuid import uuid4

from fashion.adapters.workers.fake_data import (
    AWARDS, CITIES, GARMENT_NAMES, GARMENT_TYPES, MATERIALS, PALETTES, SCHOOLS, SHOWS, SILHOUETTES, STYLES,
    TECHNIQUES, THEMES, TITLE_ADJECTIVES, TITLE_NOUNS, TITLE_TAILS, critic_review, make_brand_name,
    person_name,
)
from fashion.application.dto import BrandDto, CollectionDto, DesignerDto, GarmentDto, GenerationBatchDto
from fashion.application.errors import NotFoundError, ValidationFailedError
from fashion.application.ports_in import GenerationUseCase, WorkerUseCase
from fashion.application.ports_out import MemoryProbe
from fashion.domain.models import SEASON_LABELS, SEASONS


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
    Коли вільної оперативної пам'яті менше за межу (MemoryProbe), запис стає на паузу
    і продовжується, щойно пам'ять звільниться: краще повільніше, ніж падіння БД через OOM.
    """
    WEIGHTS = {"designer": 0.10, "brand": 0.05, "collection": 0.25, "garment": 0.60}
    TICK_SECONDS = 0.1
    MAX_BATCH = 2000
    UNLIMITED_BATCH = 500
    CONTROL_POLL_SECONDS = 0.5
    REPORT_SECONDS = 1.0
    MEMORY_POLL_SECONDS = 1.0

    def __init__(self, facade: GenerationUseCase, rate_per_second: float = 5.0,
                 seed: int | None = None, workers: WorkerUseCase | None = None,
                 memory: MemoryProbe | None = None):
        self._facade = facade
        self._memory = memory
        self.memory_paused = False
        self._rate = rate_per_second
        self._workers = workers
        self._random = random.Random(seed)
        self._designer_ids = _Recent()
        self._without_collections = deque(maxlen=20_000)   # нові дизайнери, ще без колекцій
        self._brands = _Recent()          # (id, назва, стиль)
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
                if self._memory_low():                # мало пам'яті — чекаємо, без сплеску потім
                    stop.wait(self.MEMORY_POLL_SECONDS)
                    window_start, produced = time.monotonic(), 0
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

    def _memory_low(self) -> bool:
        if self._memory is None:
            return False
        free = self._memory.available_mb()
        if free is None:
            return False
        if not self.memory_paused and free < self._memory.pause_below_mb:
            self.memory_paused = True
            self._unreported["memory_pauses"] += 1
            log.warning("Мало оперативної пам'яті: вільно %.0f МБ (межа %.0f МБ) — запис призупинено",
                        free, self._memory.pause_below_mb)
            self._report()
        elif self.memory_paused and free >= self._memory.resume_above_mb:
            self.memory_paused = False
            log.info("Пам'ять звільнилась: вільно %.0f МБ — запис продовжено", free)
        return self.memory_paused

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
        style = r.choice(STYLES)
        biography = (
            f"{name} — {'дизайнерка' if female else 'дизайнер'} у стилі «{style}». Навчання: {r.choice(SCHOOLS)}. "
            f"Власна студія у {r.choice(CITIES)} з {r.randint(2005, 2024)} року. "
            f"Ключова тема робіт — {r.choice(THEMES)}; улюблена техніка — {r.choice(TECHNIQUES)}. "
            f"Покази на {r.choice(SHOWS)}, відзнака {r.choice(AWARDS)}."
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
                         style_category=r.choice(STYLES))
        batch.brands.append(brand)
        self._brands.add((brand.id, brand.name, brand.style_category))
        self.created["brand"] += 1

    def _generate_collection(self, batch: GenerationBatchDto) -> None:
        r = self._random
        brand_id, brand_name, brand_style = self._brands.choice(r)
        title = f"{r.choice(TITLE_ADJECTIVES)} {r.choice(TITLE_NOUNS)} {r.choice(TITLE_TAILS)}".strip()
        season, year = r.choice(SEASONS), r.randint(2015, 2026)
        theme, style = r.choice(THEMES), r.choice(STYLES)
        materials = r.sample(MATERIALS, 2)
        designer_ids = self._designer_ids.sample(r, r.randint(1, min(3, len(self._designer_ids))))
        if self._without_collections:   # кожен новий дизайнер отримує хоча б одну колекцію
            first = self._without_collections.popleft()
            designer_ids = [first] + [d for d in designer_ids if d != first][:2]
        concept = (
            f"Колекція «{title}» досліджує тему «{theme}» через стиль «{style}». "
            f"Основні матеріали — {materials[0]} і {materials[1]}, палітра — {r.choice(PALETTES)}. "
            f"Силует: {r.choice(SILHOUETTES)}; техніка: {r.choice(TECHNIQUES)}."
        )
        press_release = (
            f"{brand_name} представляє колекцію «{title}» сезону {SEASON_LABELS[season]} {year} "
            f"на {r.choice(SHOWS)}. Над колекцією працювали дизайнери: {len(designer_ids)}. "
            f"Покази відбулися в {r.choice(CITIES)}."
        )
        collection = CollectionDto(
            id=uuid4(), title=title, season=season, year=year, concept_description=concept,
            press_release=press_release,
            video_url=f"https://video.example.com/shows/{r.getrandbits(48):012x}",
            brand_id=brand_id, designer_ids=designer_ids,
            critic_review=critic_review(r, title, season, year), brand_style=brand_style,
        )
        batch.collections.append(collection)
        self._collection_ids.add(collection.id)
        self.created["collection"] += 1

    def _generate_garment(self, batch: GenerationBatchDto) -> None:
        r = self._random
        garment_type = r.choice(GARMENT_TYPES)
        batch.garments.append(GarmentDto(
            id=uuid4(), collection_id=self._collection_ids.choice(r), type=garment_type,
            name=f"{garment_type.capitalize()} «{r.choice(GARMENT_NAMES)}»",
            material=r.choice(MATERIALS),
        ))
        self.created["garment"] += 1
