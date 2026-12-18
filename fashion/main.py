"""Командний рядок: запуск процесів і службових команд (застосунок збирає bootstrap.py).

    python -m fashion.main serve                       вебінтерфейс, панель керування і REST API (:8000)
    python -m fashion.main generator                   генератор, швидкість задає панель керування (0..5000/с)
    python -m fashion.main reader                      фонове читання, швидкість задає панель керування
    python -m fashion.main generate [--count N] [--rate R] [--seed S]   разова генерація N записів
    python -m fashion.main queries                     усі запити до MongoDB на живих даних
    python -m fashion.main reindex                     перебудувати Elasticsearch і Neo4j з MongoDB
    python -m fashion.main clear                       видалити всі дані (схема лишається)
    python -m fashion.main critic-reviews              коментарі критиків колекціям, де їх ще немає
    python -m fashion.main brand-styles                стиль бренду в колекціях, створених до міграції 008
    python -m fashion.main migrate [--status]          застосувати міграції схеми / показати журнал
    python -m fashion.main transfer --target-uri URI   онлайн-перенесення бази на інший сервер
    python -m fashion.main benchmark [--docs N]        запис: один шард проти трьох
    python -m fashion.main loadtest [--rps 10 20 50]   навантажувальний тест HTTP API (затримка, RPS)
    python -m fashion.main capacity [--seconds 10]     межа кожного шару окремо — діаграма вузьких місць

Налаштування — змінні оточення (див. Settings): MONGO_URI, MONGO_DB, MONGO_READ_PREFERENCE,
MONGO_TRANSACTIONS, AUTO_MIGRATE, ES_URL (кілька вузлів через кому), ES_INDEX_PREFIX, ES_REPLICAS,
NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, REDIS_URL (redis://… або sentinel://h1:26379,h2:26379/master/db;
порожня змінна вимикає відповідну БД), LOG_DIR, LOG_CONFIG, LOG_LEVEL, GENERATOR_COUNT,
GENERATOR_RATE, READER_RATE.
"""
import argparse
import logging
import os
import signal
import sys
import threading
from pathlib import Path

from fashion.adapters import log_stream
from fashion.adapters.storage.mongo import mongo_client
from fashion.adapters.workers.generator import DataGenerator
from fashion.adapters.workers.reader import ShadowReader
from fashion.application.services.logs import LogService
from fashion.bootstrap import build_application
from fashion.logging_setup import configured_levels, setup_logging
from fashion.maintenance import add_brand_styles, add_critic_reviews, clear_data, reindex, run_queries
from fashion.settings import Settings


log = logging.getLogger("fashion.main")


