"""Установка отдельных ZIP в существующую игру. Никогда не распаковываем их сами."""

import hashlib
import json
import re
import stat
import zlib
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import requests

from core.launch.client_archive import PACK_STATE, archive_game_directory, profile_key, safe_file_name
from core.launch.managed_files import exists, move
from core.launch.options_builder import ServerProfile
from core.launch.profile_store import MARKER_FILENAME, load_installed_profile

FOLDERS = {"shader": "shaderpacks", "resourcepack": "resourcepacks"}
MAX_BYTES = 256 * 1024 * 1024


class PackError(Exception):
    pass


def _index(items: list) -> dict[tuple[int, str], dict]:
    """Данные каталога и журнала проходят одни и те же проверки до работы с путями."""
    records = {}
    paths = set()
    for item in items:
        name, kind = item["file_name"], item["kind"]
        if (
            kind not in FOLDERS or not isinstance(name, str) or not safe_file_name(name)
            or name.startswith((".", " ")) or not name.lower().endswith(".zip")
            or "\x7f" in name or len(name.encode("utf-8")) > 255
            or type(item["size"]) is not int or not 0 < item["size"] <= MAX_BYTES
            or type(item["id"]) is not int or not re.fullmatch(r"[a-f0-9]{128}", item["sha512"])
            or not all(isinstance(item[k], str) for k in ("name", "description", "version", "performance"))
        ):
            raise PackError("Некорректные данные файла в каталоге дополнений")
        path = (kind, normalize("NFC", name).casefold())
        identity = (item["id"], item["sha512"])
        if path in paths or identity in records:
            raise PackError("В списке дополнений совпадают имена файлов или идентификаторы")
        paths.add(path)
        # Не принимаем от сервера флаги владения, состояния и пути назначения.
        records[identity] = {k: item[k] for k in (
            "id", "kind", "file_name", "name", "description", "version", "size",
            "performance", "sha512", "recommended",
        )}
    return records


def _installed(app_data: Path, profile: ServerProfile) -> Path | None:
    game = archive_game_directory(app_data, profile) if profile.client_zip_url else app_data / "minecraft"
    current = app_data
    for part in (".", *game.relative_to(app_data).parts):
        current = current / part
        if not exists(current, directory=True):
            return None
    if not exists(game.parent / MARKER_FILENAME):
        return None
    marker = load_installed_profile(game.parent)
    if not marker or profile_key(marker) != profile_key(profile):
        return None
    if not profile.client_zip_url and marker != profile:
        return None  # При следующем запуске sync_install_dir заменит эту установку.
    return game


def _read_state(game: Path | None, key: str) -> dict:
    if not game or not exists(game / PACK_STATE):
        return {}
    state = json.loads((game / PACK_STATE).read_text(encoding="utf-8"))
    if state["key"] != key:
        raise PackError("Список установленных дополнений относится к другой сборке")
    return _index(state["items"])


def _path(game: Path, item: dict) -> Path:
    directory = game / FOLDERS[item["kind"]]
    exists(directory, directory=True)  # Запрещены символьные ссылки и junction.
    return directory / item["file_name"]


def _matches(path: Path, item: dict) -> bool:
    if path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha512").hexdigest() == item["sha512"]


def _check_archive(path: Path, kind: str) -> None:
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 65536 or sum(e.file_size for e in entries) > 1024**3:
            raise PackError("Превышен допустимый объём содержимого ZIP")
        if len({e.filename for e in entries}) != len(entries):
            raise PackError("Повторяющиеся пути в ZIP")
        for info in entries:
            parts = info.orig_filename.removesuffix("/").split("/")
            if (
                info.orig_filename != info.filename or "\x7f" in info.filename
                or any(not safe_file_name(part) for part in parts)
                or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
                or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            ):
                raise PackError("ZIP содержит недопустимый путь, ссылку, шифрование или неизвестный формат сжатия")
        if kind == "shader":
            if not any(e.filename.startswith("shaders/") and e.file_size and not e.is_dir() for e in entries):
                raise PackError("В корне ZIP отсутствует папка shaders с файлами шейдера")
        else:
            if "pack.mcmeta" not in archive.namelist() or archive.getinfo("pack.mcmeta").file_size > 1024**2:
                raise PackError("В корне ZIP нужен pack.mcmeta до 1 МБ")
            metadata = json.loads(archive.read("pack.mcmeta"))
            if not isinstance(metadata, dict) or not isinstance(metadata.get("pack"), dict):
                raise PackError("Неверное описание ресурспака в pack.mcmeta")
        if archive.testzip() is not None:
            raise PackError("ZIP дополнения повреждён")


