# DBIS-Coursework
Mariia Pavliuk/Adelina Khytrenko/Kadina Diana

# `Controller -> Facade -> Service(s) -> Repository (порт) <- Adapter (MongoDB / Neo4j / Elasticsearch / Redis)`

Звіт про роботу (огляд архітектури, схеми модулів і класів, контейнеризація): [docs/report.md](docs/report.md)

## Запуск у Docker

```
docker compose up -d --build                                      # шардований кластер MongoDB, Elasticsearch, веб
                                                                  # UI: http://localhost:8000, API: http://localhost:8000/docs
docker compose run --rm generator                                 # генератор: 2000 записів у MongoDB та Elasticsearch
docker compose run --rm tools python -m fashion.main queries      # усі запити до MongoDB
docker compose run --rm tools python -m fashion.main benchmark    # запис: 1 шард проти 3
docker compose run --rm tools python -m fashion.main reindex      # перебудова індексу Elasticsearch
docker compose --profile demo run --rm demo                       # перевірка Docker (етап 6)
docker compose down                                               # зупинити (дані в томах, логи в ./logs)
```