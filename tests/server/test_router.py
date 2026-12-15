import pytest

from pipewright.core.errors import ConfigError
from pipewright.server.messages import HTTPError, Request, Response
from pipewright.server.router import Router


def _router():
    router = Router()

    @router.get("/api/datasets/{name}")
    def show(request):
        return Response.json({"name": request.params["name"]})

    @router.get("/files/{path:path}")
    def files(request):
        return Response.text(request.params["path"])

    @router.post("/api/datasets/{name}/versions")
    def add_version(request):
        return Response.json(request.json(), 201)

    return router


def test_placeholders_match_one_segment_and_are_decoded():
    handler, params = _router().match("GET", "/api/datasets/daily%20sales")
    assert handler.__name__ == "show" and params == {"name": "daily sales"}
    assert _router().match("HEAD", "/api/datasets/x/")[1] == {"name": "x"}
    assert _router().match("GET", "/files/a/b/c.csv")[1] == {"path": "a/b/c.csv"}


def test_unknown_paths_and_methods():
    router = _router()
    with pytest.raises(HTTPError) as missing:
        router.match("GET", "/api/datasets/a/b")
    assert missing.value.status == 404
    with pytest.raises(HTTPError) as wrong:
        router.match("DELETE", "/api/datasets/orders")
    assert wrong.value.status == 405
    assert wrong.value.headers["Allow"] == "GET, HEAD, OPTIONS"


def test_dispatch_passes_params_and_json_body():
    request = Request.from_target("POST", "/api/datasets/orders/versions?dry=1", body=b'{"rows": 3}')
    response = _router().dispatch(request)
    assert response.status == 201 and request.params == {"name": "orders"}
    assert request.arg("dry", type=int) == 1
    assert b'"rows": 3' in response.body


def test_bad_bodies_and_duplicate_routes_are_rejected():
    with pytest.raises(HTTPError) as bad:
        Request("POST", "/", body=b"[1, 2]").json()
    assert bad.value.status == 400
    router = _router()
    with pytest.raises(ConfigError):
        router.add("GET", "/api/datasets/{name}", lambda request: Response())