def _download(url: str, dest: Path, item: dict) -> None:
    total = 0
    digest = hashlib.sha512()
    with requests.get(url, stream=True, timeout=(10, 60), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise PackError("Сервер не вернул ZIP дополнения")
        with dest.open("xb") as out:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                total += len(chunk)
                if total > item["size"]:
                    raise PackError("Размер загрузки превышает заявленный")
                digest.update(chunk)
                out.write(chunk)
    if total != item["size"] or digest.hexdigest() != item["sha512"]:
        raise PackError("Размер или SHA-512 скачанного файла не совпадает с каталогом")
    try:
        _check_archive(dest, item["kind"])
    except (BadZipFile, ValueError, RuntimeError, EOFError, zlib.error, RecursionError) as exc:
        raise PackError("Получен повреждённый ZIP") from exc


class PackLibrary:
    def __init__(self, app_data: Path, profile: ServerProfile, catalog: dict):
        self.key = profile_key(profile)
        if catalog["key"] != self.key:
            raise PackError("Профиль изменился. Обновите каталог дополнений.")
        self.app_data = app_data
        self.profile = profile
        self.items = _index(catalog["items"])
        self.urls = {(p["id"], p["sha512"]): p["url"] for p in catalog["items"]}
        self.game = _installed(app_data, profile)
        self.owned = _read_state(self.game, self.key)

    def view(self) -> dict:
        entries = []
        # Можно убрать и ранее установленный ZIP, который администратор снял с публикации.
        for identity, item in (self.owned | self.items).items():
            archived = identity not in self.items
            status = "available"
            if self.game:
                path = _path(self.game, item)
                if exists(path):
                    owned = self.owned.get(identity)
                    status = "conflict"
                    if _matches(path, item):
                        status = "installed" if owned and _path(self.game, owned) == path else "local"
            if not archived or status == "installed":
                entries.append(dict(item, status=status, archived=archived))
        entries.sort(key=lambda i: (i["archived"], not i["recommended"], i["name"].casefold()))
        return {"ok": True, "key": self.key, "installed": self.game is not None, "items": entries}

    def change(self, pack_id: int, sha512: str, *, remove: bool, check_profile: Callable[[], None]) -> None:
        game = self.game
        if not game:
            raise PackError("Сначала установите игру через лаунчер")
        identity = (pack_id, sha512)
        item = (self.owned if remove else self.items).get(identity)
        if not item:
            raise PackError("Список дополнений изменился. Обновите каталог.")
        path = _path(game, item)
        updated = self.owned.copy()
        if remove:
            if not exists(path) or not _matches(path, item):
                raise PackError("Файл изменён или перенесён. Лаунчер не будет его удалять.")
            del updated[identity]
        else:
            if exists(path):
                raise PackError(f"Файл {path.name} уже существует. Перезапись отменена.")
            updated = {k: v for k, v in updated.items() if _path(game, v) != path}
            updated[identity] = item

        with TemporaryDirectory(prefix=".pack-", dir=game) as tmp:
            staged = Path(tmp) / "pack.zip"
            if not remove:
                _download(self.urls[identity], staged, item)
            check_profile()
            if _installed(self.app_data, self.profile) != game or _read_state(game, self.key) != self.owned:
                raise PackError("Установка изменилась. Обновите каталог дополнений.")
            pending = Path(tmp) / "state.json"
            pending.write_text(json.dumps({"key": self.key, "items": list(updated.values())}), encoding="utf-8")
            path = _path(game, item)
            if remove:
                if not exists(path) or not _matches(path, item):
                    raise PackError("Файл изменился. Удаление отменено.")
                source, target = path, staged
            else:
                path.parent.mkdir(exist_ok=True)
                source, target = staged, path
            move(source, target)
            try:
                pending.replace(game / PACK_STATE)
            except OSError:
                move(target, source)
                raise
            self.owned = updated
