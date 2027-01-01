import json
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import requests

from core.launch.client_archive import ZIP_MODS_DIR
from core.launch.zip_mods import ZipModError, sync_zip_mods
from core.sync.downloader import DownloadIntegrityError


def mod(name="extra.jar", data=b"extra", id=1):
    return {
        "file_name": name, "name": name, "file_hash": sha256(data).hexdigest(),
        "url": f"https://example.test/{name}", "id": id, "size": len(data),
    }


def manifest(required=(), optional=(), disabled=()):
    return {"required": list(required), "optional": list(optional), "disabled": list(disabled)}


@pytest.fixture
def mods(tmp_path):
    path = tmp_path / "mods"
    path.mkdir()
    (path / "base.jar").write_bytes(b"base")
    (path / "user.jar").write_bytes(b"user")
    (path / "options.txt").write_bytes(b"options")
    return path


@pytest.fixture(autouse=True)
def download(mocker):
    def response(data):
        if isinstance(data, Exception):
            raise data
        return nullcontext(SimpleNamespace(
            raise_for_status=lambda: None,
            iter_content=lambda **_: [data],
        ))

    def serve(*payloads):
        items = iter(payloads)
        get.side_effect = lambda *a, **k: response(next(items))
        return get

    get = mocker.patch("requests.Session.get", side_effect=AssertionError("unexpected download"))
    return serve


def jar(descriptor="META-INF/neoforge.mods.toml", body='[[mods]]\nmodId="sodium"'):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(descriptor, body)
    return buffer.getvalue()


@pytest.mark.parametrize(("descriptor", "body"), [
    ("META-INF/neoforge.mods.toml", '[[mods]]\nmodId="extra"\n[[mods]]\nmodId="sodium"'),
    ("META-INF/mods.toml", '[[mods]]\nmodId="sodium"'),
    ("fabric.mod.json", '{"id":"sodium"}'),
    ("quilt.mod.json", '{"quilt_loader":{"id":"sodium"}}'),
])
def test_identical_pin_reused_and_second_id_detected_on_next_launch(tmp_path, mods, descriptor, body):
    base = jar()
    (mods / "sodium.jar").write_bytes(base)
    (mods / "sodium-extra.jar").write_bytes(jar(body='[[mods]]\nmodId="sodium_extra"'))
    overlay = manifest([mod("sodium.jar", base)])
    sync_zip_mods(tmp_path, overlay, set())
    other = jar(descriptor, body)
    (mods / "manual.jar").write_bytes(other)
    with pytest.raises(ZipModError, match=r"sodium.*sodium.jar.*manual.jar"):
        sync_zip_mods(tmp_path, overlay, set())
    assert (mods / "manual.jar").read_bytes() == other
    sync_zip_mods(tmp_path, manifest(), set())
    assert (mods / "sodium.jar").read_bytes() == base


def test_replace_conflict_needs_explicit_exclusion_and_is_reversible(tmp_path, mods, download):
    old, new = jar(), jar(body='[[mods]]\nmodId="sodium"\nversion="new"')
    (mods / "base.jar").write_bytes(old)
    overlay = manifest([mod("new.jar", new)])
    download(new, new)
    with pytest.raises(ZipModError, match="base.jar"):
        sync_zip_mods(tmp_path, overlay, set())
    assert not (mods / "new.jar").exists() and (mods / "base.jar").read_bytes() == old
    overlay["disabled"] = ["base.jar"]
    sync_zip_mods(tmp_path, overlay, set())
    assert (mods / "new.jar").read_bytes() == new and not (mods / "base.jar").exists()
    overlay["disabled"] = []
    with pytest.raises(ZipModError, match="sodium"):
        sync_zip_mods(tmp_path, overlay, set())
    assert not (mods / "base.jar").exists()
    sync_zip_mods(tmp_path, manifest(), set())
    assert not (mods / "new.jar").exists() and (mods / "base.jar").read_bytes() == old


def test_two_incoming_mods_conflict_before_original_files_move(tmp_path, mods, download):
    both = jar()
    download(both, both)
    overlay = manifest([mod("a.jar", both), mod("b.jar", both, id=2)], disabled=["base.jar"])
    with pytest.raises(ZipModError, match=r"sodium.*a.jar.*b.jar"):
        sync_zip_mods(tmp_path, overlay, set())
    assert {p.name for p in mods.iterdir()} == {"base.jar", "user.jar", "options.txt"}


