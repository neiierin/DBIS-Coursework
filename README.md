# DBIS-Coursework
Mariia Pavliuk/Adelina Khytrenko/Kadina Diana

Варіант 11 — **«Модні бренди та дизайнери»**: бренди, дизайнери (модельєри), колекції, моделі одягу.

# `Controller -> Facade -> Service(s) -> Repository (порт) <- Adapter (MongoDB / Neo4j / Elasticsearch / Redis)`

Звіт про роботу (архітектура, СУБД, шардинг, map-reduce, пошук, кеш, тести, навантаження): [docs/report.md](docs/report.md)

| СУБД | Роль |
|---|---|
| MongoDB 7 (mongos + 3 шарди) | основне сховище, джерело істини |
| Elasticsearch 8.17 | повнотекстовий пошук: концепції, прес-релізи, біографії |
| Neo4j 5 | зв'язки дизайнер–колекція–бренд, колаборації, рекомендації схожих брендів |
| Redis 7 | кеш пошуку з нормалізованим ключем, статистика, швидкість генератора і читача |

## Запуск у Docker

```
docker compose up -d --build                                      # усі сервіси
                                                                  # UI: http://localhost:8000 (панель керування),
                                                                  # API: http://localhost:8000/docs, Neo4j Browser: http://localhost:7474
# швидкість генератора (0–5000 записів/с) і фонового читання задається слайдерами на панелі керування
docker compose run --rm tests                                     # автоматизовані тести (pytest)
docker compose run --rm tools python -m fashion.main generate --count 2000 --rate 0   # разова генерація
docker compose run --rm tools python -m fashion.main queries      # усі запити до MongoDB
docker compose run --rm tools python -m fashion.main benchmark    # запис: 1 шард проти 3
docker compose run --rm tools python -m fashion.main loadtest --rps 10 20 50   # навантажувальний тест API
docker compose run --rm tools python -m fashion.main reindex      # перебудова Elasticsearch і Neo4j з MongoDB
docker compose --profile demo run --rm demo                       # перевірка Docker (етап 6)
docker compose down                                               # зупинити (дані в томах, логи в ./logs)
```

Логи: `./logs/<команда>.log`. Рівень — через конфігураційний файл:
`LOG_CONFIG=fashion/config/logging.debug.json docker compose up -d` (DEBUG: кожен запит до БД, вузол і час) або `LOG_LEVEL=WARNING`.
