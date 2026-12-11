"""Database access: engines, units of work and migration helpers.

SQLite is the local default. Write transactions use ``BEGIN IMMEDIATE`` so the single-writer lock is
taken up front (no lock-upgrade deadlocks between the API process, workers and the MCP subprocess).
On PostgreSQL both engines are the same pooled engine and row locks (``SELECT ... FOR UPDATE``) plus
version-column compare-and-swap provide the same guarantees.
"""
from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

log = logging.getLogger("talentscout.db")
T = TypeVar("T")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _configure_sqlite(engine: Engine, *, immediate: bool) -> None:
    @event.listens_for(engine, "connect")
    def on_connect(dbapi_connection, _record):  # pragma: no cover - exercised implicitly
        dbapi_connection.isolation_level = None  # we emit BEGIN ourselves
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    @event.listens_for(engine, "begin")
    def on_begin(connection):
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")


def is_transient_db_error(exc: BaseException) -> bool:
    """Lock contention and dropped connections are retryable; constraint/syntax errors are not."""
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return True
    if isinstance(exc, OperationalError):
        text_ = str(getattr(exc, "orig", exc)).lower()
        return any(word in text_ for word in ("locked", "busy", "connection", "timeout",
                                              "server closed", "could not connect", "terminating"))
    return False


class Database:
    def __init__(self, url: str, *, pool_size: int = 8):
        parsed = make_url(url)
        self.is_sqlite = parsed.get_backend_name() == "sqlite"
        if self.is_sqlite:
            if parsed.database and parsed.database != ":memory:":
                path = Path(parsed.database).expanduser().resolve()
                path.parent.mkdir(parents=True, exist_ok=True)
                parsed = parsed.set(database=str(path))
            args = {"check_same_thread": False, "timeout": 10}
            self.write_engine = create_engine(parsed, connect_args=args, pool_size=pool_size,
                                              max_overflow=pool_size)
            self.read_engine = create_engine(parsed, connect_args=args, pool_size=pool_size,
                                             max_overflow=pool_size)
            _configure_sqlite(self.write_engine, immediate=True)
            _configure_sqlite(self.read_engine, immediate=False)
        else:
            self.write_engine = create_engine(parsed, pool_size=pool_size, max_overflow=pool_size,
                                              pool_pre_ping=True)
            self.read_engine = self.write_engine
        self.url = parsed.render_as_string(hide_password=False)

    @contextmanager
    def write(self) -> Iterator[Session]:
        """One atomic transaction; commits on success and rolls back on any exception."""
        with Session(self.write_engine, expire_on_commit=False) as session, session.begin():
            yield session

    @contextmanager
    def read(self) -> Iterator[Session]:
        with Session(self.read_engine, expire_on_commit=False) as session:
            try:
                yield session
            finally:
                session.rollback()

    def transact(self, fn: Callable[[Session], T], *, attempts: int = 3, base: float = 0.1,
                 cap: float = 1.0) -> T:
        """Run ``fn`` as one atomic write transaction, retrying only transient database errors.

        Safe because a failed attempt rolled back completely; ``fn`` must not have side effects
        outside the session. Attempts are bounded and backoff uses full jitter. A dropped connection
        discards the pool so the next attempt opens a fresh connection.
        """
        for attempt in range(1, attempts + 1):
            try:
                with self.write() as session:
                    return fn(session)
            except Exception as exc:
                if attempt >= attempts or not is_transient_db_error(exc):
                    raise
                log.warning("transient database error (attempt %d/%d): %s", attempt, attempts,
                            type(exc).__name__)
                if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                    self.write_engine.dispose()
                time.sleep(random.uniform(0, min(cap, base * 2 ** (attempt - 1))))
        raise AssertionError("unreachable")

    def ping(self) -> bool:
        with self.read() as session:
            session.execute(text("SELECT 1"))
        return True

    def dispose(self) -> None:
        self.write_engine.dispose()
        if self.read_engine is not self.write_engine:
            self.read_engine.dispose()


def alembic_config(url: str):
    from alembic.config import Config
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def upgrade_to_head(url: str) -> None:
    from alembic import command
    command.upgrade(alembic_config(url), "head")


def schema_is_current(db: Database) -> bool:
    from alembic.script import ScriptDirectory
    head = ScriptDirectory.from_config(alembic_config(db.url)).get_current_head()
    with db.read() as session:
        try:
            row = session.execute(text("SELECT version_num FROM alembic_version")).first()
        except Exception:  # noqa: BLE001 - missing table/db means 'not current'
            return False
    return bool(row) and row[0] == head
