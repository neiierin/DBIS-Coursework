"""Сервіси — бізнес-логіка, по файлу на кожну область:

    catalog.py      бренди, дизайнери, колекції, моделі одягу (CRUD і перевірка посилань)
    relations.py    колаборації та схожі бренди (граф Neo4j)
    search.py       повнотекстовий пошук, нормалізація запиту, кеш і історія запитів
    analytics.py    map-reduce по шардах MongoDB
    generation.py   запис пакетів від генератора
    monitoring.py   панель керування і стан кластера
    logs.py         спільний журнал подій
    projection.py   розсилання змін з MongoDB в Elasticsearch, Neo4j і Redis (CQRS)
    common.py       спільні дрібниці для сервісів
"""
