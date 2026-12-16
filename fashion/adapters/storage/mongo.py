"""MongoDB: підключення, журнал команд, транзакції (одиниця роботи)."""
import logging
from contextvars import ContextVar
from typing import Callable

from pymongo import MongoClient, ReadPreference, monitoring
from pymongo.client_session import ClientSession
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from fashion.adapters.storage import orm
from fashion.application.ports_out import UnitOfWork


class MongoCommandLogger(monitoring.CommandListener):
    """DEBUG-трасування: кожна команда MongoDB, вузол, що відповів, і час відповіді."""
    def __init__(self):
        self._log = logging.getLogger("fashion.db.mongo")
        self._targets: dict[int, str] = {}   # request_id -> база.колекція (є лише в started)

    def started(self, event):
        if not self._log.isEnabledFor(logging.DEBUG):
            return
        target = event.command.get(event.command_name)
        self._targets[event.request_id] = (f"{event.database_name}.{target}" if isinstance(target, str)
                                           else event.database_name)

    def succeeded(self, event):
        host, port = event.connection_id
        self._log.debug("%s %s -> %s:%s %.2f мс", event.command_name,
                        self._targets.pop(event.request_id, event.database_name),
                        host, port, event.duration_micros / 1000)

    def failed(self, event):
        host, port = event.connection_id
        self._log.warning("%s %s -> %s:%s ПОМИЛКА за %.2f мс: %s", event.command_name,
                          self._targets.pop(event.request_id, event.database_name), host, port,
                          event.duration_micros / 1000, event.failure)


def _listeners() -> list:
    # Слухач підключено завжди: рівень DEBUG можна ввімкнути зі сторінки «Логи» без перезапуску,
    # а невдалі команди (WARNING) потрібні і на рівні INFO. Вимкнений DEBUG коштує одну перевірку рівня.
    return [MongoCommandLogger()]


def mongo_client(uri: str, **options) -> MongoClient:
    """Окремий клієнт драйвера (шарди напряму, сервер-ціль міграції). UUID зберігаються як _id."""
    return MongoClient(uri, uuidRepresentation="standard", event_listeners=_listeners(), **options)


def connect_orm(uri: str, db_name: str, **options) -> MongoClient:
    """Підключення ORM (MongoEngine); повертає його MongoClient для міграцій і транзакцій."""
    return orm.connect(uri, db_name, event_listeners=_listeners(), **options)


def is_sharded_cluster(client: MongoClient) -> bool:
    return client.admin.command("hello").get("msg") == "isdbgrid"


def supports_transactions(client: MongoClient) -> bool:
    """Транзакції є в наборі реплік і в шардованому кластері (MongoDB 4.2+), але не в окремому mongod."""
    hello = client.admin.command("hello")
    return hello.get("msg") == "isdbgrid" or "setName" in hello


SESSION: ContextVar[ClientSession | None] = ContextVar("mongo_session", default=None)


class MongoUnitOfWork(UnitOfWork):
    """Транзакція MongoDB (на кількох шардах — двофазна фіксація через mongos).

    readConcern "snapshot": усі читання транзакції бачать один знімок даних.
    writeConcern "majority": фіксація підтверджується, лише коли зміни є на більшості членів
    кожного набору реплік — після падіння первинного вузла вони не відкотяться.
    Тимчасові помилки (WriteConflict, вибори первинного вузла, LockTimeout) мають мітку
    TransientTransactionError: with_transaction повторює всю транзакцію до 120 с.
    Сесія зберігається в ContextVar — репозиторії беруть її самі, сервіси про неї не знають.
    """
    def __init__(self, client: MongoClient, enabled: bool = True):
        self._client = client
        self._enabled = enabled and supports_transactions(client)
        self._log = logging.getLogger("fashion.db.mongo")

    @property
    def transactional(self) -> bool:
        return self._enabled

    def run(self, work: Callable):
        if not self._enabled or SESSION.get() is not None:   # вкладений виклик — у тій самій транзакції
            return work()
        attempts = 0

        def callback(_session):
            nonlocal attempts
            attempts += 1
            return work()
        with self._client.start_session() as session:
            token = SESSION.set(session)
            try:
                result = session.with_transaction(
                    callback, read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority", wtimeout=15_000),
                    read_preference=ReadPreference.PRIMARY)
            finally:
                SESSION.reset(token)
        if attempts > 1:
            self._log.warning("Транзакцію повторено %d раз(и) через тимчасовий конфлікт", attempts - 1)
        return result
