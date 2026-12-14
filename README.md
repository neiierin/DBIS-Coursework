# DBIS-Coursework
Mariia Pavliuk/Adelina Khytrenko/Kadina Diana

# `Controller -> Facade -> Service(s) -> Repository (порт) <- Adapter (MongoDB / Neo4j / Elasticsearch / Redis)`

Звіт про роботу (огляд архітектури, схеми модулів і класів, контейнеризація): [docs/report.md](docs/report.md)

## Запуск у Docker

```
docker compose up --build   # застосунок + MongoDB; лог пишеться в ./logs/app.log
docker compose down         # видалити контейнери (логи й дані MongoDB лишаються)

docker compose up generator                                        # генератор: 1000 записів у MongoDB
docker compose run --rm generator python -m fashion.main queries   # усі запити до MongoDB
```