"""
=============================================================================
OceENS - Main FastAPI application
=============================================================================
Builds the application and assembles the routers. The business logic lives in
the dedicated modules:

- `oceens.routers`: the routes, split by domain;
- `oceens.core.security`: authentication, roles and scopes;
- `oceens.core.dependencies`: shared `templates` and `logger`;
- `oceens.services.helpers`: navigation, statistics, filters, sorting;
- `oceens.services`: aggregations, CSV export, LLM client;
- `oceens.production_signals`: errors and logs sent to PostHog.
"""

from contextlib import asynccontextmanager
import os
import shutil
import sys
import subprocess
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select
from starlette.middleware.sessions import SessionMiddleware
import uvicorn

from oceens import production_signals
from oceens.core.auth import AUTH_MODE, SECRET_KEY, router as auth_router
from oceens.core.database import create_db_and_tables, engine
from oceens.core.dependencies import logger
from oceens.core.seed import DEFAULT_PROVIDER_NAME, seed_all_if_necessary
from oceens.models import LLMProvider
from oceens.services.llm_client import config_problems

from oceens.routers import (
    pages,
    prompts,
    sections_questions,
    students,
    summaries,
    survey_templates,
    surveys,
    users,
)
from oceens.routers.llm import costs as llm_costs
from oceens.routers.llm import prices as llm_prices
from oceens.routers.llm import providers as llm_providers

load_dotenv()


# Static files shipped in the package: like the templates, they are
# located relative to this file so as not to depend on the current directory.
STATIC_DIR = Path(__file__).resolve().parent / "static"

# RUN_SUMMARIES_DAEMON values read as "enabled"
_TRUTHY = {"1", "true", "yes", "on"}


def _maybe_start_summaries_daemon():
    """Starts the summaries daemon as a separate process if the env asks for it.

    Enabled only if RUN_SUMMARIES_DAEMON is true (1/true/yes/on). In
    production, `launch.sh` already does it: so we do not want to start it
    every time. Returns the Popen (or None if not started).
    """
    if os.environ.get("RUN_SUMMARIES_DAEMON", "").strip().lower() not in _TRUTHY:
        return None

    logger.info("Démarrage du daemon de synthèses (RUN_SUMMARIES_DAEMON activé)...")
    # The installed entry point, the very one `launch.sh` starts. We
    # look for it first next to the current interpreter, to stay in
    # uvicorn's environment even if PATH points elsewhere. Failing that, the
    # module behind that entry point, with the same interpreter: an
    # environment where the script is missing must still generate its summaries.
    command = _summaries_daemon_command()
    return subprocess.Popen(command)


def _summaries_daemon_command():
    """Command that starts the daemon: the entry point, otherwise its module."""
    bin_dir = Path(sys.executable).parent
    for name in ("oceens-summaries", "oceens-summaries.exe"):
        entry_point = bin_dir / name
        if entry_point.exists():
            return [str(entry_point)]

    entry_point = shutil.which("oceens-summaries")
    if entry_point:
        return [entry_point]

    return [sys.executable, "-m", "oceens.summaries_generator_daemon"]


