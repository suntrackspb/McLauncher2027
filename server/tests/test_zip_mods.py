"""Доставка отдельных модов поверх ZIP без смешивания с полным манифестом."""
import pytest

from app.core.config import settings
from tests.test_admin import TEST_PASSWORD

ADMIN = "/api/v1/admin"
PROFILE = "/api/v1/launcher/profile?supports_client_zip=true"
PACK = dict(mc_version="26.1.2", loader="neoforge", loader_version="26.1.2.130",
            server_address="mc.local", server_port=25565, client_zip_url="https://example.test/r2.zip")


@pytest.fixture
async def auth(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", TEST_PASSWORD)
    monkeypatch.setattr(settings, "admin_jwt_secret", "test-jwt-secret")
    monkeypatch.setattr(settings, "mods_storage_dir", str(tmp_path))
    response = await client.post(f"{ADMIN}/login", json={"password": TEST_PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def activate(client, auth, **changes):
    response = await client.put(f"{ADMIN}/profile", headers=auth, json={**PACK, **changes})
    assert response.status_code == 200
    return response.json()["zip_mods_key"]


async def upload(client, auth, name, **options):
    return await client.post(
        f"{ADMIN}/mods", headers=auth,
        data=dict(name=name, loader="neoforge", mc_version="26.1.2", **{"mod_type": "required", **options}),
        files={"file": (name, b"PK\x03\x04" + name.encode(), "application/java-archive")},
    )


async def test_overlay_scope_and_upgrade(client, auth):
    legacy = await upload(client, auth, "legacy.jar")
    assert legacy.json()["zip_mods_key"] is None
    key = await activate(client, auth)
    profile = (await client.get(PROFILE + "&supports_zip_mods=true")).json()
    assert profile["zip_mods_key"] == key
    url = f"/api/v1/mods/overlay?key={key}"
    empty = {"required": [], "optional": [], "disabled": []}
    assert (await client.get(url)).json() == empty
    assert (await upload(client, auth, "server.jar", client_side="false")).status_code == 200
    optional = await upload(client, auth, "extra.jar", mod_type="optional", server_side="false")
    assert (await client.get(PROFILE)).status_code == 200
    required = await upload(client, auth, "common.jar", zip_mods_key=key)
    assert required.json()["zip_mods_key"] == key
    assert (await client.get(PROFILE)).status_code == 409
    expected = dict(required=[required.json()], optional=[optional.json()], disabled=[])
    assert (await client.get(url)).json() == expected
    manifest = await client.get("/api/v1/mods/manifest?mc_version=26.1.2&loader=neoforge")
    assert manifest.json() == [legacy.json()]

    assert await activate(client, auth, server_port=23456) == key
    new = await activate(client, auth, client_zip_url="https://example.test/r3.zip")
    assert new != key and (await client.get(url)).status_code == 409
    assert (await client.get(f"/api/v1/mods/overlay?key={new}")).json() == empty
    assert (await upload(client, auth, "stale.jar", zip_mods_key=key)).status_code == 409
    assert (await upload(client, auth, "common.jar")).status_code == 200
    assert await activate(client, auth) == key
    assert (await client.get(url)).json() == expected

    route = f"{ADMIN}/mods/{required.json()['id']}"
    assert (await client.patch(route, headers=auth, json={"loader": "fabric"})).status_code == 400
    assert (await client.patch(route, headers=auth, json={"client_side": False})).status_code == 200
    assert (await client.get(PROFILE)).status_code == 200
    assert (await client.delete(route, headers=auth)).status_code == 204
    assert (await client.get(url)).json() == {**expected, "required": []}


async def test_disable_and_restore(client, auth):
    key = await activate(client, auth)
    url = f"{ADMIN}/zip-exclusions"
    rule = dict(key=key, file_name="Base Mod [1].jar", client_side=True, server_side=False)
    assert (await client.post(url, json=rule)).status_code == 401
    assert (await client.get(url, params={"key": key})).status_code == 401
    for invalid in ("../base.jar", "mods/base.jar", "mods\\base.jar", "config.json", "NUL.jar", "CONOUT$.jar", "*.jar"):
        resp = await client.post(url, headers=auth, json={**rule, "file_name": invalid})
        assert resp.status_code == 400, invalid
    assert (await client.post(url, headers=auth, json={**rule, "client_side": False})).status_code == 400
    item = (await client.post(url, headers=auth, json=rule)).json()
    assert (await client.get(url, params={"key": key}, headers=auth)).json() == [item]
    assert (await client.post(url, headers=auth, json=rule)).status_code == 409
    assert (await upload(client, auth, rule["file_name"].upper())).status_code == 409
    assert (await upload(client, auth, "bad.jar", server_side="false", client_side="false")).status_code == 400
    assert (await client.get(PROFILE)).status_code == 409
    overlay = f"/api/v1/mods/overlay?key={key}"
    assert (await client.get(overlay)).json()["disabled"] == [rule["file_name"]]
    action = f"{url}/{item['id']}?key={key}"
    assert (await client.delete(action)).status_code == 401
    assert (await client.delete(action, headers=auth)).status_code == 204
    assert (await client.get(overlay)).json()["disabled"] == []
    assert (await client.get(PROFILE)).status_code == 200
    assert (await client.post(url, headers=auth, json={**rule, "server_side": True, "client_side": False})).status_code == 200
    assert (await client.get(overlay)).json()["disabled"] == []


async def test_equivalent_names_cannot_conflict_across_filesystems(client, auth):
    key = await activate(client, auth)
    rule = dict(key=key, file_name="Mód.jar", client_side=True, server_side=False)
    assert (await client.post(f"{ADMIN}/zip-exclusions", headers=auth, json=rule)).status_code == 200
    assert (await upload(client, auth, "mo\u0301d.jar")).status_code == 409
