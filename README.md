# DBIS-Coursework
Mariia Pavliuk/Adelina Khytrenko/Kadina Diana

Варіант 11 — **«Модні бренди та дизайнери»**: бренди, дизайнери (модельєри), колекції, моделі одягу.

# `Controller -> Facade -> Service(s) -> Repository (порт) <- Adapter (MongoDB / Neo4j / Elasticsearch / Redis)`

Звіт про роботу (архітектура, СУБД, шардинг, map-reduce, пошук, кеш, реплікація, міграції, ORM, транзакції, тести, навантаження): [Файли/Звіт.md](Файли/Звіт.md). Там само — PDF з вимогами.

| СУБД | Роль | Репліки |
|---|---|---|
| MongoDB 7 (2 mongos + 3 шарди) | основне сховище, джерело істини; ORM — MongoEngine | config-сервер і кожен шард — набір із 3 реплік на 3 з 4 «серверів» |
| Elasticsearch 8.17 | повнотекстовий пошук: концепції, прес-релізи, біографії | 3 вузли, 1 репліка кожного шарду |
| Neo4j 5 | зв'язки дизайнер–колекція–бренд, колаборації, рекомендації схожих брендів | один сервер (Community); при відмові зміни чекають у черзі outbox |
| Redis 7 | кеш пошуку з нормалізованим ключем, статистика, швидкість генератора і читача | master + репліка, 3 Sentinel (автоматичний failover) |

Застосунок: два вебвузли (`web`, `web-2`) за балансувальником nginx (`lb`).

## Запуск у Docker

```
docker compose up -d --build                                      # усі сервіси
                                                                  # UI: http://localhost:8000 (панель керування, сторінка «Кластер»),
                                                                  # API: http://localhost:8000/docs, Neo4j Browser: http://localhost:7474
# швидкість генератора (0–5000 записів/с) і фонового читання задається слайдерами на панелі керування
docker compose run --rm tests                                     # автоматизовані тести (pytest)
docker compose run --rm tools python -m fashion.main generate --count 2000 --rate 0   # разова генерація
docker compose run --rm tools python -m fashion.main queries      # усі запити до MongoDB
docker compose run --rm tools python -m fashion.main benchmark    # запис: 1 шард проти 3
docker compose run --rm tools python -m fashion.main loadtest --rps 10 20 50   # навантажувальний тест API
docker compose run --rm tools python -m fashion.main reindex      # перебудова Elasticsearch і Neo4j з MongoDB
docker compose run --rm tools python -m fashion.main migrate [--status]        # міграції схеми / журнал
docker compose --profile migration up -d mongo-target            # окремий сервер-ціль
docker compose run --rm tools python -m fashion.main transfer --target-uri mongodb://mongo-target:27017   # онлайн-перенесення бази
docker compose --profile demo run --rm demo                       # перевірка Docker (етап 6)
docker compose down                                               # зупинити (дані в томах, логи в ./logs)
```

Імітація відмови «сервера» (усі контейнери з міткою `fashion.node`):

```
sh docker/node.sh list
sh docker/node.sh stop node2        # вимкнути node1..node4
sh docker/node.sh start node2       # увімкнути: репліки наздоганяють самі
docker compose run --rm mongo-rs-init   # повернути первинні вузли MongoDB на «свої» сервери
```

Логи: `./logs/<команда>.log`. Рівень — через конфігураційний файл:
`LOG_CONFIG=fashion/config/logging.debug.json docker compose up -d` (DEBUG: кожен запит до БД, вузол і час) або `LOG_LEVEL=WARNING`.
