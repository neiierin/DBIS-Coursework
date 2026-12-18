"""Neo4j: граф дизайнерів, брендів і колекцій; колаборації та рекомендації."""
import logging
import time
from uuid import UUID

from neo4j import Driver as Neo4jDriver
from neo4j import RoutingControl
from neo4j.exceptions import DriverError

from fashion.adapters.storage.cluster_nodes import node_of
from fashion.application.dto import (
    BrandSimilarityDto, ClusterComponentDto, CollaborationDto, ReplicaMemberDto,
)
from fashion.application.errors import DependencyUnavailableError
from fashion.application.ports_out import (
    ClusterStatusRepository, RecommendationGraphRepository, RelationGraphRepository,
)
from fashion.domain.models import Brand, Collection, Designer


# Вузли зберігають лише id і поля, потрібні для обходу та підписів; повні картки — у MongoDB.
NEO4J_SCHEMA = {
    "designer_id": "CREATE CONSTRAINT designer_id IF NOT EXISTS FOR (d:Designer) REQUIRE d.id IS UNIQUE",
    "brand_id": "CREATE CONSTRAINT brand_id IF NOT EXISTS FOR (b:Brand) REQUIRE b.id IS UNIQUE",
    "collection_id": "CREATE CONSTRAINT collection_id IF NOT EXISTS FOR (c:Collection) REQUIRE c.id IS UNIQUE",
    "brand_style": "CREATE INDEX brand_style IF NOT EXISTS FOR (b:Brand) ON (b.style_category)",
}
NEO4J_LABELS = {"designer": "Designer", "brand": "Brand", "collection": "Collection"}
# WHERE coalesce(x.version, 0) <= row.version: старіша версія сутності (запізніла проєкція)
# не перезаписує новішу; вузли-заглушки, створені через MERGE з інших запитів, версії не мають.
_SAVE_DESIGNERS = """
UNWIND $rows AS row
MERGE (d:Designer {id: row.id})
WITH d, row WHERE coalesce(d.version, 0) <= row.version
SET d.name = row.name, d.style = row.style, d.version = row.version
"""
_SAVE_BRANDS = """
UNWIND $rows AS row
MERGE (b:Brand {id: row.id})
WITH b, row WHERE coalesce(b.version, 0) <= row.version
SET b.name = row.name, b.style_category = row.style_category, b.version = row.version
WITH b, row
OPTIONAL MATCH (:Designer)-[old:ГОЛОВНИЙ_ДИЗАЙНЕР]->(b)
DELETE old
WITH DISTINCT b, row
MERGE (h:Designer {id: row.head_designer_id})
MERGE (h)-[:ГОЛОВНИЙ_ДИЗАЙНЕР]->(b)
"""
_SAVE_COLLECTIONS = """
UNWIND $rows AS row
MERGE (c:Collection {id: row.id})
WITH c, row WHERE coalesce(c.version, 0) <= row.version
SET c.title = row.title, c.season = row.season, c.year = row.year, c.version = row.version
WITH c, row
OPTIONAL MATCH (c)-[old:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(:Brand)
DELETE old
WITH DISTINCT c, row
OPTIONAL MATCH (:Designer)-[old:РОЗРОБИВ]->(c)
DELETE old
WITH DISTINCT c, row
MERGE (b:Brand {id: row.brand_id})
MERGE (c)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(b)
WITH c, row
UNWIND row.designer_ids AS designer_id
MERGE (d:Designer {id: designer_id})
MERGE (d)-[:РОЗРОБИВ]->(c)
"""
# Колаборації: інші дизайнери, що працювали над тими самими колекціями
_COLLABORATIONS = """
MATCH (d:Designer {id: $id})-[:РОЗРОБИВ]->(c:Collection)<-[:РОЗРОБИВ]-(p:Designer)
WHERE p <> d
RETURN p.id AS partner_id, p.name AS partner_name, c.id AS collection_id,
       c.title AS collection_title, c.year AS year
ORDER BY c.year DESC, c.title, p.name
LIMIT $limit
"""
# Схожі бренди: та сама стилістика і/або спільні дизайнери (бренд -> колекції -> дизайнери ->
# їхні колекції -> інші бренди). Спершу бренди того ж стилю, далі — за кількістю спільних дизайнерів.
_SIMILAR_BY_DESIGNERS = """
MATCH (b:Brand {id: $id})<-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]-(:Collection)<-[:РОЗРОБИВ]-(d:Designer)
      -[:РОЗРОБИВ]->(:Collection)-[:ПРЕДСТАВЛЕНА_БРЕНДОМ]->(o:Brand)
WHERE o <> b
WITH b, o, count(DISTINCT d) AS shared
RETURN o.id AS id, shared, o.style_category = b.style_category AS same_style
ORDER BY same_style DESC, shared DESC, o.name
LIMIT $limit
"""
_SIMILAR_BY_STYLE = """
MATCH (b:Brand {id: $id})
MATCH (o:Brand {style_category: b.style_category})
WHERE o <> b AND NOT o.id IN $exclude
RETURN o.id AS id, 0 AS shared, true AS same_style
ORDER BY o.name
LIMIT $limit
"""


