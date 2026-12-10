"""SQLite database configuration and the session dependency.

This module centralises:
- creating the SQLAlchemy engine pointing at the SQLite file;
- `create_db_and_tables()`, called at startup to create the tables;
- `SessionDep`, the FastAPI dependency that injects a session into routes.
"""

import logging
import os
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from sqlalchemy import text
from sqlmodel import SQLModel, create_engine, Session, select

# User is defined in models/ and inherits from SQLModel
from oceens.models import User

logger = logging.getLogger("uvicorn.error")

# Location of the database file: configurable through the environment variable
# LOCAL_DATABASE_DIR, otherwise the database/ folder at the project root (ignored by Git)
#
# The code lives under src/oceens/: the repository root is three levels above
# this file, and it is recognised by its pyproject.toml. When installed somewhere
# other than a working copy (site-packages), that marker does not exist and the
# database falls back to the current directory — the only place the caller
# chooses. To pin the location in every case: LOCAL_DATABASE_DIR.
_CHECKOUT_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = (
    _CHECKOUT_ROOT if (_CHECKOUT_ROOT / "pyproject.toml").exists() else Path.cwd()
)
DEFAULT_DATABASE_DIR = PROJECT_ROOT / "database"
RAW_DATABASE_PATH = os.getenv("LOCAL_DATABASE_DIR")

if RAW_DATABASE_PATH:
    DATABASE_PATH = Path(RAW_DATABASE_PATH).expanduser()
    if not DATABASE_PATH.is_absolute():
        DATABASE_PATH = (PROJECT_ROOT / DATABASE_PATH).resolve()
else:
    DATABASE_PATH = DEFAULT_DATABASE_DIR.resolve()

DATABASE_PATH.mkdir(parents=True, exist_ok=True)
DATABASE_URL = f"sqlite:///{(DATABASE_PATH / 'db_oceens.db').resolve().as_posix()}"

# check_same_thread=False: needed for SQLite with FastAPI (multi-threaded)
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

# Columns added after the first production release, per table. SQLite
# accepts `ALTER TABLE ... ADD COLUMN` without rewriting the table, and an added
# column is NULL on existing rows — which the models already
# expect (unknown cost for earlier summaries, fallback to the default
# provider for prompts).
_ADDED_COLUMNS = {
    "summaries": (
        ("model_used", "TEXT"),
        ("input_tokens", "INTEGER"),
        ("output_tokens", "INTEGER"),
    ),
    # Added with the multi-provider configuration: databases deployed
    # before it do not have it, and its absence breaks every read of the
    # `prompts` table.
    "prompts": (("provider_id", "INTEGER"),),
    # Flat fee per generation, added when it turned out that the school's
    # self-hosted LLM is not free per call.
    "llm_model_prices": (
        ("flat_cost_min", "REAL DEFAULT 0"),
        ("flat_cost_max", "REAL DEFAULT 0"),
    ),
}


def migrate_added_columns():
    """Adds the missing columns to tables already deployed.

    `SQLModel.metadata.create_all()` creates missing tables but never
    touches an existing table: a production database therefore keeps its original
    schema, and any query on a new column fails with
    "no such column". This function closes the gap at startup.

    Idempotent: it compares the real schema (`PRAGMA table_info`) with the
    expected list and issues an `ALTER TABLE` only for what is really missing.
    """
    with engine.connect() as connection:
        for table, columns in _ADDED_COLUMNS.items():
            # Table not created yet (fresh database): create_all handles it
            # with the full schema, there is nothing to migrate.
            exists = connection.execute(
                text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:t"),
                {"t": table},
            ).first()
            if not exists:
                continue

            present = {
                row[1]  # PRAGMA table_info : (cid, name, type, ...)
                for row in connection.execute(text(f"PRAGMA table_info({table})"))
            }

            for column, sql_type in columns:
                if column in present:
                    continue
                # Table and column names come from the constant
                # above, never from user input: no risk of
                # injection, and ALTER TABLE does not accept a bound parameter.
                connection.execute(
                    text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
                )
                connection.commit()
                logger.info("Migration : colonne %s.%s ajoutée", table, column)


def create_db_and_tables():
    """Creates the missing tables, then migrates the existing ones."""
    SQLModel.metadata.create_all(engine)
    migrate_added_columns()

def get_session() -> Session:
    """FastAPI dependency: provides a database session, closed automatically.

    The `yield` (generator) lets FastAPI keep the session open for the
    duration of the request, then close it cleanly at the end (`with` block).
    """
    with Session(engine) as session:
        yield session

# Type alias to inject a session into a route: `session: SessionDep`
SessionDep = Annotated[Session, Depends(get_session)]

def get_or_create_user(email: str) -> str:
    """Returns the user matching the email, creating it if missing.

    Called at sign-in: we only know the Microsoft email, so we fetch the existing
    `users` row or create a new one on the fly.

    Args:
        email: the user's email address (from Microsoft Entra ID)
    """
    # Normalise the email (no spaces, lowercase) to avoid duplicates
    email = email.strip().lower()

    # 1. Look the user up by email
    statement = select(User).where(User.mail == email)
    with Session(engine) as session:
        user = session.exec(statement).first()

        if not user:
            # 2. Not found → we create it
            user = User(mail=email)
            session.add(user)
            session.commit()
            session.refresh(user)  # reload to get the generated user_id

        return user
