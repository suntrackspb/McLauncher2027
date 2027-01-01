"""Дополнения к ZIP. Моды из архива и файлы игрока по умолчанию неприкосновенны."""

import json
import re
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize

from core.launch.client_archive import ZIP_MODS_DIR, safe_file_name
from core.launch.managed_files import FileSafetyError as ZipModError, exists as _exists, move as _move
from core.launch.mod_ids import check_duplicates
from core.loaders.base import ProgressReporter
from core.sync.downloader import apply_sync_plan
from core.sync.mod_sync import ModEntry, SyncPlan, sha256_of


def _check_names(names: Iterable[str]) -> dict[str, str]:
    seen = {}
    for name in names:
        if (
            not isinstance(name, str) or not safe_file_name(name)
            or name.startswith((".", " ")) or not name.lower().endswith(".jar")
            or "\x7f" in name or len(name.encode("utf-8")) > 255
        ):
            raise ZipModError(f"Недопустимое имя мода ZIP-сборки: {name!r}")
        key = normalize("NFC", name).casefold()
        if key in seen:
            raise ZipModError(f"Конфликт имён модов ZIP-сборки: {name}")
        seen[key] = name
    return seen


def _valid_hash(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _wanted(overlay: dict, enabled: set[int]) -> dict[str, ModEntry]:
    try:
        required = [ModEntry.from_dict(item) for item in overlay["required"]]
        optional = [ModEntry.from_dict(item) for item in overlay["optional"]]
        entries = required + optional
        _check_names([e.file_name for e in entries] + overlay["disabled"])
        if len({e.id for e in entries}) != len(entries) or any(
            not _valid_hash(e.file_hash) or type(e.id) is not int for e in entries
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ZipModError("Некорректный список модов ZIP-сборки") from exc
    selected = required + [entry for entry in optional if entry.id in enabled]
    return {entry.file_name: entry for entry in selected}


def _read_state(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    if not _exists(path):
        return {}, {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        managed, hidden = state["managed"], state["disabled"]
        if not isinstance(managed, dict) or not isinstance(hidden, dict):
            raise ValueError
        _check_names([*managed, *hidden])
        if not all(_valid_hash(h) for h in [*managed.values(), *hidden.values()]):
            raise ValueError
        return managed, hidden
    except (KeyError, TypeError, ValueError) as exc:
        raise ZipModError(f"Повреждены данные модов ZIP-сборки: {path}") from exc


def sync_zip_mods(
    game: Path, overlay: dict, enabled: set[int], reporter: ProgressReporter | None = None,
) -> None:
    wanted = _wanted(overlay, enabled)
    disabled = set(overlay["disabled"])
    mods, metadata = game / "mods", game / ZIP_MODS_DIR
    backups, state = metadata / "disabled", metadata / "state.json"
    folders = (game, mods, metadata, backups)
    for folder in folders:
        if not _exists(folder, directory=True):
            folder.mkdir()
    managed, hidden = _read_state(state)

    # На FAT, NTFS и APFS разные имена могут ссылаться на один файл.
    names = set(wanted) | disabled | set(managed) | set(hidden)
    expected_names = _check_names(names)
    for directory in (mods, backups):
        for path in directory.iterdir():
            exact = expected_names.get(normalize("NFC", path.name).casefold())
            if exact and exact != path.name:
                raise ZipModError(f"Конфликт имён модов ZIP-сборки: {exact} и {path.name}")

    next_managed, next_hidden = {}, {}
    downloads = []
    moves = []
    with TemporaryDirectory(dir=metadata) as temp:
        staging = Path(temp)
        for name in sorted(names):
            local, backup = mods / name, backups / name
            current = sha256_of(local) if _exists(local) else None
            if name in hidden:
                if not _exists(backup) or sha256_of(backup) != hidden[name]:
                    raise ZipModError(f"Резервная копия мода {name} отсутствует или изменена")
                if current is not None:
                    raise ZipModError(f"Нельзя восстановить мод {name}: файл уже есть в mods")
                if name in disabled:
                    next_hidden[name] = hidden[name]
                    continue
                moves.append((backup, local, hidden[name]))
                current = hidden[name]

            owned = current is not None and current == managed.get(name)
            entry = wanted.get(name)
            if entry is None:
                if owned:
                    moves.append((local, staging / name, current))
                elif name in disabled and current is not None:
                    if _exists(backup):
                        raise ZipModError(f"Резервная копия мода {name} уже существует")
                    moves.append((local, backup, current))
                    next_hidden[name] = current
                continue

            if current is not None and not owned:
                if current != entry.file_hash:
                    raise ZipModError(f"Конфликт с локальным модом {name}. Переместите его из mods.")
                continue  # Такой же файл уже был в сборке. Не забираем его под управление.

            next_managed[name] = entry.file_hash
            if current != entry.file_hash:
                if owned:
                    moves.append((local, staging / name, current))
                downloads.append(entry)

        # До проверки ВСЕХ загрузок папка mods и состояние остаются прежними.
        incoming = staging / "new"
        if downloads:
            apply_sync_plan(SyncPlan(downloads, []), incoming, reporter)
        if not all(_exists(path, directory=True) for path in folders) or _read_state(state) != (managed, hidden):
            raise ZipModError("Установка ZIP-сборки изменилась во время синхронизации")
        moves.extend((incoming / e.file_name, mods / e.file_name, e.file_hash) for e in downloads)
        check_duplicates(mods, set(wanted), moves)
        if not moves and (managed, hidden) == (next_managed, next_hidden):
            return
        pending = staging / "state.json"
        pending.write_text(json.dumps({"managed": next_managed, "disabled": next_hidden}), encoding="utf-8")

        done = []
        try:
            for source, target, expected in moves:
                if not _exists(source) or sha256_of(source) != expected:
                    raise ZipModError(f"Мод {source.name} изменился во время синхронизации")
                _move(source, target)
                done.append((source, target))
            pending.replace(state)
        except BaseException:
            for source, target in reversed(done):
                _move(target, source)
            raise
