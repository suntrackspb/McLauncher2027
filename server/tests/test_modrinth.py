import hashlib
import json

import httpx
import pytest

from app.core.config import settings
from app.services import modrinth_service
from tests.test_admin import TEST_PASSWORD

JEI = b"PK\x03\x04jei"
LIB = b"PK\x03\x04lib"


def _file(name, content):
    return {
        "url": f"https://cdn.modrinth.com/{name}",
        "filename": name,
        "primary": True,
        "hashes": {"sha512": hashlib.sha512(content).hexdigest()},
    }


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/search"):
        facets = json.loads(request.url.params["facets"])
        assert ["categories:forge"] in facets and ["versions:1.21"] in facets
        return httpx.Response(200, json={"hits": [{"project_id": "jei", "title": "JEI", "downloads": 5}]})
    if path.endswith("/project/jei"):
        return httpx.Response(200, json={"title": "JEI", "description": "Items"})
    if path.endswith("/project/lib"):
        return httpx.Response(200, json={"title": "Lib"})
    if path.endswith("/project/old"):
        return httpx.Response(200, json={"title": "Old"})
    if path.endswith("/project/jei/version"):
        return httpx.Response(200, json=[{
            "version_type": "release",
            "files": [_file("jei-forge.jar", JEI)],
            "dependencies": [{"project_id": "lib", "dependency_type": "required"},
                             {"project_id": "x", "dependency_type": "optional"}],
        }])
    if path.endswith("/project/lib/version"):
        return httpx.Response(200, json=[{"version_type": "release", "files": [_file("lib.jar", LIB)], "dependencies": []}])
    if path.endswith("/project/old/version"):
        return httpx.Response(200, json=[])
    if path == "/jei-forge.jar":
        return httpx.Response(200, content=JEI)
    if path == "/lib.jar":
        return httpx.Response(200, content=LIB)
    return httpx.Response(404)


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", TEST_PASSWORD)
    monkeypatch.setattr(settings, "admin_jwt_secret", "test-jwt-secret")
    monkeypatch.setattr(settings, "mods_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "public_base_url", "http://test.local")
    monkeypatch.setattr(
        modrinth_service, "_client",
        lambda: httpx.AsyncClient(base_url=modrinth_service.API_URL, transport=httpx.MockTransport(_handler)),
    )


async def _headers(client):
    resp = await client.post("/api/v1/admin/login", json={"password": TEST_PASSWORD})
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    await client.put("/api/v1/admin/profile", headers=headers, json={
        "mc_version": "1.21", "loader": "forge", "loader_version": "51.0.33",
        "server_address": "mc.local", "server_port": 25565})
    return headers


async def test_search_filters_by_profile(client):
    headers = await _headers(client)
    resp = await client.get("/api/v1/admin/modrinth/search", params={"q": "jei"}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()[0]["title"] == "JEI"


async def test_install_pulls_required_dependencies_once(client):
    headers = await _headers(client)
    body = {"project_id": "jei", "mod_type": "optional"}
    resp = await client.post("/api/v1/admin/modrinth/install", headers=headers, json=body)
    assert resp.status_code == 200
    installed = resp.json()["installed"]
    assert [m["file_name"] for m in installed] == ["jei-forge.jar", "lib.jar"]
    assert all(m["mod_type"] == "optional" and m["loader"] == "forge" and m["mc_version"] == "1.21" for m in installed)
    assert [m["modrinth_project_id"] for m in installed] == ["jei", "lib"]

    again = await client.post("/api/v1/admin/modrinth/install", headers=headers, json=body)
    assert again.json() == {"installed": [], "skipped": ["JEI", "Lib"]}


async def test_install_without_matching_version_is_404(client):
    headers = await _headers(client)
    resp = await client.post("/api/v1/admin/modrinth/install", headers=headers, json={"project_id": "old"})
    assert resp.status_code == 404
    assert "forge 1.21" in resp.json()["detail"]


async def test_modrinth_requires_admin(client):
    assert (await client.get("/api/v1/admin/modrinth/search")).status_code == 401


async def test_modrinth_scopes_dependencies_to_active_zip(client):
    headers = await _headers(client)
    body = {"project_id": "jei", "mod_type": "required"}
    path = "/api/v1/admin/modrinth/install"
    assert (await client.post(path, headers=headers, json=body)).status_code == 200
    profile = (await client.get("/api/v1/admin/profile", headers=headers)).json()
    resp = await client.put("/api/v1/admin/profile", headers=headers,
                            json={**profile, "client_zip_url": "https://example.test/pack.zip"})
    key = resp.json()["zip_mods_key"]
    result = await client.post(path, headers=headers, json={**body, "zip_mods_key": key})
    mods = result.json()["installed"]
    assert [m["file_name"] for m in mods] == ["jei-forge.jar", "lib.jar"]
    assert all(m["zip_mods_key"] == key for m in mods)
    assert (await client.get(f"/api/v1/mods/overlay?key={key}")).json()["required"] == mods


@pytest.mark.parametrize("side", ["server_side", "client_side"])
async def test_zip_shared_library_follows_single_side_project(client, monkeypatch, side):
    def handler(request):
        if request.url.path.endswith("/project/jei"):
            return httpx.Response(200, json={"title": "JEI", side: "unsupported"})
        return _handler(request)

    monkeypatch.setattr(
        modrinth_service, "_client",
        lambda: httpx.AsyncClient(base_url=modrinth_service.API_URL, transport=httpx.MockTransport(handler)),
    )
    headers = await _headers(client)
    profile = (await client.get("/api/v1/admin/profile", headers=headers)).json()
    resp = await client.put("/api/v1/admin/profile", headers=headers,
                            json={**profile, "client_zip_url": "https://example.test/pack.zip"})
    key = resp.json()["zip_mods_key"]
    result = await client.post("/api/v1/admin/modrinth/install", headers=headers,
                               json={"project_id": "jei", "zip_mods_key": key})
    mods = result.json()["installed"]
    assert len(mods) == 2 and all(m[side] is False for m in mods)
    overlay = (await client.get(f"/api/v1/mods/overlay?key={key}")).json()
    assert overlay["required"] == (mods if side == "server_side" else [])


async def test_zip_existing_optional_library_conflict_does_not_publish_partial_list(client):
    headers = await _headers(client)
    profile = (await client.get("/api/v1/admin/profile", headers=headers)).json()
    resp = await client.put("/api/v1/admin/profile", headers=headers,
                            json={**profile, "client_zip_url": "https://example.test/pack.zip"})
    key = resp.json()["zip_mods_key"]
    url = "/api/v1/admin/modrinth/install"
    lib = await client.post(url, headers=headers, json={"project_id": "lib", "mod_type": "optional", "zip_mods_key": key})
    failure = await client.post(url, headers=headers, json={"project_id": "jei", "zip_mods_key": key})
    assert failure.status_code == 409 and "lib.jar" in failure.json()["detail"]
    overlay = (await client.get(f"/api/v1/mods/overlay?key={key}")).json()
    assert overlay["required"] == [] and overlay["optional"] == lib.json()["installed"]


@pytest.fixture
async def neoforge_zip(client, monkeypatch):
    headers = await _headers(client)
    profile = (await client.get("/api/v1/admin/profile", headers=headers)).json()
    response = await client.put("/api/v1/admin/profile", headers=headers, json={
        **profile, "loader": "neoforge", "loader_version": "26.1.2.130", "mc_version": "26.1.2",
        "client_zip_url": "https://example.test/r2.zip",
    })
    key = response.json()["zip_mods_key"]
    versions, projects, calls = {}, {}, []

    def add(project, vid, *dependencies, loaders=("neoforge",)):
        projects[project] = {"id": project, "title": project, "server_side": "unsupported"}
        filename = f"{project}-{vid}.jar"
        versions[vid] = {
            "id": vid, "project_id": project, "version_type": "release",
            "game_versions": ["26.1.2"], "loaders": loaders, "dependencies": list(dependencies),
            "files": [_file(filename, b"PK\x03\x04" + filename.encode())],
        }
        return versions[vid]

    def handler(request):
        path = request.url.path.removeprefix("/v2/")
        calls.append(path)
        if path.startswith("version/"):
            return httpx.Response(200, json=versions[path.split("/")[1]])
        if path.startswith("project/"):
            pid = path.split("/")[1]
            if path.endswith("/version"):
                assert json.loads(request.url.params["loaders"]) == ["neoforge"]
                assert json.loads(request.url.params["game_versions"]) == ["26.1.2"]
                return httpx.Response(200, json=[v for v in reversed(versions.values()) if v["project_id"] == pid])
            return httpx.Response(200, json=projects[pid])
        assert path.endswith(".jar")
        return httpx.Response(200, content=b"PK\x03\x04" + path.lstrip("/").encode())

    monkeypatch.setattr(
        modrinth_service, "_client",
        lambda: httpx.AsyncClient(base_url=modrinth_service.API_URL, transport=httpx.MockTransport(handler)),
    )

    async def install(project, **options):
        return await client.post("/api/v1/admin/modrinth/install", headers=headers,
                                 json={"project_id": project, "zip_mods_key": key, **options})

    return add, install, calls, key


def _requires(pid, vid=None):
    return {"project_id": pid, "version_id": vid, "dependency_type": "required"}


@pytest.mark.parametrize("dependency_id", ["AANobbMI", None])
async def test_iris_pins_sodium_without_requesting_latest(neoforge_zip, dependency_id):
    add, install, calls, _ = neoforge_zip
    add("YL57xq9U", "qE5Y7GrZ", _requires(dependency_id, "zg4YQ9EL"))
    add("AANobbMI", "zg4YQ9EL")
    add("AANobbMI", "newer")
    installed = (await install("YL57xq9U")).json()["installed"]
    assert [m["file_name"] for m in installed] == ["YL57xq9U-qE5Y7GrZ.jar", "AANobbMI-zg4YQ9EL.jar"]
    assert all(m["client_side"] and not m["server_side"] for m in installed)
    assert "version/zg4YQ9EL" in calls and "project/AANobbMI/version" not in calls
    assert "AANobbMI-newer.jar" not in str(calls)


@pytest.mark.parametrize("incompatible", [
    {"loaders": ["fabric"]}, {"game_versions": ["1.21"]}, {"project_id": "wrong"}, {"id": "wrong"},
])
async def test_bad_pin_never_falls_back_to_latest(neoforge_zip, incompatible):
    add, install, calls, _ = neoforge_zip
    add("iris", "v1", _requires("sodium", "pinned"))
    add("sodium", "pinned").update(incompatible)
    add("sodium", "latest")
    assert (await install("iris")).status_code == 409
    assert not any(path.endswith(".jar") for path in calls)


async def test_existing_another_sodium_rejects_entire_install(client, neoforge_zip):
    add, install, _, key = neoforge_zip
    add("iris", "v1", _requires("sodium", "pinned"))
    add("sodium", "pinned")
    add("sodium", "newer")
    previous = (await install("sodium")).json()["installed"]
    assert (await install("iris")).status_code == 409
    overlay = (await client.get(f"/api/v1/mods/overlay?key={key}")).json()
    assert overlay["required"] == previous


@pytest.mark.parametrize("dependency", [
    _requires("lib", "different"),
    {"project_id": "lib", "dependency_type": "incompatible"},
    {"project_id": "lib", "dependency_type": "incompatible", "version_id": "pinned"},
])
async def test_conflicting_branches_abort_before_download(neoforge_zip, dependency):
    add, install, calls, _ = neoforge_zip
    add("root", "v1", _requires("left"), _requires("right"))
    add("left", "v2", _requires("lib", "pinned"))
    add("right", "v3", dependency)
    add("lib", "pinned")
    assert (await install("root")).status_code == 409
    assert not any(path.endswith(".jar") for path in calls)


async def test_lamb_universal_jar_skips_fabric_api_only_for_neoforge(neoforge_zip):
    add, install, calls, _ = neoforge_zip
    add("lamb", "v1", _requires("P7dR8mSH"), _requires("common"), loaders=["fabric", "quilt", "neoforge"])
    add("common", "v2")
    result = (await install("lamb")).json()["installed"]
    assert [m["modrinth_project_id"] for m in result] == ["lamb", "common"]
    assert "P7dR8mSH" not in str(calls)


@pytest.mark.parametrize("forbidden, status", [("current", 409), ("old", 200)])
async def test_specific_incompatibility_checks_installed_binary(neoforge_zip, forbidden, status):
    add, install, _, _ = neoforge_zip
    add("lib", "old")
    add("lib", "current")
    assert (await install("lib")).status_code == 200
    add("other", "v1", {"project_id": "lib", "dependency_type": "incompatible", "version_id": forbidden})
    assert (await install("other")).status_code == status


async def test_list_versions_requires_admin_and_filters_current_pack(client, neoforge_zip):
    add, _, calls, key = neoforge_zip
    add("iris", "older").update(name="Iris 1.11.4", version_number="1.11.4")
    add("iris", "different-loader", loaders=["fabric"])
    add("iris", "different-game")["game_versions"] = ["26.2"]
    add("iris", "no-file")["files"] = []
    add("iris", "wrong-file")["files"][0]["filename"] = "pack.zip"
    add("iris", "beta").update(name="Iris Beta", version_number="1.11.5", version_type="beta")
    auth = await client.post("/api/v1/admin/login", json={"password": TEST_PASSWORD})
    headers = {"Authorization": f"Bearer {auth.json()['access_token']}"}
    path = "/api/v1/admin/modrinth/versions"
    params = {"project_id": "iris", "zip_mods_key": key}
    assert (await client.get(path, params=params)).status_code == 401
    stale = await client.get(path, headers=headers, params={**params, "zip_mods_key": "old"})
    assert stale.status_code == 409 and not calls
    result = await client.get(path, headers=headers, params=params)
    assert result.status_code == 200 and result.json() == [
        {"version_id": "beta", "version": "1.11.5", "title": "Iris Beta",
         "file_name": "iris-beta.jar", "version_type": "beta"},
        {"version_id": "older", "version": "1.11.4", "title": "Iris 1.11.4",
         "file_name": "iris-older.jar", "version_type": "release"},
    ]
    assert calls == ["project/iris/version"]


async def test_admin_can_pick_older_iris_and_its_own_sodium(neoforge_zip):
    add, install, calls, _ = neoforge_zip
    add("iris", "stable", _requires("sodium", "compatible"))
    add("iris", "latest", _requires("sodium", "newer"))
    add("sodium", "compatible")
    add("sodium", "newer")
    result = await install("iris", version_id="stable")
    assert [m["file_name"] for m in result.json()["installed"]] == ["iris-stable.jar", "sodium-compatible.jar"]
    assert "project/iris/version" not in calls and "project/sodium/version" not in calls


@pytest.mark.parametrize("changes", [
    {"project_id": "another"}, {"game_versions": ["26.2"]}, {"loaders": ["fabric"]},
    {"files": [_file("not-a-mod.zip", b"archive")]},
])
async def test_explicit_root_version_rechecked_at_install(neoforge_zip, changes):
    add, install, calls, _ = neoforge_zip
    add("iris", "bad").update(changes)
    add("iris", "valid")
    assert (await install("iris", version_id="bad")).status_code == 409
    assert calls == ["version/bad"]
    assert (await install("iris", version_id="../bad")).status_code == 422
