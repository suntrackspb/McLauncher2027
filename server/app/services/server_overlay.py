"""Синхронизация дополнений поверх установленной вручную серверной сборки."""

import hashlib
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import uuid4

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, ValidationError

from app.services import mod_storage
from app.services.mod_names import jar_key, valid_jar_name
from app.services.remote_fs import RemoteError, RemoteFS

if TYPE_CHECKING:
    from app.services.server_sync import ModToSync, SyncReport

MODS_DIR = "mods"
REMOVED_DIR = "mods_removed"
LEDGER = "mclauncher-overlay.json"
PREVIOUS = f"{LEDGER}.previous"


def _jar(name: str) -> str:
    if not valid_jar_name(name):
        raise ValueError("Недопустимое имя файла мода")
    return name


_Jar = Annotated[str, AfterValidator(_jar)]
_Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Extras = TypeAdapter(dict[_Jar, _Hash])


class _File(BaseModel, extra="forbid"):
    sha256: _Hash
    # В журнале нет произвольных путей. Каталог бэкапа и временный файл
    # строятся только из сгенерированного идентификатора и проверенного имени.
    stamp: str = Field(pattern=r"^[0-9]{8}-[0-9]{6}-[a-f0-9]{32}$")

    def checked_backup(self, fs: RemoteFS, name: str) -> str:
        path = f"{REMOVED_DIR}/{self.stamp}/{name}"
        if _hash(fs.read(path)) != self.sha256:
            raise RemoteError(f"Резервная копия {name} была изменена")
        return path

    @property
    def staged(self) -> str:
        return f"mclauncher-{self.stamp}.part"


class _Ledger(BaseModel, extra="forbid"):
    version: Literal[1]
    extras: dict[_Jar, _Hash]
    disabled: dict[_Jar, _File]
    uploading: dict[_Jar, _File] = Field(default_factory=dict)

    def save(self, fs: RemoteFS) -> None:
        temp = f"{LEDGER}.{uuid4().hex}.tmp"
        data = self.model_dump_json().encode()
        fs.write(temp, data)
        if fs.read(temp) != data:
            raise RemoteError("Журнал ZIP повреждён при передаче")
        try:
            fs.rename(temp, LEDGER)
        except RemoteError:
            # Некоторые хостинги разрешают rename только в свободное имя.
            # При обрыве между переносами plan() прочитает прежний журнал.
            root = _names(fs, "")
            if not {LEDGER, temp} <= root or PREVIOUS in root:
                raise
            fs.rename(LEDGER, PREVIOUS)
            try:
                fs.rename(temp, LEDGER)
            except RemoteError:
                with suppress(RemoteError):
                    if LEDGER not in _names(fs, ""):
                        fs.rename(PREVIOUS, LEDGER)
                raise
            fs.remove(PREVIOUS)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid4().hex


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _names(fs: RemoteFS, path: str) -> set[str]:
    return {entry.name for entry in fs.list_dir(path)}


def _check_destinations(remaining: set[str], report: "SyncReport") -> None:
    # На сервере без учёта регистра rename может затереть другой файл.
    occupied = {jar_key(name) for name in remaining}
    for name in report.mods_upload + report.mods_restore:
        if jar_key(name) in occupied:
            raise RemoteError(f"Место для {name} на сервере уже занято")
        occupied.add(jar_key(name))


@dataclass
class OverlayPlan:
    ledger: _Ledger
    wanted: dict[str, str]
    disabled: set[str]
    active: dict[str, str]
    dirty: bool
    recovery: Literal["restore", "discard"] | None = None

    def fingerprint(self) -> list:
        return [self.ledger.model_dump(), self.wanted, sorted(self.disabled), self.active, self.recovery]

    def apply(self, fs: RemoteFS, report: "SyncReport") -> None:
        # Прерванную замену завершаем только при применении проверенного плана.
        if self.recovery == "restore":
            fs.rename(PREVIOUS, LEDGER)
        elif self.recovery == "discard":
            fs.remove(PREVIOUS)
        if not (report.mods_remove or report.mods_upload or report.mods_restore):
            if self.dirty:
                self.ledger.save(fs)
            return

        if report.mods_upload or report.mods_restore:
            fs.mkdirs(MODS_DIR)
        # Сначала готовим загрузки вне mods/. Обрыв записи не оставит битый JAR.
        for name in report.mods_upload:
            file = _File(sha256=self.wanted[name], stamp=_stamp())
            data = mod_storage.read_mod_file(file.sha256)
            if _hash(data) != file.sha256:
                raise RemoteError(f"Файл {name} в хранилище не соответствует SHA-256")
            fs.write(file.staged, data)
            del data
            if _hash(fs.read(file.staged)) != file.sha256:
                raise RemoteError(f"Переданный на сервер файл {name} не соответствует SHA-256")
            self.ledger.uploading[name] = file

        # Загрузка на хостинг может быть долгой. Перепроверяем источники
        # и назначения до изменения журнала и первого переноса.
        if report.mods_upload or report.mods_restore:
            _check_destinations(_names(fs, MODS_DIR).difference(report.mods_remove), report)
        if report.mods_remove:
            for name in report.mods_remove:
                if _hash(fs.read(f"{MODS_DIR}/{name}")) != self.active[name]:
                    raise RemoteError(f"Мод {name} изменён во время синхронизации")
            stamp = _stamp()
            report.backup_dir = f"{REMOVED_DIR}/{stamp}"
            fs.mkdirs(report.backup_dir)
            for name in report.mods_remove:
                if name not in self.ledger.extras:
                    self.ledger.disabled[name] = _File(sha256=self.active[name], stamp=stamp)

        # До первого перемещения фиксируем пути бэкапов и загрузок. Если связь
        # оборвётся, следующий план учтёт только завершённые rename.
        self.ledger.save(fs)
        for name in report.mods_remove:
            fs.rename(f"{MODS_DIR}/{name}", f"{report.backup_dir}/{name}")
            self.ledger.extras.pop(name, None)
        for name, file in self.ledger.uploading.items():
            fs.rename(file.staged, f"{MODS_DIR}/{name}")
            self.ledger.extras[name] = file.sha256
        self.ledger.uploading.clear()
        for name in report.mods_restore:
            backup = self.ledger.disabled.pop(name)
            fs.rename(backup.checked_backup(fs, name), f"{MODS_DIR}/{name}")
        self.ledger.save(fs)


