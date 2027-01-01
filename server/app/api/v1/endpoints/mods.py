from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.crud import crud_mod
from app.models.mod import ModType
from app.schemas.mod import ModOut, ZipOverlay
from app.services import mod_service
from app.services.errors import ServiceError

router = APIRouter(prefix="/mods", tags=["mods"])


@router.get("/overlay", response_model=ZipOverlay)
async def overlay(
    key: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Только изменения к активному архиву, включая восстановление при пустом списке."""
    try:
        await mod_service.current_pack(db, key)
    except ServiceError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    mods = [m for m in await crud_mod.for_pack(db, key) if m.client_side]
    return {
        "required": [m for m in mods if m.mod_type == ModType.required],
        "optional": [m for m in mods if m.mod_type == ModType.optional],
        "disabled": [e.file_name for e in await crud_mod.exclusions(db, key) if e.client_side],
    }


@router.get("/manifest", response_model=list[ModOut])
async def manifest(
    loader: str,
    mc_version: str,
    db: AsyncSession = Depends(get_db),
):
    """Обязательные моды — клиент сверяет с локальной папкой mods/ и
    докачивает/удаляет расхождения."""
    return await mod_service.get_required_mods(db, loader, mc_version)


@router.get("/optional", response_model=list[ModOut])
async def optional(
    loader: str,
    mc_version: str,
    db: AsyncSession = Depends(get_db),
):
    """Каталог опциональных модов. Какие из них включены — решает и хранит клиент
    локально, сервер это не отслеживает (см. DEV_PLAN.md)."""
    return await mod_service.get_optional_mods(db, loader, mc_version)