def init_neo4j_schema(driver: Neo4jDriver) -> None:
    """Створює лише відсутні обмеження та індекси. «CREATE … IF NOT EXISTS» з кількох процесів
    одночасно бере схемні блокування і може дати DeadlockDetected — тому спершу перевірка."""
    records, _, _ = driver.execute_query("SHOW INDEXES YIELD name")
    existing = {r["name"] for r in records}
    for name, statement in NEO4J_SCHEMA.items():
        if name not in existing:
            driver.execute_query(statement)


def _is_unavailable(error: Exception) -> bool:
    """Neo4j недоступний: збій з'єднання драйвера (ServiceUnavailable, SessionExpired тощо),
    мережева помилка або ім'я вузла не резолвиться — контейнер/сервер вимкнено
    (драйвер кидає тоді ValueError «Cannot resolve address»)."""
    return (isinstance(error, (DriverError, OSError))
            or (isinstance(error, ValueError) and "resolve address" in str(error)))


class _Neo4jRepository:
    """Запобіжник (circuit breaker) на читання: після збою Neo4j BREAKER_SECONDS запити з
    шляху користувача до нього не йдуть зовсім — картка відкривається одразу з тим, що є
    в MongoDB, замість чекати таймаут з'єднання (≈4 с) на кожному запиті. Спільний для
    всіх репозиторіїв процесу: сервер Neo4j один. Запис (проєкцію) цей запобіжник не
    зачіпає: у проєктора свій, а відновлення з outbox має пробувати з'єднатися завжди."""
    BREAKER_SECONDS = 15.0
    _open_until = 0.0

    def __init__(self, driver: Neo4jDriver):
        self._driver = driver
        self._log = logging.getLogger("fashion.db.neo4j")

    def _query(self, name: str, cypher: str, write: bool = False, **params) -> list:
        if not write and time.monotonic() < _Neo4jRepository._open_until:
            raise DependencyUnavailableError("Neo4j: недоступний (запобіжник відкрито після недавнього збою)")
        try:
            records, summary, _ = self._driver.execute_query(
                cypher, params, routing_=RoutingControl.WRITE if write else RoutingControl.READ)
        except Exception as error:
            if not _is_unavailable(error):
                raise
            if not write:
                if time.monotonic() >= _Neo4jRepository._open_until:
                    self._log.warning("Neo4j недоступний (%s): %.0f с графові дані не запитуються",
                                      error, self.BREAKER_SECONDS)
                _Neo4jRepository._open_until = time.monotonic() + self.BREAKER_SECONDS
            raise DependencyUnavailableError(f"Neo4j: {error}") from error
        if not write and _Neo4jRepository._open_until:
            _Neo4jRepository._open_until = 0.0
            self._log.info("Neo4j знову доступний")
        if self._log.isEnabledFor(logging.DEBUG):
            self._log.debug("%s -> %s %d мс (перший рядок %d мс)", name, summary.server.address,
                            (summary.result_available_after or 0) + (summary.result_consumed_after or 0),
                            summary.result_available_after or 0)
        return records


    def clear(self) -> int:
        """Видаляє всі вузли й зв'язки частинами, щоб не вичерпати пам'ять Neo4j."""
        deleted = 0
        while True:
            [record] = self._query("clear", "MATCH (n) WITH n LIMIT 10000 DETACH DELETE n "
                                            "RETURN count(n) AS n", write=True)
            if not record["n"]:
                return deleted
            deleted += record["n"]


