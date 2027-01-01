"""Каталог клиентских архивов, без операций с файлами игрового сервера."""

import asyncio
import hashlib
import json
import re
import stat
import tempfile
import zipfile
import zlib
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO
from unicodedata import normalize

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.pack import Pack
from app.models.server_profile import ServerProfile
from app.schemas.pack import Kind, ModrinthPack
from app.services import modrinth_service as mr
from app.services.errors import ServiceError
from app.services.mod_names import valid_component, valid_file_name
from app.services.profile_service import get_profile

MAX_BYTES = 256 * 1024 * 1024
MAX_EXPANDED = 1024 * 1024 * 1024
_LOADER = {"shader": "iris", "resourcepack": "minecraft"}
_storage_lock = asyncio.Lock()


async def profile_for(db: AsyncSession, key: str) -> ServerProfile:
    profile = await get_profile(db)
    if profile.packs_key != key:
        raise ServiceError("Профиль изменился. Обновите каталог.", error_code="CONFLICT")
    return profile


async def catalog(db: AsyncSession) -> dict:
    key = (await get_profile(db)).packs_key
    items = await db.scalars(
        select(Pack).where(Pack.key == key).order_by(Pack.recommended.desc(), Pack.name, Pack.id)
    )
    return {"key": key, "items": list(items)}


async def get_pack(db: AsyncSession, key: str, pack_id: int) -> Pack:
    await profile_for(db, key)
    pack = await db.get(Pack, pack_id)
    if pack is None or pack.key != key:
        raise ServiceError("Пак в этой сборке не найден", error_code="NotFound")
    return pack


async def add(db: AsyncSession, *, key: str, kind: Kind, **values) -> Pack:
    # Завершаем проверкой профиля, поскольку импорт может занять время.
    db.expire_all()
    await profile_for(db, key)
    file_key = normalize("NFC", values["file_name"]).casefold()
    pack = Pack(key=key, kind=kind, file_key=file_key, **values)
    db.add(pack)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ServiceError(
            "Такой файл или проект уже есть в этом разделе каталога.", error_code="CONFLICT"
        ) from exc
    return pack


def validate_zip(source: BinaryIO, kind: Kind) -> None:
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > 65536 or sum(e.file_size for e in entries) > MAX_EXPANDED:
                raise ServiceError("Слишком большой объём распакованных данных в ZIP")
            if len({e.filename for e in entries}) != len(entries):
                raise ServiceError("Повторяющиеся пути в ZIP")
            for entry in entries:
                name = entry.filename
                if (
                    entry.flag_bits & 1 or stat.S_ISLNK(entry.external_attr >> 16)
                    or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or entry.orig_filename != name
                    or any(not valid_component(p) for p in name.removesuffix("/").split("/"))
                ):
                    raise ServiceError("В ZIP есть небезопасные пути, ссылки, шифрование или неподдерживаемое сжатие")
            if kind == "shader":
                if not any(e.filename.startswith("shaders/") and e.file_size and not e.is_dir() for e in entries):
                    raise ServiceError("В корне ZIP нужна папка shaders с файлами шейдера")
            else:
                meta = archive.getinfo("pack.mcmeta")
                if meta.file_size > 1024 * 1024:
                    raise ServiceError("Слишком большой pack.mcmeta")
                data = json.loads(archive.read(meta))
                if not isinstance(data, dict) or not isinstance(data.get("pack"), dict):
                    raise ServiceError("В pack.mcmeta отсутствует описание пака")
            if archive.testzip() is not None:
                raise ServiceError("Проверка CRC архива не пройдена")
    except KeyError as exc:
        raise ServiceError("В корне ZIP ресурспака нужен pack.mcmeta") from exc
    except (zipfile.BadZipFile, ValueError, RuntimeError, EOFError, zlib.error, RecursionError) as exc:
        raise ServiceError("Не удалось прочитать ZIP или pack.mcmeta") from exc


def store_zip(source: BinaryIO, filename: str, kind: Kind) -> dict:
    """Загрузка с ограничением размера. Не распаковываем присланный ZIP на диск."""
    if not valid_file_name(filename, ".zip"):
        raise ServiceError("Нужен файл .zip с допустимым именем без пути")
    target = Path(settings.packs_storage_dir)
    target.mkdir(parents=True, exist_ok=True)
    total = 0
    digest = hashlib.sha512()
    with tempfile.TemporaryDirectory(dir=target) as temp:
        staging = Path(temp) / "upload"
        with staging.open("w+b") as output:
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ServiceError("Размер ZIP превышает 256 МБ")
                digest.update(chunk)
                output.write(chunk)
            output.seek(0)
            validate_zip(output, kind)
        checksum = digest.hexdigest()
        staging.replace(target / f"{checksum}.zip")
    return dict(file_name=filename, sha512=checksum, size=total, url=f"/pack-files/{checksum}.zip")


