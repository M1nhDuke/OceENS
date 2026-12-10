FROM python:3.12-slim

# uv installs the dependencies from uv.lock: the same versions as on a
# development machine, with no resolution at build time.
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*

# Dependencies first, without the project: this layer stays cached as long
# as the lock does not change, and a code change does not rebuild it.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-install-project

# All the application code lives under src/oceens: a single COPY, templates,
# static files and seed CSVs included.
COPY src ./src
RUN uv sync --frozen

# The database/ directory is created automatically by database.py at startup.
# Mount /app/database as a volume to keep the SQLite database across restarts.
# The .env file must NOT be copied into the image: provide the secrets with
# --env-file .env at launch (docker run) or through environment variables.

# The image always runs behind a proxy that terminates TLS (App Service, a
# reverse proxy…), and that proxy's address, as seen from the container, is only
# known at deploy time. So uvicorn trusts `X-Forwarded-Proto` from any address:
# without this, it only trusts it from 127.0.0.1, and pages link their CSS over
# http://, which the browser blocks on an HTTPS page. A deployment that
# knows its proxy's address passes it instead (`-e FORWARDED_ALLOW_IPS=…`).
ENV FORWARDED_ALLOW_IPS="*"

# `oceens` is the entry point installed with the package (uvicorn on 0.0.0.0:8000).
CMD ["oceens"]