def _stop_event() -> threading.Event:
    """Event, який встановлюють SIGTERM (docker stop) і Ctrl+C: воркер дописує поточний пакет."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return stop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fashion.main")
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="разова генерація даних")
    generate.add_argument("--count", type=int, default=int(os.getenv("GENERATOR_COUNT", "500")),
                          help="скільки записів створити; 0 — без обмеження")
    generate.add_argument("--rate", type=float, default=float(os.getenv("GENERATOR_RATE", "5")),
                          help="записів за секунду; 0 — без затримки")
    generate.add_argument("--seed", type=int, default=None)
    generator = commands.add_parser("generator", help="генератор зі швидкістю з панелі керування")
    generator.add_argument("--rate", type=float, default=float(os.getenv("GENERATOR_RATE", "0")),
                           help="початкова швидкість, якщо на панелі ще не задано; 0 — пауза")
    reader = commands.add_parser("reader", help="фонове читання зі швидкістю з панелі керування")
    reader.add_argument("--rate", type=float, default=float(os.getenv("READER_RATE", "0")))
    reader.add_argument("--threads", type=int, default=16)
    commands.add_parser("queries", help="виконати всі запити до MongoDB і вивести результат")
    commands.add_parser("reindex", help="перебудувати Elasticsearch і Neo4j з MongoDB")
    commands.add_parser("clear", help="видалити всі дані з усіх БД (схема лишається)")
    commands.add_parser("critic-reviews", help="коментарі критиків колекціям, де їх ще немає")
    commands.add_parser("brand-styles", help="стиль бренду в колекціях, створених до міграції 008")
    migrate = commands.add_parser("migrate", help="застосувати міграції схеми")
    migrate.add_argument("--status", action="store_true", help="лише показати журнал міграцій")
    transfer = commands.add_parser("transfer", help="онлайн-перенесення бази на інший сервер")
    transfer.add_argument("--target-uri", required=True)
    transfer.add_argument("--target-db", default=None, help="за замовчуванням — та сама назва бази")
    transfer.add_argument("--idle", type=float, default=5.0, help="завершити, коли змін немає N секунд")
    serve = commands.add_parser("serve", help="вебінтерфейс і REST API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    benchmark = commands.add_parser("benchmark", help="швидкість запису: один шард проти трьох")
    benchmark.add_argument("--docs", type=int, default=20_000, help="документів на прогін (пакетний режим)")
    benchmark.add_argument("--repeats", type=int, default=3)
    loadtest = commands.add_parser("loadtest", help="навантажувальний тест HTTP API")
    loadtest.add_argument("--url", default=os.getenv("API_URL", "http://web:8000"))
    loadtest.add_argument("--rps", type=float, nargs="+", default=[10, 20, 50])
    loadtest.add_argument("--seconds", type=float, default=20)
    capacity = commands.add_parser("capacity", help="пропускна здатність кожного шару (діаграма вузьких місць)")
    capacity.add_argument("--url", default=os.getenv("API_URL", "http://lb:8000"))
    capacity.add_argument("--seconds", type=float, default=10, help="тривалість вимірювання кожного шару")
    capacity.add_argument("--processes", type=int, default=4)
    capacity.add_argument("--threads", type=int, default=8, help="потоків у кожному процесі")
    args = parser.parse_args(argv)

    setup_logging(Path(os.getenv("LOG_DIR", "logs")), f"{args.command}.log")
    settings = Settings.from_env()
    log.info("MongoDB: %s/%s, Elasticsearch: %s, Neo4j: %s, Redis: %s", settings.mongo_uri,
             settings.mongo_db, settings.es_url or "вимкнено", settings.neo4j_uri or "вимкнено",
             settings.redis_url or "вимкнено")

    if args.command == "benchmark":
        from fashion.tools.benchmark import run_benchmark
        run_benchmark(settings.mongo_uri, Path(os.getenv("LOG_DIR", "logs")), args.docs, args.repeats)
        return 0
    if args.command == "loadtest":
        from fashion.tools.loadtest import run_loadtest
        run_loadtest(args.url, args.rps, args.seconds, Path(os.getenv("LOG_DIR", "logs")))
        return 0
    if args.command == "capacity":
        from fashion.tools.capacity import run_capacity
        run_capacity(settings, args.url, args.seconds, Path(os.getenv("LOG_DIR", "logs")),
                     args.processes, args.threads)
        return 0

    app = build_application(settings, migrate=False if args.command == "migrate" else None)
    journal = None
    if app.log_store is not None:   # логи процесу -> спільний журнал (сторінка «Логи»)
        journal = log_stream.install(app.log_store, args.command, configured_levels(LogService.LOGGERS))
    log.info("Шардований кластер: %s, транзакції: %s", "так" if app.sharded else "ні (окремий mongod)",
             "так" if app.unit_of_work.transactional else "ні")
    try:
        if args.command == "generate":
            DataGenerator(app.generation_facade, args.rate, args.seed).run(args.count or None)
        elif args.command in ("generator", "reader"):
            if app.monitoring_facade is None:
                log.error("REDIS_URL не задано: швидкість нема звідки читати")
                return 1
            if app.monitoring_facade.target_rate(args.command) is None:
                app.monitoring_facade.set_rates(**{"generator": None, "reader": None, args.command: args.rate})
            stop = _stop_event()
            if args.command == "generator":
                app.projector.start_recovery()   # відкладені проєкції (outbox) — у фоні
                DataGenerator(app.generation_facade, args.rate, workers=app.monitoring_facade,
                              memory=app.memory).run(controlled=True, stop=stop)
            else:
                ShadowReader(app.collection_facade, app.brand_facade, app.monitoring_facade,
                             threads=args.threads).run(stop=stop)
        elif args.command == "queries":
            run_queries(app)
        elif args.command == "reindex":
            reindex(app)
        elif args.command == "clear":
            clear_data(app)
        elif args.command == "critic-reviews":
            add_critic_reviews(app)
        elif args.command == "brand-styles":
            add_brand_styles(app)
        elif args.command == "migrate":
            if not args.status:
                applied = app.migrations.migrate()
                log.info("Застосовано: %s", ", ".join(applied) if applied else "нічого (схема актуальна)")
            for migration_id, description, record in app.migrations.status():
                log.info("%-28s %-55s %s", migration_id, description,
                         f"{record['applied_at']:%Y-%m-%d %H:%M:%S} {record['duration_ms']:.0f} мс — "
                         f"{record['summary']}" if record else "ОЧІКУЄ")
        elif args.command == "transfer":
            from fashion.adapters.storage.transfer import transfer as run_transfer
            target = mongo_client(args.target_uri, serverSelectionTimeoutMS=30_000)
            report = run_transfer(app.client, settings.mongo_db, target, args.target_db or settings.mongo_db,
                                  idle_seconds=args.idle)
            target.close()
            return 0 if report.ok else 2
        elif args.command == "serve":
            import uvicorn

            from fashion.adapters.web.routes import Controllers, create_app
            if app.monitoring:
                app.monitoring.start_sampler()
            app.projector.start_recovery()
            web = create_app(Controllers(
                designers=app.designer_controller, brands=app.brand_controller,
                collections=app.collection_controller, search=app.search_controller,
                analytics=app.analytics_controller, recommendations=app.recommendation_controller,
                monitor=app.monitor_controller, cluster=app.cluster_controller, logs=app.log_controller))
            uvicorn.run(web, host=args.host, port=args.port, log_config=None)
    except KeyboardInterrupt:
        log.info("Зупинено користувачем")
    finally:
        if journal is not None:
            journal.close()   # дописати буфер у журнал до закриття з'єднання з Redis
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
