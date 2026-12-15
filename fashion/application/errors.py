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


class DuplicateIdError(IntegrityViolationError):
    """Документ із таким id уже існує (унікальний індекс _id)."""


class ValidationFailedError(ValueError):
    """Дані не пройшли перевірку схеми (ORM або $jsonSchema у MongoDB)."""


class ConcurrentModificationError(RuntimeError):
    """Оптимістичне блокування: документ змінив хтось інший після того, як клієнт його прочитав
    (версія в If-Match не збігається з поточною). Клієнт має перечитати документ і повторити зміну."""
    def __init__(self, entity: str, entity_id: UUID, expected: int, actual: int | None):
        super().__init__(f"{entity} {entity_id}: очікувалась версія {expected}, поточна {actual}")
        self.entity = entity
        self.entity_id = entity_id
        self.expected = expected
        self.actual = actual


class DependencyUnavailableError(RuntimeError):
    """Допоміжне сховище (Neo4j, Redis) недоступне. Сервіси, для яких воно не критичне,
    повертають частковий результат замість помилки 500."""
