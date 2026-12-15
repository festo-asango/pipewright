import json
import urllib.error
import urllib.request

import pytest

from pipewright.core.errors import NotFoundError
from pipewright.server.app import App, start_in_thread
from pipewright.server.messages import Response
from pipewright.server.router import Router


@pytest.fixture
def running():
    router = Router()
    router.add("GET", "/api/health", lambda request: Response.json({"status": "ok"}))
    router.add("GET", "/api/items/{name}", lambda request: Response.json({"name": request.params["name"]}))

    def missing(request):
        raise NotFoundError("dataset", request.params["name"], ["orders"])

    router.add("GET", "/api/missing/{name}", missing)
    with start_in_thread(App(router, token="secret", cors_origins=["https://ui.test"])) as server:
        yield server


def _get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, dict(response.headers), json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read())


def test_health_is_public_and_other_routes_need_the_token(running):
    assert _get(running.url + "/api/health")[0] == 200
    status, headers, body = _get(running.url + "/api/items/a")
    assert status == 401 and body["error"]["code"] == "unauthorized"
    assert headers["WWW-Authenticate"].startswith("Bearer")
    status, headers, body = _get(running.url + "/api/items/a", {"Authorization": "Bearer secret", "Origin": "https://ui.test"})
    assert (status, body) == (200, {"name": "a"})
    assert headers["Access-Control-Allow-Origin"] == "https://ui.test"


def test_library_errors_become_json_error_responses(running):
    status, _, body = _get(running.url + "/api/missing/sales?token=secret")
    assert status == 404
    assert body["error"]["code"] == "not_found"
    assert body["error"]["details"] == {"kind": "dataset", "name": "sales"}