def test_add_update_toggle_and_remove_only_launcher_downloads(tmp_path, mods, download):
    get = download(b"extra", b"optional", b"v2")
    overlay = manifest([mod()], [mod("optional.jar", b"optional", id=2)])
    sync_zip_mods(tmp_path, overlay, set())
    assert (mods / "extra.jar").read_bytes() == b"extra"
    assert not (mods / "optional.jar").exists()

    sync_zip_mods(tmp_path, overlay, {2})
    sync_zip_mods(tmp_path, overlay, {2})
    assert get.call_count == 2
    assert (mods / "optional.jar").read_bytes() == b"optional"

    overlay["required"] = [mod(data=b"v2")]
    sync_zip_mods(tmp_path, overlay, set())
    assert (mods / "extra.jar").read_bytes() == b"v2"
    assert not (mods / "optional.jar").exists()

    sync_zip_mods(tmp_path, manifest(), set())
    assert {p.name for p in mods.iterdir()} == {"base.jar", "user.jar", "options.txt"}


def test_disable_is_exact_and_reversible_even_with_missing_names(tmp_path, mods):
    backup = tmp_path / ZIP_MODS_DIR / "disabled/base.jar"
    overlay = manifest(disabled=["base.jar", "missing.jar"])
    sync_zip_mods(tmp_path, overlay, set())
    sync_zip_mods(tmp_path, overlay, set())
    assert not (mods / "base.jar").exists()
    assert backup.read_bytes() == b"base"
    assert (mods / "user.jar").read_bytes() == b"user"
    sync_zip_mods(tmp_path, manifest(), set())
    assert (mods / "base.jar").read_bytes() == b"base"
    assert not backup.exists()


def test_restore_never_clobbers_a_new_local_file_or_backup(tmp_path, mods):
    backup = tmp_path / ZIP_MODS_DIR / "disabled/base.jar"
    overlay = manifest(disabled=["base.jar"])
    sync_zip_mods(tmp_path, overlay, set())
    (mods / "base.jar").write_bytes(b"new")
    for desired in [manifest(), overlay]:
        with pytest.raises(ZipModError, match="base.jar"):
            sync_zip_mods(tmp_path, desired, set())
        assert (mods / "base.jar").read_bytes() == b"new"
        assert backup.read_bytes() == b"base"
    (mods / "base.jar").unlink()
    backup.write_bytes(b"tampered")
    with pytest.raises(ZipModError, match="base.jar"):
        sync_zip_mods(tmp_path, manifest(), set())
    assert not (mods / "base.jar").exists()


def test_matching_archive_jar_remains_unmanaged_and_different_one_conflicts(tmp_path, mods):
    sync_zip_mods(tmp_path, manifest([mod("base.jar", b"base")]), set())
    sync_zip_mods(tmp_path, manifest(), set())
    with pytest.raises(ZipModError, match="base.jar"):
        sync_zip_mods(tmp_path, manifest([mod("base.jar", b"new")]), set())
    assert (mods / "base.jar").read_bytes() == b"base"


def test_modified_managed_mod_is_never_overwritten_or_removed(tmp_path, mods, download):
    download(b"extra")
    overlay = manifest([mod()])
    sync_zip_mods(tmp_path, overlay, set())
    (mods / "extra.jar").write_bytes(b"player")
    with pytest.raises(ZipModError, match="extra.jar"):
        sync_zip_mods(tmp_path, overlay, set())
    sync_zip_mods(tmp_path, manifest(), set())
    assert (mods / "extra.jar").read_bytes() == b"player"


@pytest.mark.parametrize("error, bad_data", [
    (DownloadIntegrityError, b"wrong"),
    (requests.Timeout, requests.Timeout()),
])
def test_failed_download_keeps_prior_state_and_all_jars(tmp_path, mods, download, error, bad_data):
    download(b"extra", b"update", bad_data)
    sync_zip_mods(tmp_path, manifest([mod()]), set())
    state = tmp_path / ZIP_MODS_DIR / "state.json"
    old = state.read_bytes()
    overlay = manifest([mod(data=b"update"), mod("new.jar", b"new", id=2)], disabled=["base.jar"])
    with pytest.raises(error):
        sync_zip_mods(tmp_path, overlay, set())
    assert state.read_bytes() == old
    assert (mods / "extra.jar").read_bytes() == b"extra"
    assert (mods / "base.jar").read_bytes() == b"base"
    assert not (mods / "new.jar").exists()


