from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app import database
from app.database import Database, DatabaseUnavailableError, server_url
from app.models import Base, Dataset

from .conftest import MYSQL_URL

LOST = "(2013, 'Lost connection to MySQL server during query')"
UNKNOWN_DATABASE = "(1049, \"Unknown database 'retail_forecast'\")"


def _failing(message: str):
    def fail(*_args, **_kwargs):
        raise OperationalError("SELECT 1", {}, Exception(message))

    return fail


def test_server_url_strips_database_but_keeps_options():
    url = server_url("mysql+pymysql://rsf:secret@db.local:3307/retail_forecast?charset=utf8mb4")
    assert url.database is None
    assert url.host == "db.local" and url.port == 3307
    assert url.username == "rsf" and url.password == "secret"
    assert url.query == {"charset": "utf8mb4"}


def test_sqlite_initialise_and_session(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'x.db'}")
    assert db.initialize(force=True)
    assert db.ping() == (True, None)
    assert db.display_name == "SQLite" and db.server_version()
    with db.session() as session:
        assert session.execute(text("SELECT COUNT(*) FROM datasets")).scalar() == 0


def test_unreachable_database_retries_lazily():
    db = Database("mysql+pymysql://x:y@127.0.0.1:1/none?connect_timeout=1")
    assert db.initialize(force=True) is False
    assert db.last_error
    assert db.initialize() is False  # throttled retry
    with pytest.raises(DatabaseUnavailableError):
        with db.session():
            pass


@pytest.mark.mysql
def test_mysql_database_is_created_automatically():
    if not MYSQL_URL:
        pytest.skip("RSF_TEST_MYSQL_URL not set")
    url = MYSQL_URL.replace("/retail_forecast_test", "/retail_forecast_autocreate")
    admin = create_engine(server_url(MYSQL_URL))
    try:
        with admin.connect() as conn:
            conn.execute(text("DROP DATABASE IF EXISTS retail_forecast_autocreate"))
        db = Database(url, auto_create=True)
        assert db.initialize(force=True), db.last_error
        assert db.ping() == (True, None)
        db.dispose()
    except Exception as exc:  # privileges differ between environments
        if "1044" in str(exc) or "1045" in str(exc):
            pytest.skip(f"MySQL user may not create databases: {exc}")
        raise
    finally:
        try:
            with admin.connect() as conn:
                conn.execute(text("DROP DATABASE IF EXISTS retail_forecast_autocreate"))
        except OperationalError as exc:
            # Refused for the same missing rights as above: the test made nothing to drop, and raising here would
            # replace the skip with the same error.
            if "1044" not in str(exc) and "1045" not in str(exc):
                raise
        finally:
            admin.dispose()


def test_connection_lost_between_requests_is_reported_and_recovers(tmp_path, monkeypatch):
    db = Database(f"sqlite:///{tmp_path / 'x.db'}")
    db.RETRY_SECONDS = 0.0  # retry at once, as five seconds after the last attempt
    with db.session() as session:
        day = date(2024, 3, 1)
        session.add(Dataset(name="Spring", original_filename="spring.csv", date_min=day, date_max=day))
    assert db.ping() == (True, None)

    monkeypatch.setattr(db.engine, "connect", _failing(LOST))  # the server goes away
    assert db.ping() == (False, LOST)
    assert db.server_version() is None
    with pytest.raises(DatabaseUnavailableError, match="Lost connection"):
        with db.session():
            pass
    assert db.last_error == LOST

    monkeypatch.undo()  # and comes back
    assert db.ping() == (True, None)
    assert db.last_error is None
    with db.session() as session:
        assert session.execute(text("SELECT name FROM datasets")).scalar() == "Spring"


CLOSED = "Cannot operate on a closed database."
CANNOT_OPEN = "unable to open database file"


def _spring(session) -> None:
    day = date(2024, 3, 1)
    session.add(Dataset(name="Spring", original_filename="spring.csv", date_min=day, date_max=day))


@pytest.fixture
def ready_db(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'x.db'}")
    with db.session() as session:
        _spring(session)
    yield db
    db.dispose()


def _drop_next_query(db: Database) -> None:
    """The connection a query runs on drops, as when the server restarts or closes it."""

    def drop(*_args):
        event.remove(db.engine, "before_cursor_execute", drop)
        raise sqlite3.ProgrammingError(CLOSED)

    event.listen(db.engine, "before_cursor_execute", drop)


def _refuse(*_args):
    raise sqlite3.OperationalError(CANNOT_OPEN)


