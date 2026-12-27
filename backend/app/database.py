"""Database engine / session management.

The service starts even when MySQL is unreachable: :class:`Database` retries
initialisation lazily so the desktop client can show a "MySQL Disconnected"
status and recover automatically once the server comes up. A request that
loses the database later is answered the same way, and marks it not ready.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from .migrations import SchemaUpgradeError, upgrade

log = logging.getLogger(__name__)


class DatabaseUnavailableError(RuntimeError):
    """Raised when the database cannot be reached."""


def server_url(url: str) -> URL:
    """The same connection URL without a database name (connects to the server only)."""
    parsed = make_url(url)
    return URL.create(
        drivername=parsed.drivername,
        username=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port,
        database=None,
        query=parsed.query,
    )


def _ensure_mysql_database(url: str) -> None:
    """Create the MySQL schema named in *url* if it does not exist yet."""
    db_name = make_url(url).database
    if not db_name:
        return
    server_engine = create_engine(server_url(url), pool_pre_ping=True)
    try:
        with server_engine.connect() as conn:
            conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{db_name.replace('`', '')}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
            conn.commit()
    finally:
        server_engine.dispose()


def create_db_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

        return engine
    return create_engine(url, pool_pre_ping=True, pool_recycle=1800, pool_size=5, max_overflow=10)


class Database:
    RETRY_SECONDS = 5.0

    def __init__(self, url: str, auto_create: bool = True) -> None:
        self.url = url
        self.auto_create = auto_create
        self.engine = create_db_engine(url)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, autoflush=False)
        self._ready = False
        self._last_attempt = 0.0
        self._last_error: str | None = None
        self._lock = threading.Lock()

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    @property
    def display_name(self) -> str:
        return {"mysql": "MySQL", "sqlite": "SQLite"}.get(self.dialect, self.dialect)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def initialize(self, force: bool = False) -> bool:
        """Create the tables, or upgrade those of an earlier version. Returns ``True`` when the database is usable."""
        if self._ready:
            return True
        with self._lock:
            if self._ready:
                return True
            now = time.monotonic()
            if not force and now - self._last_attempt < self.RETRY_SECONDS and self._last_attempt:
                return False
            self._last_attempt = now
            try:
                try:
                    version = upgrade(self.engine)
                except OperationalError as exc:
                    # 1049 = Unknown database
                    if self.dialect == "mysql" and self.auto_create and "1049" in str(exc.orig):
                        log.info("Creating MySQL database for %s", make_url(self.url).database)
                        _ensure_mysql_database(self.url)
                        self.engine.dispose()
                        version = upgrade(self.engine)
                    else:
                        raise
                self._ready = True
                self._last_error = None
                log.info("Database ready (%s, schema %d)", self.display_name, version)
                return True
            except SchemaUpgradeError as exc:
                self._last_error = str(exc)
                log.error("Database not usable: %s", exc, exc_info=exc.__cause__)
                return False
            except SQLAlchemyError as exc:
                self._last_error = _short_error(exc)
                log.warning("Database not available: %s", self._last_error)
                return False

    def ping(self) -> tuple[bool, str | None]:
        if not self._ready and not self.initialize():
            return False, self._last_error
        return self._check_connection()

    def _check_connection(self) -> tuple[bool, str | None]:
        """Connect and run ``SELECT 1``; when that fails, the database is not ready until it can be set up again."""
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            self._last_error = _short_error(exc)
            self._ready = False
            self._last_attempt = time.monotonic()  # the next attempt waits RETRY_SECONDS, as after a failed start
            return False, self._last_error
        return True, None

    def _lost_database(self, exc: BaseException) -> str | None:
        """Why the database is unreachable when *exc* came from losing it, or ``None`` for any other error.

        A connection that failed or dropped raises OperationalError or InterfaceError, but so do some errors in a
        query (SQLite reports a missing column that way, MySQL a deadlock), so a new connection decides which it was.
        """
        if not isinstance(exc, DBAPIError):
            return None
        if not (exc.connection_invalidated or isinstance(exc, (OperationalError, InterfaceError))):
            return None
        connected, error = self._check_connection()
        if not connected:
            log.warning("Lost the database: %s", error)
            return error
        # The connection dropped, but the server answers again: this request still failed for that reason.
        return _short_error(exc) if exc.connection_invalidated else None

    def server_version(self) -> str | None:
        try:
            with self.engine.connect() as conn:
                if self.dialect == "mysql":
                    return str(conn.execute(text("SELECT VERSION()")).scalar())
                if self.dialect == "sqlite":
                    return str(conn.execute(text("SELECT sqlite_version()")).scalar())
        except SQLAlchemyError:
            return None
        return None

    @contextmanager
    def session(self) -> Iterator[Session]:
        if not self.initialize():
            raise DatabaseUnavailableError(self._last_error or "Database is not available.")
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception as exc:
            session.rollback()
            if reason := self._lost_database(exc):
                raise DatabaseUnavailableError(reason) from exc
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()


def _short_error(exc: Exception) -> str:
    orig = getattr(exc, "orig", None)
    message = str(orig if orig is not None else exc)
    return message.splitlines()[0][:300]
