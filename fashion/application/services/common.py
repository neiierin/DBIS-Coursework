"""Спільне для сервісів: перевірка посилань між сутностями, одиниця роботи без транзакції."""
from uuid import UUID

from fashion.application.errors import NotFoundError
from fashion.application.ports_out import UnitOfWork


SEARCH_CACHE_PREFIX = "search:"


def require(entity, name: str, entity_id: UUID):
    if entity is None:
        raise NotFoundError(name, entity_id)
    return entity


def require_touched(repository, ids: list[UUID], name: str) -> None:
    """Фіксує посилання в транзакції і перевіряє, що всі цілі існують (аналог FOREIGN KEY)."""
    unique = list(dict.fromkeys(ids))
    if unique and repository.touch(unique) != len(unique):
        found = {e.id for e in repository.get_by_ids(unique)}
        raise NotFoundError(name, next(i for i in unique if i not in found))


class _DirectUnitOfWork(UnitOfWork):
    """Без транзакцій: для тестів з підмінними репозиторіями та окремого mongod."""
    def run(self, work):
        return work()

    @property
    def transactional(self) -> bool:
        return False


NO_TRANSACTION = _DirectUnitOfWork()
