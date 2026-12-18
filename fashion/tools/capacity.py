"""Пропускна здатність кожного шару системи — діаграма вузьких місць.

Кожен компонент навантажується ОКРЕМО і «до упору»: замкнений цикл, кожен потік надсилає
наступний запит, щойно отримав відповідь на попередній. Так видно межу самого компонента,
а не всієї системи. Клієнт навантаження — кілька процесів по кілька потоків, щоб межею
не став GIL самого тесту. Перша секунда — розігрів, не рахується.

    docker compose run --rm tools python -m fashion.main capacity [--seconds 10]

Результат — у лог і в $LOG_DIR/capacity.json; сторінка «Вузькі місця» в UI малює з нього
діаграму від найвужчого місця до найширшого. Увага: усі «сервери» — контейнери на одному
комп'ютері, тож компоненти ділять одні й ті самі ядра й диск.
"""
import json
import logging
import multiprocessing as mp
import os
import random
import statistics
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import uuid4

from fashion.settings import Settings


log = logging.getLogger("fashion.capacity")

WARMUP_S = 1.0
LATENCY_SAMPLE = 5000          # латентностей на процес для p50/p95
BENCH_DB = "fashion_bench"
_WORDS = ["вишивка", "народна", "морське", "узбережжя", "мінімалізм", "авангард", "шовк", "льон",
          "весна-літо", "осінь-зима", "архітектура", "космос", "Антверпені", "Парижі", "плісирування",
          "печворк", "силует", "пастельна", "денім", "кашемір", "Central", "Marangoni"]
_CACHED_QUERIES = ["шовк вишивка", "денім мінімалізм", "кашемір силует", "льон пастельна", "космос авангард"]


# ---------- що саме навантажується (виконується в дочірньому процесі) ----------
def _redis_get(settings: Settings):
    from fashion.adapters.storage.redis_store import redis_client
    client = redis_client(settings.redis_url)
    client.set("capacity:probe", json.dumps({"hits": [{"title": "x" * 80}] * 10}), ex=600)
    return lambda r: client.get("capacity:probe")


def _mongo_find_by_id(settings: Settings, ids: list):
    from fashion.adapters.storage.mongo import mongo_client
    collection = mongo_client(settings.mongo_uri)[settings.mongo_db]["collections"]
    return lambda r: collection.find_one({"_id": r.choice(ids)})


def _mongo_insert_one(settings: Settings):
    from fashion.adapters.storage.mongo import mongo_client
    collection = mongo_client(settings.mongo_uri)[BENCH_DB]["capacity"]   # w=majority — з MONGO_URI
    return lambda r: collection.insert_one({"_id": uuid4(), "collection_id": uuid4(), "type": "сукня",
                                            "name": "Модель", "material": "льон"})


def _mongo_insert_many(settings: Settings):
    from fashion.adapters.storage.mongo import mongo_client
    collection = mongo_client(settings.mongo_uri)[BENCH_DB]["capacity"]

    def call(r):
        collection.insert_many([{"_id": uuid4(), "collection_id": uuid4(), "type": "сукня", "name": "Модель",
                                 "material": "льон"} for _ in range(1000)], ordered=False)
        return 1000                                   # документів за один виклик
    return call


def _unique_query(r: random.Random) -> str:
    # ≈ 300 тис. різних запитів: кожен — промах кешу, тобто справжній пошук в Elasticsearch
    return " ".join(r.sample(_WORDS, 3)) + f" {r.randint(1900, 2100)}"


def _es_search(settings: Settings):
    from fashion.adapters.storage.elasticsearch_index import ElasticsearchSearchRepository, elasticsearch_client
    from fashion.application.dto import SearchRequestDto
    from fashion.application.services.search import FullTextSearchService
    search = FullTextSearchService(ElasticsearchSearchRepository(
        elasticsearch_client(settings.es_url), settings.es_index_prefix, settings.es_replicas))
    return lambda r: search.search(SearchRequestDto(query=_unique_query(r)))