class Neo4jRelationRepository(_Neo4jRepository, RelationGraphRepository):
    """Рядки пакета сортуються за id: паралельні транзакції беруть блокування вузлів в одному
    порядку, що зменшує ймовірність взаємоблокування (DeadlockDetected). Якщо воно все ж
    трапилося, драйвер (execute_query) повторює транзакцію: це тимчасова помилка."""
    def save_graph(self, designers: list[Designer], brands: list[Brand],
                   collections: list[Collection]) -> None:
        if designers:
            self._query("save designers", _SAVE_DESIGNERS, write=True, rows=sorted((
                {"id": str(d.id), "name": d.name, "style": d.style, "version": d.version}
                for d in designers), key=lambda r: r["id"]))
        if brands:
            self._query("save brands", _SAVE_BRANDS, write=True, rows=sorted((
                {"id": str(b.id), "name": b.name, "style_category": b.style_category,
                 "head_designer_id": str(b.head_designer_id), "version": b.version}
                for b in brands), key=lambda r: r["id"]))
        if collections:
            self._query("save collections", _SAVE_COLLECTIONS, write=True, rows=sorted((
                {"id": str(c.id), "title": c.title, "season": c.season, "year": c.year,
                 "brand_id": str(c.brand_id), "designer_ids": sorted(str(i) for i in c.designer_ids),
                 "version": c.version}
                for c in collections), key=lambda r: r["id"]))

    def find_collaborations(self, designer_id: UUID, limit: int = 20) -> list[CollaborationDto]:
        return [CollaborationDto(UUID(r["partner_id"]), r["partner_name"] or "", UUID(r["collection_id"]),
                                 r["collection_title"] or "", r["year"] or 0)
                for r in self._query("collaborations", _COLLABORATIONS, id=str(designer_id), limit=limit)]

    def delete_node(self, entity_type: str, entity_id: UUID) -> None:
        label = NEO4J_LABELS[entity_type]
        self._query("delete node", f"MATCH (n:{label} {{id: $id}}) DETACH DELETE n", write=True,
                    id=str(entity_id))


class Neo4jRecommendationRepository(_Neo4jRepository, RecommendationGraphRepository):
    def find_similar_brands(self, brand_id: UUID, limit: int = 5) -> list[BrandSimilarityDto]:
        rows = self._query("similar brands (designers)", _SIMILAR_BY_DESIGNERS, id=str(brand_id),
                           limit=limit)
        if len(rows) < limit:  # доповнюємо брендами тієї ж стилістики
            rows += self._query("similar brands (style)", _SIMILAR_BY_STYLE, id=str(brand_id),
                                exclude=[r["id"] for r in rows], limit=limit - len(rows))
        return [BrandSimilarityDto(UUID(r["id"]), r["shared"], bool(r["same_style"])) for r in rows]


class Neo4jClusterStatusRepository(ClusterStatusRepository):
    """Neo4j Community — один сервер без реплік: показуємо лише, чи він доступний."""
    def __init__(self, driver: Neo4jDriver, host: str):
        self._driver = driver
        self._host = host

    def status(self) -> list[ClusterComponentDto]:
        try:
            self._driver.execute_query("RETURN 1", routing_=RoutingControl.READ)
            member = ReplicaMemberDto(self._host, node_of(self._host), "UP", True)
            return [ClusterComponentDto("neo4j", "neo4j", "ok", "один сервер (Community: без кластера)",
                                        [member])]
        except Exception as error:  # noqa: BLE001
            member = ReplicaMemberDto(self._host, node_of(self._host), "DOWN", False)
            return [ClusterComponentDto("neo4j", "neo4j", "down",
                                        f"недоступний; зміни чекають у черзі проєкцій ({type(error).__name__})",
                                        [member])]
