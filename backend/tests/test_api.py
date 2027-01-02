"""End-to-end tests of the REST API (SQLite always, MySQL when RSF_TEST_MYSQL_URL is set)."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text

from app.config import Settings
from app.main import create_app
from app.models import Base
from app.services import dataset_service
from app.services.llm_preprocessor import LlmPreprocessor

from .conftest import MYSQL_URL, HashingEncoder, monthly_csv

BACKENDS = ["sqlite"] + (["mysql"] if MYSQL_URL else [])
LOCAL = "http://127.0.0.1:8000"  # the address the desktop app uses


def _reset_mysql(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        Base.metadata.drop_all(conn)
        conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    engine.dispose()


@pytest.fixture(params=BACKENDS)
def client(request, tmp_path):
    if request.param == "mysql":
        _reset_mysql(MYSQL_URL)
        url = MYSQL_URL
    else:
        url = f"sqlite:///{tmp_path / 'test.db'}"
    settings = Settings(database_url=url, data_dir=tmp_path / "data", llm_enabled=True, max_upload_mb=10)
    app = create_app(settings, preprocessor=LlmPreprocessor(HashingEncoder(), enabled=True))
    with TestClient(app, base_url=LOCAL) as test_client:
        test_client.backend = request.param  # type: ignore[attr-defined]
        yield test_client


def upload(client, data: bytes, filename: str = "historical_sales_data.csv", **form):
    return client.post("/api/v1/datasets", files={"file": (filename, data, "text/csv")}, data=form)


@pytest.fixture
def dataset(client, sample_csv):
    response = upload(client, sample_csv)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def model(client, dataset):
    response = client.post("/api/v1/models/train", json={"dataset_id": dataset["id"]})
    assert response.status_code == 201, response.text
    return response.json()


def test_health_reports_database_and_engines(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["database"]["connected"] is True
    assert body["database"]["engine"] == ("MySQL" if client.backend == "mysql" else "SQLite")
    assert body["database"]["version"]
    assert body["forecasting_engine"] == "prophet"
    assert body["llm"]["enabled"] is True
    assert body["version"] == "1.1.0"
    assert client.get("/api/v1/health").status_code == 200


def test_upload_dataset_runs_preprocessing(client, dataset):
    assert dataset["original_filename"] == "historical_sales_data.csv"
    assert dataset["name"] == "historical_sales_data"
    assert dataset["rejected_rows"] == 6
    assert dataset["row_count"] > 20000
    assert dataset["date_min"] == "2022-01-01" and dataset["date_max"] == "2024-12-31"
    assert dataset["month_count"] == 36
    assert dataset["category_count"] == 6
    assert sorted(dataset["categories"]) == [
        "Apparel",
        "Electronics",
        "Grocery",
        "Health & Beauty",
        "Home & Garden",
        "Toys & Games",
    ]
    pre = dataset["preprocessing"]
    assert pre["engine"] == "gpt2"
    assert pre["categories"]["raw_count"] > pre["categories"]["normalized_count"]
    labels = pre["notes"]["label_counts"]
    assert labels["promotion"] > 0 and labels["disruption"] > 0 and labels["holiday"] > 0
    assert dataset["column_mapping"]["units"] == "Units Sold"
    assert len(dataset["warnings"]) == 2


def test_upload_with_name_and_mapping_override(client):
    data = b"Day,Qty\n2024-01-01,5\n2024-02-01,6\n"
    response = upload(client, data, "x.csv", name="My data", column_mapping=json.dumps({"date": "Day", "units": "Qty"}))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "My data"
    assert body["preprocessing"]["column_mapping_methods"] == {"date": "override", "units": "override"}


def test_rows_dated_in_the_future_are_left_out_of_the_dataset(client):
    today = date.today()
    days = pd.date_range(today - timedelta(days=240), today - timedelta(days=1), freq="D")
    rows = [f"{d:%Y-%m-%d},Widget,{100 + d.day % 7}" for d in days]
    rows.append(f"{today + timedelta(days=70):%Y-%m-%d},Widget,900")  # a planned order
    response = upload(client, ("Date,Product,Units Sold\n" + "\n".join(rows) + "\n").encode(), "orders.csv")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["date_max"] == f"{days[-1]:%Y-%m-%d}"
    assert (body["row_count"], body["rejected_rows"]) == (len(days), 1)
    assert [w for w in body["warnings"] if w.startswith("1 row(s) skipped because they are dated in the future")]
    next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    assert body["next_forecast_month"] <= next_month.isoformat()

    model = client.post("/api/v1/models/train", json={"dataset_id": body["id"]}).json()
    assert model["training_end"] <= today.replace(day=1).isoformat()


def test_upload_names_months_with_no_rows(client):
    lines = monthly_csv(36).decode().splitlines()
    del lines[1 + 14]  # March 2022
    response = upload(client, ("\n".join(lines) + "\n").encode(), "gap.csv")
    assert response.status_code == 201, response.text
    assert [w for w in response.json()["warnings"] if "have no rows at all" in w and "no sales: March 2022." in w]


def test_upload_of_quarterly_sales_is_refused_and_not_stored(client):
    quarters = pd.date_range("2019-01-01", periods=24, freq="3MS")
    rows = "".join(f"{quarter:%Y-%m-%d},{3000 + i}\n" for i, quarter in enumerate(quarters))
    before = client.get("/api/v1/datasets").json()
    response = upload(client, f"Date,Units\n{rows}".encode(), "quarterly.csv")
    assert response.status_code == 422
    assert response.json()["detail"].startswith("The file holds quarterly sales")
    assert "Upload monthly, weekly or daily sales instead." in response.json()["detail"]
    assert client.get("/api/v1/datasets").json() == before


def test_upload_of_web_shop_timestamps_with_a_time_zone(client):
    # A European shop's export over a year carries +01:00 in winter and +02:00 in summer. It used to fail with an
    # internal error.
    days = pd.date_range("2024-01-01", "2024-12-31", freq="D")
    rows = "".join(
        f"{d:%Y-%m-%d}T21:15:00{'+02:00' if 4 <= d.month <= 10 else '+01:00'},{5 + d.day % 3}\n" for d in days
    )
    response = upload(client, f"Order Date,Units\n{rows}".encode(), "shop.csv")
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["date_min"], body["date_max"]) == ("2024-01-01", "2024-12-31")
    assert (body["row_count"], body["rejected_rows"]) == (len(days), 0)


def test_upload_of_excel_unicode_text(client):
    # Excel's "Save as Unicode Text" writes a .txt file in UTF-16 with a byte order mark, tabs and Windows line ends.
    table = monthly_csv(24).decode().replace(",", "\t").replace("\n", "\r\n")
    response = upload(client, "\ufeff".encode("utf-16-le") + table.encode("utf-16-le"), "sales.txt")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["row_count"] == 24 and body["rejected_rows"] == 0
    assert body["preprocessing"]["encoding"] == "utf-16-le"
    assert body["preprocessing"]["delimiter"] == "\t"


def test_upload_of_an_excel_workbook(client):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Sales"
    book.active.append(["Month", "Units"])
    for i, month in enumerate(pd.date_range("2022-01-01", periods=24, freq="MS")):
        book.active.append([month.to_pydatetime(), 1000 + 10 * i])
    book.create_sheet("Notes")
    buffer = io.BytesIO()
    book.save(buffer)

    response = upload(client, buffer.getvalue(), "Sales 2024.xlsx")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "Sales 2024" and body["original_filename"] == "Sales 2024.xlsx"
    assert body["row_count"] == 24 and body["month_count"] == 24 and body["rejected_rows"] == 0
    assert body["preprocessing"]["sheet"] == "Sales"
    assert body["preprocessing"]["delimiter"] is None and body["preprocessing"]["encoding"] is None
    assert "'Notes' was not" in body["warnings"][0]
    model = client.post("/api/v1/models/train", json={"dataset_id": body["id"], "engine": "seasonal_trend"})
    assert model.status_code == 201, model.text


@pytest.mark.parametrize(
    "data,filename,form,status,fragment",
    [
        (b"a,b\n1,2\n", "bad.csv", {}, 422, "Could not find"),
        (b"Date,Units\n2024-01-01,3 pcs\n2024-02-01,4 pcs\n", "pcs.csv", {}, 422, "such as '3 pcs' and '4 pcs'"),
        (b"Date,Item,Unit Price\n2024-01-01,Mug,4.99\n", "price.csv", {}, 422, "'Unit Price' was not taken"),
        (b"Date,Units\n2024-01-01,1\n", "data.pdf", {}, 422, "Only .csv, .tsv, .txt or .xlsx"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "data.xls", {}, 422, "save it as an Excel Workbook (.xlsx)"),
        (b"Date,Units\n2024-01-01,1\n", "d.csv", {"column_mapping": "{oops"}, 422, "JSON object"),
        (b"Date,Units\n2024-01-01,1\n", "d.csv", {"column_mapping": "[1]"}, 422, "map field names"),
        (b"", "empty.csv", {}, 422, "empty"),
    ],
)
def test_upload_validation_errors(client, data, filename, form, status, fragment):
    response = upload(client, data, filename, **form)
    assert response.status_code == status
    assert fragment in response.json()["detail"]


def test_infinite_and_impossible_numbers_do_not_reach_the_database(client):
    rows = "".join(f"{d:%Y-%m-%d},10,20\n" for d in pd.date_range("2024-01-01", "2024-12-31"))
    bad = "2024-03-05,inf,20\n2024-03-06,-Infinity,20\n2024-03-07,1e400,20\n2024-03-08,1e39,20\n2024-03-09,10,1e39\n"
    response = upload(client, f"Date,Units,Revenue\n{rows}{bad}".encode())
    assert response.status_code == 201, response.text
    uploaded = response.json()
    assert uploaded["total_units"] == 3670.0 and uploaded["rejected_rows"] == 4
    assert (
        "4 row(s) skipped because units were missing, not numeric or impossibly large: 'inf' (line 368), "
        "'-Infinity' (line 369), '1e400' (line 370), '1e39' (line 371)." in uploaded["warnings"]
    )
    march = client.get(f"/api/v1/datasets/{uploaded['id']}/monthly").json()["points"][2]
    assert march["units"] == 320.0
    model = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"], "engine": "seasonal_trend"})
    assert model.status_code == 201 and model.json()["metrics"]["mape"] is not None


def test_upload_size_limit(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'x.db'}", data_dir=tmp_path, max_upload_mb=0)
    with TestClient(create_app(settings, preprocessor=LlmPreprocessor(None, enabled=False)), base_url=LOCAL) as small:
        response = upload(small, b"Date,Units\n2024-01-01,1\n")
        assert response.status_code == 413


# ------------------------------------------------------------- requests from other websites

SMALL_CSV = b"Date,Units\n2024-01-01,5\n2024-02-01,6\n"


@pytest.mark.parametrize(
    "headers",
    [
        {},  # the desktop app sends no Origin
        {"host": "localhost:8000"},
        {"host": "[::1]:8000"},
        {"origin": "http://127.0.0.1:8000"},  # "Try it out" on the service's own /docs page
        {"host": "localhost:8000", "origin": "http://localhost:8000"},
    ],
)
def test_local_requests_are_accepted(client, headers):
    response = client.post("/api/v1/datasets", files={"file": ("a.csv", SMALL_CSV, "text/csv")}, headers=headers)
    assert response.status_code == 201, response.text


def test_docs_page_still_works(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


@pytest.mark.parametrize(
    "headers,fragment",
    [
        ({"origin": "https://evil.example"}, "web pages at https://evil.example"),
        ({"origin": "null"}, "web pages at null"),
        ({"origin": "http://127.0.0.1.evil.example"}, "web pages at"),
        ({"host": "evil.example:8000"}, "'evil.example:8000' is not an address of this service"),  # DNS rebinding
        ({"host": "127.0.0.1@evil.example"}, "not an address of this service"),
        ({"host": ""}, "no Host header"),
    ],
)
def test_requests_from_other_websites_are_refused(client, headers, fragment):
    response = client.post("/api/v1/datasets", files={"file": ("a.csv", SMALL_CSV, "text/csv")}, headers=headers)
    assert response.status_code == 403
    assert fragment in response.json()["detail"]
    assert "RSF_ALLOWED_HOSTS" in response.json()["detail"] or "no Host header" in response.json()["detail"]
    assert client.get("/api/v1/datasets").json() == []
    assert client.get("/health", headers=headers).status_code == 403


def test_request_without_a_host_header_is_refused(client):
    app = client.app
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.0",
        "method": "GET",
        "scheme": "http",
        "path": "/health",
        "raw_path": b"/health",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 403


def test_extra_hosts_can_be_allowed(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'x.db'}",
        data_dir=tmp_path,
        allowed_hosts="Forecast-Server, 10.0.0.5",
        llm_enabled=False,
    )
    with TestClient(create_app(settings), base_url="http://forecast-server:8000") as remote:
        assert remote.get("/health").status_code == 200
        assert remote.get("/health", headers={"origin": "http://forecast-server:8000"}).status_code == 200
        assert remote.get("/health", headers={"host": "10.0.0.5:8000"}).status_code == 200
        assert remote.get("/health", headers={"host": "other-server:8000"}).status_code == 403


def test_health_names_gpt2_that_cannot_be_imported(tmp_path, monkeypatch):
    # As without the GPT-2 packages, or when a PyTorch DLL fails to load: GPT stays on and the reason is reported.
    monkeypatch.setitem(sys.modules, "torch", None)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'x.db'}", data_dir=tmp_path / "data", llm_enabled=True)
    with TestClient(create_app(settings), base_url=LOCAL) as client:
        llm = client.get("/health").json()["llm"]
    assert (llm["enabled"], llm["engine"], llm["provider"], llm["loaded"]) == (True, "lexicon", "gpt2", False)
    assert "GPT-2 packages could not be imported" in llm["error"]


def test_the_address_the_service_listens_on_is_allowed(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'x.db'}", data_dir=tmp_path, host="192.168.1.20")
    with TestClient(create_app(settings, preprocessor=LlmPreprocessor(None, enabled=False))) as lan:
        assert lan.get("/health", headers={"host": "192.168.1.20:8000"}).status_code == 200
        assert lan.get("/health").status_code == 403  # "testserver"


def test_dataset_queries(client, dataset):
    listing = client.get("/api/v1/datasets").json()
    assert [d["id"] for d in listing] == [dataset["id"]]
    assert listing[0]["month_count"] == 36
    detail = client.get(f"/api/v1/datasets/{dataset['id']}").json()
    assert detail["categories"] == dataset["categories"]
    monthly = client.get(f"/api/v1/datasets/{dataset['id']}/monthly").json()
    assert len(monthly["points"]) == 36
    assert monthly["points"][0]["month"] == "2022-01-01"
    assert sum(p["units"] for p in monthly["points"]) == pytest.approx(dataset["total_units"])
    assert any(p["promo_intensity"] > 0 for p in monthly["points"])
    cat = client.get(f"/api/v1/datasets/{dataset['id']}/monthly", params={"scope": "Electronics"}).json()
    assert cat["scope"] == "Electronics" and len(cat["points"]) == 36
    assert client.get("/api/v1/datasets/9999").status_code == 404
    assert client.get(f"/api/v1/datasets/{dataset['id']}/monthly", params={"scope": "Nope"}).status_code == 404


def test_train_model(client, model, dataset):
    assert model["engine"] == "prophet"
    assert model["status"] == "trained"
    assert model["use_llm_features"] == bool(model["metrics"]["regressors"])
    assert model["training_months"] == 36
    assert model["training_start"] == "2022-01-01" and model["training_end"] == "2024-12-01"
    metrics = model["metrics"]
    assert 0 < metrics["mape"] < 25
    assert "baseline" in metrics and "llm_improvement_pct" in metrics
    assert metrics["mape"] <= metrics["baseline"]["mape"]
    # Prophet with each seasonality mode, and the seasonal-trend engine, each with and without store-note events
    assert sorted((c["engine"], c["seasonality_mode"]) for c in metrics["candidates"]) == [
        ("prophet", "additive"),
        ("prophet", "additive"),
        ("prophet", "multiplicative"),
        ("prophet", "multiplicative"),
        ("seasonal_trend", "additive"),
        ("seasonal_trend", "additive"),
    ]
    assert model["dataset_name"] == dataset["name"]
    assert client.get(f"/api/v1/models/{model['id']}").json()["id"] == model["id"]
    assert [m["id"] for m in client.get("/api/v1/models", params={"dataset_id": dataset["id"]}).json()] == [model["id"]]


def test_train_options_and_errors(client, dataset):
    response = client.post(
        "/api/v1/models/train",
        json={
            "dataset_id": dataset["id"],
            "scope": "Toys & Games",
            "use_llm_features": False,
            "seasonality_mode": "multiplicative",
            "holdout_months": 3,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["scope"] == "Toys & Games" and body["use_llm_features"] is False
    assert body["metrics"]["holdout_months"] == 3
    assert client.post("/api/v1/models/train", json={"dataset_id": 999}).status_code == 404
    assert client.post("/api/v1/models/train", json={"dataset_id": dataset["id"], "scope": "Nope"}).status_code == 404
    assert (
        client.post("/api/v1/models/train", json={"dataset_id": dataset["id"], "seasonality_mode": "x"}).status_code
        == 422
    )

    short = upload(client, monthly_csv(4), "short.csv").json()
    response = client.post("/api/v1/models/train", json={"dataset_id": short["id"]})
    assert response.status_code == 422
    assert "At least 6 months" in response.json()["detail"]


def sales_csv(dates, category: str | None = None) -> str:
    """Rows with steadily growing sales, higher in summer."""
    return "".join(
        f"{d:%Y-%m-%d},{100 + i // 10 + (20 if d.month in (6, 7, 8) else 0)},{category or 'Garden'}\n"
        for i, d in enumerate(dates)
    )


HEADER = "Date,Units,Category\n"


@pytest.mark.parametrize(
    "freq,end,left_out",
    [
        ("D", "2025-01-02", "January 2025 is left out of training because its sales stop on 2 January"),
        ("W-MON", "2025-01-13", "January 2025 is left out of training because its sales stop on 13 January"),
        ("D", "2024-12-31", None),
        ("W-MON", "2024-12-30", None),
        ("MS", "2024-12-01", None),
    ],
)
def test_unfinished_last_month_is_left_out_of_training(client, freq, end, left_out):
    complete = sales_csv(pd.date_range("2022-01-01", "2024-12-31", freq=freq))
    data = sales_csv(pd.date_range("2022-01-01", end, freq=freq))
    expected = client.post(
        "/api/v1/models/train",
        json={"dataset_id": upload(client, (HEADER + complete).encode()).json()["id"], "engine": "seasonal_trend"},
    ).json()

    uploaded = upload(client, (HEADER + data).encode()).json()
    model = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"], "engine": "seasonal_trend"}).json()

    assert model["training_end"] == "2024-12-01" and model["training_months"] == 36
    assert model["metrics"] == expected["metrics"]
    for warnings in (uploaded["warnings"], model["warnings"]):
        about_it = [w for w in warnings if "left out of training" in w]
        assert len(about_it) == (1 if left_out else 0)
        assert all(left_out in w for w in about_it)
    # the sales themselves are still stored and shown
    assert uploaded["date_max"] == pd.date_range("2022-01-01", end, freq=freq)[-1].strftime("%Y-%m-%d")


def test_a_row_without_sales_marks_the_last_month_as_finished(client):
    rows = sales_csv(pd.date_range("2023-01-01", "2025-01-10"))
    uploaded = upload(client, f"{HEADER}{rows}2025-01-31,0,Garden\n".encode()).json()
    model = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"]}).json()
    assert uploaded["warnings"] == [] and model["training_end"] == "2025-01-01"


def test_unfinished_month_is_judged_for_the_whole_file_not_per_category(client):
    rows = sales_csv(pd.date_range("2023-01-01", "2024-12-31"), "Garden")
    rows += sales_csv(pd.date_range("2023-01-01", "2024-12-09"), "Toys")  # sold out early in a month that is whole
    uploaded = upload(client, (HEADER + rows).encode()).json()
    model = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"], "scope": "Toys"}).json()
    assert model["training_end"] == "2024-12-01"
    assert not any("left out of training" in w for w in uploaded["warnings"] + model["warnings"])

    rows += sales_csv(pd.date_range("2025-01-01", "2025-01-05"), "Garden")
    uploaded = upload(client, (HEADER + rows).encode()).json()
    toys, garden = (
        client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"], "scope": scope}).json()
        for scope in ("Toys", "Garden")
    )
    assert toys["training_end"] == garden["training_end"] == "2024-12-01"
    assert not any("left out of training" in w for w in toys["warnings"])  # nothing of Toys was left out
    assert any("January 2025 is left out of training" in w for w in garden["warnings"])


def test_too_little_history_mentions_the_month_left_out(client):
    uploaded = upload(client, (HEADER + sales_csv(pd.date_range("2024-01-01", "2024-06-04"))).encode()).json()
    assert uploaded["month_count"] == 6
    response = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"]})
    assert response.status_code == 422
    assert "At least 6 months" in response.json()["detail"]
    assert "June 2024 is left out of training" in response.json()["detail"]


def train_on(client, rows: list[str], **request) -> tuple[dict, dict]:
    uploaded = upload(client, (HEADER + "".join(rows)).encode()).json()
    model = client.post(
        "/api/v1/models/train", json={"dataset_id": uploaded["id"], "engine": "seasonal_trend", **request}
    ).json()
    return uploaded, model


@pytest.mark.parametrize(
    "freq,start,left_out",
    [
        ("D", "2022-01-28", "January 2022 is left out of training because its sales start on 28 January"),
        ("W-MON", "2022-01-24", "January 2022 is left out of training because its sales start on 24 January"),
        ("D", "2022-01-01", None),
        ("W-MON", "2022-01-03", None),
        ("MS", "2022-01-01", None),
        ("ME", "2022-01-31", None),
    ],
)
def test_unfinished_first_month_is_left_out_of_training(client, freq, start, left_out):
    rows = sales_csv(pd.date_range(start, "2024-12-31", freq=freq)).splitlines(keepends=True)
    _, expected = train_on(client, [row for row in rows if row >= "2022-02"] if left_out else rows)

    uploaded, model = train_on(client, rows)

    assert model["training_start"] == ("2022-02-01" if left_out else "2022-01-01")
    assert model["training_end"] == "2024-12-01" and model["training_months"] == (35 if left_out else 36)
    assert model["metrics"] == expected["metrics"]
    for warnings in (uploaded["warnings"], model["warnings"]):
        about_it = [w for w in warnings if "left out of training" in w]
        assert len(about_it) == (1 if left_out else 0)
        assert all(left_out in w for w in about_it)
    # the sales themselves are still stored and shown
    assert uploaded["date_min"] == start


def test_a_row_without_sales_marks_the_first_month_as_whole(client):
    rows = sales_csv(pd.date_range("2023-01-10", "2024-12-31"))
    uploaded, model = train_on(client, ["2023-01-01,0,Garden\n", rows])
    assert uploaded["warnings"] == [] and model["training_start"] == "2023-01-01"


def test_both_unfinished_months_are_left_out(client):
    uploaded, model = train_on(client, [sales_csv(pd.date_range("2022-01-28", "2025-01-02"))])
    assert model["training_start"] == "2022-02-01" and model["training_end"] == "2024-12-01"
    assert model["training_months"] == 35
    for warnings in (uploaded["warnings"], model["warnings"]):
        assert [w.split(" because")[0] for w in warnings] == [
            "January 2022 is left out of training",
            "January 2025 is left out of training",
        ]


def forecast_from(client, model: dict, month: str, horizon: int = 3) -> dict:
    year, number = map(int, month.split("-"))
    response = client.post(
        "/api/v1/forecasts",
        json={"model_id": model["id"], "start_year": year, "start_month": number, "horizon_months": horizon},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_months_left_out_of_training_are_not_shown_as_history_or_actuals(client):
    # Sales from 28 January 2022 to 10 January 2025: both the first and the last month are unfinished.
    uploaded, model = train_on(client, [sales_csv(pd.date_range("2022-01-28", "2025-01-10"))])
    assert model["training_start"] == "2022-02-01" and model["training_end"] == "2024-12-01"
    assert uploaded["next_forecast_month"] == "2025-01-01"  # January still needs a forecast
    assert client.get(f"/api/v1/datasets/{uploaded['id']}").json()["next_forecast_month"] == "2025-01-01"

    from_january = forecast_from(client, model, "2025-01")
    assert from_january["points"][0]["actual"] is None  # ten days of sales are not January's actual
    assert from_january["history"][-1]["month"] == "2024-12-01"

    back_dated = forecast_from(client, model, "2024-11")
    assert [p["actual"] is not None for p in back_dated["points"]] == [True, True, False]
    assert client.get(f"/api/v1/forecasts/{back_dated['id']}").json()["points"] == back_dated["points"]

    from_february = forecast_from(client, model, "2025-02")
    assert from_february["history"][-1]["month"] == "2024-12-01"  # nor are they history

    near_the_start = forecast_from(client, model, "2022-05")
    assert [h["month"] for h in near_the_start["history"]] == ["2022-02-01", "2022-03-01", "2022-04-01"]

    export = client.get(f"/api/v1/forecasts/{back_dated['id']}/export.csv").text.splitlines()
    assert [line.split(",")[0] for line in export[1:]] == ["2024-11", "2024-12", "2025-01"]
    assert [line.split(",")[-1] != "" for line in export[1:]] == [True, True, False]


def test_forecasts_saved_with_an_unfinished_month_as_actual_no_longer_show_it(client):
    from datetime import date

    from sqlalchemy import update

    from app.models import ForecastPoint

    _, model = train_on(client, [sales_csv(pd.date_range("2022-01-01", "2025-01-10"))])
    saved = forecast_from(client, model, "2024-12")
    with client.app.state.ctx.db.session() as session:  # as an earlier version stored it
        session.execute(
            update(ForecastPoint)
            .where(ForecastPoint.forecast_id == saved["id"], ForecastPoint.month == date(2025, 1, 1))
            .values(actual=3073.0)
        )

    points = client.get(f"/api/v1/forecasts/{saved['id']}").json()["points"]
    assert points[0]["actual"] is not None and points[1]["actual"] is None
    export = client.get(f"/api/v1/forecasts/{saved['id']}/export.csv").text.splitlines()
    assert export[2].startswith("2025-01,") and export[2].endswith(",")


def test_next_forecast_month_follows_a_finished_last_month(client):
    uploaded, _ = train_on(client, [sales_csv(pd.date_range("2023-01-01", "2024-12-31"))])
    assert uploaded["next_forecast_month"] == "2025-01-01"
    uploaded, _ = train_on(client, [sales_csv(pd.date_range("2023-01-01", "2024-12-01", freq="MS"))])
    assert uploaded["next_forecast_month"] == "2025-01-01"


def test_unfinished_first_month_is_judged_for_the_whole_file_not_per_category(client):
    garden = sales_csv(pd.date_range("2023-01-01", "2024-12-31"), "Garden")
    toys = sales_csv(pd.date_range("2023-01-20", "2024-12-31"), "Toys")  # a new line, launched in a whole month
    uploaded, model = train_on(client, [garden, toys], scope="Toys")
    assert model["training_start"] == "2023-01-01"
    assert not any("left out of training" in w for w in uploaded["warnings"] + model["warnings"])

    earlier = sales_csv(pd.date_range("2022-12-27", "2022-12-31"), "Garden")
    uploaded, toys_model = train_on(client, [earlier, garden, toys], scope="Toys")
    _, garden_model = train_on(client, [earlier, garden, toys], scope="Garden")
    assert toys_model["training_start"] == garden_model["training_start"] == "2023-01-01"
    assert not any("left out of training" in w for w in toys_model["warnings"])  # nothing of Toys was left out
    assert any("December 2022 is left out of training" in w for w in garden_model["warnings"])


STEADY = sales_csv(pd.date_range("2022-01-01", "2024-12-31"), "Steady")
STOPPED = sales_csv(
    pd.date_range("2022-01-01", "2023-06-30"), "Stopped"
)  # 3,000 to 5,000 units a month until June 2023


@pytest.mark.parametrize("engine", ["seasonal_trend", "prophet"])
def test_a_category_that_stopped_selling_is_trained_on_the_months_it_sold_nothing(client, engine):
    uploaded, model = train_on(client, [STEADY, STOPPED], scope="Stopped", engine=engine)
    assert model["training_start"] == "2022-01-01" and model["training_end"] == "2024-12-01"
    assert model["training_months"] == 36
    assert [w for w in model["warnings"] if "last sold" in w] == [
        "Category 'Stopped' last sold in June 2023, so the 18 months after it, up to December 2024, are trained as "
        "months with no sales. If it still sells, check that the file holds its sales for those months."
    ]
    assert not any("last sold" in w for w in uploaded["warnings"])

    forecast = forecast_from(client, model, "2025-01")
    assert all(p["predicted"] < 300 for p in forecast["points"])  # not the 5,000 a month it sold in its last months
    # The chart's history holds the months without sales, instead of jumping from June 2023 to the forecast.
    assert [h["month"] for h in forecast["history"]] == [f"2024-{m:02d}-01" for m in range(1, 13)]
    assert all(h["units"] == 0 for h in forecast["history"])

    back_dated = forecast_from(client, model, "2024-11")
    assert [p["actual"] for p in back_dated["points"]] == [0, 0, None]
    assert client.get(f"/api/v1/forecasts/{back_dated['id']}").json()["points"] == back_dated["points"]
    export = client.get(f"/api/v1/forecasts/{back_dated['id']}/export.csv").text.splitlines()
    assert [line.split(",")[-1] for line in export[1:]] == ["0", "0", ""]


def test_a_category_that_sells_to_the_end_or_started_late_is_trained_on_its_own_months(client):
    late = sales_csv(pd.date_range("2023-07-01", "2024-12-31"), "Late")
    _, steady = train_on(client, [STEADY, STOPPED, late], scope="Steady")
    _, expected = train_on(client, [STEADY], scope="Steady")
    assert steady["training_start"] == "2022-01-01" and steady["training_end"] == "2024-12-01"
    assert steady["metrics"] == expected["metrics"]

    _, started_late = train_on(client, [STEADY, STOPPED, late], scope="Late")
    assert started_late["training_start"] == "2023-07-01" and started_late["training_end"] == "2024-12-01"
    assert started_late["training_months"] == 18
    for model in (steady, started_late):
        assert not any("last sold" in w for w in model["warnings"])


def test_a_category_that_stopped_a_month_before_the_end_is_named_with_that_month(client):
    stopped = sales_csv(pd.date_range("2022-01-01", "2024-11-30"), "Stopped")
    _, model = train_on(client, [STEADY, stopped], scope="Stopped")
    assert model["training_end"] == "2024-12-01"
    assert [w for w in model["warnings"] if "last sold" in w] == [
        "Category 'Stopped' last sold in November 2024, so December 2024, the month after it, is trained as a month "
        "with no sales. If it still sells, check that the file holds its sales for that month."
    ]


def test_a_stopped_category_is_not_trained_on_an_unfinished_last_month(client):
    unfinished = sales_csv(pd.date_range("2025-01-01", "2025-01-05"), "Steady")
    uploaded, model = train_on(client, [STEADY, STOPPED, unfinished], scope="Stopped")
    assert any("January 2025 is left out of training" in w for w in uploaded["warnings"])
    assert model["training_end"] == "2024-12-01" and model["training_months"] == 36
    assert any("the 18 months after it, up to December 2024" in w for w in model["warnings"])
    assert not any("January 2025" in w for w in model["warnings"])  # nothing of the category was left out


def test_too_little_history_mentions_the_first_month_left_out(client):
    uploaded, _ = train_on(client, [sales_csv(pd.date_range("2024-01-25", "2024-06-30"))])
    assert uploaded["month_count"] == 6
    response = client.post("/api/v1/models/train", json={"dataset_id": uploaded["id"]})
    assert response.status_code == 422
    assert "At least 6 months" in response.json()["detail"]
    assert "January 2024 is left out of training" in response.json()["detail"]


@pytest.mark.parametrize("horizon", [3, 6, 12])
def test_generate_forecast(client, dataset, model, horizon):
    response = client.post(
        "/api/v1/forecasts",
        json={"dataset_id": dataset["id"], "start_year": 2025, "start_month": 1, "horizon_months": horizon},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["horizon_months"] == horizon
    assert body["model_id"] == model["id"]
    assert len(body["points"]) == horizon
    assert body["points"][0]["month"] == "2025-01-01"
    assert body["end_month"] == body["points"][-1]["month"]
    assert all(p["lower"] <= p["predicted"] <= p["upper"] for p in body["points"])
    assert all(p["actual"] is None for p in body["points"])
    assert body["total_predicted"] == pytest.approx(sum(p["predicted"] for p in body["points"]))
    assert len(body["history"]) == 12 and body["history"][-1]["month"] == "2024-12-01"
    assert body["used_llm_features"] == model["use_llm_features"]
    assert body["accuracy"] == model["metrics"]["accuracy"]


def test_forecast_overlapping_history_includes_actuals(client, dataset, model):
    body = client.post(
        "/api/v1/forecasts", json={"model_id": model["id"], "start_year": 2024, "start_month": 10, "horizon_months": 6}
    ).json()
    actuals = [p["actual"] for p in body["points"]]
    assert all(a is not None for a in actuals[:3]) and all(a is None for a in actuals[3:])


def test_forecast_errors(client, dataset, model):
    def post(**payload):
        return client.post(
            "/api/v1/forecasts", json={"start_year": 2025, "start_month": 1, "horizon_months": 3, **payload}
        )

    assert post(dataset_id=dataset["id"], horizon_months=4).status_code == 422
    assert post(dataset_id=dataset["id"], start_month=13).status_code == 422
    assert post().status_code == 422
    assert post(dataset_id=dataset["id"], start_year=2019).status_code == 422
    assert post(dataset_id=dataset["id"], start_year=2040).status_code == 422
    assert post(model_id=999).status_code == 404
    assert post(dataset_id=999).status_code == 404
    assert post(dataset_id=dataset["id"], scope="Apparel").status_code == 404  # no model for that scope
    other = upload(client, monthly_csv(24), "other.csv").json()
    assert post(dataset_id=other["id"]).status_code == 404
    assert post(dataset_id=other["id"], model_id=model["id"]).status_code == 422


def test_forecast_history_export_and_delete(client, dataset, model):
    ids = []
    for month in (1, 4):
        ids.append(
            client.post(
                "/api/v1/forecasts",
                json={"dataset_id": dataset["id"], "start_year": 2025, "start_month": month, "horizon_months": 3},
            ).json()["id"]
        )
    listing = client.get("/api/v1/forecasts").json()
    assert listing["total"] == 2
    assert [f["id"] for f in listing["items"]] == list(reversed(ids))
    assert listing["items"][0]["dataset_name"] == dataset["name"]
    assert client.get("/api/v1/forecasts", params={"limit": 1}).json()["items"][0]["id"] == ids[1]
    assert client.get("/api/v1/forecasts", params={"dataset_id": 999}).json()["total"] == 0

    detail = client.get(f"/api/v1/forecasts/{ids[0]}").json()
    assert len(detail["points"]) == 3
    csv_response = client.get(f"/api/v1/forecasts/{ids[0]}/export.csv")
    assert csv_response.status_code == 200
    lines = csv_response.text.strip().splitlines()
    assert lines[0].startswith("Month,Predicted Sales (Units)")
    assert lines[1].startswith("2025-01,") and len(lines) == 4

    assert client.delete(f"/api/v1/forecasts/{ids[0]}").status_code == 204
    assert client.get(f"/api/v1/forecasts/{ids[0]}").status_code == 404
    assert client.delete(f"/api/v1/forecasts/{ids[0]}").status_code == 404
    assert client.get("/api/v1/forecasts").json()["total"] == 1


def test_forecast_names_the_interval_its_model_was_trained_with(client):
    from app.models import TrainedModel

    rows = [sales_csv(pd.date_range("2022-01-01", "2024-12-31"))]
    _, at_80 = train_on(client, rows)
    assert client.put("/api/v1/settings", json={"interval_width": 0.95}).status_code == 200
    _, at_95 = train_on(client, rows)
    assert at_80["params"]["interval_width"] == 0.8 and at_95["params"]["interval_width"] == 0.95

    narrow = forecast_from(client, at_80, "2025-01")
    wide = forecast_from(client, at_95, "2025-01")
    assert narrow["interval_width"] == 0.8
    assert wide["interval_width"] == 0.95
    assert client.get(f"/api/v1/forecasts/{wide['id']}").json()["interval_width"] == 0.95
    assert sum(p["upper"] - p["lower"] for p in wide["points"]) > sum(p["upper"] - p["lower"] for p in narrow["points"])

    # Models saved without the width were trained and forecast with the 80% default.
    with client.app.state.ctx.db.session() as session:
        model = session.get(TrainedModel, at_95["id"])
        model.params = {key: value for key, value in model.params.items() if key != "interval_width"}
    assert client.get(f"/api/v1/forecasts/{wide['id']}").json()["interval_width"] == 0.8


def test_a_forecast_interval_covers_the_errors_its_model_made_in_back_tests(client):
    from app.models import TrainedModel
    from app.services import forecasting

    days = pd.date_range("2022-01-01", "2024-12-31")
    _, model = train_on(
        client, [f"{day:%Y-%m-%d},{100 + i // 10 + (i * 37) % 23},Garden\n" for i, day in enumerate(days)]
    )
    calibration = model["params"]["interval_calibration"]
    assert calibration["errors"] >= 3 and calibration["error_rms"] > 0
    with client.app.state.ctx.db.session() as session:
        stored = session.get(TrainedModel, model["id"])
        payload, profile = stored.model_payload, stored.regressor_profile
    own = [
        (float(round(row.yhat_lower)), float(round(row.yhat_upper)))
        for row in forecasting.predict(payload, profile, "2025-01-01", 3).itertuples()
    ]

    covered = forecast_from(client, model, "2025-01")
    assert all(
        p["lower"] <= lower and p["upper"] >= upper for p, (lower, upper) in zip(covered["points"], own, strict=True)
    )
    assert sum(p["upper"] - p["lower"] for p in covered["points"]) > sum(upper - lower for lower, upper in own)

    # Models trained by earlier versions have no back-test errors stored and keep the engine's own interval.
    with client.app.state.ctx.db.session() as session:
        stored = session.get(TrainedModel, model["id"])
        stored.params = {key: value for key, value in stored.params.items() if key != "interval_calibration"}
    assert [(p["lower"], p["upper"]) for p in forecast_from(client, model, "2025-01")["points"]] == own


def test_delete_model_and_dataset_cascade(client, dataset, model):
    client.post("/api/v1/forecasts", json={"dataset_id": dataset["id"], "start_year": 2025, "start_month": 1})
    assert client.delete(f"/api/v1/models/{model['id']}").status_code == 204
    assert client.get("/api/v1/forecasts").json()["total"] == 0
    assert client.get(f"/api/v1/models/{model['id']}").status_code == 404
    client.post("/api/v1/models/train", json={"dataset_id": dataset["id"]})
    assert client.delete(f"/api/v1/datasets/{dataset['id']}").status_code == 204
    assert client.get("/api/v1/datasets").json() == []
    assert client.get("/api/v1/models").json() == []
    assert client.delete(f"/api/v1/datasets/{dataset['id']}").status_code == 404


def test_settings_round_trip(client):
    defaults = client.get("/api/v1/settings").json()
    assert defaults == {
        "llm_enabled": True,
        "default_horizon_months": 3,
        "interval_width": 0.8,
        "history_months_in_chart": 12,
    }
    updated = client.put("/api/v1/settings", json={"default_horizon_months": 12, "interval_width": 0.9}).json()
    assert updated["default_horizon_months"] == 12 and updated["interval_width"] == 0.9
    assert client.get("/api/v1/settings").json() == updated
    assert client.put("/api/v1/settings", json={"default_horizon_months": 5}).status_code == 422
    assert client.put("/api/v1/settings", json={"interval_width": 2}).status_code == 422


def test_llm_toggle_switches_preprocessing_engine(client, sample_csv):
    client.put("/api/v1/settings", json={"llm_enabled": False})
    body = upload(client, sample_csv).json()
    assert body["preprocessing"]["engine"] == "lexicon"
    model = client.post("/api/v1/models/train", json={"dataset_id": body["id"]}).json()
    assert model["use_llm_features"] is False
    notes = client.post("/api/v1/preprocessing/classify-notes", json={"notes": ["BOGO weekend"]}).json()
    assert notes["engine"] == "lexicon"


def test_dashboard_summary(client, dataset, model):
    client.post("/api/v1/forecasts", json={"dataset_id": dataset["id"], "start_year": 2025, "start_month": 1})
    summary = client.get("/api/v1/dashboard/summary").json()
    assert (summary["dataset_count"], summary["model_count"], summary["forecast_count"]) == (1, 1, 1)
    assert summary["latest_dataset"]["id"] == dataset["id"]
    assert summary["latest_model"]["id"] == model["id"]
    assert summary["latest_forecast"]["start_month"] == "2025-01-01"


def test_classify_notes_endpoint(client):
    response = client.post(
        "/api/v1/preprocessing/classify-notes", json={"notes": ["Flash sale 25% off", "Store closed - flood", " "]}
    )
    body = response.json()
    assert body["engine"] == "gpt2"
    assert [r["label"] for r in body["results"]] == ["promotion", "disruption", "other"]
    assert client.post("/api/v1/preprocessing/classify-notes", json={"notes": []}).status_code == 422


def test_database_unavailable_returns_503(tmp_path):
    settings = Settings(
        database_url="mysql+pymysql://nobody:wrong@127.0.0.1:1/none?connect_timeout=1",
        data_dir=tmp_path,
        llm_enabled=False,
    )
    with TestClient(create_app(settings), base_url=LOCAL) as offline:
        health = offline.get("/health").json()
        assert health["status"] == "degraded"
        assert health["database"]["connected"] is False
        assert health["database"]["engine"] == "MySQL"
        assert health["database"]["error"]
        response = offline.get("/api/v1/datasets")
        assert response.status_code == 503
        assert "MySQL database is not reachable" in response.json()["detail"]


# What the database driver says when it cannot connect, as the server has stopped.
CANNOT_CONNECT = {
    "sqlite": ("unable to open database file",),
    "mysql": (2003, "Can't connect to MySQL server on '127.0.0.1' ([Errno 111] Connection refused)"),
}


def test_database_lost_between_requests_returns_503_and_recovers(client, dataset):
    db = client.app.state.ctx.db
    db.RETRY_SECONDS = 0.0  # retry at once, as five seconds after the last attempt
    assert client.get("/health").json()["database"]["connected"] is True

    def refuse(*_args):
        raise db.engine.dialect.loaded_dbapi.OperationalError(*CANNOT_CONNECT[client.backend])

    event.listen(db.engine, "do_connect", refuse)  # the server stops: no new connection succeeds
    db.engine.dispose()  # and the open ones are gone
    try:
        # The first request after the outage already says what is wrong, before any health check.
        response = client.get("/api/v1/datasets")
        assert response.status_code == 503, response.text
        detail = response.json()["detail"]
        assert detail.startswith(f"The {db.display_name} database is not reachable: ")
        assert CANNOT_CONNECT[client.backend][-1] in detail
        health = client.get("/health").json()  # and the health check agrees
        assert health["status"] == "degraded" and health["database"]["connected"] is False
        assert CANNOT_CONNECT[client.backend][-1] in health["database"]["error"]
        assert client.post("/api/v1/models/train", json={"dataset_id": dataset["id"]}).status_code == 503
    finally:
        event.remove(db.engine, "do_connect", refuse)  # the server is back

    assert client.get("/health").json()["database"]["connected"] is True
    response = client.get("/api/v1/datasets")
    assert response.status_code == 200
    assert [d["id"] for d in response.json()] == [dataset["id"]]


def test_query_errors_are_not_taken_for_a_lost_database(client, dataset, monkeypatch):
    db = client.app.state.ctx.db

    def bad_query(*_args, **_kwargs):
        with db.session() as session:
            session.execute(text("SELECT missing_column FROM datasets"))

    monkeypatch.setattr(dataset_service, "list_datasets", bad_query)
    response = TestClient(client.app, base_url=LOCAL, raise_server_exceptions=False).get("/api/v1/datasets")
    assert response.status_code == 500
    assert response.json()["detail"].startswith("Internal server error: ")
    assert client.get("/health").json()["database"]["connected"] is True
