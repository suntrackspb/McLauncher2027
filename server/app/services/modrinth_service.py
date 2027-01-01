"""Поиск и установка модов с Modrinth (https://docs.modrinth.com/api/).

Моды ищутся и ставятся строго под текущий профиль сервера (загрузчик +
версия Minecraft). Скачанный jar проверяется по sha512 из ответа Modrinth и
дальше живёт как обычный загруженный вручную мод — лаунчеру источник не важен.
"""

import asyncio
import hashlib
import json

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import crud_mod
from app.models.mod import Mod, ModType
from app.services import mod_service, mod_storage, profile_service
from app.services.errors import ServiceError
from app.services.mod_names import valid_jar_name

API_URL = "https://api.modrinth.com/v2"
# Modrinth просит осмысленный User-Agent, без него может резать по лимитам.
USER_AGENT = "McLauncher2027-admin (github.com/suntrackspb)"
# Защита от бесконечной цепочки зависимостей.
MAX_DEPENDENCIES = 20
FABRIC_API_PROJECT = "P7dR8mSH"


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=API_URL, timeout=30.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    )


async def _get_json(client: httpx.AsyncClient, path: str, **params):
    try:
        resp = await client.get(path, params=params or None)
    except httpx.HTTPError as exc:
        raise ServiceError(f"Modrinth недоступен: {exc}", error_code="MODRINTH") from exc
    if resp.status_code == 404:
        raise ServiceError("Мод не найден на Modrinth", error_code="NotFound")
    if resp.status_code != 200:
        raise ServiceError(f"Modrinth ответил {resp.status_code}", error_code="MODRINTH")
    return resp.json()


async def search(db: AsyncSession, query: str, limit: int = 20) -> list[dict]:
    profile = await profile_service.get_profile(db)
    facets = [
        ["project_type:mod"],
        [f"categories:{profile.loader.lower()}"],
        [f"versions:{profile.mc_version}"],
    ]
    async with _client() as client:
        data = await _get_json(
            client, "/search", query=query, limit=limit, facets=json.dumps(facets)
        )
    return [
        {
            "project_id": hit["project_id"],
            "slug": hit.get("slug"),
            "title": hit.get("title") or hit.get("slug"),
            "description": hit.get("description") or "",
            "icon_url": hit.get("icon_url"),
            "downloads": hit.get("downloads", 0),
            "client_side": hit.get("client_side"),
            "server_side": hit.get("server_side"),
        }
        for hit in data.get("hits", [])
    ]


async def _project_versions(client: httpx.AsyncClient, project_id: str, loader: str, mc_version: str) -> list[dict]:
    return await _get_json(
        client,
        f"/project/{project_id}/version",
        loaders=json.dumps([loader.lower()]),
        game_versions=json.dumps([mc_version]),
    )


async def _latest_version(client: httpx.AsyncClient, project_id: str, loader: str, mc_version: str) -> dict | None:
    candidates = await _project_versions(client, project_id, loader, mc_version)
    # Modrinth отдаёт от новых к старым. Для автоматической установки предпочитаем релиз.
    releases = [v for v in candidates if v.get("version_type") == "release"]
    return (releases or candidates or [None])[0]


def _primary_file(version: dict) -> dict:
    files = version.get("files") or []
    if not files:
        raise ServiceError("У версии мода нет файлов", error_code="MODRINTH")
    return next((f for f in files if f.get("primary")), files[0])


def _matches_profile(version: dict, pid: str | None, loader: str, mc_version: str) -> bool:
    return bool(
        version.get("id") and version.get("project_id")
        and (pid is None or version["project_id"] == pid)
        and loader in (version.get("loaders") or []) and mc_version in (version.get("game_versions") or [])
        and version.get("files") and valid_jar_name(_primary_file(version).get("filename"))
    )


