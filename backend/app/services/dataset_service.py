"""Dataset ingestion: CSV -> GPT-2 preprocessing -> MySQL."""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import date
from pathlib import PurePath

import numpy as np
import pandas as pd
from dateutil.relativedelta import relativedelta
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from ..errors import NotFoundError, UnprocessableError
from ..models import ALL_SCOPE, Dataset, MonthlySales, SalesRecord
from ..schemas import DatasetDetail, DatasetSummary, MonthlyPoint, MonthlySeries
from .csv_ingest import CsvValidationError, parse_sales_csv
from .forecasting import find_unfinished_first_month, find_unfinished_month
from .llm_preprocessor import LlmPreprocessor

log = logging.getLogger(__name__)

INSERT_CHUNK = 5000


def _none_if_nan(value):
    if value is None:
        return None
    if isinstance(value, float) and np.isnan(value):
        return None
    return value


def preprocess_frame(frame: pd.DataFrame, preprocessor: LlmPreprocessor) -> tuple[pd.DataFrame, dict]:
    """Apply language-model category normalisation and note event classification."""
    frame = frame.copy()
    summary: dict = {}

    categories = frame["category"].dropna()
    if not categories.empty:
        started = time.perf_counter()
        norm = preprocessor.normalize_categories(categories.tolist())
        frame["category"] = frame["category"].map(
            lambda c: norm.mapping.get(c.strip(), c) if isinstance(c, str) else None
        )
        summary["categories"] = {
            "raw_count": int(categories.nunique()),
            "normalized_count": int(frame["category"].dropna().nunique()),
            "merges": norm.merges,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }

    frame["event_label"] = None
    frame["event_confidence"] = np.nan
    notes = frame["note"].dropna()
    if not notes.empty:
        started = time.perf_counter()
        classified = preprocessor.classify_notes(notes.unique().tolist())
        labels = {note: c.label for note, c in classified.items()}
        confidences = {note: c.confidence for note, c in classified.items()}
        stripped = frame["note"].map(lambda n: n.strip() if isinstance(n, str) else None)
        frame["event_label"] = stripped.map(lambda n: labels.get(n) if n else None)
        frame["event_confidence"] = stripped.map(lambda n: confidences.get(n) if n else np.nan)
        counts = frame["event_label"].value_counts().to_dict()
        examples: dict[str, list[str]] = {}
        for note, c in classified.items():
            bucket = examples.setdefault(c.label, [])
            if len(bucket) < 3:
                bucket.append(note)
        summary["notes"] = {
            "rows_with_notes": int(notes.size),
            "distinct_notes": len(classified),
            "label_counts": {
                label: int(counts.get(label, 0)) for label in ("promotion", "disruption", "holiday", "other")
            },
            "sources": dict(Counter(c.source for c in classified.values())),
            "examples": examples,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }
    # Read after the work: an engine that failed part-way through hands over to its fallback.
    summary["engine"] = preprocessor.engine_name
    if preprocessor.active_model:
        summary["model"] = preprocessor.active_model
    return frame, summary


def aggregate_monthly(frame: pd.DataFrame) -> pd.DataFrame:
    """Monthly totals and event intensities for all products and per category."""
    work = frame.copy()
    work["month"] = work["date"].dt.to_period("M").dt.to_timestamp()
    work["is_promo"] = (work["event_label"] == "promotion").astype(float)
    work["is_disruption"] = (work["event_label"] == "disruption").astype(float)
    work["is_holiday"] = (work["event_label"] == "holiday").astype(float)

    def _agg(group: pd.DataFrame, scope: str) -> pd.DataFrame:
        out = group.groupby("month").agg(
            units=("units", "sum"),
            revenue=("revenue", lambda s: s.sum(min_count=1)),
            record_count=("units", "size"),
            promo_intensity=("is_promo", "mean"),
            disruption_intensity=("is_disruption", "mean"),
            holiday_intensity=("is_holiday", "mean"),
        )
        full = pd.date_range(out.index.min(), out.index.max(), freq="MS")
        out = out.reindex(full)
        out[["units", "record_count", "promo_intensity", "disruption_intensity", "holiday_intensity"]] = out[
            ["units", "record_count", "promo_intensity", "disruption_intensity", "holiday_intensity"]
        ].fillna(0)
        out = out.rename_axis("month").reset_index()
        out["scope"] = scope
        return out

    parts = [_agg(work, ALL_SCOPE)]
    if work["category"].notna().any():
        for category, group in work.dropna(subset=["category"]).groupby("category"):
            parts.append(_agg(group, str(category)))
    return pd.concat(parts, ignore_index=True)


