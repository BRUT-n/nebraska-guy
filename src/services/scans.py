import logging

from src.database.crud import scans as crud_scans
from src.database.tables.tables import Scan
from src.services import tasks

logger = logging.getLogger(__name__)


async def create_and_queue_scan(
    root_package: str,
    root_ecosystem: str,
) -> Scan:
    """
    Создает новый скан в Postgres и ставит задачу Celery.
    """
    scan = await crud_scans.create_scan(root_package=root_package, root_ecosystem=root_ecosystem)

    task = tasks.run_scan_task.delay(scan.scan_id, scan.root_package)

    logger.info(
        "Поставлена задача %s в Celery для скана %d (%s)",
        task.id,
        scan.scan_id,
        root_package,
    )

    return scan
