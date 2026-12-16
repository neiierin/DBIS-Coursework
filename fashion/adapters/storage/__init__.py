"""Сховища (вихідні адаптери): реалізації портів ports_out для кожної бази даних.

    mongo.py, mongo_repositories.py, mongo_cluster.py   MongoDB — основне сховище
    orm.py                                             опис документів MongoDB (MongoEngine)
    migrations.py                                      версіоновані міграції схеми
    transfer.py                                        онлайн-перенесення бази на інший сервер
    elasticsearch_index.py                             Elasticsearch — повнотекстовий пошук
    neo4j_graph.py                                     Neo4j — граф зв'язків і рекомендації
    redis_store.py                                     Redis — кеш, журнал логів, керування воркерами
    cluster_nodes.py                                   на якому «сервері» працює кожен контейнер
"""