def ingest_csv(
    session: Session,
    data: bytes,
    filename: str,
    preprocessor: LlmPreprocessor,
    name: str | None = None,
    overrides: dict[str, str] | None = None,
) -> Dataset:
    started = time.perf_counter()
    try:
        parsed = parse_sales_csv(data, preprocessor if preprocessor.enabled else None, overrides)
    except CsvValidationError as exc:
        raise UnprocessableError(str(exc)) from exc

    frame, summary = preprocess_frame(parsed.frame, preprocessor)
    summary["column_mapping_methods"] = parsed.mapping_methods
    summary["date_format"] = parsed.date_format
    summary["delimiter"] = parsed.delimiter
    summary["encoding"] = parsed.encoding
    summary["sheet"] = parsed.sheet
    monthly = aggregate_monthly(frame)
    warnings = list(parsed.warnings)
    sale_dates = frame["date"].unique()
    for unfinished in (find_unfinished_first_month(sale_dates), find_unfinished_month(sale_dates)):
        if unfinished is not None:
            warnings.append(str(unfinished))

    safe_name = PurePath(filename or "upload.csv").name[:255]
    dataset = Dataset(
        name=(name or PurePath(safe_name).stem or "Sales data")[:255],
        original_filename=safe_name,
        size_bytes=len(data),
        row_count=int(len(frame)),
        rejected_rows=int(parsed.rejected_rows),
        product_count=int(frame["product"].dropna().nunique()),
        category_count=int(frame["category"].dropna().nunique()),
        date_min=frame["date"].min().date(),
        date_max=frame["date"].max().date(),
        total_units=float(frame["units"].sum()),
        column_mapping=parsed.column_mapping,
        preprocessing=summary,
        warnings=warnings,
    )
    session.add(dataset)
    session.flush()

    records = pd.DataFrame(
        {
            "dataset_id": dataset.id,
            "sale_date": frame["date"].dt.date,
            "product": frame["product"],
            "category": frame["category"],
            "units": frame["units"].astype(float),
            "revenue": frame["revenue"].astype(float),
            "note": frame["note"],
            "event_label": frame["event_label"],
            "event_confidence": frame["event_confidence"].astype(float),
        }
    )
    # One chunk of rows at a time: a dictionary per row of a large file would take more memory than the whole upload.
    for start in range(0, len(records), INSERT_CHUNK):
        chunk = records.iloc[start : start + INSERT_CHUNK].to_dict("records")
        session.execute(insert(SalesRecord), [{k: _none_if_nan(v) for k, v in row.items()} for row in chunk])

    monthly_rows = [
        {
            "dataset_id": dataset.id,
            "scope": row["scope"],
            "month": row["month"].date(),
            "units": float(row["units"]),
            "revenue": _none_if_nan(float(row["revenue"])) if row["revenue"] is not None else None,
            "record_count": int(row["record_count"]),
            "promo_intensity": round(float(row["promo_intensity"]), 6),
            "disruption_intensity": round(float(row["disruption_intensity"]), 6),
            "holiday_intensity": round(float(row["holiday_intensity"]), 6),
        }
        for row in monthly.to_dict("records")
    ]
    for start in range(0, len(monthly_rows), INSERT_CHUNK):
        session.execute(insert(MonthlySales), monthly_rows[start : start + INSERT_CHUNK])
    session.flush()
    summary["duration_ms"] = int((time.perf_counter() - started) * 1000)
    dataset.preprocessing = dict(summary)
    log.info(
        "Ingested dataset %s (%d rows, %d months) in %d ms",
        dataset.id,
        dataset.row_count,
        int((monthly["scope"] == ALL_SCOPE).sum()),
        summary["duration_ms"],
    )
    return dataset


