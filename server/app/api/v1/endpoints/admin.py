import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import admin_auth
from app.core.database import get_db
from app.crud import crud_mod
from app.models.mod import ModType
from app.schemas.admin import AdminLoginRequest, AdminLoginResponse, ServerProfileUpdate
from app.schemas.launcher import ServerProfileOut, UpdaterUrls
from app.schemas.mod import ExclusionCreate, ExclusionOut, ModOut, ModUpdate
from app.services import launcher_service, mod_service, modrinth_service, profile_service
from app.services.errors import ServiceError

router = APIRouter(prefix="/admin", tags=["admin"])
DB = Annotated[AsyncSession, Depends(get_db)]

_bearer = HTTPBearer(auto_error=False)


def require_admin(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> None:
    if not credentials or not admin_auth.verify_admin_token(credentials.credentials):
        raise HTTPException(status_code=401, detail="Требуется авторизация администратора")


@router.post("/login", response_model=AdminLoginResponse)
async def login(payload: AdminLoginRequest):
    if not hmac.compare_digest(payload.password, admin_auth.get_admin_password()):
        raise HTTPException(status_code=403, detail="Неверный пароль")
    return AdminLoginResponse(access_token=admin_auth.create_admin_token())


def _mod_error(exc: ServiceError) -> HTTPException:
    status = {"NotFound": 404, "MODRINTH": 502, "NO_PROFILE": 409, "CONFLICT": 409}.get(exc.error_code, 400)
    return HTTPException(status_code=status, detail=exc.message)


@router.get("/zip-exclusions", response_model=list[ExclusionOut], dependencies=[Depends(require_admin)])
async def zip_exclusions(key: str, db: DB):
    try:
        await mod_service.current_pack(db, key)
        return await crud_mod.exclusions(db, key)
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.post("/zip-exclusions", response_model=ExclusionOut, dependencies=[Depends(require_admin)])
async def disable_jar(payload: ExclusionCreate, db: DB):
    try:
        return await mod_service.add_exclusion(db, **payload.model_dump())
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.delete("/zip-exclusions/{exclusion_id}", status_code=204, dependencies=[Depends(require_admin)])
async def restore_jar(exclusion_id: int, key: str, db: DB):
    try:
        await mod_service.restore(db, key, exclusion_id)
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.get("/mods", response_model=list[ModOut], dependencies=[Depends(require_admin)])
async def list_mods(db: AsyncSession = Depends(get_db)):
    return await mod_service.list_all_mods(db)


@router.post("/mods", response_model=ModOut, dependencies=[Depends(require_admin)])
async def upload_mod(
    name: Annotated[str, Form(min_length=1, max_length=128)],
    mod_type: Annotated[ModType, Form()],
    loader: Annotated[str, Form(min_length=1, max_length=32)],
    mc_version: Annotated[str, Form(min_length=1, max_length=32)],
    file: Annotated[UploadFile, File()],
    db: DB,
    description: Annotated[str | None, Form(max_length=512)] = None,
    server_side: Annotated[bool, Form()] = True,
    client_side: Annotated[bool, Form()] = True,
    zip_mods_key: Annotated[str | None, Form()] = None,
):
    try:
        mod = await mod_service.upload_mod(
            db,
            name=name,
            description=description,
            file_name=file.filename or "mod.jar",
            mod_type=mod_type,
            loader=loader,
            mc_version=mc_version,
            content=await file.read(),
            server_side=server_side,
            client_side=client_side,
            zip_mods_key=zip_mods_key,
        )
    except ServiceError as exc:
        raise _mod_error(exc) from exc
    return mod


@router.patch("/mods/{mod_id}", response_model=ModOut, dependencies=[Depends(require_admin)])
async def update_mod(mod_id: int, payload: ModUpdate, db: AsyncSession = Depends(get_db)):
    fields = payload.model_dump(exclude_unset=True)
    if fields.get("name") is not None:
        fields["name"] = fields["name"].strip()
    if "description" in fields and fields["description"] is not None:
        fields["description"] = fields["description"].strip() or None
    # name/mod_type/loader/mc_version в БД не nullable — явный null не принимаем
    for key in ("name", "mod_type", "loader", "mc_version", "server_side", "client_side"):
        if key in fields and fields[key] is None:
            raise HTTPException(status_code=422, detail=f"Поле {key} не может быть null")
    try:
        return await mod_service.update_mod(db, mod_id, **fields)
    except ServiceError as exc:
        status = 404 if exc.error_code == "NotFound" else 400
        raise HTTPException(status_code=status, detail=exc.message) from exc


@router.delete("/mods/{mod_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_mod(mod_id: int, db: AsyncSession = Depends(get_db)):
    try:
        await mod_service.delete_mod(db, mod_id)
    except ServiceError as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc


ModrinthId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class ModrinthInstallRequest(BaseModel):
    project_id: ModrinthId
    mod_type: ModType = ModType.required
    zip_mods_key: str | None = None
    version_id: ModrinthId | None = None


class ModrinthVersionOut(BaseModel):
    version_id: str
    version: str
    title: str
    file_name: str
    version_type: str


@router.get("/modrinth/search", dependencies=[Depends(require_admin)])
async def modrinth_search(q: str = Query("", max_length=100), db: AsyncSession = Depends(get_db)):
    try:
        return await modrinth_service.search(db, q)
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.get("/modrinth/versions", response_model=list[ModrinthVersionOut], dependencies=[Depends(require_admin)])
async def modrinth_versions(project_id: ModrinthId, db: DB, zip_mods_key: str | None = None):
    try:
        return await modrinth_service.versions(db, project_id, zip_mods_key)
    except ServiceError as exc:
        raise _mod_error(exc) from exc


@router.post("/modrinth/install", dependencies=[Depends(require_admin)])
async def modrinth_install(payload: ModrinthInstallRequest, db: AsyncSession = Depends(get_db)):
    try:
        result = await modrinth_service.install(db, **payload.model_dump())
    except ServiceError as exc:
        raise _mod_error(exc) from exc
    return {
        "installed": [ModOut.model_validate(m) for m in result["installed"]],
        "skipped": result["skipped"],
    }


@router.get(
    "/profile", response_model=ServerProfileOut, response_model_exclude_defaults=True,
    dependencies=[Depends(require_admin)],
)
async def get_profile(db: AsyncSession = Depends(get_db)):
    try:
        return await profile_service.get_profile(db)
    except ServiceError as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc


@router.put(
    "/profile", response_model=ServerProfileOut, response_model_exclude_defaults=True,
    dependencies=[Depends(require_admin)],
)
async def update_profile(payload: ServerProfileUpdate, db: AsyncSession = Depends(get_db)):
    return await profile_service.update_profile(
        db,
        mc_version=payload.mc_version,
        loader=payload.loader,
        loader_version=payload.loader_version,
        server_address=payload.server_address,
        server_port=payload.server_port,
        client_zip_url=payload.client_zip_url,
    )


@router.get("/launcher/updater", dependencies=[Depends(require_admin)])
async def get_launcher_updater(db: Annotated[AsyncSession, Depends(get_db)]) -> UpdaterUrls:
    return await launcher_service.get_updater_urls(db)


@router.put("/launcher/updater", dependencies=[Depends(require_admin)])
async def update_launcher_updater(
    payload: UpdaterUrls, db: Annotated[AsyncSession, Depends(get_db)],
) -> UpdaterUrls:
    return await launcher_service.save_updater_urls(db, payload)