def _neo4j_similar(settings: Settings, brand_ids: list):
    from neo4j import GraphDatabase

    from fashion.adapters.storage.neo4j_graph import Neo4jRecommendationRepository
    driver = GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password))
    repository = Neo4jRecommendationRepository(driver)
    return lambda r: repository.find_similar_brands(r.choice(brand_ids), 6)


def _http(settings: Settings, base: str, kind: str, collection_ids: list):
    def get(path: str):
        with urllib.request.urlopen(base + path, timeout=10) as response:
            response.read()

    if kind == "meta":
        return lambda r: get("/api/meta")
    if kind == "card":
        return lambda r: get(f"/api/collections/{r.choice(collection_ids)}")
    if kind == "search_cached":
        return lambda r: get("/api/search?" + urllib.parse.urlencode({"q": r.choice(_CACHED_QUERIES)}))
    return lambda r: get("/api/search?" + urllib.parse.urlencode({"q": _unique_query(r)}))


def _child(setup, args, seconds: float, threads: int, queue) -> None:
    try:
        call = setup(*args)
    except Exception as error:  # noqa: BLE001
        queue.put((0, 0, [], f"{type(error).__name__}: {error}"))
        return
    lock = threading.Lock()
    totals = {"units": 0, "errors": 0}
    latencies: list[float] = []
    warm_until = time.monotonic() + WARMUP_S
    end = warm_until + seconds
    last_error = [""]

    def loop(seed: int) -> None:
        r = random.Random(seed)
        units = errors = 0
        local: list[float] = []
        while (now := time.monotonic()) < end:
            started = time.perf_counter()
            try:
                done = call(r)
                ok = True
            except Exception as error:  # noqa: BLE001
                ok, done = False, 0
                last_error[0] = f"{type(error).__name__}: {str(error)[:200]}"
            if now < warm_until:
                continue
            if ok:
                units += done if isinstance(done, int) else 1
                if len(local) < LATENCY_SAMPLE:
                    local.append((time.perf_counter() - started) * 1000)
            else:
                errors += 1
        with lock:
            totals["units"] += units
            totals["errors"] += errors
            latencies.extend(local)

    workers = [threading.Thread(target=loop, args=(os.getpid() * 1000 + i,)) for i in range(threads)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    queue.put((totals["units"], totals["errors"], latencies[:LATENCY_SAMPLE], last_error[0]))


def _measure(setup, args, seconds: float, processes: int, threads: int) -> dict:
    ctx = mp.get_context("fork")   # дочірні процеси створюють власні клієнти БД після fork
    queue = ctx.Queue()
    children = [ctx.Process(target=_child, args=(setup, args, seconds, threads, queue)) for _ in range(processes)]
    for child in children:
        child.start()
    results = [queue.get() for _ in children]
    for child in children:
        child.join()
    units = sum(r[0] for r in results)
    errors = sum(r[1] for r in results)
    latencies = sorted(v for r in results for v in r[2])
    error = next((r[3] for r in results if r[3]), "")
    return {
        "ops_per_s": round(units / seconds, 1), "errors": errors, "concurrency": processes * threads,
        "p50_ms": round(statistics.median(latencies), 2) if latencies else None,
        "p95_ms": round(latencies[int(len(latencies) * 0.95)], 2) if latencies else None,
        "last_error": error,
    }


# ---------- повний конвеєр запису: справжній генератор на найвищій швидкості ----------
def _api(base: str, path: str, body: dict | None = None):
    request = urllib.request.Request(base + path, method="PUT" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _generator_pipeline(base: str, seconds: float) -> dict:
    """Генератор у контейнері ставиться на 5000 записів/с (максимум панелі); фактична швидкість —
    з панелі керування (скільки записів генератор устиг записати за секунду)."""
    try:
        _api(base, "/api/monitor/rates", {"generator": 5000, "reader": 0})
        time.sleep(8)                                              # розгін і перше вікно статистики
        samples = []
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            samples.append(_api(base, "/api/monitor/stats")["generated_rate"])
            time.sleep(1)
    finally:
        _api(base, "/api/monitor/rates", {"generator": 0, "reader": 0})
    samples = [s for s in samples if s > 0] or [0]
    return {"ops_per_s": round(statistics.median(samples), 1), "errors": 0, "concurrency": 1,
            "p50_ms": None, "p95_ms": None, "last_error": "", "target": 5000}


def _redis_server_capacity(settings: Settings) -> float | None:
    """Теоретична межа одного ядра Redis для GET: 10^6 / (мкс на команду з INFO commandstats)."""
    from fashion.adapters.storage.redis_store import redis_client
    stats = redis_client(settings.redis_url).info("commandstats").get("cmdstat_get")
    return round(1_000_000 / stats["usec_per_call"]) if stats and stats.get("usec_per_call") else None


LAYERS = [
    # key, назва, тип обмеження, одиниця, пояснення, як розширити
    ("generator", "Повний конвеєр запису (генератор → MongoDB + outbox)", "Network / Disk I/O", "записів/с",
     "Один потік; на пакет — outbox, 4 послідовні insert_many, touch() посилань, кожен з w:majority "
     "(чекає 2 з 3 реплік шарду).",
     "Кілька генераторів паралельно, брокер (Kafka) між генератором і БД, більші пакети, w:1 для генератора."),
    ("neo4j", "Neo4j: рекомендації «схожі бренди»", "CPU / Disk I/O, один сервер", "запитів/с",
     "Обхід графа (2 Cypher-запити) на єдиному сервері Community без реплік читання; паралельно пише проєкція.",
     "Neo4j Enterprise з read-репліками, кеш рекомендацій у Redis."),
    ("es_search", "Elasticsearch: пошук без кешу", "CPU", "запитів/с",
     "Повнотекстовий запит із лематизацією і підсвічуванням по 2 індексах × 3 шарди; heap 384 МБ на вузол.",
     "Більше heap, окремі вузли під читання, довший TTL кешу, refresh_interval ширший під час масового запису."),
    ("api_search_uncached", "API: пошук без кешу (через nginx)", "CPU (Python) + ES", "запитів/с",
     "FastAPI → Redis (промах) → Elasticsearch → запис у кеш і в історію пошуку.",
     "Async-драйвери, більше процесів uvicorn, балансування за запитом, а не за IP."),
    ("mongo_insert_one", "MongoDB: запис по одному документу (w:majority)", "Network I/O (реплікація)", "док./с",
     "Кожен insert чекає підтвердження від більшості реплік шарду: обмежує мережевий round-trip, а не диск.",
     "Пакетний запис (bulk), w:1, де допустимо."),
    ("api_card", "API: картка колекції (через nginx)", "CPU (Python, GIL)", "запитів/с",
     "Кілька читань MongoDB за ключем + серіалізація JSON в одному процесі uvicorn.",
     "Більше процесів uvicorn (workers) або вебвузлів, кеш карток у Redis."),
    ("api_search_cached", "API: пошук із кешу Redis (через nginx)", "CPU (Python, GIL)", "запитів/с",
     "Нормалізація запиту → GET у Redis → JSON. Elasticsearch не викликається.",
     "Більше процесів uvicorn, кеш на рівні nginx."),
    ("api_meta", "API: порожній запит (межа самого вебвузла)", "CPU (Python, GIL)", "запитів/с",
     "FastAPI без звернень до БД: стеля одного процесу uvicorn. nginx прив'язує клієнта до вузла за IP, "
     "тож один клієнт завжди потрапляє на ОДИН з двох вебвузлів.",
     "uvicorn --workers N, балансування round-robin, async-обробники."),
    ("mongo_find", "MongoDB: читання документа за _id", "Network I/O", "запитів/с",
     "Точковий запит через mongos на один шард (хеш _id), читання з первинного вузла.",
     "Читання з реплік (secondaryPreferred), більше mongos, більше шардів."),
    ("redis_get", "Redis: GET (кеш пошуку)", "Memory / Network", "операцій/с",
     "Читання готового результату з пам'яті; практична цифра обмежена клієнтом Python, "
     "теоретична — сервером (одне ядро).",
     "Читання з реплік Redis, Redis Cluster (шардування ключів)."),
    ("mongo_insert_many", "MongoDB: пакетний запис insert_many по 1000", "Disk I/O", "док./с",
     "Один мережевий round-trip на 1000 документів, розподіл по 3 шардах.",
     "Більше шардів (на окремих дисках), більші пакети."),
]


def run_capacity(settings: Settings, base_url: str, seconds: float, log_dir: Path,
                 processes: int = 4, threads: int = 8) -> list[dict]:
    from fashion.adapters.storage.mongo import mongo_client
    client = mongo_client(settings.mongo_uri)
    db = client[settings.mongo_db]
    collection_ids = [d["_id"] for d in db.collections.aggregate([{"$sample": {"size": 2000}}, {"$project": {"_id": 1}}])]
    brand_ids = [d["_id"] for d in db.brands.aggregate([{"$sample": {"size": 2000}}, {"$project": {"_id": 1}}])]
    if not collection_ids or not brand_ids:
        raise RuntimeError("Даних немає: спершу запустіть генератор")
    client[BENCH_DB]["capacity"].drop()

    plans = {
        "redis_get": (_redis_get, (settings,)),
        "mongo_find": (_mongo_find_by_id, (settings, collection_ids)),
        "mongo_insert_one": (_mongo_insert_one, (settings,)),
        "mongo_insert_many": (_mongo_insert_many, (settings,)),
        "es_search": (_es_search, (settings,)),
        "neo4j": (_neo4j_similar, (settings, brand_ids)),
        "api_meta": (_http, (settings, base_url, "meta", collection_ids)),
        "api_card": (_http, (settings, base_url, "card", collection_ids)),
        "api_search_cached": (_http, (settings, base_url, "search_cached", collection_ids)),
        "api_search_uncached": (_http, (settings, base_url, "search_uncached", collection_ids)),
    }
    # Генератор і фоновий читач — на паузу: кожен шар міряється без стороннього навантаження
    rates = _api(base_url, "/api/monitor/rates")
    _api(base_url, "/api/monitor/rates", {"generator": 0, "reader": 0})
    results = []
    try:
        time.sleep(3)
        for key, name, bound, unit, why, scale in LAYERS:
            log.info("Вимірювання: %s…", name)
            if key == "generator":
                measured = _generator_pipeline(base_url, max(seconds, 15))
            else:
                setup, args = plans[key]
                measured = _measure(setup, args, seconds, processes, threads)
            result = {"key": key, "name": name, "bound": bound, "unit": unit, "why": why, "scale": scale,
                      **measured}
            if key == "redis_get":
                result["theoretical_ops_per_s"] = _redis_server_capacity(settings)
            results.append(result)
            log.info("%-62s %10.1f %-10s p50 %s мс, p95 %s мс, помилок %d%s", name, result["ops_per_s"], unit,
                     result["p50_ms"], result["p95_ms"], result["errors"],
                     f" ({result['last_error']})" if result["last_error"] else "")
    finally:
        _api(base_url, "/api/monitor/rates", {"generator": rates.get("generator"), "reader": rates.get("reader")})

    client[BENCH_DB]["capacity"].drop()
    client.close()
    results.sort(key=lambda r: r["ops_per_s"])        # від найвужчого місця до найширшого
    report = {"measured_at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": seconds,
              "client": f"{processes} процеси × {threads} потоків", "cpus": os.cpu_count(), "layers": results}
    (log_dir / "capacity.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