# --------------------------------------------------------------------- queries


def get_dataset(session: Session, dataset_id: int) -> Dataset:
    dataset = session.get(Dataset, dataset_id)
    if dataset is None:
        raise NotFoundError(f"Dataset {dataset_id} was not found.")
    return dataset


def month_counts(session: Session, dataset_ids: list[int]) -> dict[int, int]:
    if not dataset_ids:
        return {}
    rows = session.execute(
        select(MonthlySales.dataset_id, func.count())
        .where(MonthlySales.dataset_id.in_(dataset_ids), MonthlySales.scope == ALL_SCOPE)
        .group_by(MonthlySales.dataset_id)
    )
    return {int(ds_id): int(count) for ds_id, count in rows}


def to_summary(dataset: Dataset, month_count: int = 0) -> DatasetSummary:
    summary = DatasetSummary.model_validate(dataset)
    summary.month_count = month_count
    return summary


def list_datasets(session: Session) -> list[DatasetSummary]:
    datasets = list(session.scalars(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc())))
    counts = month_counts(session, [d.id for d in datasets])
    return [to_summary(d, counts.get(d.id, 0)) for d in datasets]


def categories(session: Session, dataset_id: int) -> list[str]:
    rows = session.scalars(
        select(MonthlySales.scope)
        .where(MonthlySales.dataset_id == dataset_id, MonthlySales.scope != ALL_SCOPE)
        .distinct()
        .order_by(MonthlySales.scope)
    )
    return list(rows)


def sale_dates(session: Session, dataset_id: int) -> list[date]:
    return list(session.scalars(select(SalesRecord.sale_date).where(SalesRecord.dataset_id == dataset_id).distinct()))


def next_forecast_month(session: Session, dataset: Dataset) -> date:
    """The first month that still needs a forecast.

    That is the month after the last sale, unless the sales stop partway through the last month. Training leaves such a
    month out, so it still needs a forecast of its own.
    """
    unfinished = find_unfinished_month(sale_dates(session, dataset.id))
    if unfinished is not None:
        return unfinished.month.date()
    return dataset.date_max.replace(day=1) + relativedelta(months=1)


def dataset_detail(session: Session, dataset_id: int) -> DatasetDetail:
    dataset = get_dataset(session, dataset_id)
    count = month_counts(session, [dataset.id]).get(dataset.id, 0)
    detail = DatasetDetail.model_validate(dataset)
    detail.month_count = count
    detail.categories = categories(session, dataset_id)
    detail.next_forecast_month = next_forecast_month(session, dataset)
    return detail


def monthly_series(session: Session, dataset_id: int, scope: str = ALL_SCOPE) -> MonthlySeries:
    get_dataset(session, dataset_id)
    rows = list(
        session.scalars(
            select(MonthlySales)
            .where(MonthlySales.dataset_id == dataset_id, MonthlySales.scope == scope)
            .order_by(MonthlySales.month)
        )
    )
    if not rows:
        raise NotFoundError(f"No sales found for category '{scope}' in dataset {dataset_id}.")
    return MonthlySeries(
        dataset_id=dataset_id,
        scope=scope,
        points=[MonthlyPoint.model_validate(r) for r in rows],
    )


def delete_dataset(session: Session, dataset_id: int) -> None:
    dataset = get_dataset(session, dataset_id)
    # explicit deletes keep this fast on MySQL and correct on SQLite
    from ..models import Forecast, ForecastPoint, TrainedModel  # noqa: PLC0415

    forecast_ids = select(Forecast.id).where(Forecast.dataset_id == dataset_id)
    session.execute(delete(ForecastPoint).where(ForecastPoint.forecast_id.in_(forecast_ids)))
    session.execute(delete(Forecast).where(Forecast.dataset_id == dataset_id))
    session.execute(delete(TrainedModel).where(TrainedModel.dataset_id == dataset_id))
    session.execute(delete(MonthlySales).where(MonthlySales.dataset_id == dataset_id))
    session.execute(delete(SalesRecord).where(SalesRecord.dataset_id == dataset_id))
    session.delete(dataset)
    session.flush()
