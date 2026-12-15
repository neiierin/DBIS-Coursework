"""Керування відмовами для демонстрації: вимкнути / ввімкнути «сервер» (усі контейнери з міткою
fashion.node=<вузол>) або окремий контейнер — кнопками на сторінці «Кластер».

    python -m fashion.chaos            HTTP на :8001; nginx віддає його як /api/chaos/*

Працює через Docker Engine API (сокет /var/run/docker.sock змонтовано лише в цей контейнер).
Тому сервіс живе окремо від вебвузлів: вимкнення node1 зупиняє web, але не сам пульт.
Дозволено лише контейнери цього проєкту на вузлах node1..node4; балансувальник (edge) і сам
пульт зупинити не можна. Призначено для локального стенда, не для робочого середовища.
"""
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException

from fashion.logging_setup import setup_logging

log = logging.getLogger("fashion.chaos")
NODES = ("node1", "node2", "node3", "node4")
PROJECT = os.getenv("COMPOSE_PROJECT_NAME", "dbis-coursework")
SOCKET = os.getenv("DOCKER_SOCKET", "/var/run/docker.sock")


class Docker:
    def __init__(self, socket_path: str = SOCKET):
        self._http = httpx.Client(transport=httpx.HTTPTransport(uds=socket_path),
                                  base_url="http://docker", timeout=30)

    def containers(self) -> list[dict]:
        filters = f'{{"label":["com.docker.compose.project={PROJECT}","fashion.node"]}}'
        response = self._http.get("/containers/json", params={"all": "true", "filters": filters})
        response.raise_for_status()
        result = []
        for c in response.json():
            labels = c.get("Labels", {})
            result.append({"name": c["Names"][0].lstrip("/"), "service": labels.get("com.docker.compose.service"),
                           "node": labels.get("fashion.node"), "state": c["State"], "status": c["Status"]})
        return sorted(result, key=lambda c: (c["node"] or "", c["name"]))

    def action(self, name: str, verb: str) -> None:
        response = self._http.post(f"/containers/{name}/{verb}", params={"t": 2} if verb == "stop" else None)
        if response.status_code not in (204, 304):
            raise HTTPException(response.status_code, response.text)


def create_app(docker: Docker) -> FastAPI:
    app = FastAPI(title="Fashion DBIS — керування відмовами")

    def allowed(name: str) -> dict:
        found = next((c for c in docker.containers() if c["name"] == name), None)
        if found is None or found["node"] not in NODES:
            raise HTTPException(404, f"Контейнер {name} не належить до вузлів {', '.join(NODES)}")
        return found

    @app.get("/api/chaos/containers")
    def containers():
        return {"enabled": True, "nodes": list(NODES),
                "containers": [c for c in docker.containers() if c["node"] in NODES]}

    @app.post("/api/chaos/nodes/{node}/{verb}")
    def node_action(node: str, verb: str):
        if node not in NODES or verb not in ("stop", "start"):
            raise HTTPException(400, "Вузол node1..node4, дія stop або start")
        members = [c for c in docker.containers() if c["node"] == node]
        started = time.perf_counter()
        # усі контейнери вузла — одночасно, як при вимкненні живлення сервера
        with ThreadPoolExecutor(max_workers=max(1, len(members))) as pool:
            list(pool.map(lambda c: docker.action(c["name"], verb), members))
        names = ", ".join(c["service"] for c in members)
        if verb == "stop":
            log.warning("ВИМКНЕНО сервер %s (імітація відмови): %s", node, names)
        else:
            log.warning("УВІМКНЕНО сервер %s: %s — члени наборів реплік доганяють оплог", node, names)
        return {"node": node, "action": verb, "containers": [c["name"] for c in members],
                "took_ms": round((time.perf_counter() - started) * 1000)}

    @app.post("/api/chaos/containers/{name}/{verb}")
    def container_action(name: str, verb: str):
        if verb not in ("stop", "start") or not re.fullmatch(r"[a-z0-9-]+", name):
            raise HTTPException(400, "Дія stop або start")
        c = allowed(name)
        docker.action(name, verb)
        log.warning("%s контейнер %s (%s, вузол %s)", "ЗУПИНЕНО" if verb == "stop" else "ЗАПУЩЕНО",
                    c["service"], name, c["node"])
        return {"container": name, "action": verb}

    return app


def main() -> None:
    import uvicorn
    setup_logging(Path(os.getenv("LOG_DIR", "logs")), "chaos.log")
    if os.getenv("REDIS_URL"):   # дії пульта видно на сторінці «Логи»
        from fashion.adapters import log_stream
        from fashion.adapters.outbound import RedisLogStoreRepository, redis_client
        log_stream.install(RedisLogStoreRepository(redis_client(os.environ["REDIS_URL"])), "chaos", {})
    if not Path(SOCKET).exists():
        log.error("Немає %s: керування відмовами вимкнено", SOCKET)
    uvicorn.run(create_app(Docker()), host="0.0.0.0", port=8001, log_config=None)


if __name__ == "__main__":
    main()
