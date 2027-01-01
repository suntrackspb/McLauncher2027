import asyncio

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import crud_mod, crud_server_profile
from app.models.mod import Mod, ModType, ZipExclusion
from app.services import mod_storage
from app.services.errors import ServiceError
from app.services.mod_names import jar_key, valid_jar_name


async def current_pack(
    db: AsyncSession, key: str | None, loader: str | None = None, mc_version: str | None = None,
) -> str | None:
    """Привязка новой записи к активному архиву. Старый профиль не меняет другой ZIP."""
    profile = await crud_server_profile.get(db)
    current = profile.zip_mods_key if profile else None
    if key is not None and current != key:
        raise ServiceError("Профиль изменился. Обновите список модов.", error_code="CONFLICT")
    if current and loader and (loader.lower() != profile.loader.lower() or mc_version != profile.mc_version):
        raise ServiceError("Версия или загрузчик не совпадают с ZIP-профилем", error_code="CONFLICT")
    return current


def _check_sides(client: bool, server: bool) -> None:
    if not client and not server:
        raise ServiceError("Выберите игроков, сервер или обе стороны", error_code="BadRequest")


async def _check_name(db: AsyncSession, key: str | None, name: str) -> None:
    if not valid_jar_name(name):
        raise ServiceError("Укажите точное имя файла .jar без пути и шаблонов", error_code="BadRequest")
    if key:
        taken = [m.file_name for m in await crud_mod.for_pack(db, key)]
        taken.extend(e.file_name for e in await crud_mod.exclusions(db, key))
        if jar_key(name) in {jar_key(other) for other in taken}:
            raise ServiceError(f"Файл {name} уже добавлен или отключён в этой сборке", error_code="CONFLICT")


async def add_exclusion(
    db: AsyncSession, *, key: str, file_name: str, client_side: bool, server_side: bool,
) -> ZipExclusion:
    await current_pack(db, key)
    _check_sides(client_side, server_side)
    await _check_name(db, key, file_name)
    item = ZipExclusion(zip_mods_key=key, file_name=file_name, client_side=client_side, server_side=server_side)
    db.add(item)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ServiceError("Файл уже отключён", error_code="CONFLICT") from exc
    return item


async def restore(db: AsyncSession, key: str, exclusion_id: int) -> None:
    await current_pack(db, key)
    item = await db.get(ZipExclusion, exclusion_id)
    if item is None or item.zip_mods_key != key:
        raise ServiceError("Исключение не найдено", error_code="NotFound")
    await db.delete(item)
    await db.commit()


async def get_required_mods(db: AsyncSession, loader: str, mc_version: str) -> list[Mod]:
    return await crud_mod.get_by_filter(
        db, mod_type=ModType.required, loader=loader, mc_version=mc_version
    )


async def get_optional_mods(db: AsyncSession, loader: str, mc_version: str) -> list[Mod]:
    return await crud_mod.get_by_filter(
        db, mod_type=ModType.optional, loader=loader, mc_version=mc_version
    )


async def list_all_mods(db: AsyncSession) -> list[Mod]:
    return await crud_mod.get_all(db)


async def upload_mod(
    db: AsyncSession,
    *,
    name: str,
    description: str | None,
    file_name: str,
    mod_type: ModType,
    loader: str,
    mc_version: str,
    content: bytes,
    server_side: bool = True,
    client_side: bool = True,
    zip_mods_key: str | None = None,
    commit: bool = True,
    modrinth_project_id: str | None = None,
) -> Mod:
    key = await current_pack(db, zip_mods_key, loader, mc_version)
    _check_sides(client_side, server_side)
    await _check_name(db, key, file_name)
    file_hash, size = await asyncio.to_thread(mod_storage.save_mod_file, content)
    return await crud_mod.create(
        db,
        name=name,
        description=description,
        file_name=file_name,
        url=mod_storage.mod_url(file_hash),
        file_hash=file_hash,
        size=size,
        mod_type=mod_type,
        loader=loader,
        mc_version=mc_version,
        server_side=server_side,
        client_side=client_side,
        zip_mods_key=key,
        commit=commit,
        modrinth_project_id=modrinth_project_id,
    )


async def delete_mod(db: AsyncSession, mod_id: int) -> None:
    mod = await crud_mod.get_by_id(db, mod_id)
    if not mod:
        raise ServiceError("Мод не найден", error_code="NotFound")
    file_hash = mod.file_hash
    await crud_mod.delete(db, mod)
    # один и тот же jar могут использовать несколько записей (хеш = имя файла)
    if await crud_mod.count_by_hash(db, file_hash) == 0:
        mod_storage.delete_mod_file(file_hash)


async def update_mod(db: AsyncSession, mod_id: int, **fields) -> Mod:
    mod = await crud_mod.get_by_id(db, mod_id)
    if not mod:
        raise ServiceError("Мод не найден", error_code="NotFound")
    if "name" in fields and not (fields["name"] or "").strip():
        raise ServiceError("Название не может быть пустым", error_code="BadRequest")
    _check_sides(fields.get("client_side", mod.client_side), fields.get("server_side", mod.server_side))
    if mod.zip_mods_key and any(k in fields and fields[k] != getattr(mod, k) for k in ("loader", "mc_version")):
        raise ServiceError("У дополнения к ZIP нельзя менять версию и загрузчик", error_code="BadRequest")
    return await crud_mod.update(db, mod, **fields)
