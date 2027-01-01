"""Model training orchestration (MySQL monthly series -> Prophet)."""

from __future__ import annotations

import logging

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import NotFoundError, UnprocessableError
from ..models import Dataset, MonthlySales, TrainedModel
from ..schemas import ModelSummary, TrainRequest
from . import forecasting
from .dataset_service import get_dataset, sale_dates

log = logging.getLogger(__name__)


def load_history(session: Session, dataset_id: int, scope: str) -> pd.DataFrame:
    rows = session.execute(
        select(
            MonthlySales.month,
            MonthlySales.units,
            MonthlySales.promo_intensity,
            MonthlySales.disruption_intensity,
        )
        .where(MonthlySales.dataset_id == dataset_id, MonthlySales.scope == scope)
        .order_by(MonthlySales.month)
    ).all()
    if not rows:
        label = "all products" if not scope else f"category '{scope}'"
        raise NotFoundError(f"No monthly sales found for {label} in dataset {dataset_id}.")
    frame = pd.DataFrame(rows, columns=["ds", "y", "promo_intensity", "disruption_intensity"])
    frame["ds"] = pd.to_datetime(frame["ds"])
    return frame


def _until_last_month(history: pd.DataFrame, last_month: pd.Timestamp, scope: str) -> tuple[pd.DataFrame, str | None]:
    """Extend a category that stopped selling to the last month the whole file is trained on.

    A category's monthly sales end with its own last sale, so the months after it, in which it sold nothing, would
    never be seen and its forecast would carry on as if it still sold. They count as months with no sales, as the
    months without rows between its first and last sale already do.
    """
    if history.empty or history["ds"].max() >= last_month:
        return history, None
    last_sale = history["ds"].max()
    silent = pd.date_range(last_sale, last_month, freq="MS")[1:]
    no_sales = pd.DataFrame({"ds": silent, "y": 0.0, "promo_intensity": 0.0, "disruption_intensity": 0.0})
    if len(silent) == 1:
        after, those = f"{last_month:%B %Y}, the month after it, is trained as a month", "that month"
    else:
        after, those = (
            f"the {len(silent)} months after it, up to {last_month:%B %Y}, are trained as months",
            "those months",
        )
    warning = (
        f"Category '{scope}' last sold in {last_sale:%B %Y}, so {after} with no sales. If it still sells, check that "
        f"the file holds its sales for {those}."
    )
    return pd.concat([history, no_sales], ignore_index=True), warning


def train_model(
    session: Session,
    request: TrainRequest,
    llm_default: bool,
    interval_width: float,
    min_months: int,
) -> tuple[TrainedModel, list[str]]:
    get_dataset(session, request.dataset_id)
    history = load_history(session, request.dataset_id, request.scope)
    warnings: list[str] = []
    # Judged on the whole file: a category that sells rarely, or started later, says little about the export's dates.
    dates = sale_dates(session, request.dataset_id)
    unfinished_first = forecasting.find_unfinished_first_month(dates)
    if unfinished_first is not None and history["ds"].min() <= unfinished_first.month:
        history = history[history["ds"] >= unfinished_first.next_month]
        warnings.append(str(unfinished_first))
    unfinished = forecasting.find_unfinished_month(dates)
    if unfinished is not None and history["ds"].max() >= unfinished.month:
        history = history[history["ds"] <= unfinished.previous_month]
        warnings.append(str(unfinished))
    last_month = unfinished.previous_month if unfinished is not None else forecasting.month_start(max(dates))
    history, stopped = _until_last_month(history, last_month, request.scope)
    if stopped:
        warnings.append(stopped)
    use_llm = llm_default if request.use_llm_features is None else request.use_llm_features
    options = forecasting.TrainingOptions(
        use_llm_features=use_llm,
        holdout_months=request.holdout_months,
        seasonality_mode=request.seasonality_mode,
        changepoint_prior_scale=request.changepoint_prior_scale,
        interval_width=interval_width,
        engine=request.engine,
    )
    try:
        result = forecasting.train(history, options, min_months=min_months)
    except forecasting.ForecastingError as exc:
        raise UnprocessableError(" ".join([str(exc), *warnings])) from exc

    model = TrainedModel(
        dataset_id=request.dataset_id,
        scope=request.scope,
        engine=result.engine,
        status="trained",
        use_llm_features=bool(result.regressors),
        params={**result.params, "llm_features_requested": use_llm},
        metrics=result.metrics,
        regressor_profile=result.regressor_profile,
        training_start=result.training_start.date(),
        training_end=result.training_end.date(),
        training_months=result.training_months,
        duration_ms=result.duration_ms,
        model_payload=result.payload,
    )
    session.add(model)
    session.flush()
    log.info(
        "Trained model %s (%s) on dataset %s scope=%r: MAPE=%s in %d ms",
        model.id,
        model.engine,
        model.dataset_id,
        model.scope,
        result.metrics.get("mape"),
        result.duration_ms,
    )
    return model, warnings + result.warnings


def get_model(session: Session, model_id: int) -> TrainedModel:
    model = session.get(TrainedModel, model_id)
    if model is None:
        raise NotFoundError(f"Model {model_id} was not found.")
    return model


def latest_model(session: Session, dataset_id: int, scope: str | None = None) -> TrainedModel | None:
    query = select(TrainedModel).where(TrainedModel.dataset_id == dataset_id, TrainedModel.status == "trained")
    if scope is not None:
        query = query.where(TrainedModel.scope == scope)
    return session.scalars(query.order_by(TrainedModel.created_at.desc(), TrainedModel.id.desc()).limit(1)).first()


def to_summary(model: TrainedModel, dataset_name: str | None = None, warnings: list[str] | None = None) -> ModelSummary:
    summary = ModelSummary.model_validate(model)
    summary.dataset_name = dataset_name
    summary.warnings = warnings or []
    return summary


def list_models(session: Session, dataset_id: int | None = None) -> list[ModelSummary]:
    query = select(TrainedModel, Dataset.name).join(Dataset, Dataset.id == TrainedModel.dataset_id)
    if dataset_id is not None:
        query = query.where(TrainedModel.dataset_id == dataset_id)
    rows = session.execute(query.order_by(TrainedModel.created_at.desc(), TrainedModel.id.desc())).all()
    return [to_summary(model, name) for model, name in rows]


def delete_model(session: Session, model_id: int) -> None:
    from sqlalchemy import delete  # noqa: PLC0415

    from ..models import Forecast, ForecastPoint  # noqa: PLC0415

    model = get_model(session, model_id)
    forecast_ids = select(Forecast.id).where(Forecast.model_id == model_id)
    session.execute(delete(ForecastPoint).where(ForecastPoint.forecast_id.in_(forecast_ids)))
    session.execute(delete(Forecast).where(Forecast.model_id == model_id))
    session.delete(model)
    session.flush()
