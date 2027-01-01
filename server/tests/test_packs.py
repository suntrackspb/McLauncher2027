import hashlib
import io
import json
import zipfile

import httpx
import pytest

from app.core.config import settings
from app.services import modrinth_service, pack_service
from tests.test_admin import TEST_PASSWORD

ADMIN = "/api/v1/admin"
PACKS = ADMIN + "/packs"
PUBLIC = "/api/v1/packs"
PROFILE = dict(mc_version="26.1.2", loader="neoforge", loader_version="26.1.2.130",
               server_address="mc.local", server_port=25565, client_zip_url="https://example.test/r2.zip")


def archive(path="shaders/a.fsh", contents="void main(){}"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr(path, contents)
    return stream.getvalue()


@pytest.fixture
async def admin(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", TEST_PASSWORD)
    monkeypatch.setattr(settings, "admin_jwt_secret", "test-jwt-secret")
    monkeypatch.setattr(settings, "packs_storage_dir", str(tmp_path))
    result = await client.post(f"{ADMIN}/login", json={"password": TEST_PASSWORD})
    headers = {"Authorization": f"Bearer {result.json()['access_token']}"}
    result = await client.put(f"{ADMIN}/profile", headers=headers, json=PROFILE)
    return headers, result.json()["zip_mods_key"]


async def upload(client, admin, filename="Visual.zip", content=None, **options):
    headers, key = admin
    fields = dict(key=key, kind="shader", name=" Visual ", version="v1")
    return await client.post(
        PACKS, headers=headers, data={**fields, **options},
        files={"file": (filename, archive() if content is None else content, "application/zip")},
    )


async def test_auth(client, admin):
    _, key = admin
    assert (await client.get(PUBLIC)).json() == dict(key=key, items=[])
    for method, url in [
        ("POST", ""), ("POST", "/modrinth"), ("GET", "/search"), ("GET", "/versions"),
        ("PATCH", "/1"), ("DELETE", "/1"),
    ]:
        assert (await client.request(method, PACKS + url)).status_code == 401


async def test_archive_roundtrip_and_presentation(client, admin, tmp_path):
    headers, key = admin
    raw = archive()
    shader = (await upload(client, admin, content=raw, performance="high")).json()
    assert shader["name"] == "Visual" and shader["performance"] == "high"
    assert shader["sha512"] == hashlib.sha512(raw).hexdigest()
    assert shader["size"] == len(raw) and (await client.get(shader["url"])).content == raw
    pack = (await upload(client, admin, kind="resourcepack", content=archive("pack.mcmeta", '{"pack":{}}'),
                         recommended="true", name="Textures")).json()
    assert (await client.get(PUBLIC)).json()["items"] == [pack, shader]
    route = f"{PACKS}/{shader['id']}?key={key}"
    assert (await client.patch(route, headers=headers, json={"url": "https://evil.test"})).status_code == 422
    assert (await client.patch(route, headers=headers, json={"name": " "})).status_code == 422
    patch = dict(name="New", description="Описание", performance="low", recommended=True)
    updated = (await client.patch(route, headers=headers, json=patch)).json()
    assert updated == {**shader, **patch}
    assert (await client.get(f"/api/v1/mods/overlay?key={key}")).json() == dict(required=[], optional=[], disabled=[])
    assert (await client.delete(route, headers=headers)).status_code == 204
    assert (await client.get(shader["url"])).status_code == 404
    assert not (tmp_path / (shader["sha512"] + ".zip")).exists()
    assert (await client.get(PUBLIC)).json()["items"] == [pack]


@pytest.mark.parametrize("filename,kind,content", [
    ("bad.zip", "shader", b"invalid"),
    ("x.jar", "shader", archive()),
    ("../name.zip", "shader", archive()),
    ("NUL.zip", "shader", archive()),
    ("x.zip", "shader", archive("shaders/../bad")),
    ("x.zip", "shader", archive("shaders/CON.txt")),
    ("x.zip", "shader", archive("shaders/a.fsh", "")),
    ("x.zip", "shader", archive("outer/shaders/test.txt")),
    ("x.zip", "shader", archive("pack.mcmeta")),
    ("x.zip", "resourcepack", archive("shaders/test")),
    ("x.zip", "resourcepack", archive("pack.mcmeta", "{}")),
    ("x.zip", "resourcepack", archive("pack.mcmeta", "bad json")),
])
async def test_wrong_zip_rejected(client, admin, tmp_path, filename, kind, content):
    result = await upload(client, admin, filename, content, kind=kind)
    assert result.status_code == 400
    assert not any(tmp_path.iterdir())


async def test_content_and_name_collisions(client, admin, tmp_path, monkeypatch):
    first = (await upload(client, admin)).json()
    assert (await upload(client, admin, "VISUAL.zip", archive(contents="different"))).status_code == 409
    assert (await upload(client, admin, "renamed.zip")).status_code == 409
    monkeypatch.setattr(pack_service, "MAX_BYTES", 10)
    assert (await upload(client, admin, "other.zip")).status_code == 400
    assert (await client.get(first["url"])).content == archive_from_disk(tmp_path, first)
    assert len(list(tmp_path.iterdir())) == 1


def archive_from_disk(tmp_path, item):
    return (tmp_path / (item["sha512"] + ".zip")).read_bytes()


async def test_moving_between_profiles_and_shared_file(client, admin):
    headers, key = admin
    old = (await upload(client, admin)).json()
    await client.put(f"{ADMIN}/profile", headers=headers, json={**PROFILE, "client_zip_url": None})
    current = (await client.get(PUBLIC)).json()
    assert current["items"] == [] and current["key"] != key
    assert (await upload(client, admin)).status_code == 409
    new = (await upload(client, (headers, current["key"]), content=(await client.get(old["url"])).content)).json()
    assert old["url"] == new["url"]
    for k, expected in [(key, 409), (current["key"], 404)]:
        res = await client.delete(f"{PACKS}/{old['id']}?key={k}", headers=headers)
        assert res.status_code == expected
    assert (await client.delete(f"{PACKS}/{new['id']}?key={current['key']}", headers=headers)).status_code == 204
    assert (await client.get(old["url"])).status_code == 200
    await client.put(f"{ADMIN}/profile", headers=headers, json=PROFILE)
    assert (await client.get(PUBLIC)).json() == dict(key=key, items=[old])


@pytest.mark.parametrize("kind,loader", [("shader", "iris"), ("resourcepack", "minecraft")])
async def test_modrinth_version_pinning(client, admin, monkeypatch, tmp_path, kind, loader):
    headers, key = admin
    params = dict(key=key, kind=kind, project_id="Ab1")
    url = "https://cdn.modrinth.com/data/Ab1/versions/X/test.zip"
    project = dict(id="Ab1", project_type=kind, title="Example", description="Demo")
    file = dict(filename="test.zip", hashes={"sha512": "a" * 128}, size=512, url=url, primary=True)
    release = dict(id="X", project_id="Ab1", version_number="1.0", name="Release", files=[file],
                   game_versions=["26.1.2"], loaders=[loader], version_type="release")
    selected = release.copy()

    def handler(request):
        path = request.url.path
        query = request.url.params
        if path.endswith("/search"):
            facets = json.loads(query["facets"])
            assert [f"project_type:{kind}"] in facets and ["versions:26.1.2"] in facets
            assert (["categories:iris"] in facets) == (kind == "shader")
            return httpx.Response(200, json={"hits": [dict(project, project_id="Ab1")]})
        if path.endswith("/project/Ab1/version"):
            assert json.loads(query["loaders"]) == [loader]
            return httpx.Response(200, json=[dict(release, id="bad", loaders=["fabric"]), release])
        if path.endswith("/project/Ab1"):
            return httpx.Response(200, json=project)
        if path.endswith("/version/X"):
            return httpx.Response(200, json=selected)
        raise AssertionError(path)

    monkeypatch.setattr(modrinth_service, "_client", lambda: httpx.AsyncClient(
        base_url=modrinth_service.API_URL, transport=httpx.MockTransport(handler)))
    hits = await client.get(PACKS + "/search", headers=headers, params=dict(key=key, kind=kind, q="test"))
    assert hits.json()[0]["project_id"] == "Ab1"
    versions = (await client.get(PACKS + "/versions", headers=headers, params=params)).json()
    assert [v["version_id"] for v in versions] == ["X"]
    payload = dict(params, version_id="X", recommended=True)
    for change in (
        dict(id="other"), dict(project_id="other"), dict(game_versions=["1.20"]),
        dict(loaders=["forge"]), dict(files=[dict(file, url="http://bad.example")]),
        dict(files=[dict(file, filename="foo.jar")]), dict(files=[dict(file, hashes={})]),
    ):
        selected = dict(release, **change)
        assert (await client.post(PACKS + "/modrinth", headers=headers, json=payload)).status_code == 400
    selected = release
    added = (await client.post(PACKS + "/modrinth", headers=headers, json=payload)).json()
    assert added["version_id"] == "X" and added["url"] == url and added["name"] == "Example"
    assert (await client.get(PUBLIC)).json()["items"] == [added]
    assert (await client.post(PACKS + "/modrinth", headers=headers, json=payload)).status_code == 409
    assert not any(tmp_path.iterdir())
