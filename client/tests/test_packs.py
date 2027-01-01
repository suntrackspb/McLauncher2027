from contextlib import nullcontext
from dataclasses import asdict, replace
from hashlib import sha512
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import requests

from core.api_client.client import ApiError
from core.launch.client_archive import PACK_STATE, archive_game_directory, profile_key
from core.launch.options_builder import ServerProfile
from core.launch.packs import MAX_BYTES
from core.launch.profile_store import MARKER_FILENAME, save_installed_profile
from ui_bridge.api import LauncherApi


def archive(name="shaders/a.fsh", content=b"shader"):
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr(name, content)
    return buf.getvalue()


SHADER = archive()
RESOURCES = archive("pack.mcmeta", b'{"pack":{"description":"Test"}}')
PROFILE = ServerProfile("26.1.2", "neoforge", "26.1.2.130", "mc.local", 25565, "https://mc.local/r2.zip")
KEY = profile_key(PROFILE)


def entry(data=SHADER, **changes):
    digest = sha512(data).hexdigest()
    item = dict(id=1, kind="shader", name="Shader", description="", version="A", performance="medium",
                file_name="test.zip", size=len(data), sha512=digest, url=f"/pack-files/{digest}.zip",
                recommended=False)
    return {**item, **changes}


def response(data):
    return nullcontext(SimpleNamespace(
        status_code=200, raise_for_status=lambda: None,
        iter_content=lambda **kwargs: iter([data[:12], data[12:]]),
    ))


@pytest.fixture
def env(tmp_path, mocker):
    mocker.patch("core.settings.store.get_app_data_dir", lambda name: tmp_path)
    mocker.patch("ui_bridge.api.get_app_data_dir", lambda name: tmp_path)
    api = LauncherApi()
    api._session = {"username": "Alex"}
    api._api_client.base_url = "https://launcher.local"
    profile = mocker.patch.object(api._api_client, "get_profile", return_value=asdict(PROFILE))
    data = {"key": KEY, "items": [entry()]}
    catalog = mocker.patch.object(api._api_client, "_get_dict", return_value=data)
    get = mocker.patch("requests.get", return_value=response(SHADER))
    game = archive_game_directory(tmp_path, PROFILE)
    game.mkdir(parents=True)
    save_installed_profile(game.parent, PROFILE)
    return SimpleNamespace(api=api, game=game, data=data, catalog=catalog, profile=profile, get=get,
                           file=game / "shaderpacks/test.zip", args=(KEY, 1, entry()["sha512"]))


def test_install_and_remove_packs_and_keep_settings(env):
    options = env.game / "options.txt"
    options.write_text("unchanged")
    r = entry(RESOURCES, id=2, kind="resourcepack", recommended=True, url="https://cdn.modrinth.com/test.zip")
    env.data["items"].append(r)
    result = env.api.get_packs()
    env.catalog.assert_called_once_with("/api/v1/packs")
    assert result["installed"] and [v["id"] for v in result["items"]] == [2, 1]
    result = env.api.install_pack(*env.args)
    assert result["items"][1]["status"] == "installed"
    assert env.get.call_args.args[0] == f"https://launcher.local/pack-files/{env.args[2]}.zip"
    assert env.get.call_args.kwargs["allow_redirects"] is False
    env.get.return_value = response(RESOURCES)
    assert env.api.install_pack(KEY, 2, r["sha512"])["ok"]
    assert env.get.call_args.args[0] == r["url"]
    resource_file = env.game / "resourcepacks/test.zip"
    assert env.file.read_bytes() == SHADER and resource_file.read_bytes() == RESOURCES
    assert not (env.game / "shaders").exists() and options.read_text() == "unchanged"

    env.data["items"].clear()
    assert all(item["archived"] for item in env.api.get_packs()["items"])
    assert env.api.remove_pack(*env.args)["ok"]
    assert not env.file.exists() and resource_file.exists()
    assert env.api.remove_pack(KEY, 2, r["sha512"])["items"] == []
    assert not resource_file.exists() and options.read_text() == "unchanged"


@pytest.mark.parametrize("data,status", [(b"manual", "conflict"), (SHADER, "local")])
def test_local_file_is_never_adopted(env, data, status):
    env.file.parent.mkdir()
    env.file.write_bytes(data)
    assert env.api.get_packs()["items"][0]["status"] == status
    assert not env.api.install_pack(*env.args)["ok"]
    assert not env.api.remove_pack(*env.args)["ok"]
    assert env.file.read_bytes() == data
    env.get.assert_not_called()


def test_manual_change_prevents_delete(env):
    assert env.api.install_pack(*env.args)["ok"]
    env.file.write_bytes(b"X" * len(SHADER))
    assert not env.api.remove_pack(*env.args)["ok"]
    assert env.file.read_bytes() == b"X" * len(SHADER)


