"""Повнотекстовий пошук: запит до Elasticsearch, нормалізація запиту, кеш у Redis, історія запитів."""
import logging
import re
import time
from uuid import UUID

from fashion.application.dto import SearchHitDto, SearchLogEntryDto, SearchRequestDto, SearchResultDto
from fashion.application.ports_out import CacheRepository, SearchIndexRepository, SearchLogRepository
from fashion.application.services.common import SEARCH_CACHE_PREFIX


log = logging.getLogger("fashion.services")


class FullTextSearchService:
    """Повнотекстовий пошук: концепції, прес-релізи, коментарі критиків, біографії."""
    def __init__(self, search_index: SearchIndexRepository):
        self._search_index = search_index

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        if not request.query.strip():
            return SearchResultDto(total=0)
        request.stems = normalize_query(request.query).split()
        request.phrases = quoted_phrases(request.query)
        return self._search_index.search(request)


# Нормалізація пошукових запитів для ключа кешу
_WORD_RE = re.compile(r"[^\W_]+(?:['’ʼ][^\W_]+)*")
_CYRILLIC_RE = re.compile(r"[а-яіїєґ]")
# Закінчення іменників і прикметників, від найдовших до найкоротших (легкий стемінг)
_UA_ENDINGS = sorted({
    "ами", "ями", "ові", "еві", "ого", "ому", "ими", "іми", "ій", "ої", "ою", "ею", "єю", "ях",
    "ах", "ам", "ям", "ом", "ем", "ів", "їв", "ей", "ий", "их", "ім", "им", "ою", "ую", "юю",
    "ая", "яя", "ее", "а", "я", "о", "е", "є", "у", "ю", "і", "и", "ї", "ь",
}, key=len, reverse=True)


def stem_word(word: str) -> str:
    """Відкидає відмінкове закінчення українського слова: «вишивки», «вишивкою» -> «вишивк».
    Основа має лишитися не коротшою за 3 літери; латиниця не змінюється."""
    if not _CYRILLIC_RE.search(word) or len(word) <= 3:
        return word
    for ending in _UA_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


_QUOTED_RE = re.compile(r'"([^"]+)"|«([^»]+)»|“([^”]+)”')


def quoted_phrases(query: str) -> list[str]:
    """Фрази в лапках ("…", «…», “…”) — їх шукають дослівно: «"тримає увесь показ"»."""
    return [" ".join(next(g for g in groups if g).split()) for groups in _QUOTED_RE.findall(query)
            if any(g.strip() for g in groups)]


def normalize_query(query: str) -> str:
    """Нижній регістр, без розділових знаків, основи слів, без повторів, за алфавітом:
    «Народна вишивка» і «вишивки народної» дають однаковий рядок «вишивк народн»."""
    words = (w.replace("’", "'").replace("ʼ", "'") for w in _WORD_RE.findall(query.lower()))
    return " ".join(sorted({stem_word(w) for w in words}))


class SearchCacheService:
    """Кеш результатів пошуку в Redis за нормалізованим ключем.

    Генератор кеш не скидає: результат живе TTL_SECONDS (узгодженість «з часом»),
    інакше при записі тисяч документів за секунду кеш не влучав би ніколи.
    Ручні зміни через API скидають кеш одразу (ReadModelProjector).
    """
    TTL_SECONDS = 60

    def __init__(self, cache: CacheRepository):
        self._cache = cache

    @staticmethod
    def key(request: SearchRequestDto) -> str:
        types = ",".join(sorted(set(request.entity_types)))
        key = f"{SEARCH_CACHE_PREFIX}{types}:{request.page}:{request.size}:{normalize_query(request.query)}"
        phrases = quoted_phrases(request.query)   # у фразі важливий порядок слів — він іде в ключ
        return key + "".join(f'|"{p.lower()}"' for p in phrases)

    def get_cached(self, request: SearchRequestDto) -> SearchResultDto | None:
        key = self.key(request)
        data = self._cache.get(key)
        if data is None:
            return None
        return SearchResultDto(
            total=data["total"],
            hits=[SearchHitDto(h["entity_type"], UUID(h["entity_id"]), h["title"], h["highlight"],
                               h["score"]) for h in data["hits"]],
            cached=True, cache_key=key,
        )

    def put_cached(self, request: SearchRequestDto, result: SearchResultDto) -> None:
        self._cache.put(self.key(request), {
            "total": result.total,
            "hits": [{"entity_type": h.entity_type, "entity_id": str(h.entity_id), "title": h.title,
                      "highlight": h.highlight, "score": h.score} for h in result.hits],
        }, self.TTL_SECONDS)

    def invalidate(self) -> None:
        self._cache.invalidate(SEARCH_CACHE_PREFIX)


class SearchStatisticsService:
    """Останні пошукові запити користувачів зі статусом «Знайдено» / «Пусто»."""
    FOUND, EMPTY = "Знайдено", "Пусто"

    def __init__(self, search_log: SearchLogRepository | None):
        self._log = search_log

    def record(self, request: SearchRequestDto, result: SearchResultDto) -> None:
        status = self.FOUND if result.total else self.EMPTY
        log.info("Пошук «%s» [%s]: %s (%d), %.1f мс, кеш: %s", request.query, result.cache_key,
                 status, result.total, result.took_ms, "так" if result.cached else "ні")
        if self._log:
            self._log.record(SearchLogEntryDto(
                query=request.query, cache_key=result.cache_key, total=result.total, status=status,
                cached=result.cached, took_ms=round(result.took_ms, 2), at=time.time()))

    def recent(self, limit: int = 15) -> list[SearchLogEntryDto]:
        return self._log.recent(limit) if self._log else []
