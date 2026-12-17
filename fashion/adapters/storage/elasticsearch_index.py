"""Elasticsearch: індекси колекцій і дизайнерів, повнотекстовий пошук, стан кластера."""
import html
import logging
from collections import defaultdict
from typing import Callable, Iterator
from uuid import UUID

from elasticsearch import BadRequestError as EsBadRequestError
from elasticsearch import Elasticsearch
from elasticsearch import NotFoundError as EsNotFoundError
from elasticsearch.helpers import bulk as es_bulk

from fashion.adapters.storage.cluster_nodes import node_of
from fashion.application.dto import (
    ClusterComponentDto, ReplicaMemberDto, SearchHitDto, SearchRequestDto, SearchResultDto,
)
from fashion.application.ports_out import ClusterStatusRepository, SearchIndexRepository
from fashion.domain.models import Collection, Designer


ES_INDICES = {"collection": "collections", "designer": "designers"}
ES_INDEX_VERSION = 3   # версія мапінгу/налаштувань; фізичний індекс <аліас>_v3, запити йдуть через аліас
# Лематизація: аналізатор ukrainian (плагін analysis-ukrainian, словник Morfologik) зводить слово
# до словникової форми — «колекціями», «колекції» -> «колекція», «Києві» -> «Київ». Той самий
# аналізатор обробляє і запит, тож будь-яка форма слова в пошуку знаходить усі інші.
_UK_TEXT = {"type": "text", "analyzer": "ukrainian"}
ES_MAPPINGS = {
    "collections": {"properties": {
        "title": {**_UK_TEXT, "fields": {"raw": {"type": "keyword"}}},
        "concept_description": _UK_TEXT,
        "press_release": _UK_TEXT,
        "critic_review": _UK_TEXT,
        "season": {"type": "keyword"},
        "year": {"type": "integer"},
        "brand_id": {"type": "keyword"},
    }},
    "designers": {"properties": {
        "name": {**_UK_TEXT, "fields": {"raw": {"type": "keyword"}}},
        "biography": _UK_TEXT,
        "style": _UK_TEXT,
    }},
}
ES_SEARCH_FIELDS = ["title^3", "name^3", "style^2", "concept_description", "press_release", "critic_review",
                    "biography"]
ES_HIGHLIGHT_FIELDS = ("title", "name", "style", "concept_description", "press_release", "critic_review",
                       "biography")


def elasticsearch_client(urls: str) -> Elasticsearch:
    """Кілька адрес вузлів через кому: клієнт розподіляє запити і обходить недоступний вузол."""
    hosts = [u.strip() for u in urls.split(",") if u.strip()]
    return Elasticsearch(hosts, request_timeout=30, max_retries=3, retry_on_timeout=True)


