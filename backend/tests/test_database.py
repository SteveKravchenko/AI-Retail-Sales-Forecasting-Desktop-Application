from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from app.database import Database, DatabaseUnavailableError, server_url

from .conftest import MYSQL_URL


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
        with admin.connect() as conn:
            conn.execute(text("DROP DATABASE IF EXISTS retail_forecast_autocreate"))
        admin.dispose()
