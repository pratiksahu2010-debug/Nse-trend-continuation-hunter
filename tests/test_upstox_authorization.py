import httpx
import pytest

from app.streamer import (
    AUTHORIZE_URL,
    UpstoxAuthorizationError,
    _get_authorized_redirect_uri,
)


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, response, **kwargs):
        self.response = response
        self.kwargs = kwargs
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, headers):
        self.calls.append((url, headers))
        return self.response


def test_v3_authorization_uses_official_authorize_endpoint_and_bearer_header():
    response = FakeResponse(
        200,
        {
            "status": "success",
            "data": {"authorized_redirect_uri": "wss://feed.example.test/session"},
        },
    )
    clients = []

    def factory(**kwargs):
        client = FakeClient(response, **kwargs)
        clients.append(client)
        return client

    uri = _get_authorized_redirect_uri("secret-token", client_factory=factory)

    assert uri == "wss://feed.example.test/session"
    assert clients[0].calls == [
        (
            AUTHORIZE_URL,
            {
                "Accept": "application/json",
                "Authorization": "Bearer secret-token",
            },
        )
    ]


def test_v3_authorization_rejects_http_403_without_exposing_token():
    response = FakeResponse(403, {"status": "error", "errors": ["access denied"]})

    def factory(**kwargs):
        return FakeClient(response, **kwargs)

    with pytest.raises(UpstoxAuthorizationError) as error:
        _get_authorized_redirect_uri("secret-token", client_factory=factory)

    assert error.value.status_code == 403
    assert "secret-token" not in str(error.value)
    assert "HTTP 403" in str(error.value)


def test_v3_authorization_rejects_non_websocket_redirect():
    response = FakeResponse(
        200,
        {"status": "success", "data": {"authorized_redirect_uri": "https://example.test"}},
    )

    def factory(**kwargs):
        return FakeClient(response, **kwargs)

    with pytest.raises(UpstoxAuthorizationError, match="valid socket URL"):
        _get_authorized_redirect_uri("secret-token", client_factory=factory)
