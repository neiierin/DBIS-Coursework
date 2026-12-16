"""Навантажувальний тест HTTP API: задана кількість запитів за секунду протягом заданого часу.

    python -m fashion.main loadtest --url http://web:8000 --rps 10 20 50 --seconds 20

Суміш запитів, як у користувача: картка колекції (40%), фільтр колекцій (20%), картка бренду
з рекомендаціями (20%), повнотекстовий пошук (20%; половина — нові запити, що йдуть в
Elasticsearch, половина — повтори, що мають влучити в кеш Redis). Запит, який не встиг за 5 с,
рахується як помилка. Результат — у лог і logs/loadtest.json.
"""
import json
import logging
import random
import statistics
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger("fashion.loadtest")

_WORDS = ["вишивка", "народна", "морське", "узбережжя", "мінімалізм", "авангард", "шовк", "льон",
          "весна-літо", "осінь-зима", "архітектура", "космос", "Антверпені", "Парижі", "плісирування",
          "печворк", "силует", "пастельна", "денім", "кашемір", "Central", "Marangoni"]


def _get(url: str) -> dict | list:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


class LoadTest:
    def __init__(self, base_url: str, seed: int = 42):
        self._base = base_url.rstrip("/")
        self._random = random.Random(seed)
        self._lock = threading.Lock()
        collections = _get(f"{self._base}/api/collections?size=100")
        brands = _get(f"{self._base}/api/brands?size=100")
        if not collections or not brands:
            raise RuntimeError("Даних немає: спершу запустіть генератор")
        self._collection_ids = [c["id"] for c in collections]
        self._brand_ids = [b["id"] for b in brands]
        self._recent_queries: list[str] = []

    def _next_url(self) -> tuple[str, str]:
        r = self._random
        with self._lock:
            kind = r.choices(["collection", "filter", "brand", "search"], [0.4, 0.2, 0.2, 0.2])[0]
            if kind == "collection":
                return kind, f"/api/collections/{r.choice(self._collection_ids)}"
            if kind == "filter":
                return kind, f"/api/collections?year={r.randint(2015, 2026)}&season={r.choice(['SS', 'FW'])}"
            if kind == "brand":
                return kind, f"/api/brands/{r.choice(self._brand_ids)}/recommendations"
            if self._recent_queries and r.random() < 0.5:
                words = r.choice(self._recent_queries).split()
                r.shuffle(words)                      # інший порядок слів — той самий ключ кешу
                query = " ".join(words)
            else:
                query = " ".join(r.sample(_WORDS, 2)) + f" {r.randint(2015, 2026)}"
                self._recent_queries.append(query)
            return "search", "/api/search?" + urllib.parse.urlencode({"q": query})

    def run_step(self, rps: float, seconds: float) -> dict:
        latencies: dict[str, list[float]] = {}
        errors = 0
        lock = threading.Lock()

        def one(kind: str, path: str) -> None:
            nonlocal errors
            started = time.perf_counter()
            try:
                _get(self._base + path)
                elapsed = (time.perf_counter() - started) * 1000
                with lock:
                    latencies.setdefault(kind, []).append(elapsed)
            except Exception as error:  # noqa: BLE001
                with lock:
                    errors += 1
                log.warning("%s: %s", path, error)

        total = int(rps * seconds)
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=64) as pool:
            for i in range(total):
                delay = started + i / rps - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                pool.submit(one, *self._next_url())
        elapsed = time.perf_counter() - started
        every = sorted(v for values in latencies.values() for v in values)

        def summary(values: list[float]) -> dict:
            values = sorted(values)
            if not values:
                return {"n": 0}
            return {"n": len(values), "avg": round(statistics.fmean(values), 1),
                    "p50": round(values[len(values) // 2], 1),
                    "p95": round(values[min(len(values) - 1, int(len(values) * 0.95))], 1),
                    "max": round(values[-1], 1)}

        result = {"target_rps": rps, "actual_rps": round(len(every) / elapsed, 1), "errors": errors,
                  "all": summary(every), **{k: summary(v) for k, v in sorted(latencies.items())}}
        log.info("RPS %s: фактично %s/с, помилок %d, p50 %s мс, p95 %s мс; %s", rps, result["actual_rps"],
                 errors, result["all"].get("p50"), result["all"].get("p95"),
                 {k: (v.get("p50"), v.get("p95")) for k, v in result.items() if isinstance(v, dict) and k != "all"})
        return result


def run_loadtest(base_url: str, steps: list[float], seconds: float, log_dir: Path) -> list[dict]:
    test = LoadTest(base_url)
    results = [test.run_step(rps, seconds) for rps in steps]
    (log_dir / "loadtest.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
