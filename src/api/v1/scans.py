import logging

from fastapi import APIRouter, HTTPException, Path, Query, status
from pydantic import TypeAdapter
from src.database.crud.scans import get_list_scans, get_scan_by_id
from src.models.scan import ScanCreateSchema, ScanReadSchema
from src.services import scans as scans_service

router = APIRouter(prefix="/scans", tags=["scans"])

scans_list_adapter = TypeAdapter(list[ScanReadSchema])


logger = logging.getLogger(__name__)


# доработать для сервисного слоя и соединить все в одно
@router.post(
    "",
    response_model=ScanReadSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_scan(payload: ScanCreateSchema) -> ScanReadSchema:
    """
    Создает новую запись о скане в Postgres и отдает пользователю.
    Ставит задачу краулера в очередь Celery.
    """
    scan = await scans_service.create_and_queue_scan(payload.root_package, payload.root_ecosystem)
    return ScanReadSchema.model_validate(scan)


@router.get("/{scan_id}", response_model=ScanReadSchema)
async def get_scan(
    scan_id: int = Path(..., gt=0, description="Идентификатор скана"),
) -> ScanReadSchema:
    """
    Получить скан по его ID.
    """
    scan = await get_scan_by_id(scan_id=scan_id)
    if scan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Scan with id={scan_id} not found",
        )
    return ScanReadSchema.model_validate(scan)


@router.get(
    "",
    response_model=list[ScanReadSchema],
)
async def get_all_scans(
    limit: int = Query(
        default=10,
        ge=1,
        le=20,
        description="Максимальное количество возвращаемых сканов",
    ),
    offset: int = Query(default=0, ge=0, description="Смещение для итерации по страницам"),
) -> list[ScanReadSchema]:
    """
    Возвращает список сканов с пагинацией.
    """
    scans = await get_list_scans(limit=limit, offset=offset)
    return scans_list_adapter.validate_python(scans)
