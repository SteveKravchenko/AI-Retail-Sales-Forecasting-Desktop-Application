"""Creating and upgrading the database schema (SQLite always, MySQL when RSF_TEST_MYSQL_URL is set).

The 1.0.0 databases are built from the frozen DDL in ``tests/data``, not from the current models, so these tests keep
proving the upgrade from 1.0.0 after the models change.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, String, create_engine, insert, inspect, text

from app import migrations
from app.config import Settings
from app.database import Database, DatabaseUnavailableError
from app.main import create_app
from app.migrations import Migration, add_column, latest_version, recorded_versions, schema_migrations
from app.models import AppSetting, Base, Dataset, Forecast, TrainedModel
from app.services.llm_preprocessor import LlmPreprocessor

from .conftest import MYSQL_URL, reset_mysql

DATA = Path(__file__).parent / "data"
BACKENDS = ["sqlite"] + (["mysql"] if MYSQL_URL else [])
# How version 1.0.0 created the tables: the service itself on SQLite and MySQL, or a DBA with schema.mysql.sql.
SCHEMAS_1_0_0 = [pytest.param(("sqlite", "schema-1.0.0.sqlite.sql"), id="sqlite")] + (
    [
        pytest.param(("mysql", "schema-1.0.0.mysql.sql"), id="mysql"),
        pytest.param(("mysql", "schema-1.0.0.mysql-dba.sql"), id="mysql-dba"),
    ]
    if MYSQL_URL
    else []
)
TABLE_ROWS = {
    "datasets": 1,
    "sales_records": 3,
    "monthly_sales": 3,
    "trained_models": 1,
    "forecasts": 1,
    "forecast_points": 2,
    "app_settings": 1,
}


@pytest.fixture
def new_url(request, tmp_path):
    """The URL of an empty database."""
    if request.param == "mysql":
        reset_mysql(MYSQL_URL)
        yield MYSQL_URL
        reset_mysql(MYSQL_URL)
    else:
        yield f"sqlite:///{tmp_path / 'forecast.db'}"


@pytest.fixture
def old_url(request, tmp_path):
    """The URL of a database that version 1.0.0 made, with one upload, model and forecast in it."""
    backend, script = request.param
    if backend == "mysql":
        reset_mysql(MYSQL_URL)
        url = MYSQL_URL
    else:
        url = f"sqlite:///{tmp_path / 'forecast-1.0.0.db'}"
    _run_script(url, DATA / script)
    _add_1_0_0_data(url)
    yield url
    if backend == "mysql":
        reset_mysql(MYSQL_URL)


def _run_script(url: str, path: Path) -> None:
    """Run the CREATE TABLE and CREATE INDEX statements of an SQL script."""
    lines = [re.sub(r"--.*$", "", line) for line in path.read_text(encoding="utf-8").splitlines()]
    engine = create_engine(url)
    with engine.begin() as conn:
        for statement in "\n".join(lines).split(";"):
            if statement.strip().upper().startswith(("CREATE TABLE", "CREATE INDEX")):
                conn.exec_driver_sql(statement)
    engine.dispose()


def _add_1_0_0_data(url: str) -> None:
    created = datetime(2024, 4, 1, 10, 0)
    rows = {
        "datasets": [
            dict(
                id=1,
                name="Store sales 2024",
                original_filename="sales.csv",
                size_bytes=1234,
                row_count=3,
                rejected_rows=0,
                product_count=2,
                category_count=1,
                date_min=date(2024, 1, 5),
                date_max=date(2024, 3, 9),
                total_units=30.0,
                column_mapping='{"date": "Order Date"}',
                preprocessing='{"engine": "gpt2"}',
                warnings="[]",
                created_at=created,
            )
        ],
        "sales_records": [
            dict(
                id=i,
                dataset_id=1,
                sale_date=date(2024, i, 5),
                product="Mug",
                category="Kitchen",
                units=10.0 * i,
                revenue=None,
                note="Spring promo" if i == 2 else None,
                event_label=None,
                event_confidence=None,
            )
            for i in (1, 2, 3)
        ],
        "monthly_sales": [
            dict(
                id=i,
                dataset_id=1,
                scope="",
                month=date(2024, i, 1),
                units=10.0 * i,
                revenue=None,
                record_count=1,
                promo_intensity=1.0 if i == 2 else 0.0,
                disruption_intensity=0.0,
                holiday_intensity=0.0,
            )
            for i in (1, 2, 3)
        ],
        "trained_models": [
            dict(
                id=1,
                dataset_id=1,
                scope="",
                engine="prophet",
                status="trained",
                use_llm_features=True,
                params='{"seasonality": "additive"}',
                metrics='{"mape": 4.5}',
                regressor_profile="{}",
                training_start=date(2024, 1, 1),
                training_end=date(2024, 3, 1),
                training_months=3,
                duration_ms=120,
                model_payload="serialised model",
                created_at=created,
            )
        ],
        "forecasts": [
            dict(
                id=1,
                dataset_id=1,
                model_id=1,
                scope="",
                start_month=date(2024, 4, 1),
                horizon_months=3,
                total_predicted=75.0,
                engine="prophet",
                created_at=created,
            )
        ],
        "forecast_points": [
            dict(id=i, forecast_id=1, month=date(2024, 3 + i, 1), predicted=25.0, lower=20.0, upper=30.0, actual=None)
            for i in (1, 2)
        ],
        "app_settings": [dict(key="llm_enabled", value="true", updated_at=created)],
    }
    engine = create_engine(url)
    with engine.begin() as conn:
        for table, values in rows.items():
            columns = list(values[0])
            names = ", ".join(conn.dialect.identifier_preparer.quote(c) for c in columns)
            conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({', '.join(f':{c}' for c in columns)})"), values)
    engine.dispose()


def _row_counts(url: str) -> dict[str, int]:
    engine = create_engine(url)
    with engine.connect() as conn:
        counts = {table: conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar() for table in TABLE_ROWS}
    engine.dispose()
    return counts


def _versions(url: str) -> list[int]:
    engine = create_engine(url)
    with engine.connect() as conn:
        versions = recorded_versions(conn)
    engine.dispose()
    return versions


def _columns(url: str, table: str) -> list[str]:
    engine = create_engine(url)
    with engine.connect() as conn:
        names = [column["name"] for column in inspect(conn).get_columns(table)]
    engine.dispose()
    return names


def _schema(url: str) -> dict:
    """Tables, columns, keys and indexes, compared by what they cover rather than by their names."""
    engine = create_engine(url)
    with engine.connect() as conn:
        found = inspect(conn)
        schema = {
            table: {
                "columns": {c["name"]: (str(c["type"]), c["nullable"]) for c in found.get_columns(table)},
                "primary key": tuple(found.get_pk_constraint(table)["constrained_columns"]),
                "foreign keys": sorted(
                    (
                        tuple(fk["constrained_columns"]),
                        fk["referred_table"],
                        tuple(fk["referred_columns"]),
                        (fk.get("options") or {}).get("ondelete"),
                    )
                    for fk in found.get_foreign_keys(table)
                ),
                "indexes": sorted((tuple(ix["column_names"]), bool(ix["unique"])) for ix in found.get_indexes(table)),
                "unique": sorted(tuple(uq["column_names"]) for uq in found.get_unique_constraints(table)),
            }
            for table in sorted(found.get_table_names())
        }
    engine.dispose()
    return schema


def _ready(url: str) -> Database:
    db = Database(url)
    assert db.initialize(force=True), db.last_error
    return db


def _broken_database(db: Database) -> str:
    assert db.initialize(force=True) is False
    with pytest.raises(DatabaseUnavailableError):
        with db.session():
            pass
    db.dispose()
    return db.last_error or ""


@pytest.mark.parametrize("new_url", BACKENDS, indirect=True)
def test_new_database_gets_the_tables_and_every_version(new_url):
    _ready(new_url).dispose()

    assert set(Base.metadata.tables) | {"schema_migrations"} <= set(_schema(new_url))
    assert _versions(new_url) == [step.version for step in migrations.MIGRATIONS]
    _ready(new_url).dispose()  # starting again changes nothing
    assert _versions(new_url) == [step.version for step in migrations.MIGRATIONS]


@pytest.mark.parametrize("old_url", SCHEMAS_1_0_0, indirect=True)
def test_database_from_1_0_0_is_recognised_and_keeps_its_data(old_url):
    db = _ready(old_url)

    assert _versions(old_url) == [step.version for step in migrations.MIGRATIONS]
    assert _row_counts(old_url) == TABLE_ROWS
    with db.session() as session:
        dataset = session.get(Dataset, 1)
        assert dataset.name == "Store sales 2024" and dataset.column_mapping == {"date": "Order Date"}
        assert [r.units for r in sorted(dataset.records, key=lambda r: r.sale_date)] == [10.0, 20.0, 30.0]
        assert session.get(TrainedModel, 1).metrics == {"mape": 4.5}
        assert [p.month for p in session.get(Forecast, 1).points] == [date(2024, 4, 1), date(2024, 5, 1)]
        assert session.get(AppSetting, "llm_enabled").value == "true"
    db.dispose()

    _ready(old_url).dispose()  # the next start finds nothing to do
    assert _versions(old_url) == [step.version for step in migrations.MIGRATIONS]
    assert _row_counts(old_url) == TABLE_ROWS


@pytest.mark.parametrize("old_url", SCHEMAS_1_0_0, indirect=True)
def test_upgraded_database_matches_a_new_one(old_url, tmp_path):
    """Fails when a model changes without a migration step that makes the same change to existing databases."""
    _ready(old_url).dispose()
    upgraded = _schema(old_url)

    if old_url == MYSQL_URL:
        reset_mysql(MYSQL_URL)
        new_url = MYSQL_URL
    else:
        new_url = f"sqlite:///{tmp_path / 'new.db'}"
    _ready(new_url).dispose()

    assert upgraded == _schema(new_url)


@pytest.mark.parametrize("old_url", SCHEMAS_1_0_0, indirect=True)
def test_a_new_step_runs_once_and_keeps_the_data(old_url, monkeypatch):
    calls = []

    def add_region(conn):
        calls.append(1)
        add_column(conn, "datasets", Column("region", String(40), nullable=False, server_default=""))

    step = Migration(latest_version() + 1, "add datasets.region", add_region)
    monkeypatch.setattr(migrations, "MIGRATIONS", [*migrations.MIGRATIONS, step])

    db = _ready(old_url)
    assert "region" in _columns(old_url, "datasets")
    assert _versions(old_url)[-1] == step.version
    with db.session() as session:
        assert session.execute(text("SELECT region FROM datasets WHERE id = 1")).scalar() == ""
    db.dispose()
    assert _row_counts(old_url) == TABLE_ROWS

    _ready(old_url).dispose()
    assert calls == [1]


@pytest.mark.parametrize("old_url", SCHEMAS_1_0_0, indirect=True)
def test_a_failed_step_keeps_the_data_says_why_and_can_run_again(old_url, monkeypatch):
    region = Column("region", String(40), nullable=False, server_default="")

    def fails_halfway(conn):
        add_column(conn, "datasets", region)
        raise RuntimeError("the disk is full")

    version = latest_version() + 1
    monkeypatch.setattr(
        migrations, "MIGRATIONS", [*migrations.MIGRATIONS, Migration(version, "add region", fails_halfway)]
    )

    error = _broken_database(Database(old_url))
    assert f"could not be upgraded to schema {version} (add region): the disk is full" in error
    assert "Its data is still there" in error
    assert version not in _versions(old_url)
    assert _row_counts(old_url) == TABLE_ROWS

    # A fixed step runs again over whatever the failed attempt left behind.
    fixed = Migration(version, "add region", lambda conn: add_column(conn, "datasets", region))
    monkeypatch.setattr(migrations, "MIGRATIONS", [*migrations.MIGRATIONS[:-1], fixed])
    _ready(old_url).dispose()
    assert _versions(old_url)[-1] == version
    assert _columns(old_url, "datasets").count("region") == 1
    assert _row_counts(old_url) == TABLE_ROWS


@pytest.mark.parametrize("new_url", BACKENDS, indirect=True)
def test_database_from_a_newer_version_is_left_alone(new_url):
    _ready(new_url).dispose()
    newer = latest_version() + 1
    engine = create_engine(new_url)
    with engine.begin() as conn:
        conn.execute(insert(schema_migrations).values(version=newer, name="from the future", applied_at=datetime.now()))
    engine.dispose()
    before = _schema(new_url)

    error = _broken_database(Database(new_url))

    assert f"upgraded by a newer version of the app (database schema {newer}" in error
    assert "Nothing in the database was changed" in error
    assert _schema(new_url) == before
    assert _versions(new_url)[-1] == newer


def test_health_says_why_the_database_cannot_be_used(tmp_path):
    url = f"sqlite:///{tmp_path / 'forecast.db'}"
    _ready(url).dispose()
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(insert(schema_migrations).values(version=99, name="from the future", applied_at=datetime.now()))
    engine.dispose()

    settings = Settings(database_url=url, data_dir=tmp_path / "data", llm_enabled=False)
    app = create_app(settings, preprocessor=LlmPreprocessor(None, enabled=False))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        health = client.get("/health").json()
        datasets = client.get("/api/v1/datasets")

    assert health["status"] == "degraded" and health["database"]["connected"] is False
    assert "upgraded by a newer version of the app (database schema 99" in health["database"]["error"]
    assert datasets.status_code == 503 and "newer version" in datasets.json()["detail"]
