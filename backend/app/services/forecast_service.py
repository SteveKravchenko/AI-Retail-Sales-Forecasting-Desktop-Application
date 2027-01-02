"""Forecast generation and history."""

from __future__ import annotations

import csv
import io
import logging
from datetime import date

import pandas as pd
from dateutil.relativedelta import relativedelta
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..errors import NotFoundError, UnprocessableError
from ..models import Dataset, Forecast, ForecastPoint, MonthlySales, TrainedModel
from ..schemas import (
    ForecastDetail,
    ForecastList,
    ForecastPointOut,
    ForecastRequest,
    ForecastSummary,
    HistoryPoint,
)
from . import forecasting
from .model_service import get_model, latest_model

log = logging.getLogger(__name__)

MAX_YEARS_AHEAD = 5
DEFAULT_INTERVAL_WIDTH = 0.8


def _end_month(start: date, horizon: int) -> date:
    return start + relativedelta(months=horizon - 1)


def _trained_on(model: TrainedModel | None, month: date) -> bool:
    """True for a month the model was trained on.

    A first or last month whose sales start or stop partway through is left out of training. Its units are only part
    of the month's sales, so they are not shown as history or as the actual sales of a forecast month.
    """
    return model is None or model.training_start <= month <= model.training_end


def interval_width(model: TrainedModel | None) -> float:
    """The prediction interval the model's lower and upper bounds cover, such as 0.95.

    Models record the width they were trained with. Without one, they used the 80% default.
    """
    width = ((model.params if model else None) or {}).get("interval_width")
    return DEFAULT_INTERVAL_WIDTH if width is None else float(width)


def _actual(point: ForecastPoint, model: TrainedModel | None) -> float | None:
    # Forecasts saved by earlier versions may hold the units of a month that was left out.
    return point.actual if _trained_on(model, point.month) else None


def resolve_model(session: Session, request: ForecastRequest) -> TrainedModel:
    if request.model_id is not None:
        model = get_model(session, request.model_id)
        if request.dataset_id is not None and model.dataset_id != request.dataset_id:
            raise UnprocessableError(f"Model {model.id} does not belong to dataset {request.dataset_id}.")
        return model
    if request.dataset_id is None:
        raise UnprocessableError("Provide either dataset_id or model_id.")
    if session.get(Dataset, request.dataset_id) is None:
        raise NotFoundError(f"Dataset {request.dataset_id} was not found.")
    model = latest_model(session, request.dataset_id, request.scope)
    if model is None:
        raise NotFoundError("No trained model exists for this dataset yet. Train a model first.")
    return model


def create_forecast(session: Session, request: ForecastRequest) -> Forecast:
    model = resolve_model(session, request)
    start = date(request.start_year, request.start_month, 1)
    if start < model.training_start:
        raise UnprocessableError(
            f"Start month {start:%b %Y} is before the first month of training data ({model.training_start:%b %Y})."
        )
    limit = model.training_end + relativedelta(years=MAX_YEARS_AHEAD)
    if start > limit:
        raise UnprocessableError(
            f"Start month {start:%b %Y} is too far beyond the training data (latest supported: {limit:%b %Y})."
        )
    try:
        predicted = forecasting.predict(
            model.model_payload or "",
            model.regressor_profile or {},
            start,
            request.horizon_months,
            interval_width=interval_width(model),
            calibration=(model.params or {}).get("interval_calibration"),
            training_end=model.training_end,
        )
    except forecasting.ForecastingError as exc:
        raise UnprocessableError(str(exc)) from exc

    end = _end_month(start, request.horizon_months)
    actual_rows = session.execute(
        select(MonthlySales.month, MonthlySales.units).where(
            MonthlySales.dataset_id == model.dataset_id,
            MonthlySales.scope == model.scope,
            MonthlySales.month >= start,
            MonthlySales.month <= min(end, model.training_end),
        )
    ).all()
    actuals = {m: float(u) for m, u in actual_rows}

    forecast = Forecast(
        dataset_id=model.dataset_id,
        model_id=model.id,
        scope=model.scope,
        start_month=start,
        horizon_months=request.horizon_months,
        engine=model.engine,
    )
    total = 0.0
    for row in predicted.itertuples(index=False):
        month = pd.Timestamp(row.ds).date()
        value = float(round(row.yhat))
        total += value
        forecast.points.append(
            ForecastPoint(
                month=month,
                predicted=value,
                lower=float(round(row.yhat_lower)),
                upper=float(round(row.yhat_upper)),
                # A trained month without a row comes after a category's last sale: it sold nothing.
                actual=actuals.get(month, 0.0) if month <= model.training_end else None,
            )
        )
    forecast.total_predicted = total
    session.add(forecast)
    session.flush()
    log.info("Created forecast %s from model %s (%s, %d months)", forecast.id, model.id, start, request.horizon_months)
    return forecast


