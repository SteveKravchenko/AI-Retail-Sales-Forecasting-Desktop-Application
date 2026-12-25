"""Pydantic request / response models (the public REST contract)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ------------------------------------------------------------------ health


class DatabaseStatus(ApiModel):
    connected: bool
    engine: str
    version: str | None = None
    error: str | None = None


class LlmStatus(ApiModel):
    enabled: bool
    engine: str  # "gpt" (a current GPT model), "gpt2" or "lexicon": the engine new uploads will use
    provider: str | None = None  # "openai" (an OpenAI-compatible API) or "gpt2" (the bundled model)
    model: str | None = None
    server: str | None = None  # host of the OpenAI-compatible API, e.g. api.openai.com or localhost:11434
    fallback: str | None = None  # engine used when the GPT server cannot be reached
    loaded: bool
    error: str | None = None


class HealthResponse(ApiModel):
    status: Literal["ok", "degraded"]
    version: str
    app_name: str
    database: DatabaseStatus
    llm: LlmStatus
    forecasting_engine: str
    prophet_version: str | None = None
    server_time: datetime


# ------------------------------------------------------------------ datasets


class CategoryMerge(ApiModel):
    canonical: str
    variants: list[str]


class DatasetSummary(ApiModel):
    id: int
    name: str
    original_filename: str
    size_bytes: int
    row_count: int
    rejected_rows: int
    product_count: int
    category_count: int
    date_min: date
    date_max: date
    total_units: float
    month_count: int = 0
    created_at: datetime


class DatasetDetail(DatasetSummary):
    column_mapping: dict[str, str]
    preprocessing: dict
    warnings: list[str]
    categories: list[str] = Field(default_factory=list)
    next_forecast_month: date | None = Field(
        default=None,
        description="The first month that still needs a forecast: the month after the last sale, or the last month "
        "itself when its sales stop partway through and it was left out of training.",
    )


class MonthlyPoint(ApiModel):
    month: date
    units: float
    revenue: float | None = None
    record_count: int = 0
    promo_intensity: float = 0.0
    disruption_intensity: float = 0.0
    holiday_intensity: float = 0.0


class MonthlySeries(ApiModel):
    dataset_id: int
    scope: str
    points: list[MonthlyPoint]


# ------------------------------------------------------------------ models


class TrainRequest(ApiModel):
    dataset_id: int
    scope: str = Field(default="", description="Category to train on; empty string = all products.")
    use_llm_features: bool | None = Field(default=None, description="Defaults to the server setting.")
    holdout_months: int | None = Field(default=None, ge=1, le=24)
    seasonality_mode: Literal["auto", "additive", "multiplicative"] = "auto"
    changepoint_prior_scale: float = Field(default=0.05, gt=0, le=1)
    engine: Literal["auto", "prophet", "seasonal_trend"] = "auto"


class ModelSummary(ApiModel):
    id: int
    dataset_id: int
    dataset_name: str | None = None
    scope: str
    engine: str
    status: str
    use_llm_features: bool
    metrics: dict
    params: dict
    training_start: date
    training_end: date
    training_months: int
    duration_ms: int
    created_at: datetime
    warnings: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------ forecasts


class ForecastRequest(ApiModel):
    dataset_id: int | None = None
    model_id: int | None = None
    scope: str = ""
    start_year: int = Field(ge=1900, le=2200)
    start_month: int = Field(ge=1, le=12)
    horizon_months: int = Field(default=3)

    @field_validator("horizon_months")
    @classmethod
    def _horizon(cls, value: int) -> int:
        if value not in (3, 6, 12):
            raise ValueError("horizon_months must be 3 (quarter), 6 (half-year) or 12 (year)")
        return value


class ForecastPointOut(ApiModel):
    month: date
    predicted: float
    lower: float
    upper: float
    actual: float | None = None


class HistoryPoint(ApiModel):
    month: date
    units: float


class ForecastSummary(ApiModel):
    id: int
    dataset_id: int
    dataset_name: str | None = None
    model_id: int
    scope: str
    start_month: date
    end_month: date
    horizon_months: int
    total_predicted: float
    engine: str
    accuracy: float | None = None
    mape: float | None = None
    created_at: datetime


class ForecastDetail(ForecastSummary):
    points: list[ForecastPointOut]
    history: list[HistoryPoint]
    model_metrics: dict = Field(default_factory=dict)
    used_llm_features: bool = False
    # Probability that a month's sales fall between lower and upper: the interval the model was trained with.
    interval_width: float = 0.8


class ForecastList(ApiModel):
    items: list[ForecastSummary]
    total: int


# ------------------------------------------------------------------ settings / dashboard


class ServerSettings(ApiModel):
    llm_enabled: bool = True
    default_horizon_months: int = 3
    interval_width: float = Field(default=0.8, ge=0.5, le=0.99)
    history_months_in_chart: int = Field(default=12, ge=3, le=60)

    @field_validator("default_horizon_months")
    @classmethod
    def _horizon(cls, value: int) -> int:
        if value not in (3, 6, 12):
            raise ValueError("default_horizon_months must be 3, 6 or 12")
        return value


class ServerSettingsUpdate(ApiModel):
    llm_enabled: bool | None = None
    default_horizon_months: int | None = None
    interval_width: float | None = Field(default=None, ge=0.5, le=0.99)
    history_months_in_chart: int | None = Field(default=None, ge=3, le=60)

    @field_validator("default_horizon_months")
    @classmethod
    def _horizon(cls, value: int | None) -> int | None:
        if value is not None and value not in (3, 6, 12):
            raise ValueError("default_horizon_months must be 3, 6 or 12")
        return value


class DashboardSummary(ApiModel):
    dataset_count: int
    model_count: int
    forecast_count: int
    latest_dataset: DatasetSummary | None = None
    latest_model: ModelSummary | None = None
    latest_forecast: ForecastSummary | None = None


class NoteClassificationRequest(ApiModel):
    notes: list[str] = Field(min_length=1, max_length=500)


class NoteClassificationOut(ApiModel):
    note: str
    label: str
    confidence: float
    source: str


class NoteClassificationResponse(ApiModel):
    engine: str
    results: list[NoteClassificationOut]


class ErrorResponse(ApiModel):
    detail: str
