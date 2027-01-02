"""Shared pytest fixtures.

Environment variables that enable optional integration suites:

``RSF_TEST_MYSQL_URL``   run the API tests a second time against MySQL
                         (e.g. ``mysql+pymysql://rsf:rsf_password@127.0.0.1/retail_forecast_test``)
``RSF_TEST_GPT2_MODEL``  run tests with real GPT-2 weights (model id or local folder)
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import sqlalchemy as sa

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "scripts"))

from generate_sample_data import generate  # noqa: E402

from app.services.llm_preprocessor import LlmPreprocessor  # noqa: E402

MYSQL_URL = os.environ.get("RSF_TEST_MYSQL_URL")
GPT2_MODEL = os.environ.get("RSF_TEST_GPT2_MODEL")


def reset_mysql(url: str) -> None:
    """Drop every table of the MySQL test database, including the record of schema versions."""
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
        for table in sa.inspect(conn).get_table_names():
            conn.execute(sa.text(f"DROP TABLE `{table}`"))
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
    engine.dispose()


class HashingEncoder:
    """Deterministic, dependency-free stand-in for GPT-2 (character trigram hashing)."""

    name = "hashing"

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            padded = f"  {text.lower()}  "
            for i in range(len(padded) - 2):
                h = int(hashlib.md5(padded[i : i + 3].encode()).hexdigest(), 16)
                out[row, h % self.dim] += 1.0
        return out


class FailingEncoder:
    name = "failing"

    def encode(self, texts):
        raise RuntimeError("weights not available")


@pytest.fixture(scope="session")
def sample_rows() -> list[list[str]]:
    return generate(date(2022, 1, 1), date(2024, 12, 31), seed=7)


def rows_to_csv(rows: list[list[str]], header: list[str] | None = None) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        header or ["Order Date", "Product Name", "Product Category", "Units Sold", "Revenue ($)", "Store Notes"]
    )
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


@pytest.fixture(scope="session")
def sample_csv(sample_rows) -> bytes:
    return rows_to_csv(sample_rows)


@pytest.fixture(scope="session")
def shipped_sample_csv() -> bytes:
    """The sample file shipped with the app (sample-data/historical_sales_data.csv), as its generator writes it."""
    return rows_to_csv(generate(date(2021, 1, 1), date(2024, 12, 31), seed=42))


@pytest.fixture()
def hashing_preprocessor() -> LlmPreprocessor:
    return LlmPreprocessor(HashingEncoder(), enabled=True)


@pytest.fixture()
def lexicon_preprocessor() -> LlmPreprocessor:
    return LlmPreprocessor(None, enabled=False)


@pytest.fixture(scope="session")
def gpt2_preprocessor() -> LlmPreprocessor:
    if not GPT2_MODEL:
        pytest.skip("RSF_TEST_GPT2_MODEL not set")
    from app.services.llm_preprocessor import build_preprocessor

    pre = build_preprocessor(True, GPT2_MODEL)
    if not pre.warmup():
        pytest.skip(f"GPT-2 could not be loaded: {pre.load_error}")
    return pre


def monthly_csv(months: int, start: str = "2021-01-01", base: float = 1000.0, slope: float = 10.0) -> bytes:
    """Small monthly CSV with trend + yearly seasonality."""
    import pandas as pd

    idx = pd.date_range(start, periods=months, freq="MS")
    lines = ["Date,Sales"]
    for i, ts in enumerate(idx):
        value = base + slope * i + 150 * np.sin(2 * np.pi * (ts.month - 1) / 12)
        lines.append(f"{ts:%Y-%m-%d},{value:.0f}")
    return ("\n".join(lines) + "\n").encode()
