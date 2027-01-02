"""Versioned upgrades of the database schema.

The tables are described by the SQLAlchemy models in ``models.py``. A new, empty database gets them straight from
the models. A database made by an earlier version is brought up to date by the numbered steps in ``MIGRATIONS``;
each step is recorded in the ``schema_migrations`` table once it has run, so it never runs twice.

Version 1 is the schema of releases 1.0.0 and 1.1.0, which did not record a version yet: a database that has the
application's tables but no ``schema_migrations`` rows is taken to be at version 1.

To change the schema:

1. change the model in ``models.py``; new databases get the change from there;
2. append a :class:`Migration` with the next number that makes the same change to an existing database. MySQL, and
   SQLite through Python's sqlite3 driver, commit each ``ALTER TABLE`` at once, so a step that fails halfway is not
   rolled back: write every step so it can run again, for example with :func:`add_column`, which skips a column that
   is already there. A step must never drop data that the previous version still uses;
3. make the same change in ``backend/sql/schema.mysql.sql``.

``tests/test_migrations.py`` upgrades real 1.0.0 databases and fails while the result differs from a new database.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, insert, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.schema import CreateColumn

from .models import Base, utcnow

log = logging.getLogger(__name__)

# Two PCs can share one MySQL server; only one of them may upgrade it at a time.
LOCK_NAME = "retail_forecast_schema_upgrade"
LOCK_WAIT_SECONDS = 10

_metadata = MetaData()
schema_migrations = Table(
    "schema_migrations",
    _metadata,
    Column("version", Integer, primary_key=True, autoincrement=False),
    Column("name", String(200), nullable=False),
    Column("applied_at", DateTime, nullable=False),
)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[Connection], None]


def _tables_of_1_0_0(_conn: Connection) -> None:
    """Nothing to change: databases made before versions were recorded already have these tables."""


MIGRATIONS: list[Migration] = [
    Migration(1, "tables of version 1.0.0", _tables_of_1_0_0),
]


class SchemaUpgradeError(RuntimeError):
    """The database could not be brought to the schema this version of the service needs."""


def latest_version() -> int:
    return max(step.version for step in MIGRATIONS)


def recorded_versions(conn: Connection) -> list[int]:
    """The versions recorded in the database, oldest first (empty when none are)."""
    if not inspect(conn).has_table(schema_migrations.name):
        return []
    return sorted(conn.scalars(select(schema_migrations.c.version)))


def upgrade(engine: Engine) -> int:
    """Create or upgrade the tables, and return the schema version the database is at."""
    steps = sorted(MIGRATIONS, key=lambda step: step.version)
    with engine.connect() as conn, _upgrade_lock(conn):
        return _upgrade(conn, steps)


def _upgrade(conn: Connection, steps: list[Migration]) -> int:
    latest = steps[-1].version
    with conn.begin():
        app_tables = set(Base.metadata.tables) & set(inspect(conn).get_table_names())
        schema_migrations.create(conn, checkfirst=True)
        applied = set(conn.scalars(select(schema_migrations.c.version)))

    newest = max(applied, default=0)
    if newest > latest:
        raise SchemaUpgradeError(
            f"This database was upgraded by a newer version of the app (database schema {newest}; this version "
            f"knows up to {latest}). Install that version or a newer one, or connect to another database. "
            "Nothing in the database was changed."
        )

    if not applied and not app_tables:
        with conn.begin():
            Base.metadata.create_all(conn)
            for step in steps:
                _record(conn, step)
        log.info("Created the tables (database schema %d)", latest)
        return latest

    if not applied:
        log.info("This database was made before schema versions were recorded; it has schema %d", steps[0].version)
        with conn.begin():
            _record(conn, steps[0])
        applied.add(steps[0].version)

    for step in steps:
        if step.version in applied:
            continue
        log.info("Upgrading the database to schema %d: %s", step.version, step.name)
        try:
            with conn.begin():
                step.apply(conn)
                _record(conn, step)
        except Exception as exc:
            raise SchemaUpgradeError(
                f"The database could not be upgraded to schema {step.version} ({step.name}): {_first_line(exc)}. "
                "Its data is still there. The service tries again when it reconnects; the service log has the "
                "details."
            ) from exc
        log.info("The database is at schema %d", step.version)

    # Tables that a step did not create, for example after an earlier attempt failed halfway.
    with conn.begin():
        Base.metadata.create_all(conn, checkfirst=True)
    return latest


def _record(conn: Connection, step: Migration) -> None:
    conn.execute(insert(schema_migrations).values(version=step.version, name=step.name, applied_at=utcnow()))


@contextmanager
def _upgrade_lock(conn: Connection) -> Iterator[None]:
    if conn.dialect.name != "mysql":
        yield
        return
    with conn.begin():
        acquired = conn.execute(text("SELECT GET_LOCK(:name, :wait)"), {"name": LOCK_NAME, "wait": LOCK_WAIT_SECONDS})
        if acquired.scalar() != 1:
            raise SchemaUpgradeError(
                "Another copy of the forecasting service is upgrading this database. It tries again in a moment."
            )
    try:
        yield
    finally:
        try:
            with conn.begin():
                conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})
        except Exception:  # the connection broke; closing it releases the lock on the server
            conn.invalidate()


def add_column(conn: Connection, table: str, column: Column) -> None:
    """Add *column* to *table*, unless an earlier attempt already did.

    A ``NOT NULL`` column needs a ``server_default`` for the rows that are already there.
    """
    if column.name in {existing["name"] for existing in inspect(conn).get_columns(table)}:
        return
    definition = CreateColumn(column).compile(dialect=conn.dialect)
    conn.execute(text(f"ALTER TABLE {conn.dialect.identifier_preparer.quote(table)} ADD COLUMN {definition}"))


def _first_line(exc: BaseException) -> str:
    orig = getattr(exc, "orig", None)
    message = str(orig if orig is not None else exc).strip()
    return message.splitlines()[0][:300] if message else type(exc).__name__