def plan(
    fs: RemoteFS, mods: list["ModToSync"], disabled: list[str], report: "SyncReport",
) -> OverlayPlan:
    root = _names(fs, "")
    try:
        previous = _Ledger.model_validate_json(fs.read(PREVIOUS)) if PREVIOUS in root else None
        if LEDGER in root:
            ledger = _Ledger.model_validate_json(fs.read(LEDGER))
        else:
            ledger = previous or _Ledger(version=1, extras={}, disabled={})
        wanted = _Extras.validate_python({m.file_name: m.file_hash for m in mods})
    except ValidationError as exc:
        raise RemoteError("Повреждён журнал ZIP или некорректны данные дополнений") from exc
    if not all(valid_jar_name(name) for name in disabled):
        raise RemoteError("Недопустимое имя отключаемого мода ZIP")
    if len({jar_key(n) for n in [*wanted, *disabled]}) != len(mods) + len(disabled):
        raise RemoteError("Повторяющиеся имена дополнений или отключаемых модов ZIP")
    if ledger.disabled.keys() & (ledger.extras.keys() | ledger.uploading.keys()):
        raise RemoteError("Конфликт записей в журнале ZIP")

    # Нет временного файла — загрузка уже перемещена в mods/. При обрыве
    # до rename сохраняем прежний хеш либо оставляем файл неуправляемым.
    dirty = bool(ledger.uploading)
    for name, file in ledger.uploading.items():
        if file.staged not in root:
            ledger.extras[name] = file.sha256
    ledger.uploading.clear()

    names = set(wanted) | set(disabled) | ledger.extras.keys() | ledger.disabled.keys()
    if len({jar_key(n) for n in names}) != len(names):
        raise RemoteError("Конфликт имён модов с журналом ZIP")
    entries = _names(fs, MODS_DIR) if MODS_DIR in root else set()
    active = {n: _hash(fs.read(f"{MODS_DIR}/{n}")) for n in names & entries}
    result = OverlayPlan(ledger, wanted, set(disabled), active, dirty)
    if previous is not None:
        result.recovery = "discard" if LEDGER in root else "restore"
    for name in sorted(names):
        actual = active.get(name)
        backup = ledger.disabled.get(name)
        if backup and actual:
            # Прерванное отключение либо уже выполненное восстановление.
            if actual != backup.sha256 or name in _names(fs, f"{REMOVED_DIR}/{backup.stamp}"):
                raise RemoteError(f"Мод {name} появился на сервере при наличии бэкапа ZIP")
            del ledger.disabled[name]
            result.dirty = True
        elif backup:
            if name in result.disabled:
                continue
            backup.checked_backup(fs, name)
            if name in wanted and wanted[name] != backup.sha256:
                raise RemoteError(f"Дополнение {name} конфликтует с восстанавливаемым модом ZIP")
            report.mods_restore.append(name)
            continue

        managed = ledger.extras.get(name)
        if managed and not actual:
            del ledger.extras[name]
            result.dirty = True
        elif managed and actual != managed:
            raise RemoteError(f"Мод {name} изменён вручную на сервере")
        if name in wanted:
            if actual == wanted[name]:
                report.mods_ok.append(name)
                continue
            if actual and not managed:
                raise RemoteError(f"Дополнение {name} конфликтует с модом на сервере")
            report.mods_upload.append(name)
        if actual and (managed or name in result.disabled):
            report.mods_remove.append(name)
    _check_destinations(entries.difference(report.mods_remove), report)
    return result