def _warn_about_default_provider():
    """Logs what will make every summary from the default provider fail.

    Here and not in the seed: the rules live in `oceens.services`, which
    `oceens.core` cannot import. Checked at every startup, and not only
    when the row is created, so that a row changed by hand is covered
    too.
    """
    with Session(engine) as session:
        provider = session.exec(
            select(LLMProvider).where(LLMProvider.name == DEFAULT_PROVIDER_NAME)
        ).first()
        if provider is None:
            return
        for problem in config_problems(provider):
            logger.warning(
                f"Fournisseur « {DEFAULT_PROVIDER_NAME} » : {problem}. Ses "
                "synthèses échoueront : corrigez-le dans /backend/providers "
                "(ou, sur une base neuve, les variables DEFAULT_PROVIDER_*)."
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle: setup at startup, teardown at shutdown.

    Before the `yield`: production signals, table creation, initial
    seed, and optional start of the summaries daemon alongside (if
    RUN_SUMMARIES_DAEMON is enabled).
    After the `yield` (at shutdown): stops the daemon, logs, then sends
    the last production signals.
    """
    # Here and not at import: uvicorn has already applied its logging
    # configuration, which would remove the log handler.
    signals = production_signals.start("oceens")
    app.state.production_signals = signals

    logger.info("Initialisation de la base de données...")
    create_db_and_tables()
    seed_all_if_necessary()
    _warn_about_default_provider()

    # Start the summaries daemon alongside uvicorn (optional)
    daemon_process = _maybe_start_summaries_daemon()

    yield

    # Stop the daemon cleanly when the application shuts down
    if daemon_process is not None:
        logger.info("Arrêt du daemon de synthèses...")
        daemon_process.terminate()  # SIGTERM: the daemon leaves its loop
        try:
            daemon_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            daemon_process.kill()  # force it if still alive after 10s

    logger.info("Fermeture de la connexion...")
    signals.shutdown()


def create_app():
    """
    Creates and configures the merged FastAPI application.
    """
    app = FastAPI(
        title="OceENS",
        description="Système de gestion et de connexion pour étudiants, professeurs et admins",
        lifespan=lifespan,
    )
    # Checked at import, not only in `lifespan`: a partial PostHog setting
    # then exits with code 1, like the other invalid
    # configurations, and not with the code 3 of a failed uvicorn start.
    production_signals.read_settings()
    # Replaced at startup by `lifespan`, if the PostHog settings are set.
    app.state.production_signals = production_signals.ProductionSignals()

    # Added before SessionMiddleware, so it runs inside it: the session
    # is already loaded when it reads the signed-in user.
    @app.middleware("http")
    async def production_signals_context(request: Request, call_next):
        """Captures a request's exception with the user's identity.

        Also logs one line per request, so an error's rate can be read on its
        route. The route's template only: a URL can carry a secret in it.
        """
        status = 500
        try:
            with request.app.state.production_signals.request_context(request):
                response = await call_next(request)
                status = response.status_code
                return response
        finally:
            route = request.scope.get("route")
            logger.info(
                "request %s %s %s",
                request.method,
                getattr(route, "path", "unmatched"),
                status,
            )

    # SessionMiddleware (authentification)
    app.add_middleware(
        SessionMiddleware,
        secret_key=SECRET_KEY,
        # In dev mode, the cookie must work over http://localhost
        https_only=AUTH_MODE != "dev",
        same_site="lax",
    )

    @app.middleware("http")
    async def redirect_errors(request: Request, call_next):
        """Sends any error back to the home page, which picks the dashboard."""
        response = await call_next(request)

        if response.status_code == 404 and request.url.path != "/":
            return RedirectResponse(url="/", status_code=303)
        return response

    # Routeur d'authentification (login/logout/callback Azure Entra ID)
    app.include_router(auth_router)

    # Static files (the Jinja templates are mounted in dependencies.py)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ┌─ Assembling the routers ───────────────────────────────────────────┐
    # The order reproduces that of the old app.py: api, then dashboard,
    # then backend. The home page stays without a prefix.
    app.include_router(pages.router)

    for module in (surveys, students, users, summaries, sections_questions):
        app.include_router(module.router)

    for module in (prompts, survey_templates, llm_costs):
        app.include_router(module.api_router)

    app.include_router(pages.dashboard_router)

    for module in (prompts, survey_templates, llm_providers, llm_prices, llm_costs):
        app.include_router(module.backend_router)
    # └────────────────────────────────────────────────────────────────────┘

    return app


# ┌─ Instance applicative globale ───────────────────────────────────────┐
app = create_app()
# └──────────────────────────────────────────────────────────────────────┘


# ASGI server settings. The proxies whose `X-Forwarded-Proto` uvicorn trusts
# are deliberately not listed here: uvicorn reads them from FORWARDED_ALLOW_IPS (by default
# 127.0.0.1 only), which each deployment sets to its own proxy.
SERVER_OPTIONS = {"host": "0.0.0.0", "port": 8000}


def run():
    """Entry point of the `oceens` command: starts the ASGI server."""
    uvicorn.run("oceens.main:app", **SERVER_OPTIONS)


if __name__ == "__main__":
    run()
