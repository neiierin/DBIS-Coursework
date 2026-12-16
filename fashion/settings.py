"""Налаштування застосунку зі змінних оточення."""
import os
from dataclasses import dataclass


@dataclass
class Settings:
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "fashion"
    mongo_read_preference: str | None = None   # перекриває readPreference з URI (фоновий читач)
    transactions: bool = True                  # MONGO_TRANSACTIONS=0 — запис без транзакцій
    generator_transactions: bool = False       # GENERATOR_TRANSACTIONS=1 — пакет генератора в транзакції
    auto_migrate: bool = True                  # AUTO_MIGRATE=0 — міграції лише командою migrate
    background_projection: bool = True         # генератор: проєкції в ES/Neo4j у фоновому потоці
    es_url: str | None = None
    es_index_prefix: str = ""                  # тести: окремі індекси test_*
    es_replicas: int = 0
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    redis_url: str | None = None
    memory_pause_mb: float = 1024              # MEMORY_PAUSE_MB: менше вільної пам'яті — запис на паузі

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mongo_uri=os.getenv("MONGO_URI", cls.mongo_uri),
            mongo_db=os.getenv("MONGO_DB", cls.mongo_db),
            mongo_read_preference=os.getenv("MONGO_READ_PREFERENCE") or None,
            transactions=os.getenv("MONGO_TRANSACTIONS", "1") != "0",
            generator_transactions=os.getenv("GENERATOR_TRANSACTIONS", "0") == "1",
            auto_migrate=os.getenv("AUTO_MIGRATE", "1") != "0",
            background_projection=os.getenv("BACKGROUND_PROJECTION", "1") != "0",
            es_url=os.getenv("ES_URL") or None,
            es_index_prefix=os.getenv("ES_INDEX_PREFIX", ""),
            es_replicas=int(os.getenv("ES_REPLICAS", "0")),
            neo4j_uri=os.getenv("NEO4J_URI") or None,
            neo4j_user=os.getenv("NEO4J_USER", cls.neo4j_user),
            neo4j_password=os.getenv("NEO4J_PASSWORD", ""),
            redis_url=os.getenv("REDIS_URL") or None,
            memory_pause_mb=float(os.getenv("MEMORY_PAUSE_MB", cls.memory_pause_mb)),
        )
