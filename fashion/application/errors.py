# Помилки прикладного рівня
from uuid import UUID


class NotFoundError(LookupError):
    """Сутність із таким id не існує."""
    def __init__(self, entity: str, entity_id: UUID):
        super().__init__(f"{entity} {entity_id} не знайдено")
        self.entity = entity
        self.entity_id = entity_id


class IntegrityViolationError(ValueError):
    """Операція порушила б посилання між сутностями (аналог зовнішнього ключа в SQL)."""


class DependencyUnavailableError(RuntimeError):
    """Допоміжне сховище (Neo4j, Redis) недоступне. Сервіси, для яких воно не критичне,
    повертають частковий результат замість помилки 500."""
