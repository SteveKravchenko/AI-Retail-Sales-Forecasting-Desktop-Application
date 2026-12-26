"""Storing an uploaded sales file in the database."""

from __future__ import annotations

import tracemalloc

import pytest
from sqlalchemy import func, select

from app.database import Database
from app.models import SalesRecord
from app.services.csv_ingest import parse_sales_csv
from app.services.dataset_service import ingest_csv


def test_every_row_is_stored_without_holding_all_of_them_at_once(tmp_path, sample_csv, lexicon_preprocessor):
    db = Database(f"sqlite:///{tmp_path / 'sales.db'}")
    assert db.initialize(force=True)
    with db.session() as session:
        tracemalloc.start()
        try:
            dataset = ingest_csv(session, sample_csv, "sales.csv", lexicon_preprocessor)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        count, units = session.execute(
            select(func.count(), func.sum(SalesRecord.units)).where(SalesRecord.dataset_id == dataset.id)
        ).one()
    expected = parse_sales_csv(sample_csv).frame
    assert count == dataset.row_count == len(expected)
    assert units == pytest.approx(expected["units"].sum())
    # Rows are turned into database rows a chunk at a time. Made all at once before the first insert, they took about
    # 19 times the file's size; now the whole upload takes about 8.
    assert peak < 12 * len(sample_csv)
