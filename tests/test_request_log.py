"""One log line per request, so an error's rate can be read on its route.

C3.c: rate = errors on a route ÷ requests on that route. PostHog Logs gets
the requests from this line. It names the route's template, never the URL
the browser sent: a query string can hold a secret (`/auth/callback?code=`).
"""

import asyncio
import logging

import pytest

from oceens.main import app


@pytest.fixture
def lines(caplog):
    """The request lines logged during the test.

    The handler goes on `uvicorn` itself: once uvicorn's logging config is
    loaded (another test does), `uvicorn` no longer propagates to the root.
    """
    uvicorn_logger = logging.getLogger("uvicorn")
    uvicorn_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger="uvicorn")
    yield lambda: [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("request ")
    ]
    uvicorn_logger.removeHandler(caplog.handler)


def get(path, query=b""):
    """A GET request to the application, sent the way uvicorn passes it on."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "root_path": "",
        "headers": [(b"host", b"oceens.example")],
        "client": ("testclient", 50000),
        "server": ("oceens.example", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    asyncio.run(app(scope, receive, send))


def test_a_request_logs_one_line_with_its_route_and_status(lines):
    get("/login")

    [line] = lines()
    assert line.startswith("request GET /login ")


def test_the_line_never_carries_the_query_string(lines):
    get("/login", query=b"code=a-secret-code")

    assert "a-secret-code" not in " ".join(lines())


def test_a_path_no_route_matches_is_logged_without_its_path(lines):
    get("/no/such/page/a-secret-token")

    [line] = lines()
    assert line == "request GET unmatched 404"
