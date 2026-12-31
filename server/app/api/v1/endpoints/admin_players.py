from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, SecretStr, StrictBool
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.admin import require_admin
from app.core.database import get_db
from app.core.security import hash_password
from app.crud import crud_player
from app.models.player import Player, RegistrationSettings

router = APIRouter(prefix="/admin/players", tags=["admin"], dependencies=[Depends(require_admin)])
Database = Annotated[AsyncSession, Depends(get_db)]


class PlayerInfo(BaseModel):
    id: int
    username: str
    uuid: str
    created_at: datetime
    is_blocked: bool
    skin_hash: str | None
    cape_hash: str | None
    server_id: str | None
    has_token: bool


class PlayerPage(BaseModel):
    items: list[PlayerInfo]
    total: int


class BlockRequest(BaseModel):
    is_blocked: StrictBool


class PasswordRequest(BaseModel):
    password: SecretStr


class Registration(BaseModel):
    enabled: StrictBool


@router.get("/registration")
async def get_registration(db: Database) -> Registration:
    return Registration(enabled=await crud_player.registration_enabled(db))


@router.put("/registration", status_code=204)
async def set_registration(payload: Registration, db: Database) -> None:
    await db.merge(RegistrationSettings(id=1, enabled=payload.enabled))
    await db.commit()


@router.get("")
async def list_players(
    db: Database,
    q: Annotated[str, Query(max_length=64)] = "",
    blocked: bool | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> PlayerPage:
    filters = []
    term = q.strip().lower()
    if term:
        filters.append(
            Player.username.contains(term, autoescape=True)
            | Player.uuid.contains(term.replace("-", "") or term, autoescape=True)
        )
    if blocked is not None:
        filters.append(Player.is_blocked == blocked)
    total = await db.scalar(select(func.count()).select_from(Player).where(*filters))
    rows = await db.execute(
        select(
            Player.id, Player.username, Player.uuid, Player.created_at, Player.is_blocked,
            Player.skin_hash, Player.cape_hash, Player.server_id,
            Player.access_token.is_not(None).label("has_token"),
        ).where(*filters).order_by(Player.id.desc()).offset(offset).limit(limit)
    )
    return PlayerPage(items=[PlayerInfo.model_validate(row) for row in rows.mappings()], total=total)


async def _apply(db: AsyncSession, uuid: str, statement) -> None:
    result = await db.execute(statement.where(Player.uuid == uuid))
    if result.rowcount != 1:
        raise HTTPException(404, "Игрок не найден")
    await db.commit()


@router.patch("/{uuid}", status_code=204)
async def set_block(uuid: str, payload: BlockRequest, db: Database) -> None:
    statement = update(Player).values(is_blocked=payload.is_blocked)
    if payload.is_blocked:
        statement = statement.values(access_token=None, server_id=None)
    await _apply(db, uuid, statement)


@router.put("/{uuid}/password", status_code=204)
async def reset_password(uuid: str, payload: PasswordRequest, db: Database) -> None:
    password = payload.password.get_secret_value()
    if len(password) < 4 or not password.strip() or len(password.encode()) > 72:
        raise HTTPException(422, "Пароль должен содержать от 4 символов до 72 байт и не состоять из пробелов")
    digest = await run_in_threadpool(hash_password, password)
    await _apply(db, uuid, update(Player).values(password_hash=digest, access_token=None, server_id=None))


@router.delete("/{uuid}", status_code=204)
async def delete_player(uuid: str, db: Database) -> None:
    await _apply(db, uuid, delete(Player))
