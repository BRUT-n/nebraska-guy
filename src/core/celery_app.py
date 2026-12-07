import asyncio

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown
from neomodel import adb, get_config

from src.core.redis_client import close_redis_client, get_redis_client
from src.settings import build_neo4j_url, build_redis_url

celery_app = Celery(
    "nebraska_guy",
    broker=build_redis_url(db_num=0),
    backend=build_redis_url(db_num=1),
    include=["src.services.tasks"],
)

celery_app.conf.update(
    task_track_started=True,
    broker_connection_retry=True,
    broker_connection_retry_on_startup=True,
    task_acks_late=True,  # защита от удаления задачи до выполнения
    task_reject_on_worker_lost=True,  # возвращает задачу в очередь если процесс исчез
    broker_transport_options={"visibility_timeout": 300},  # лимит видимости задачи, 5 минут для dev
)

_worker_loop = None


def run_async(coro):
    """
    Обертка для запуска асинхронных функций внутри задач в Celery.
    Содержит проверку активности event loop.
    """
    if _worker_loop is None or _worker_loop.is_closed():
        raise RuntimeError("Event Loop воркера не задан или уже закрыт. ")
    return _worker_loop.run_until_complete(coro)


@worker_process_init.connect
def init_worker(**kwargs):
    """
    Инициируется глобальный Event Loop и открываются постоянные соединения с Redis и Neo4j.
    """
    config = get_config()
    config.database_url = build_neo4j_url()
    global _worker_loop
    _worker_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_worker_loop)

    # Инициализация подключения к Neo4j и Redis на весь процесс
    _worker_loop.run_until_complete(adb.set_connection(config.database_url))
    client = _worker_loop.run_until_complete(get_redis_client())
    _worker_loop.run_until_complete(client.ping())


@worker_process_shutdown.connect
def shutdown_worker(**kwargs):
    """
    Закрывает соединения с БД и сам Event Loop после завершения работы воркера.
    """
    global _worker_loop
    if _worker_loop and not _worker_loop.is_closed():
        try:
            _worker_loop.run_until_complete(adb.close_connection())
            _worker_loop.run_until_complete(close_redis_client())
        finally:
            _worker_loop.close()
            _worker_loop = None