def test_failed_state_commit_rolls_back_moves(tmp_path, mods, mocker):
    mocker.patch.object(Path, "replace", side_effect=OSError("disk full"))
    with pytest.raises(OSError):
        sync_zip_mods(tmp_path, manifest(disabled=["base.jar"]), set())
    assert (mods / "base.jar").read_bytes() == b"base"
    assert not (tmp_path / ZIP_MODS_DIR / "disabled/base.jar").exists()


@pytest.mark.parametrize("name", [
    "../evil.jar", "/tmp/evil.jar", "x\\bad.jar", "x/y.jar", "bad:ads.jar",
    "CON.jar", "*.jar", "?.jar", "file.txt", "file.jar ", "bad\x00.jar", ".jar",
    ".hidden.jar", " leading.jar", "delete\x7f.jar", "a" * 252 + ".jar",
])
def test_invalid_names_rejected_in_all_lists(tmp_path, mods, name):
    for overlay in (manifest([mod(name)]), manifest(optional=[mod(name)]), manifest(disabled=[name])):
        with pytest.raises(ZipModError):
            sync_zip_mods(tmp_path, overlay, set())


@pytest.mark.parametrize("overlay", [
    manifest([mod()], [mod("EXTRA.JAR", id=2)]),
    manifest([mod()], disabled=["extra.jar"]),
    manifest(disabled=["base.jar", "base.jar"]),
    manifest(disabled=["BASE.jar"]),
])
def test_duplicate_names_and_local_case_conflicts(tmp_path, mods, overlay):
    with pytest.raises(ZipModError):
        sync_zip_mods(tmp_path, overlay, set())
    assert (mods / "base.jar").read_bytes() == b"base"


@pytest.mark.parametrize("path", ["mods", "mods/base.jar", ZIP_MODS_DIR, ZIP_MODS_DIR + "/disabled",
                                  ZIP_MODS_DIR + "/state.json"])
def test_symlinks_are_not_followed(tmp_path, path):
    link = tmp_path / path
    link.parent.mkdir(exist_ok=True)
    target = tmp_path / "outside"
    directory = not link.suffix
    if directory:
        target.mkdir()
    else:
        target.write_bytes(b"outside")
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("В Windows для создания ссылки нужен режим разработчика или права администратора")
        raise
    with pytest.raises(ZipModError):
        sync_zip_mods(tmp_path, manifest(disabled=["base.jar"]), set())
    assert link.is_symlink()
    assert not list(target.iterdir()) if directory else target.read_bytes() == b"outside"


def test_unsafe_state_fails_closed(tmp_path, mods):
    state = tmp_path / ZIP_MODS_DIR / "state.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"managed": {"../user.jar": "a" * 64}, "disabled": {}}))
    with pytest.raises(ZipModError):
        sync_zip_mods(tmp_path, manifest(), set())
    assert (mods / "user.jar").read_bytes() == b"user"


def test_local_change_during_download_does_not_get_overwritten(tmp_path, mods, download):
    get = download(b"extra", b"v2")
    sync_zip_mods(tmp_path, manifest([mod()]), set())
    response = get.side_effect

    def change_file(*a, **k):
        (mods / "extra.jar").write_bytes(b"edited")
        return response(*a, **k)

    get.side_effect = change_file
    with pytest.raises(ZipModError, match="extra.jar"):
        sync_zip_mods(tmp_path, manifest([mod(data=b"v2")], disabled=["base.jar"]), set())
    assert (mods / "base.jar").read_bytes() == b"base"
    assert (mods / "extra.jar").read_bytes() == b"edited"


def test_sibling_installation_does_not_inherit_ownership_or_backups(tmp_path, download):
    download(b"extra")
    old = tmp_path / "old"
    (old / "mods").mkdir(parents=True)
    (old / "mods/base.jar").write_bytes(b"base")
    sync_zip_mods(old, manifest([mod()], disabled=["base.jar"]), set())
    game = tmp_path / "new"
    game.mkdir()
    (game / "mods").mkdir()
    (game / "mods/extra.jar").write_bytes(b"extra")
    sync_zip_mods(game, manifest(), set())
    assert (game / "mods/extra.jar").read_bytes() == b"extra"
    assert not (game / "mods/base.jar").exists()