def test_missing_game_does_not_create_installation(env):
    env.game.rmdir()
    assert not env.api.get_packs()["installed"]
    assert not env.api.install_pack(*env.args)["ok"]
    assert not env.game.exists()
    env.game.mkdir()
    (env.game.parent / MARKER_FILENAME).unlink()
    assert not env.api.install_pack(*env.args)["ok"]
    assert not any(env.game.iterdir())
    env.get.assert_not_called()


def test_non_zip_install_and_stale_profile_switch(env, tmp_path):
    profile = replace(PROFILE, client_zip_url=None)
    game = tmp_path / "minecraft"
    game.mkdir()
    save_installed_profile(tmp_path, profile)
    env.profile.return_value = asdict(profile)
    assert not env.api.get_packs()["ok"]
    env.data["key"] = profile_key(profile)
    assert not env.api.install_pack(*env.args)["ok"]
    assert env.api.install_pack(profile_key(profile), *env.args[1:])["ok"]
    assert (game / "shaderpacks/test.zip").read_bytes() == SHADER
    assert not env.file.exists()


def test_profile_changed_during_transfer(env):
    env.profile.side_effect = [asdict(PROFILE), asdict(replace(PROFILE, client_zip_url="https://mc.local/r3.zip"))]
    assert not env.api.install_pack(*env.args)["ok"]
    assert not any(env.game.iterdir())


@pytest.mark.parametrize("changes", [
    {"url": "https://cdn.modrinth.com.evil.example/a.zip"}, {"url": "//evil.example/x.zip"},
    {"url": "/pack-files/different.zip"}, {"size": MAX_BYTES + 1}, {"sha512": "invalid"},
    {"kind": "mods"}, {"file_name": "../a.zip"}, {"file_name": "a\\b.zip"},
    {"file_name": "AUX.zip"}, {"file_name": "foo.jar"},
])
def test_invalid_catalog_entry_cannot_write(env, changes):
    env.data["items"] = [entry(**changes)]
    assert not env.api.install_pack(*env.args)["ok"]
    env.get.assert_not_called()
    assert not any(env.game.iterdir())


@pytest.mark.parametrize("data", [b"invalid", RESOURCES, archive("../shaders/a.glsl"), archive("outer/shaders/a")])
def test_correct_digest_wrong_archive_is_rejected(env, data):
    item = entry(data)
    env.data["items"] = [item]
    env.get.return_value = response(data)
    assert not env.api.install_pack(KEY, 1, item["sha512"])["ok"]
    assert not any(env.game.iterdir())


@pytest.mark.parametrize("data", [SHADER[:-1], SHADER + b"x", b"!" * len(SHADER)])
def test_bad_stream_leaves_no_files(env, data):
    env.get.return_value = response(data)
    assert not env.api.install_pack(*env.args)["ok"]
    assert not any(env.game.iterdir())


def test_launch_and_pack_operations_are_mutually_exclusive(env, mocker):
    env.api._launch_busy = True
    assert not env.api.install_pack(*env.args)["ok"]
    env.api._launch_busy = False
    thread = mocker.patch("ui_bridge.api.threading.Thread")

    def concurrent(*args, **kwargs):
        assert not env.api.install_pack(*env.args)["ok"]
        assert not env.api.play()["ok"] and not env.api.reinstall()["ok"]
        raise requests.Timeout

    env.get.side_effect = concurrent
    assert not env.api.install_pack(*env.args)["ok"]
    assert not any(env.game.iterdir())
    env.catalog.side_effect = ApiError("offline")
    assert not env.api.get_packs()["ok"]
    assert env.api.play()["ok"]
    thread.return_value.start.assert_called_once()


def test_rollback_failed_journal_write(env, mocker):
    mocker.patch.object(Path, "replace", side_effect=OSError("disk full"))
    assert not env.api.install_pack(*env.args)["ok"]
    assert not env.file.exists()


def test_rollback_failed_delete(env, mocker):
    assert env.api.install_pack(*env.args)["ok"]
    mocker.patch.object(Path, "replace", side_effect=OSError("disk full"))
    assert not env.api.remove_pack(*env.args)["ok"]
    assert env.file.read_bytes() == SHADER
    assert env.api.get_packs()["items"][0]["status"] == "installed"


@pytest.mark.parametrize("part", ["shaderpacks", "shaderpacks/test.zip", PACK_STATE])
def test_symlinks_are_rejected(env, tmp_path, part):
    link = env.game / part
    link.parent.mkdir(exist_ok=True)
    outside = tmp_path / "outside"
    directory = part == "shaderpacks"
    if directory:
        outside.mkdir()
    else:
        outside.write_bytes(SHADER)
    try:
        link.symlink_to(outside, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Создание символических ссылок запрещено")
        raise
    assert not env.api.install_pack(*env.args)["ok"]
    assert not env.api.remove_pack(*env.args)["ok"]
    assert link.is_symlink()
    assert (not list(outside.iterdir())) if directory else (outside.read_bytes() == SHADER)
