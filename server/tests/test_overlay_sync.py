import json

import pytest

from app.core.config import settings
from app.services import mod_storage, server_overlay, server_sync
from app.services.remote_fs import RemoteEntry, RemoteError, RemoteFS


class LocalFS(RemoteFS):
    """Файлы тестового сервера без сетевого подключения."""

    def __init__(self, root):
        self.root = root
        self.reads = []
        self.moves = []

    def mkdirs(self, path):
        (self.root / path).mkdir(parents=True, exist_ok=True)

    def list_dir(self, path):
        directory = self.root / path
        if not directory.is_dir():
            raise RemoteError(path)
        return [RemoteEntry(p.name, p.is_dir(), p.stat().st_size) for p in directory.iterdir()]

    def read(self, path):
        self.reads.append(path)
        if not (self.root / path).is_file():
            raise RemoteError(path)
        return (self.root / path).read_bytes()

    def write(self, path, content):
        (self.root / path).write_bytes(content)

    def rename(self, src, dst):
        self.moves.append((src, dst))
        (self.root / src).replace(self.root / dst)


@pytest.fixture
def fs(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "mods_storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "authlib_storage_dir", str(tmp_path / "authlib"))
    remote = LocalFS(tmp_path / "server")
    remote.mkdirs("mods")
    remote.write("mods/base.jar", b"base")
    remote.write("mods/other.jar", b"other")
    return remote


def _mod(name="extra.jar", data=b"one"):
    digest, size = mod_storage.save_mod_file(b"PK\x03\x04" + data)
    return server_sync.ModToSync(name, digest, size)


def _sync(fs, *mods, disabled=(), apply=True, **kwargs):
    return server_sync.sync(fs, list(mods), overlay_disabled=list(disabled), apply=apply, **kwargs)


def test_overlay_only_reads_targets_and_restores_base_on_profile_change(fs):
    mod = _mod()
    plan = _sync(fs, mod, disabled=["base.jar", "absent.jar"], apply=False)
    assert plan.mods_upload == ["extra.jar"]
    assert plan.mods_remove == ["base.jar"]
    assert plan.mods_restore == []
    assert fs.reads == ["mods/base.jar"]
    assert not fs.moves and not fs.exists(server_overlay.LEDGER)

    result = _sync(fs, mod, disabled=["base.jar", "absent.jar"], expected_plan_id=plan.plan_id)
    assert fs.read(f"{result.backup_dir}/base.jar") == b"base"
    assert fs.read("mods/extra.jar") == mod_storage.read_mod_file(mod.file_hash)
    fs.moves.clear()
    again = _sync(fs, mod, disabled=["base.jar", "absent.jar"])
    assert again.mods_ok == ["extra.jar"]
    assert not fs.moves

    plan = _sync(fs, apply=False)
    assert plan.to_dict()["mods_restore"] == ["base.jar"]
    assert plan.mods_remove == ["extra.jar"]
    result = _sync(fs, expected_plan_id=plan.plan_id)
    assert fs.read("mods/base.jar") == b"base"
    assert fs.read(f"{result.backup_dir}/extra.jar") == mod_storage.read_mod_file(mod.file_hash)
    assert "mods/other.jar" not in fs.reads
    assert {e.name for e in fs.list_dir("mods")} == {"base.jar", "other.jar"}


def test_identical_actions_for_another_zip_require_a_new_preview(fs):
    preview = _sync(fs, _mod(), overlay_key="a" * 64, apply=False)
    with pytest.raises(server_sync.PlanChanged):
        _sync(fs, _mod(), overlay_key="b" * 64, expected_plan_id=preview.plan_id)
    assert not fs.moves and not fs.exists(server_overlay.LEDGER)


def test_managed_update_same_size_backs_up_previous_version(fs):
    original, updated = _mod(), _mod(data=b"two")
    _sync(fs, original)
    plan = _sync(fs, updated, apply=False)
    assert plan.mods_upload == plan.mods_remove == ["extra.jar"]
    result = _sync(fs, updated, expected_plan_id=plan.plan_id)
    assert fs.read(f"{result.backup_dir}/extra.jar") == mod_storage.read_mod_file(original.file_hash)
    assert fs.read("mods/extra.jar") == mod_storage.read_mod_file(updated.file_hash)
    assert _sync(fs).mods_remove == ["extra.jar"]


def test_identical_manual_file_is_not_adopted(fs):
    mod = _mod()
    fs.write("mods/extra.jar", mod_storage.read_mod_file(mod.file_hash))
    assert _sync(fs, mod).mods_ok == ["extra.jar"]
    assert _sync(fs).mods_remove == []
    with pytest.raises(RemoteError):
        _sync(fs, _mod(data=b"two"), disabled=["base.jar"])
    assert not fs.moves


def test_never_moves_modified_managed_file(fs):
    _sync(fs, _mod())
    fs.moves.clear()
    fs.write("mods/extra.jar", b"PK\x03\x04two")
    for mods in ([], [_mod()], [_mod(data=b"two")]):
        with pytest.raises(RemoteError):
            _sync(fs, *mods, disabled=["base.jar"])
    assert not fs.moves
    assert fs.read("mods/extra.jar") == b"PK\x03\x04two"


def test_rejects_modified_backup_or_occupied_restore_target(fs):
    result = _sync(fs, disabled=["base.jar"])
    fs.moves.clear()
    backup = f"{result.backup_dir}/base.jar"
    fs.write(backup, b"edit")
    with pytest.raises(RemoteError):
        _sync(fs)
    fs.write(backup, b"base")
    fs.write("mods/base.jar", b"manual")
    with pytest.raises(RemoteError):
        _sync(fs)
    assert not fs.moves
    assert fs.read("mods/base.jar") == b"manual"


def test_plan_id_accounts_for_local_and_remote_content(fs):
    plan = _sync(fs, _mod(), disabled=["base.jar"], apply=False)
    with pytest.raises(server_sync.PlanChanged):
        _sync(fs, _mod(data=b"two"), disabled=["base.jar"], expected_plan_id=plan.plan_id)
    fs.write("mods/base.jar", b"edit")
    with pytest.raises(server_sync.PlanChanged):
        _sync(fs, _mod(), disabled=["base.jar"], expected_plan_id=plan.plan_id)
    assert not fs.moves and not fs.exists(server_overlay.LEDGER)


@pytest.mark.parametrize("bad", ["../base.jar", "foo\\bar.jar", "*.jar", "base.jar\n", "base.txt"])
def test_invalid_names_never_reach_remote_paths(fs, bad):
    with pytest.raises(RemoteError):
        _sync(fs, _mod(bad))
    with pytest.raises(RemoteError):
        _sync(fs, disabled=[bad])
    assert not fs.reads and not fs.moves


def test_rejects_duplicate_or_ambiguous_names(fs):
    with pytest.raises(RemoteError):
        _sync(fs, _mod(), _mod(data=b"two"))
    with pytest.raises(RemoteError):
        _sync(fs, _mod(), disabled=["EXTRA.jar"])
    with pytest.raises(RemoteError):
        _sync(fs, _mod("BASE.jar"))
    with pytest.raises(RemoteError):
        _sync(fs, _mod("café.jar"), _mod("cafe\u0301.jar"))
    assert not fs.moves


@pytest.mark.parametrize("target", ["mods/base.jar", "mods/extra.jar"])
def test_rechecks_files_after_slow_upload(fs, monkeypatch, target):
    write = fs.write

    def external_change(path, data):
        write(path, data)
        if path.endswith(".part"):
            write(target, b"manually changed")

    monkeypatch.setattr(fs, "write", external_change)
    with pytest.raises(RemoteError):
        _sync(fs, _mod(), disabled=["base.jar"])
    assert fs.read(target) == b"manually changed"
    assert not fs.moves


def test_listing_failure_does_not_treat_mods_as_empty(fs, monkeypatch):
    list_dir = fs.list_dir

    def denied(path):
        if path == "mods":
            raise RemoteError("access denied")
        return list_dir(path)

    monkeypatch.setattr(fs, "list_dir", denied)
    with pytest.raises(RemoteError, match="access denied"):
        _sync(fs, _mod("base.jar"))
    assert not fs.moves


def test_corrupt_transfer_does_not_move_previous_jar(fs, monkeypatch):
    previous = _mod()
    _sync(fs, previous)
    fs.moves.clear()
    write = fs.write

    def corrupt(path, data):
        write(path, data[:-1] if path.endswith(".part") else data)

    monkeypatch.setattr(fs, "write", corrupt)
    with pytest.raises(RemoteError, match="SHA-256"):
        _sync(fs, _mod(data=b"two"), disabled=["base.jar"])
    assert fs.read("mods/extra.jar") == mod_storage.read_mod_file(previous.file_hash)
    assert not fs.moves


def test_invalid_ledger_fails_closed(fs):
    _sync(fs, disabled=["base.jar"])
    fs.moves.clear()
    state = json.loads(fs.read(server_overlay.LEDGER))
    state["disabled"]["base.jar"]["stamp"] = "../other"
    for payload in (b"{", json.dumps(state).encode(), json.dumps({
        "version": 1, "extras": {"../evil.jar": "a" * 64}, "disabled": {},
    }).encode()):
        fs.write(server_overlay.LEDGER, payload)
        with pytest.raises(RemoteError):
            _sync(fs, _mod())
    assert not fs.moves
    assert not any(".." in path for path in fs.reads)


@pytest.mark.parametrize("failed_step", ["remove", "upload", "restore", "commit"])
def test_recovers_interrupted_apply(fs, monkeypatch, failed_step):
    _sync(fs, _mod(), disabled=["base.jar"])
    updated = _mod(data=b"two")
    rename = fs.rename

    def interrupt(src, dst):
        if (
            (failed_step == "remove" and src == "mods/other.jar")
            or (failed_step == "upload" and dst == "mods/extra.jar")
            or (failed_step == "restore" and dst == "mods/base.jar")
            or (failed_step == "commit" and dst == server_overlay.LEDGER and fs.exists("mods/base.jar"))
        ):
            raise RemoteError("connection lost")
        rename(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(fs, "rename", interrupt)
        with pytest.raises(RemoteError, match="connection lost"):
            _sync(fs, updated, disabled=["other.jar"])

    _sync(fs, updated, disabled=["other.jar"])
    assert fs.read("mods/extra.jar") == mod_storage.read_mod_file(updated.file_hash)
    assert not fs.exists("mods/other.jar")
    assert fs.read("mods/base.jar") == b"base"
    result = _sync(fs)
    assert result.mods_remove == ["extra.jar"]
    assert result.mods_restore == ["other.jar"]


def test_skipping_mods_still_patches_authlib_without_reading_ledger(fs, monkeypatch):
    fs.write(server_overlay.LEDGER, b"bad")
    authlib = f"{server_sync.AUTHLIB_DIR}/1"
    fs.mkdirs(authlib)
    fs.write(f"{authlib}/authlib-1.jar", b"original")
    monkeypatch.setattr(server_sync.authlib_service, "patched_jar", lambda _: b"patched")
    result = _sync(fs, _mod(), disabled=["base.jar"], sync_mods=False)
    assert result.mods_upload == result.mods_remove == result.mods_restore == []
    assert server_overlay.LEDGER not in fs.reads
    assert fs.read(f"{authlib}/authlib-1.jar") == b"patched"
    assert fs.read(f"{authlib}/authlib-1.jar.orig") == b"original"


def test_no_overlay_preserves_authoritative_sync(fs):
    result = server_sync.sync(fs, [_mod()], apply=True)
    assert result.mods_remove == ["base.jar", "other.jar"]
    assert result.mods_upload == ["extra.jar"]
    assert not fs.exists(server_overlay.LEDGER)
