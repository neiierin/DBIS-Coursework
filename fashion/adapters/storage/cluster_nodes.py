"""На якому «сервері» (node1–node4) працює кожен контейнер — для сторінки «Кластер»."""
import json
from pathlib import Path


# Розміщення контейнерів по «серверах» — для сторінки стану кластера (те саме, що мітки
# fashion.node у docker-compose.yml)
_TOPOLOGY = json.loads(
    (Path(__file__).resolve().parents[2] / "config" / "topology.json").read_text(encoding="utf-8"))
TOPOLOGY: dict[str, str] = _TOPOLOGY["nodes"]
ADDRESSES: dict[str, str] = _TOPOLOGY["addresses"]   # фіксовані IP (Redis, Sentinel) -> ім'я


def host_name(host: str) -> str:
    """'172.28.10.11' -> 'redis'; імена лишаються як є."""
    return ADDRESSES.get(host, host)


def node_of(host: str) -> str:
    return TOPOLOGY.get(host_name(host.split(":")[0]), "")
