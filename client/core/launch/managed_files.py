"""Проверка обычных файлов и перенос без перезаписи чужого файла."""

import os
import stat
from pathlib import Path


class FileSafetyError(Exception):
    pass


def exists(path: Path, *, directory: bool = False) -> bool:
    """Разрешаем только обычные файлы и каталоги, включая проверку junction на Windows."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise FileSafetyError(f"Недопустимая ссылка или тип файла: {path}")
    return True


def move(source: Path, target: Path) -> None:
    # Не перезаписываем даже файл, появившийся во время скачивания.
    if os.name == "nt":
        source.rename(target)  # На Windows rename запрещает замену.
    else:
        os.link(source, target, follow_symlinks=False)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise
