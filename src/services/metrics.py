import logging
from datetime import UTC, datetime

from neomodel import adb

from src.services.scoring import compute_fragility, compute_inactivity_score

logger = logging.getLogger(__name__)


async def update_metrics_for_scan(scan_id: int) -> None:
    """
    Считает и записывает счётчики связей и fragility_score для всех узлов скана.
    Берет из БД полученные данных из источника ->
    исходя из данных считает хрупкость и активность ->
    обновляет поле fragility_score по рассчетам.
    """
    rows, _ = await adb.cypher_query(
        """
        MATCH (p: Package {scan_id: $scan_id})
        SET p.dependencies_count = COUNT { (p)-[:DEPENDS_ON]->(:Package) },
            p.used_by_count = COUNT { (p)<-[:DEPENDS_ON]-(:Package)}
        RETURN elementId(p) AS node_id,
                p.bus_factor AS bus_factor,
                p.is_archived AS is_archived,
                p.last_commit_at AS last_commit_at

        """,
        {"scan_id": scan_id},
    )

    if not rows:
        return

    now = datetime.now(UTC)
    updates = []

    for node_id, bus_factor, is_archived, last_commit_at in rows:
        days_since_commit = None
        if last_commit_at is not None:
            last_commit_py = datetime.fromtimestamp(last_commit_at, tz=UTC)
            days_since_commit = (now - last_commit_py).days

        inactivity = compute_inactivity_score(is_archived, days_since_commit)
        fragility = compute_fragility(bus_factor, inactivity)

        updates.append({"node_id": node_id, "fragility_score": fragility})

    await adb.cypher_query(
        """
        UNWIND $updates AS u
        MATCH (p:Package) WHERE elementId(p) = u.node_id
        SET p.fragility_score = u.fragility_score
        """,
        {"updates": updates},
    )
    logger.info("Метрики обновлены scan %d: nodes %d", scan_id, len(updates))
