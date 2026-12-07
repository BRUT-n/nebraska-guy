import logging

from src.core.celery_app import celery_app, run_async
from src.services.crawler import run_scan

logger = logging.getLogger(__name__)


@celery_app.task(name="run_scan_task")
def run_scan_task(scan_id: int, root_package: str, max_depth: int = 10, max_nodes: int = 1000):
    """
    Задача для воркера.
    """
    logger.info("[Task] Starting scan %d for %s", scan_id, root_package)
    try:
        ctx = run_async(run_scan(scan_id, root_package, max_depth, max_nodes))
    except Exception:
        logger.exception("[Task] Scan %d failed", scan_id)
        raise
    logger.info("[Task] Scan %d done: %d nodes", scan_id, ctx.nodes_count)
    return {
        "status": "completed",
        "nodes_count": ctx.nodes_count,
        "failed_packages": ctx.failed_packages,
    }
