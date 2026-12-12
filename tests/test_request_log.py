"""One log line per request, so an error's rate can be read on its route.

C3.c: rate = errors on a route ÷ requests on that route. PostHog Logs gets
the requests from this line. It names the route's template, never the URL
the browser sent: a query string can hold a secret (`/auth/callback?code=`).
"""

import asyncio
import logging

from oceens.main import app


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


def request_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("request ")]


def test_a_request_logs_one_line_with_its_route_and_status(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn")

    get("/login")

    [line] = request_lines(caplog)
    assert line.startswith("request GET /login ")


def test_the_line_never_carries_the_query_string(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn")

    get("/login", query=b"code=a-secret-code")

    assert "a-secret-code" not in " ".join(request_lines(caplog))


def test_a_path_no_route_matches_is_logged_without_its_path(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn")

    get("/no/such/page/a-secret-token")

    [line] = request_lines(caplog)
    assert line == "request GET unmatched 404"
