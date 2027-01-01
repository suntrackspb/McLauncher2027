from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mod import Mod, ModType, ZipExclusion


async def get_by_filter(
    db: AsyncSession, *, mod_type: ModType, loader: str, mc_version: str
) -> list[Mod]:
    result = await db.execute(
        select(Mod).where(
            Mod.zip_mods_key.is_(None),
            Mod.client_side.is_(True),
            Mod.mod_type == mod_type,
            Mod.loader == loader,
            Mod.mc_version == mc_version,
        )
    )
    return list(result.scalars().all())


async def get_all(db: AsyncSession) -> list[Mod]:
    result = await db.execute(select(Mod).order_by(Mod.id))
    return list(result.scalars().all())


async def for_pack(db: AsyncSession, key: str | None) -> list[Mod]:
    result = await db.scalars(select(Mod).where(Mod.zip_mods_key == key).order_by(Mod.id))
    return list(result)


async def exclusions(db: AsyncSession, key: str) -> list[ZipExclusion]:
    result = await db.scalars(
        select(ZipExclusion).where(ZipExclusion.zip_mods_key == key).order_by(ZipExclusion.file_name)
    )
    return list(result)


async def get_by_id(db: AsyncSession, mod_id: int) -> Mod | None:
    result = await db.execute(select(Mod).where(Mod.id == mod_id))
    return result.scalar_one_or_none()


async def create(
    db: AsyncSession,
    *,
    name: str,
    description: str | None,
    file_name: str,
    url: str,
    file_hash: str,
    size: int,
    mod_type: ModType,
    loader: str,
    mc_version: str,
    server_side: bool = True,
    client_side: bool = True,
    zip_mods_key: str | None = None,
    commit: bool = True,
    modrinth_project_id: str | None = None,
) -> Mod:
    mod = Mod(
        name=name,
        description=description,
        file_name=file_name,
        url=url,
        file_hash=file_hash,
        size=size,
        mod_type=mod_type,
        loader=loader,
        mc_version=mc_version,
        server_side=server_side,
        client_side=client_side,
        zip_mods_key=zip_mods_key,
        modrinth_project_id=modrinth_project_id,
    )
    db.add(mod)
    if commit:
        await db.commit()
        await db.refresh(mod)
    else:
        await db.flush()
    return mod


async def count_by_hash(db: AsyncSession, file_hash: str) -> int:
    result = await db.execute(select(func.count()).select_from(Mod).where(Mod.file_hash == file_hash))
    return result.scalar_one()


async def update(db: AsyncSession, mod: Mod, **fields) -> Mod:
    for key, value in fields.items():
        setattr(mod, key, value)
    await db.commit()
    await db.refresh(mod)
    return mod


async def delete(db: AsyncSession, mod: Mod) -> None:
    await db.delete(mod)
    await db.commit()
