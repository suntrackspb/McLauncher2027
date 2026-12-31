import secrets
import pytest

from app.core.config import settings
from app.schemas.launcher import LauncherVersionOut

# Случайный на каждый прогон — без строковых литералов, на которые
# срабатывают сканеры секретов (GitGuardian).
TEST_PASSWORD = secrets.token_urlsafe(12)
FAKE_JAR = b"PK\x03\x04fake-jar-content"


@pytest.fixture(autouse=True)
def _isolated_admin_and_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", TEST_PASSWORD)
    monkeypatch.setattr(settings, "admin_jwt_secret", "test-jwt-secret")
    monkeypatch.setattr(settings, "mods_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "public_base_url", "http://test.local")


async def _admin_token(client) -> str:
    resp = await client.post("/api/v1/admin/login", json={"password": TEST_PASSWORD})
    return resp.json()["access_token"]


async def test_login_success(client):
    resp = await client.post("/api/v1/admin/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200
    assert resp.json()["token_type"] == "bearer"
    assert resp.json()["access_token"]


async def test_login_wrong_password(client):
    resp = await client.post("/api/v1/admin/login", json={"password": "wrong"})
    assert resp.status_code == 403


async def test_mods_list_requires_auth(client):
    resp = await client.get("/api/v1/admin/mods")
    assert resp.status_code == 401


async def test_admin_updater_urls_are_used_by_existing_launcher_api(client, mocker):
    mocker.patch(
        "app.services.launcher_service.get_latest_version",
        return_value=LauncherVersionOut(
            version="v1.2.0",
            download_url_windows="https://downloads.example.com/launcher-windows.zip",
            download_url_macos="https://downloads.example.com/launcher-macos.zip",
        ),
    )
    endpoint = "/api/v1/admin/launcher/updater"
    urls = {
        "updater_url_windows": "https://files.example.com/app_updater-windows.exe",
        "updater_url_macos": "https://files.example.com/app_updater-macos",
    }
    assert (await client.get(endpoint)).status_code == 401
    assert (await client.put(endpoint, json=urls)).status_code == 401

    token = await _admin_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get(endpoint, headers=headers)).json() == dict.fromkeys(urls)

    rejected = await client.put(
        endpoint, headers=headers,
        json={**urls, "updater_url_windows": "http://files.example.com/app_updater-windows.exe"},
    )
    assert rejected.status_code == 422
    saved = await client.put(endpoint, headers=headers, json=urls)
    assert saved.status_code == 200
    assert (await client.get(endpoint, headers=headers)).json() == urls
    response = await client.get("/api/v1/launcher/version")
    assert response.json() == {
        "version": "v1.2.0",
        "download_url_windows": "https://downloads.example.com/launcher-windows.zip",
        "download_url_macos": "https://downloads.example.com/launcher-macos.zip",
        **urls,
    }

    await client.put(endpoint, headers=headers, json={**urls, "updater_url_macos": None})
    assert (await client.get("/api/v1/launcher/version")).json()["updater_url_macos"] == ""


async def test_mods_list_rejects_bad_token(client):
    resp = await client.get("/api/v1/admin/mods", headers={"Authorization": "Bearer nonsense"})
    assert resp.status_code == 401


async def test_upload_mod_and_list(client):
    token = await _admin_token(client)
    headers = {"Authorization": f"Bearer {token}"}

    resp = await client.post(
        "/api/v1/admin/mods",
        headers=headers,
        data={"name": "JEI", "description": "Item viewer", "mod_type": "required", "loader": "forge", "mc_version": "1.20.1"},
        files={"file": ("jei.jar", FAKE_JAR, "application/java-archive")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "JEI"
    assert body["file_hash"]
    assert body["url"] == f"http://test.local/mod-files/{body['file_hash']}.jar"

    list_resp = await client.get("/api/v1/admin/mods", headers=headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    manifest_resp = await client.get(
        "/api/v1/mods/manifest", params={"loader": "forge", "mc_version": "1.20.1"}
    )
    assert len(manifest_resp.json()) == 1
    assert manifest_resp.json()[0]["name"] == "JEI"


async def test_upload_mod_rejects_non_jar(client):
    token = await _admin_token(client)
    resp = await client.post(
        "/api/v1/admin/mods",
        headers={"Authorization": f"Bearer {token}"},
        data={"name": "Bad", "mod_type": "required", "loader": "forge", "mc_version": "1.20.1"},
        files={"file": ("bad.jar", b"not a jar", "application/java-archive")},
    )
    assert resp.status_code == 400


async def test_delete_mod(client):
    token = await _admin_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    upload_resp = await client.post(
        "/api/v1/admin/mods",
        headers=headers,
        data={"name": "ToDelete", "mod_type": "optional", "loader": "forge", "mc_version": "1.20.1"},
        files={"file": ("del.jar", FAKE_JAR, "application/java-archive")},
    )
    mod_id = upload_resp.json()["id"]

    delete_resp = await client.delete(f"/api/v1/admin/mods/{mod_id}", headers=headers)
    assert delete_resp.status_code == 204

    list_resp = await client.get("/api/v1/admin/mods", headers=headers)
    assert list_resp.json() == []


async def test_delete_missing_mod_returns_404(client):
    token = await _admin_token(client)
    resp = await client.delete("/api/v1/admin/mods/9999", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


async def _upload(client, headers, name, content=FAKE_JAR, mc_version="1.20.1"):
    resp = await client.post(
        "/api/v1/admin/mods",
        headers=headers,
        data={"name": name, "mod_type": "optional", "loader": "forge", "mc_version": mc_version},
        files={"file": (f"{name}.jar", content, "application/java-archive")},
    )
    return resp.json()


async def test_delete_mod_removes_file_from_disk(client, tmp_path):
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    mod = await _upload(client, headers, "Gone")
    assert (tmp_path / f"{mod['file_hash']}.jar").exists()

    await client.delete(f"/api/v1/admin/mods/{mod['id']}", headers=headers)
    assert not (tmp_path / f"{mod['file_hash']}.jar").exists()


async def test_delete_keeps_file_while_another_mod_uses_it(client, tmp_path):
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    first = await _upload(client, headers, "A", mc_version="1.20.1")
    second = await _upload(client, headers, "B", mc_version="1.21")
    assert first["file_hash"] == second["file_hash"]
    path = tmp_path / f"{first['file_hash']}.jar"

    await client.delete(f"/api/v1/admin/mods/{first['id']}", headers=headers)
    assert path.exists()
    await client.delete(f"/api/v1/admin/mods/{second['id']}", headers=headers)
    assert not path.exists()


async def test_update_mod_changes_only_given_fields(client):
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    mod = await _upload(client, headers, "Old")

    resp = await client.patch(
        f"/api/v1/admin/mods/{mod['id']}",
        headers=headers,
        json={"name": "  New  ", "mod_type": "required", "description": "desc"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "New"
    assert body["mod_type"] == "required"
    assert body["description"] == "desc"
    assert body["loader"] == "forge"
    assert body["file_hash"] == mod["file_hash"]

    cleared = await client.patch(f"/api/v1/admin/mods/{mod['id']}", headers=headers, json={"description": ""})
    assert cleared.json()["description"] is None


async def test_update_mod_validation_and_auth(client):
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    mod = await _upload(client, headers, "X")
    url = f"/api/v1/admin/mods/{mod['id']}"

    assert (await client.patch(url, json={"name": "n"})).status_code == 401
    assert (await client.patch(url, headers=headers, json={"name": "   "})).status_code == 400
    assert (await client.patch(url, headers=headers, json={"loader": None})).status_code == 422
    assert (await client.patch(url, headers=headers, json={"mod_type": "bogus"})).status_code == 422
    assert (await client.patch("/api/v1/admin/mods/9999", headers=headers, json={"name": "n"})).status_code == 404


async def test_manage_player(client):
    base = "/api/v1/admin/players"
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    account = {"username": "Alex_one", "password": secrets.token_urlsafe()}
    assert (await client.post("/api/v1/auth/register", json=account)).status_code == 201
    login = (await client.post("/api/v1/auth/login", json=account)).json()
    path = f"{base}/{login['UUID']}"
    join = {"selectedProfile": login["UUID"], "accessToken": login["accessToken"], "serverId": "c" * 40}
    check = {"username": account["username"], "serverId": join["serverId"]}
    assert (await client.post("/api/v1/join", json=join)).status_code == 204
    page = await client.get(base, params={"q": "ALEX_"}, headers=headers)
    player = page.json()["items"][0]
    assert player["has_token"] and not player["is_blocked"]
    assert "password_hash" not in player and "access_token" not in player
    assert join["accessToken"] not in page.text
    for method, url, data in [
        ("GET", base, None), ("PATCH", path, {"is_blocked": True}),
        ("PUT", path + "/password", account), ("DELETE", path, None),
        ("GET", base + "/registration", None), ("PUT", base + "/registration", {"enabled": False}),
    ]:
        assert (await client.request(method, url, json=data)).status_code == 401

    for invalid in ("abc", "    ", "я" * 37):
        res = await client.put(path + "/password", json={"password": invalid}, headers=headers)
        assert res.status_code == 422 and invalid not in res.text
    new = {**account, "password": secrets.token_urlsafe()}
    reset = await client.put(path + "/password", json={"password": new["password"]}, headers=headers)
    assert reset.status_code == 204 and not reset.content
    assert (await client.get("/api/v1/hasJoined", params=check)).status_code == 204
    assert (await client.post("/api/v1/join", json=join)).status_code == 403
    assert (await client.post("/api/v1/auth/login", json=account)).status_code == 403
    join["accessToken"] = (await client.post("/api/v1/auth/login", json=new)).json()["accessToken"]
    assert (await client.post("/api/v1/join", json=join)).status_code == 204
    assert (await client.patch(path, json={"is_blocked": True}, headers=headers)).status_code == 204
    assert (await client.post("/api/v1/auth/login", json=new)).status_code == 403
    assert (await client.get("/api/v1/hasJoined", params=check)).status_code == 204
    assert (await client.get(base + "?blocked=false", headers=headers)).json()["total"] == 0
    assert (await client.patch(path, json={"is_blocked": False}, headers=headers)).status_code == 204
    assert (await client.post("/api/v1/join", json=join)).status_code == 403
    assert (await client.post("/api/v1/auth/login", json=new)).status_code == 200
    assert (await client.delete(path, headers=headers)).status_code == 204
    assert (await client.delete(path, headers=headers)).status_code == 404
    assert (await client.post("/api/v1/auth/login", json=new)).status_code == 403


async def test_registration_switch(client):
    path = "/api/v1/admin/players/registration"
    headers = {"Authorization": f"Bearer {await _admin_token(client)}"}
    existing = {"username": "Existing", "password": secrets.token_urlsafe()}
    other = {**existing, "username": "Other"}
    assert (await client.get(path, headers=headers)).json()["enabled"]
    assert (await client.post("/api/v1/auth/register", json=existing)).status_code == 201
    for enabled in (False, True):
        assert (await client.put(path, headers=headers, json={"enabled": enabled})).status_code == 204
        assert (await client.get(path, headers=headers)).json()["enabled"] is enabled
        assert (await client.post("/api/v1/auth/login", json=existing)).status_code == 200
        result = await client.post("/api/v1/auth/register", json=other)
        assert result.status_code == (201 if enabled else 403)