async def versions(db: AsyncSession, project_id: str, zip_mods_key: str | None = None) -> list[dict]:
    """Совместимые основные JAR в исходном порядке Modrinth."""
    await mod_service.current_pack(db, zip_mods_key)
    profile = await profile_service.get_profile(db)
    loader, mc_version = profile.loader.lower(), profile.mc_version
    async with _client() as client:
        candidates = await _project_versions(client, project_id, loader, mc_version)
    return [
        {
            "version_id": v["id"],
            "version": v.get("version_number") or v["id"],
            "title": v.get("name") or v.get("version_number") or v["id"],
            "file_name": _primary_file(v)["filename"],
            "version_type": v.get("version_type") or "release",
        }
        for v in candidates if _matches_profile(v, project_id, loader, mc_version)
    ]


async def _pinned_version(
    client: httpx.AsyncClient, pid: str | None, version_id: str, loader: str, mc_version: str,
) -> dict:
    version = await _get_json(client, f"/version/{version_id}")
    if version.get("id") != version_id or not _matches_profile(version, pid, loader, mc_version):
        raise ServiceError(
            f"Версия {version_id} мода {pid or version.get('project_id', '')} не подходит для {loader} {mc_version}.",
            error_code="CONFLICT",
        )
    return version


async def _is_installed_version(client: httpx.AsyncClient, mod: Mod, version_id: str) -> bool:
    # В каталоге хранится ID проекта и SHA-256, а у Modrinth есть только SHA-512 и SHA-1.
    version = await _get_json(client, f"/version/{version_id}")
    if version.get("project_id") != mod.modrinth_project_id or version.get("id") != version_id:
        raise ServiceError("Modrinth вернул неверную версию зависимости", error_code="MODRINTH")
    hashes = [f.get("hashes", {}).get("sha512") for f in version.get("files", [])]
    digest = await asyncio.to_thread(lambda: hashlib.sha512(mod_storage.read_mod_file(mod.file_hash)).hexdigest())
    return digest in hashes


async def _download(client: httpx.AsyncClient, file: dict) -> bytes:
    try:
        resp = await client.get(file["url"])
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise ServiceError(f"Не удалось скачать {file.get('filename')}: {exc}", error_code="MODRINTH") from exc
    expected = (file.get("hashes") or {}).get("sha512")
    if expected and hashlib.sha512(resp.content).hexdigest() != expected:
        raise ServiceError(f"Хеш {file.get('filename')} не совпал — файл повреждён", error_code="MODRINTH")
    return resp.content