async def _discard_unused(db: AsyncSession, checksum: str) -> None:
    ref = await db.scalar(select(Pack.id).where(Pack.sha512 == checksum, Pack.project_id.is_(None)).limit(1))
    if ref is None:
        with suppress(OSError):
            (Path(settings.packs_storage_dir) / f"{checksum}.zip").unlink(missing_ok=True)


async def upload(
    db: AsyncSession, *, key: str, kind: Kind, source: BinaryIO, filename: str, **fields,
) -> Pack:
    await profile_for(db, key)
    async with _storage_lock:
        archive = await asyncio.to_thread(store_zip, source, filename, kind)
        try:
            return await add(db, key=key, kind=kind, **archive, **fields)
        except ServiceError:
            await _discard_unused(db, archive["sha512"])
            raise


async def remove(db: AsyncSession, key: str, pack_id: int) -> None:
    async with _storage_lock:
        pack = await get_pack(db, key, pack_id)
        await db.delete(pack)
        await db.commit()
        if not pack.project_id:
            await _discard_unused(db, pack.sha512)


async def search(profile: ServerProfile, kind: Kind, query: str) -> list[dict]:
    facets = [[f"project_type:{kind}"], [f"versions:{profile.mc_version}"]]
    if kind == "shader":
        facets.append(["categories:iris"])
    async with mr._client() as client:
        data = await mr._get_json(client, "/search", query=query, facets=json.dumps(facets), limit=20)
    return [
        {k: item.get(k) for k in ("project_id", "title", "description", "downloads", "icon_url")}
        for item in data["hits"] if item.get("project_type") == kind
    ]


def _artifact(version: dict, project: str, kind: Kind, mc: str) -> dict | None:
    if (
        version.get("project_id") != project or mc not in version.get("game_versions", [])
        or _LOADER[kind] not in version.get("loaders", [])
        or not 1 <= len(version.get("version_number") or "") <= 64
    ):
        return None
    files = version.get("files", [])
    file = next((f for f in files if f.get("primary")), files[0] if files else None)
    if file is None:
        return None
    url = file.get("url") or ""
    checksum = file.get("hashes", {}).get("sha512") or ""
    if (
        not valid_file_name(file.get("filename"), ".zip")
        or not re.fullmatch(r"[a-f0-9]{128}", checksum)
        or not url.startswith(f"https://cdn.modrinth.com/data/{project}/") or len(url) > 2083
        or not 0 < file.get("size", 0) <= MAX_BYTES
    ):
        return None
    return dict(version_id=version["id"], version=version["version_number"], file_name=file["filename"],
                size=file["size"], sha512=checksum, url=url)


async def versions(profile: ServerProfile, kind: Kind, project_id: str) -> list[dict]:
    async with mr._client() as client:
        results = await mr._get_json(
            client, f"/project/{project_id}/version",
            loaders=json.dumps([_LOADER[kind]]), game_versions=json.dumps([profile.mc_version]),
        )
    items = []
    for version in results:
        if artifact := _artifact(version, project_id, kind, profile.mc_version):
            items.append(dict(
                version_id=artifact["version_id"], version=artifact["version"], title=version["name"],
                file_name=artifact["file_name"], size=artifact["size"], version_type=version["version_type"],
            ))
    return sorted(items, key=lambda row: row["version_type"] != "release")


async def import_version(db: AsyncSession, payload: ModrinthPack) -> Pack:
    profile = await profile_for(db, payload.key)
    async with mr._client() as client:
        project = await mr._get_json(client, f"/project/{payload.project_id}")
        version = await mr._get_json(client, f"/version/{payload.version_id}")
    artifact = _artifact(version, payload.project_id, payload.kind, profile.mc_version)
    if (
        not artifact or version.get("id") != payload.version_id or project.get("id") != payload.project_id
        or project.get("project_type") != payload.kind
    ):
        raise ServiceError("Выбранный файл не подходит для этого проекта, типа пака или версии игры")
    return await add(
        db, key=payload.key, kind=payload.kind, project_id=payload.project_id,
        name=payload.name or project["title"][:128], recommended=payload.recommended,
        performance=payload.performance,
        description=payload.description if payload.description is not None else (project.get("description") or "")[:512],
        **artifact,
    )
