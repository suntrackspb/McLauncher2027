from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.api.v1.endpoints.admin import DB, _mod_error, require_admin
from app.core.config import settings
from app.models.pack import Pack
from app.schemas.pack import (
    Catalog, Description, Key, Kind, ModrinthId, ModrinthPack, Name, PackOut, PackUpdate, Performance, Version,
)
from app.services import pack_service as service
from app.services.errors import ServiceError

router = APIRouter(tags=["packs"])
admin = APIRouter(prefix="/admin/packs", tags=["admin"], dependencies=[Depends(require_admin)])
files = APIRouter(tags=["packs"])


@contextmanager
def _errors():
    try:
        yield
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.get("/packs", response_model=Catalog)
async def catalog(db: DB):
    with _errors():
        return await service.catalog(db)


@files.get("/pack-files/{checksum}.zip", response_class=FileResponse)
async def download(checksum: str, db: DB):
    if len(checksum) != 128 or any(c not in "0123456789abcdef" for c in checksum):
        raise HTTPException(404, "Архив не найден")
    ref = await db.scalar(select(Pack.id).where(Pack.sha512 == checksum, Pack.project_id.is_(None)).limit(1))
    path = Path(settings.packs_storage_dir) / f"{checksum}.zip"
    if not ref or not path.is_file():
        raise HTTPException(404, "Архив не найден")
    return FileResponse(path, media_type="application/zip")


@admin.get("/search")
async def search(db: DB, key: Key, kind: Kind, q: Annotated[str, Query(max_length=100)] = ""):
    with _errors():
        return await service.search(await service.profile_for(db, key), kind, q)


@admin.get("/versions")
async def versions(db: DB, key: Key, kind: Kind, project_id: ModrinthId):
    with _errors():
        return await service.versions(await service.profile_for(db, key), kind, project_id)


@admin.post("/modrinth", response_model=PackOut)
async def import_version(db: DB, payload: ModrinthPack):
    with _errors():
        return await service.import_version(db, payload)


@admin.post("", response_model=PackOut)
async def upload(
    db: DB,
    file: Annotated[UploadFile, File()],
    key: Annotated[Key, Form()],
    kind: Annotated[Kind, Form()],
    name: Annotated[Name, Form()],
    version: Annotated[Version, Form()],
    description: Annotated[Description, Form()] = "",
    recommended: Annotated[bool, Form()] = False,
    performance: Annotated[Performance, Form()] = "",
):
    with _errors():
        return await service.upload(
            db, key=key, kind=kind, source=file.file, filename=file.filename or "",
            name=name, version=version, description=description, recommended=recommended, performance=performance,
        )


@admin.patch("/{pack_id}", response_model=PackOut)
async def change(db: DB, key: Key, pack_id: int, payload: PackUpdate):
    with _errors():
        pack = await service.get_pack(db, key, pack_id)
        for field, value in payload.model_dump(exclude_unset=True).items():
            if value is None:
                raise HTTPException(422, "Поля каталога не могут быть null")
            setattr(pack, field, value)
        await db.commit()
        return pack


@admin.delete("/{pack_id}", status_code=204)
async def remove(db: DB, key: Key, pack_id: int):
    with _errors():
        await service.remove(db, key, pack_id)