def get_forecast(session: Session, forecast_id: int) -> Forecast:
    forecast = session.get(Forecast, forecast_id)
    if forecast is None:
        raise NotFoundError(f"Forecast {forecast_id} was not found.")
    return forecast


def _summary(forecast: Forecast, dataset_name: str | None, model: TrainedModel | None) -> ForecastSummary:
    metrics = (model.metrics if model else None) or {}
    return ForecastSummary(
        id=forecast.id,
        dataset_id=forecast.dataset_id,
        dataset_name=dataset_name,
        model_id=forecast.model_id,
        scope=forecast.scope,
        start_month=forecast.start_month,
        end_month=_end_month(forecast.start_month, forecast.horizon_months),
        horizon_months=forecast.horizon_months,
        total_predicted=forecast.total_predicted,
        engine=forecast.engine,
        accuracy=metrics.get("accuracy"),
        mape=metrics.get("mape"),
        created_at=forecast.created_at,
    )


def history_window(
    session: Session, forecast: Forecast, months: int, model: TrainedModel | None = None
) -> list[HistoryPoint]:
    """Up to *months* months of sales before the forecast starts, leaving out months the model was not trained on.

    A month the model was trained on that has no row comes after a category's last sale, and is shown with no sales,
    as it was trained.
    """
    query = select(MonthlySales.month, MonthlySales.units).where(
        MonthlySales.dataset_id == forecast.dataset_id,
        MonthlySales.scope == forecast.scope,
        MonthlySales.month < forecast.start_month,
    )
    if model is None:
        rows = session.execute(query.order_by(MonthlySales.month.desc()).limit(months)).all()
        return [HistoryPoint(month=m, units=float(u)) for m, u in reversed(rows)]
    last = min(model.training_end, forecast.start_month - relativedelta(months=1))
    first = max(model.training_start, last - relativedelta(months=months - 1))
    units = dict(session.execute(query.where(MonthlySales.month >= first, MonthlySales.month <= last)).all())
    window = [
        first + relativedelta(months=i) for i in range((last.year - first.year) * 12 + last.month - first.month + 1)
    ]
    return [HistoryPoint(month=m, units=float(units.get(m, 0.0))) for m in window]


def forecast_detail(session: Session, forecast_id: int, history_months: int = 12) -> ForecastDetail:
    forecast = get_forecast(session, forecast_id)
    model = session.get(TrainedModel, forecast.model_id)
    dataset = session.get(Dataset, forecast.dataset_id)
    summary = _summary(forecast, dataset.name if dataset else None, model)
    return ForecastDetail(
        **summary.model_dump(),
        points=[
            ForecastPointOut.model_validate(p).model_copy(update={"actual": _actual(p, model)}) for p in forecast.points
        ],
        history=history_window(session, forecast, history_months, model),
        model_metrics=(model.metrics if model else {}) or {},
        used_llm_features=bool(model and model.use_llm_features),
        interval_width=interval_width(model),
    )


def list_forecasts(session: Session, dataset_id: int | None = None, limit: int = 50, offset: int = 0) -> ForecastList:
    base = (
        select(Forecast, Dataset.name, TrainedModel)
        .join(Dataset, Dataset.id == Forecast.dataset_id)
        .join(TrainedModel, TrainedModel.id == Forecast.model_id)
    )
    count_q = select(func.count(Forecast.id))
    if dataset_id is not None:
        base = base.where(Forecast.dataset_id == dataset_id)
        count_q = count_q.where(Forecast.dataset_id == dataset_id)
    rows = session.execute(
        base.order_by(Forecast.created_at.desc(), Forecast.id.desc()).limit(limit).offset(offset)
    ).all()
    total = int(session.scalar(count_q) or 0)
    return ForecastList(items=[_summary(f, name, m) for f, name, m in rows], total=total)


def delete_forecast(session: Session, forecast_id: int) -> None:
    forecast = get_forecast(session, forecast_id)
    session.execute(delete(ForecastPoint).where(ForecastPoint.forecast_id == forecast.id))
    session.delete(forecast)
    session.flush()


def export_csv(session: Session, forecast_id: int) -> str:
    forecast = get_forecast(session, forecast_id)
    model = session.get(TrainedModel, forecast.model_id)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["Month", "Predicted Sales (Units)", "Lower Bound", "Upper Bound", "Actual Sales (Units)"])
    for p in forecast.points:
        actual = _actual(p, model)
        writer.writerow(
            [
                p.month.strftime("%Y-%m"),
                f"{p.predicted:.0f}",
                f"{p.lower:.0f}",
                f"{p.upper:.0f}",
                "" if actual is None else f"{actual:.0f}",
            ]
        )
    return buffer.getvalue()