class ElasticsearchSearchRepository(SearchIndexRepository):
    """Індекси через аліаси: <префікс>collections -> <префікс>collections_v2.
    Зміна мапінгу = новий фізичний індекс, переіндексація і атомарне перемикання аліаса
    (міграція 004), пошук весь цей час працює зі старим індексом.
    Версія документа ES — версія сутності (version_type=external_gte): запізніла проєкція
    старішої версії відхиляється з 409 і ігнорується."""
    def __init__(self, client: Elasticsearch, prefix: str = "", replicas: int = 0):
        self._es = client
        self._prefix = prefix
        self._replicas = replicas
        self._log = logging.getLogger("fashion.db.elasticsearch")
        self._ensure_indices()

    def alias(self, name: str) -> str:
        return f"{self._prefix}{name}"

    def physical(self, name: str) -> str:
        return f"{self._prefix}{name}_v{ES_INDEX_VERSION}"

    def clear(self) -> int:
        """Видаляє всі документи; індекси, мапінги й аліаси лишаються."""
        aliases = ",".join(self.alias(name) for name in ES_MAPPINGS)
        result = self._es.options(request_timeout=3600).delete_by_query(
            index=aliases, query={"match_all": {}}, conflicts="proceed", refresh=True)
        return result["deleted"]

    def _settings(self) -> dict:
        return {"number_of_shards": 3, "number_of_replicas": self._replicas}

    def _ensure_indices(self) -> None:
        for name, mappings in ES_MAPPINGS.items():
            alias = self.alias(name)
            if self._es.indices.exists_alias(name=alias):
                self._es.indices.put_settings(index=alias, settings={"number_of_replicas": self._replicas})
                if self.physical(name) in self._es.indices.get_alias(name=alias):
                    self._es.indices.put_mapping(index=alias, properties=mappings["properties"])  # нові поля
                # інакше аліас ще на старій версії — її переносить міграція 010
            elif not self._es.indices.exists(index=alias):   # нова установка
                try:
                    self._es.indices.create(index=self.physical(name), settings=self._settings(),
                                            mappings=mappings, aliases={alias: {}})
                except EsBadRequestError:  # створив паралельний процес
                    pass
            # інакше — індекс старого формату з іменем аліаса: його переносить міграція 004

    def needs_migration(self) -> bool:
        return any(not self._es.indices.exists_alias(name=self.alias(name)) for name in ES_MAPPINGS)

    def migrate_to_versioned(self, pages: Callable[[], Iterator[tuple[list[Designer], list[Collection]]]]) -> dict:
        """Індекс старого формату -> <аліас>_v2 з перемиканням аліаса. Дані беруться з MongoDB."""
        targets = {}
        for name, mappings in ES_MAPPINGS.items():
            if self._es.indices.exists_alias(name=self.alias(name)):
                continue
            target = self.physical(name)
            if self._es.indices.exists(index=target):   # залишок перерваної спроби
                self._es.indices.delete(index=target)
            self._es.indices.create(index=target, settings={**self._settings(), "refresh_interval": "-1"},
                                    mappings=mappings)
            targets[name] = target
        if not targets:
            return {}
        counts = {name: 0 for name in targets}
        for designers, collections in pages():
            self._bulk(designers if "designers" in targets else [],
                       collections if "collections" in targets else [], targets)
            counts["designers"] = counts.get("designers", 0) + (len(designers) if "designers" in targets else 0)
            counts["collections"] = counts.get("collections", 0) + (len(collections) if "collections" in targets else 0)
        for name, target in targets.items():
            self._es.indices.put_settings(index=target, settings={"refresh_interval": "1s"})
            self._es.indices.refresh(index=target)
            actions = [{"add": {"index": target, "alias": self.alias(name)}}]
            if self._es.indices.exists(index=self.alias(name)):
                actions.append({"remove_index": {"index": self.alias(name)}})   # атомарно з add
            self._es.indices.update_aliases(actions=actions)
        return {name: counts.get(name, 0) for name in targets}

    def upgrade_to_current(self) -> dict:
        """Аліас на старій версії індексу -> новий фізичний індекс із поточним мапінгом.
        Перенесення на сервері (_reindex із зовнішніми версіями), потім атомарне перемикання
        аліаса і ще один _reindex — дописати зміни, які проєкція встигла внести в старий індекс.
        Пошук увесь час працює."""
        counts = {}
        for name, mappings in ES_MAPPINGS.items():
            alias, target = self.alias(name), self.physical(name)
            if not self._es.indices.exists_alias(name=alias):
                continue
            [old] = list(self._es.indices.get_alias(name=alias))
            if old == target:
                continue
            if self._es.indices.exists(index=target):   # залишок перерваної спроби
                self._es.indices.delete(index=target)
            self._es.indices.create(index=target, settings={**self._settings(), "refresh_interval": "-1"},
                                    mappings=mappings)
            copy = dict(source={"index": old}, dest={"index": target, "version_type": "external"},
                        conflicts="proceed", wait_for_completion=True, refresh=True)
            counts[name] = self._es.options(request_timeout=3600).reindex(**copy)["created"]
            self._es.indices.put_settings(index=target, settings={"refresh_interval": "1s"})
            self._es.indices.update_aliases(actions=[{"remove": {"index": old, "alias": alias}},
                                                     {"add": {"index": target, "alias": alias}}])
            counts[name] += self._es.options(request_timeout=3600).reindex(**copy)["created"]
            self._es.indices.delete(index=old)
        return counts

    @staticmethod
    def _phrase(text: str, boost: float = 1.0) -> dict:
        return {"multi_match": {"query": text, "type": "phrase", "fields": ES_SEARCH_FIELDS, "boost": boost}}

    @classmethod
    def _query(cls, request: SearchRequestDto) -> dict:
        """Фрази в лапках — обов'язкові й дослівні (слова поспіль, у тому ж порядку).
        Решта запиту — звичайний пошук по словах; документ, де весь запит стоїть поспіль
        (вставлене ціле речення), отримує надбавку і йде першим. Нечіткий пошук — лише для
        коротких запитів: у довгому реченні варіанти кожного слова лише сповільнюють пошук."""
        words = request.query.split()
        match = {"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS}}
        if len(words) <= 5:
            match["multi_match"].update(fuzziness="AUTO", prefix_length=1, max_expansions=20)
        should = [match, cls._phrase(request.query, boost=5)]
        if request.phrases:
            return {"bool": {"must": [cls._phrase(p) for p in request.phrases], "should": should}}
        return {"bool": {"should": should, "minimum_should_match": 1}}

    @classmethod
    def _highlight_query(cls, request: SearchRequestDto) -> dict:
        """Підсвічування без нечіткого пошуку: для кожного документа fuzzy-терміни розгорталися б
        заново (p95 ~500 мс). Точні слова + префікси основ («вишивк*») дають p95 ~60 мс
        і так само підсвічують інші відмінки. Фрази в лапках підсвічуються лише цілими."""
        if request.phrases:
            return {"bool": {"should": [cls._phrase(p) for p in [*request.phrases, request.query]]}}
        should = [{"multi_match": {"query": request.query, "fields": ES_SEARCH_FIELDS}}]
        should += [{"multi_match": {"query": stem, "type": "phrase_prefix", "fields": ES_SEARCH_FIELDS,
                                    "max_expansions": 20}}
                   for stem in request.stems if len(stem) >= 4]
        return {"bool": {"should": should}}

    def _entity_type(self, index: str) -> str:
        for entity_type, name in ES_INDICES.items():
            if index == self.alias(name) or index.startswith(self.alias(name) + "_v"):
                return entity_type
        return "collection"

    def search(self, request: SearchRequestDto) -> SearchResultDto:
        names = [ES_INDICES[t] for t in request.entity_types if t in ES_INDICES] or list(ES_MAPPINGS)
        response = self._es.search(
            index=",".join(self.alias(n) for n in names),
            query=self._query(request),
            highlight={"encoder": "html", "pre_tags": ["<mark>"], "post_tags": ["</mark>"],
                       "number_of_fragments": 2, "fragment_size": 160,
                       "fields": {name: {} for name in ES_HIGHLIGHT_FIELDS},
                       "highlight_query": self._highlight_query(request)},
            from_=request.page * request.size, size=request.size, track_total_hits=True,
        )
        if self._log.isEnabledFor(logging.DEBUG):
            self._log.debug("search %r -> %s:%s took %d мс, шардів %d", request.query, response.meta.node.host,
                            response.meta.node.port, response["took"], response["_shards"]["total"])
        hits = []
        for hit in response["hits"]["hits"]:
            source = hit["_source"]
            fragments = [f for name in ES_HIGHLIGHT_FIELDS for f in hit.get("highlight", {}).get(name, [])]
            fallback = source.get("concept_description") or source.get("biography") or ""
            hits.append(SearchHitDto(
                entity_type=self._entity_type(hit["_index"]),
                entity_id=UUID(hit["_id"]),
                title=source.get("title") or source.get("name") or "",
                highlight=" … ".join(fragments) if fragments else html.escape(fallback[:160]),
                score=round(hit["_score"], 3),
            ))
        return SearchResultDto(total=response["hits"]["total"]["value"], hits=hits)

    @staticmethod
    def _collection_document(collection: Collection) -> dict:
        return {"title": collection.title, "concept_description": collection.concept_description,
                "press_release": collection.press_release, "critic_review": collection.critic_review,
                "season": collection.season,
                "year": collection.year, "brand_id": str(collection.brand_id)}

    @staticmethod
    def _designer_document(designer: Designer) -> dict:
        return {"name": designer.name, "biography": designer.biography, "style": designer.style}

    def _bulk(self, designers: list[Designer], collections: list[Collection],
              indices: dict[str, str] | None = None, refresh: bool = False) -> None:
        indices = indices or {name: self.alias(name) for name in ES_MAPPINGS}
        actions = [{"_index": indices["designers"], "_id": str(d.id), "_version": d.version,
                    "_version_type": "external_gte", "_source": self._designer_document(d)}
                   for d in designers]
        actions += [{"_index": indices["collections"], "_id": str(c.id), "_version": c.version,
                     "_version_type": "external_gte", "_source": self._collection_document(c)}
                    for c in collections]
        if not actions:
            return
        _, errors = es_bulk(self._es, actions, raise_on_error=False, refresh="wait_for" if refresh else False)
        failed = [e for e in errors if e.get("index", {}).get("status") != 409]   # 409: є новіша версія
        if failed:
            raise RuntimeError(f"Elasticsearch bulk: {len(failed)} помилок, перша: {failed[0]}")

    def index_many(self, designers: list[Designer], collections: list[Collection],
                   wait_for_search: bool = False) -> None:
        self._bulk(designers, collections, refresh=wait_for_search)

    def refresh(self) -> None:
        """Робить щойно проіндексовані документи видимими для пошуку (для тестів)."""
        self._es.indices.refresh(index=",".join(self.alias(n) for n in ES_MAPPINGS))

    def delete_from_index(self, entity_type: str, entity_id: UUID) -> None:
        try:
            self._es.delete(index=self.alias(ES_INDICES[entity_type]), id=str(entity_id))
        except EsNotFoundError:
            pass


class ElasticsearchClusterStatusRepository(ClusterStatusRepository):
    """Вузли кластера ES і скільки первинних шардів / реплік індексу на кожному."""
    def __init__(self, client: Elasticsearch, expected_nodes: list[str]):
        # Повтори — на інших вузлах: клієнт ходить по вузлах по колу, і без повторів кожен
        # запит, що потрапив на вимкнений вузол, показував увесь кластер «недоступним»
        self._es = client.options(request_timeout=3, max_retries=max(1, len(expected_nodes) - 1))
        self._expected = expected_nodes

    def status(self) -> list[ClusterComponentDto]:
        try:
            health = self._es.cluster.health()
            nodes = self._es.cat.nodes(format="json", h="name,master,heap.percent")
            shards = self._es.cat.shards(format="json", h="index,shard,prirep,state,node")
        except Exception as error:  # noqa: BLE001
            members = [ReplicaMemberDto(n, node_of(n), "DOWN", False) for n in self._expected]
            return [ClusterComponentDto("elasticsearch", "elasticsearch", "down",
                                        f"кластер не відповідає: {type(error).__name__}", members)]
        per_node: dict[str, dict[str, int]] = defaultdict(lambda: {"p": 0, "r": 0})
        for s in shards:
            if s.get("node") and s["state"] == "STARTED" and not s["index"].startswith("."):
                per_node[s["node"]][s["prirep"]] += 1
        alive = {n["name"]: n for n in nodes}
        members = []
        for name in sorted(set(self._expected) | set(alive)):
            if name in alive:
                counts = per_node[name]
                members.append(ReplicaMemberDto(
                    name, node_of(name), "MASTER" if alive[name]["master"] == "*" else "DATA", True,
                    detail=f"первинних шардів {counts['p']}, реплік {counts['r']}, heap {alive[name]['heap.percent']}%"))
            else:
                members.append(ReplicaMemberDto(name, node_of(name), "DOWN", False))
        color = health["status"]
        status = {"green": "ok", "yellow": "degraded"}.get(color, "down")
        detail = (f"стан {color}: вузлів {health['number_of_nodes']}, активних шардів {health['active_shards']}, "
                  f"непризначених {health['unassigned_shards']}")
        return [ClusterComponentDto("elasticsearch", "elasticsearch", status, detail, members)]
