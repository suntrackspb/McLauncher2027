"""Проверка пересечений обязательных и выбранных JAR с содержимым сборки."""

import json
import tomllib
import zlib
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from core.launch.managed_files import FileSafetyError, exists

_DESCRIPTORS = (
    "META-INF/neoforge.mods.toml", "META-INF/mods.toml", "fabric.mod.json", "quilt.mod.json",
)


def _declared_ids(path: Path) -> set[str]:
    """Только верхнеуровневые ID. Вложенные библиотеки согласует сам загрузчик."""
    try:
        with ZipFile(path) as jar:
            for name in _DESCRIPTORS:
                try:
                    info = jar.getinfo(name)
                except KeyError:
                    continue
                if info.file_size > 1024 * 1024:
                    continue
                text = jar.read(name).decode("utf-8-sig")
                if name.endswith(".toml"):
                    ids = [m.get("modId") for m in tomllib.loads(text).get("mods", [])]
                else:
                    obj = json.loads(text)
                    ids = [obj.get("quilt_loader", obj).get("id")]
                return {value for value in ids if isinstance(value, str) and value}
    except (BadZipFile, ValueError, TypeError, AttributeError, RuntimeError, EOFError, zlib.error, RecursionError):
        # Часть библиотек и нестандартных JAR не имеют читаемой декларации.
        pass
    return set()


def check_duplicates(mods: Path, wanted: set[str], moves: list[tuple[Path, Path, str]]) -> None:
    """Сверяем будущий состав mods до первого изменения, с учётом отключений и восстановлений."""
    targets = {dst.name: src for src, dst, _ in moves if dst.parent == mods}
    tracked = wanted | targets.keys()
    if not tracked:
        return
    ids: dict[str, str] = {}

    def check(name: str, source: Path, record: bool) -> None:
        if not exists(source):
            return
        for mod_id in _declared_ids(source):
            if mod_id in ids:
                raise FileSafetyError(
                    f"Две версии мода {mod_id} в папке mods — {ids[mod_id]} и {name}. "
                    "Переместите лишний JAR из mods или исключите его в админке."
                )
            if record:
                ids[mod_id] = name

    for name in sorted(tracked):
        check(name, targets.get(name, mods / name), True)
    if ids:
        skip = tracked | {src.name for src, _, _ in moves if src.parent == mods}
        for path in mods.iterdir():
            if path.name not in skip and not path.name.startswith(".") and path.suffix.lower() == ".jar":
                check(path.name, path, False)
