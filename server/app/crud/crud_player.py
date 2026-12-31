from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.player import Player, RegistrationSettings


async def registration_enabled(db: AsyncSession) -> bool:
    settings = await db.get(RegistrationSettings, 1)
    return settings is None or settings.enabled


async def get_by_username(db: AsyncSession, username: str) -> Player | None:
    result = await db.execute(select(Player).where(Player.username == username.lower()))
    return result.scalar_one_or_none()


async def get_by_uuid(db: AsyncSession, uuid: str) -> Player | None:
    result = await db.execute(select(Player).where(Player.uuid == uuid))
    return result.scalar_one_or_none()


async def get_by_uuid_and_token(db: AsyncSession, uuid: str, access_token: str) -> Player | None:
    result = await db.execute(
        select(Player).where(Player.uuid == uuid, Player.access_token == access_token, ~Player.is_blocked)
    )
    return result.scalar_one_or_none()


async def get_by_username_and_server(db: AsyncSession, username: str, server_id: str) -> Player | None:
    result = await db.execute(
        select(Player).where(Player.username == username.lower(), Player.server_id == server_id, ~Player.is_blocked)
    )
    return result.scalar_one_or_none()


async def create(db: AsyncSession, *, username: str, uuid: str, password_hash: str) -> Player:
    player = Player(username=username.lower(), uuid=uuid, password_hash=password_hash)
    db.add(player)
    await db.commit()
    await db.refresh(player)
    return player


# Check the credential again at write time: a concurrent reset or block
# must not let an in-flight login/join restore a revoked session.
async def set_access_token(db: AsyncSession, player: Player, access_token: str) -> Player | None:
    result = await db.execute(
        update(Player)
        .where(Player.id == player.id, ~Player.is_blocked, Player.password_hash == player.password_hash)
        .values(access_token=access_token, server_id=None)
        .returning(Player)
        .execution_options(populate_existing=True)
    )
    updated = result.scalar_one_or_none()
    await db.commit()
    return updated


async def set_server_id(db: AsyncSession, player: Player, server_id: str) -> bool:
    result = await db.execute(
        update(Player)
        .where(Player.id == player.id, ~Player.is_blocked, Player.access_token == player.access_token)
        .values(server_id=server_id)
    )
    await db.commit()
    return result.rowcount == 1


async def set_skin_hash(db: AsyncSession, player: Player, skin_hash: str | None) -> Player:
    player.skin_hash = skin_hash
    await db.commit()
    await db.refresh(player)
    return player


async def set_cape_hash(db: AsyncSession, player: Player, cape_hash: str | None) -> Player:
    player.cape_hash = cape_hash
    await db.commit()
    await db.refresh(player)
    return player