def test_connection_lost_during_a_request_marks_the_database_unreachable(ready_db):
    db = ready_db
    _drop_next_query(db)
    event.listen(db.engine, "do_connect", _refuse)  # and the server cannot be reached
    try:
        with pytest.raises(DatabaseUnavailableError, match=CANNOT_OPEN) as raised:
            with db.session() as session:
                session.execute(text("SELECT name FROM datasets"))
        assert raised.value.__cause__.connection_invalidated  # the driver's error is kept for the log
        assert db.last_error == CANNOT_OPEN
        assert db.ping() == (False, CANNOT_OPEN)  # the health check agrees without connecting again
        with pytest.raises(DatabaseUnavailableError, match=CANNOT_OPEN):
            with db.session():
                pass
    finally:
        event.remove(db.engine, "do_connect", _refuse)  # the server is back

    assert db.initialize() is False  # it waits RETRY_SECONDS before trying again
    db.RETRY_SECONDS = 0.0
    assert db.ping() == (True, None)
    with db.session() as session:
        assert session.execute(text("SELECT name FROM datasets")).scalar() == "Spring"


def test_connection_dropped_while_the_server_still_answers(ready_db):
    db = ready_db
    _drop_next_query(db)
    with pytest.raises(DatabaseUnavailableError, match=CLOSED):  # this request failed because of the drop
        with db.session() as session:
            session.execute(text("SELECT name FROM datasets"))
    assert db.ping() == (True, None)  # but the database stays ready
    with db.session() as session:
        assert session.execute(text("SELECT name FROM datasets")).scalar() == "Spring"


def test_errors_in_a_query_are_not_taken_for_a_lost_database(ready_db):
    db = ready_db
    with pytest.raises(OperationalError, match="no such column"):  # SQLite reports a bad query this way
        with db.session() as session:
            session.execute(text("SELECT missing_column FROM datasets"))
    with pytest.raises(IntegrityError):
        with db.session() as session:
            session.add(Dataset(name=None, original_filename="x.csv", date_min=date(2024, 1, 1), date_max=None))
    assert db.ping() == (True, None) and db.last_error is None
    with db.session() as session:
        assert session.execute(text("SELECT COUNT(*) FROM datasets")).scalar() == 1


class _FakeServer:
    """Stands in for create_engine() on a MySQL server URL: records the statements run on it."""

    def __init__(self) -> None:
        self.urls: list = []
        self.statements: list[str] = []
        self.commits = 0
        self.disposed = 0

    def create_engine(self, url, **kwargs):
        if isinstance(url, str):  # the service's own engine, which connects to the database itself
            return create_engine(url, **kwargs)
        self.urls.append(url)
        return self

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, statement):
        self.statements.append(str(statement))

    def commit(self):
        self.commits += 1

    def dispose(self):
        self.disposed += 1


@pytest.fixture
def mysql_without_database(monkeypatch):
    """A MySQL server that has no database yet: creating the tables fails with error 1049 until it is created."""
    server = _FakeServer()
    calls = []

    def create_all(bind, **_kwargs):
        calls.append(bind)
        if not server.statements:
            _failing(UNKNOWN_DATABASE)()

    monkeypatch.setattr(database, "create_engine", server.create_engine)
    monkeypatch.setattr(Base.metadata, "create_all", create_all)
    server.create_all_calls = calls
    return server


@pytest.mark.parametrize(
    "name,created",
    [("retail_forecast", "retail_forecast"), ("retail`forecast", "retailforecast")],
)
def test_missing_mysql_database_is_created(mysql_without_database, name, created):
    url = f"mysql+pymysql://rsf:secret@db.local:3306/{name}?charset=utf8mb4"
    db = Database(url)
    assert db.dialect == "mysql"

    assert db.initialize(force=True), db.last_error
    server = mysql_without_database
    assert server.statements == [
        f"CREATE DATABASE IF NOT EXISTS `{created}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    ]
    assert server.commits == 1 and server.disposed == 1
    (server_url_used,) = server.urls
    assert server_url_used.database is None  # connected to the server, not to the missing database
    assert (server_url_used.host, server_url_used.username, server_url_used.password) == ("db.local", "rsf", "secret")
    assert len(server.create_all_calls) == 2  # the tables are created once the database exists
    assert db.last_error is None


def test_missing_mysql_database_is_reported_when_it_may_not_be_created(mysql_without_database):
    db = Database("mysql+pymysql://rsf:secret@db.local:3306/retail_forecast", auto_create=False)

    assert db.initialize(force=True) is False
    assert db.last_error == UNKNOWN_DATABASE
    assert mysql_without_database.statements == []


def test_url_without_a_database_name_creates_nothing(mysql_without_database):
    database._ensure_mysql_database("mysql+pymysql://rsf:secret@db.local:3306/")
    assert mysql_without_database.urls == []


def test_mysql_server_version_is_reported(monkeypatch):
    db = Database("mysql+pymysql://rsf:secret@db.local:3306/retail_forecast")

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, statement):
            assert str(statement) == "SELECT VERSION()"
            return type("Result", (), {"scalar": lambda _self: "8.0.40"})()

    monkeypatch.setattr(db.engine, "connect", Connection)
    assert db.server_version() == "8.0.40"
