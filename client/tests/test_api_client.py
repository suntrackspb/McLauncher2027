import pytest

from core.api_client.client import ApiClient, ApiError


class FakeResponse:
    def __init__(self, status_code, json_body):
        self.status_code = status_code
        self._json_body = json_body
        self.text = str(json_body)

    def json(self):
        return self._json_body


def test_register_returns_json_on_success(mocker):
    mocker.patch("requests.Session.post", return_value=FakeResponse(201, {"status": "OK"}))
    client = ApiClient("http://localhost:8000")
    assert client.register("Steve", "pw") == {"status": "OK"}


def test_login_raises_api_error_on_forbidden(mocker):
    mocker.patch(
        "requests.Session.post",
        return_value=FakeResponse(403, {"detail": "Неверный логин или пароль"}),
    )
    client = ApiClient("http://localhost:8000")
    with pytest.raises(ApiError) as exc_info:
        client.login("Steve", "wrong")
    assert exc_info.value.status_code == 403
    assert "Неверный логин" in str(exc_info.value)


def test_network_error_wrapped_as_api_error(mocker):
    import requests

    mocker.patch("requests.Session.get", side_effect=requests.ConnectionError("boom"))
    client = ApiClient("http://localhost:8000")
    with pytest.raises(ApiError):
        client.get_required_mods("forge", "1.20.1")


def test_get_required_mods_passes_query_params(mocker):
    mock_get = mocker.patch("requests.Session.get", return_value=FakeResponse(200, []))
    client = ApiClient("http://localhost:8000")
    client.get_required_mods("forge", "1.20.1")
    _, kwargs = mock_get.call_args
    assert kwargs["params"] == {"loader": "forge", "mc_version": "1.20.1"}


def test_profile_advertises_zip_mods_and_resolves_overlay_urls(mocker):
    client = ApiClient("https://example.test")
    key = "a" * 64
    get = mocker.patch("requests.Session.get", side_effect=[
        FakeResponse(200, {"zip_mods_key": key}),
        FakeResponse(200, {
            "required": [{"id": 1, "url": "/mod-files/1.jar"}],
            "optional": [{"id": 2, "url": "https://cdn.test/2.jar"}],
            "disabled": ["old.jar"],
        }),
    ])

    overlay = client.get_mod_overlay(client.get_profile()["zip_mods_key"])
    assert get.call_args_list[0].args[0] == (
        "https://example.test/api/v1/launcher/profile?supports_client_zip=true&supports_zip_mods=true"
    )
    assert get.call_args_list[1].args[0] == f"https://example.test/api/v1/mods/overlay?key={key}"
    assert overlay["required"][0]["url"] == "https://example.test/mod-files/1.jar"
    assert overlay["optional"][0]["url"] == "https://cdn.test/2.jar"
    assert overlay["disabled"] == ["old.jar"]


def test_bad_key_or_incomplete_overlay_fails_closed(mocker):
    client = ApiClient("https://example.test")
    get = mocker.patch("requests.Session.get", return_value=FakeResponse(200, {"required": []}))
    with pytest.raises(ApiError):
        client.get_mod_overlay("oops&key=other")
    get.assert_not_called()
    with pytest.raises(ApiError):
        client.get_mod_overlay("b" * 64)
