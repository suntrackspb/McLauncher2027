from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.crud import crud_mod
from app.models.mod import ModType
from app.schemas.launcher import AuthlibJarOut, LauncherVersionOut, ServerProfileOut
from app.services import authlib_service, launcher_service, profile_service
from app.services.errors import ServiceError

router = APIRouter(prefix="/launcher", tags=["launcher"])


@router.get("/version", response_model=LauncherVersionOut)
async def version(db: Annotated[AsyncSession, Depends(get_db)]) -> LauncherVersionOut:
    """Версия и ZIP из GitHub Releases, ссылки на апдейтер из админки."""
    release = await launcher_service.get_latest_version()
    urls = await launcher_service.get_updater_urls(db)
    return release.model_copy(update={
        "updater_url_windows": str(urls.updater_url_windows or ""),
        "updater_url_macos": str(urls.updater_url_macos or ""),
    })


@router.get("/profile", response_model=ServerProfileOut, response_model_exclude_defaults=True)
async def profile(
    db: Annotated[AsyncSession, Depends(get_db)],
    supports_client_zip: bool = False,
    supports_zip_mods: bool = False,
) -> ServerProfileOut:
    """Профиль установки и подключения клиента."""
    try:
        current = await profile_service.get_profile(db)
    except ServiceError as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc
    if current.client_zip_url and not supports_client_zip:
        raise HTTPException(status_code=409, detail="Обновите лаунчер для установки сборки из ZIP")
    result = ServerProfileOut.model_validate(current)
    if (key := current.zip_mods_key) and not supports_zip_mods:
        # v0.2.2 понимает сам архив, но молча пропустит обязательные изменения к нему.
        if any(m.client_side and m.mod_type == ModType.required for m in await crud_mod.for_pack(db, key)) or any(
            e.client_side for e in await crud_mod.exclusions(db, key)
        ):
            raise HTTPException(status_code=409, detail="Обновите лаунчер для синхронизации модов сборки")
        result.zip_mods_key = None
    return result


@router.get("/authlib-jars", response_model=list[AuthlibJarOut])
async def authlib_jars() -> list[AuthlibJarOut]:
    """Пропатченные authlib-jar'ы (для skin/join-редиректа на наш бэкенд) —
    кладутся руками в storage/authlib_dir при деплое (см. ops-чеклист в
    DEV_PLAN.md), не зашиты в сборку лаунчера. Клиент скачивает и кэширует
    нужную версию сам (см. core/launch/authlib_patch.py)."""
    return authlib_service.list_jars()