async def install(
    db: AsyncSession, project_id: str, mod_type: ModType, zip_mods_key: str | None = None,
    version_id: str | None = None,
) -> dict:
    """Ставит мод и его обязательные зависимости. Возвращает
    {"installed": [Mod...], "skipped": [имена уже стоящих]}."""
    profile = await profile_service.get_profile(db)
    loader, mc_version = profile.loader.lower(), profile.mc_version

    key = await mod_service.current_pack(db, zip_mods_key)
    existing = await crud_mod.for_pack(db, key)
    known = {(m.file_hash, m.loader.lower(), m.mc_version): m for m in existing}
    projects = {m.modrinth_project_id: m for m in existing if m.modrinth_project_id}

    installed: list[Mod] = []
    skipped: list[str] = []
    selected: dict[str, str | None] = {}
    pins: dict[str, str] = {}
    incompatible: list[tuple[str, str, str | None]] = []
    queue: list[tuple[str | None, str | None]] = [(project_id, version_id)]
    plan: list[tuple[str, dict, dict, bool, bool]] = []
    install_client = install_server = True

    async with _client() as client, db.begin_nested():
        while queue:
            pid, requested_version = queue.pop(0)
            if pid in selected:
                continue
            if len(selected) >= MAX_DEPENDENCIES:
                raise ServiceError("Слишком много зависимостей", error_code="MODRINTH")

            version = None
            if pid:
                requested_version = pins.get(pid, requested_version)
            if requested_version:
                version = await _pinned_version(client, pid, requested_version, loader, mc_version)
                pid = version["project_id"]
                if pid in selected:
                    if selected[pid] != requested_version:
                        raise ServiceError(f"Требуются разные версии {pid}", error_code="CONFLICT")
                    continue
            project = await _get_json(client, f"/project/{pid}")
            client_side = not key or (install_client and project.get("client_side") != "unsupported")
            server_side = install_server and project.get("server_side") != "unsupported"
            if key and pid == project_id:
                # Общая библиотека серверного мода не должна внезапно попасть ко всем игрокам.
                install_client, install_server = client_side, server_side
            elif not client_side and not server_side:
                continue
            if version is None:
                version = await _latest_version(client, pid, loader, mc_version)
            if version is None:
                if pid == project_id:
                    raise ServiceError(
                        f"У «{project.get('title')}» нет версии под {loader} {mc_version}",
                        error_code="NotFound",
                    )
                raise ServiceError(
                    f"Зависимость «{project.get('title')}» не найдена под {loader} {mc_version} — добавьте её вручную",
                    error_code="NotFound",
                )

            # В пути API допустим также slug. В каталоге сохраняем постоянный ID проекта.
            pid = project.get("id") or pid
            selected[pid] = version.get("id")
            plan.append((pid, project, _primary_file(version), client_side, server_side))
            for dep in version.get("dependencies") or []:
                dep_id = dep.get("project_id")
                pin = dep.get("version_id") if key else None
                if key and dep.get("dependency_type") == "incompatible" and dep_id:
                    incompatible.append((pid, dep_id, pin))
                if dep.get("dependency_type") != "required" or not (dep_id or pin):
                    continue
                # У общего JAR Fabric и NeoForge один список метаданных Modrinth.
                if (
                    loader == "neoforge" and dep_id == FABRIC_API_PROJECT
                    and {"fabric", "neoforge"}.issubset(version.get("loaders", []))
                ):
                    continue
                if dep_id and pin:
                    if selected.get(dep_id, pin) != pin or pins.setdefault(dep_id, pin) != pin:
                        raise ServiceError(f"Требуются разные версии {dep_id}", error_code="CONFLICT")
                queue.append((dep_id, pin))

        # Сначала сверяем весь список, чтобы конфликт между ветками не оставил частичную установку.
        for source, target, pin in incompatible:
            if target in selected:
                conflict = not pin or selected[target] == pin
            elif target in projects:
                conflict = not pin or await _is_installed_version(client, projects[target], pin)
            else:
                continue
            if conflict:
                raise ServiceError(f"Моды {source} и {target} несовместимы", error_code="CONFLICT")

        for index, (pid, project, file, client_side, server_side) in enumerate(plan):
            content = await _download(client, file)
            file_hash = hashlib.sha256(content).hexdigest()
            if key and pid in projects and projects[pid].file_hash != file_hash:
                raise ServiceError(
                    f"В этой сборке уже есть другая версия {project.get('title') or pid} "
                    f"({projects[pid].file_name}).", error_code="CONFLICT",
                )
            previous = known.get((file_hash, loader, mc_version))
            if previous:
                if key and index > 0 and (
                    (server_side and not previous.server_side)
                    or (client_side and not previous.client_side)
                    or (client_side and mod_type == ModType.required and previous.mod_type == ModType.optional)
                ):
                    raise ServiceError(
                        f"Проверьте стороны установки и обязательность зависимости {previous.file_name} "
                        "в разделе «Моды» и повторите добавление.", error_code="CONFLICT",
                    )
                skipped.append(project.get("title") or pid)
            else:
                mod = await mod_service.upload_mod(
                    db,
                    name=project.get("title") or file["filename"],
                    description=(project.get("description") or "")[:512] or None,
                    file_name=file["filename"],
                    mod_type=mod_type,
                    loader=loader,
                    mc_version=mc_version,
                    content=content,
                    server_side=server_side,
                    client_side=client_side,
                    zip_mods_key=key,
                    commit=False,
                    modrinth_project_id=pid,
                )
                known[(file_hash, loader, mc_version)] = mod
                installed.append(mod)

    # Лаунчер должен увидеть мод одновременно со всеми его зависимостями.
    await db.commit()
    return {"installed": installed, "skipped": skipped}

