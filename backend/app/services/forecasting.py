"""Monthly sales forecasting engines.

``ProphetEngine`` is the production model. ``SeasonalTrendEngine`` is a small
linear trend + month-of-year model. With the engine on automatic, training
back-tests both and keeps the one that forecasts the series better (see
``train``); the seasonal-trend engine is also used when Prophet is not
installed or cannot fit the series, so the desktop application never ends up
without a forecast.

Both engines accept optional *extra regressors* produced by the language-model
preprocessing step (GPT-2 by default):

``promo_intensity``      share of the month's sales records flagged as promotions
``disruption_intensity`` share flagged as stock-outs / closures / outages

For future months the promotion intensity is taken from the historical
calendar-month profile (retail promotions are largely seasonal and planned)
and disruptions are assumed not to occur.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date
from statistics import NormalDist

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

REGRESSORS = ("promo_intensity", "disruption_intensity")


class ForecastingError(RuntimeError):
    pass


def prophet_available() -> bool:
    try:
        import prophet  # noqa: F401, PLC0415
    except Exception:  # pragma: no cover - depends on environment
        return False
    return True


def prophet_version() -> str | None:
    try:
        import prophet  # noqa: PLC0415
    except Exception:  # pragma: no cover
        return None
    return getattr(prophet, "__version__", "unknown")


@dataclass
class TrainingOptions:
    use_llm_features: bool = True
    holdout_months: int | None = None
    seasonality_mode: str = "auto"  # "auto" | "additive" | "multiplicative"
    changepoint_prior_scale: float = 0.05
    interval_width: float = 0.8
    engine: str = "auto"  # "auto" | "prophet" | "seasonal_trend"
    intervals: bool = True  # False for back-tests, which only score the point forecast


@dataclass
class TrainingResult:
    engine: str
    payload: str
    metrics: dict
    params: dict
    regressor_profile: dict
    regressors: list[str]
    training_start: pd.Timestamp
    training_end: pd.Timestamp
    training_months: int
    duration_ms: int
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------------- utilities


def month_start(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return pd.Timestamp(year=ts.year, month=ts.month, day=1)


def month_range(start, periods: int) -> pd.DatetimeIndex:
    return pd.date_range(month_start(start), periods=periods, freq="MS")


def complete_monthly(history: pd.DataFrame) -> pd.DataFrame:
    """Ensure a continuous monthly index (missing months become 0 sales)."""
    history = history.copy()
    history["ds"] = history["ds"].map(month_start)
    history = history.groupby("ds", as_index=False).sum(numeric_only=True)
    full = pd.date_range(history["ds"].min(), history["ds"].max(), freq="MS")
    history = history.set_index("ds").reindex(full).rename_axis("ds").reset_index()
    history["y"] = history["y"].fillna(0.0)
    for reg in REGRESSORS:
        if reg in history:
            history[reg] = history[reg].fillna(0.0)
    return history


@dataclass(frozen=True)
class UnfinishedMonth:
    """The last month of a sales file when its sales stop well before the month ends."""

    month: pd.Timestamp
    last_sale: pd.Timestamp
    previous_month: pd.Timestamp  # the last month before it that has sales

    def __str__(self) -> str:
        month_end = self.month + pd.offsets.MonthEnd()
        return (
            f"{self.month:%B %Y} is left out of training because its sales stop on {self.last_sale.day} "
            f"{self.last_sale:%B}, so the month looks unfinished. If nothing was sold after that day, add a row with "
            f"0 units dated {month_end.day} {month_end:%B %Y} and upload the file again."
        )


@dataclass(frozen=True)
class UnfinishedFirstMonth:
    """The first month of a sales file when its sales start well after the month begins."""

    month: pd.Timestamp
    first_sale: pd.Timestamp
    next_month: pd.Timestamp  # the first month after it that has sales

    def __str__(self) -> str:
        return (
            f"{self.month:%B %Y} is left out of training because its sales start on {self.first_sale.day} "
            f"{self.first_sale:%B}, so the file seems to begin partway through the month. If nothing was sold before "
            f"that day, add a row with 0 units dated 1 {self.month:%B %Y} and upload the file again."
        )


def _sale_days(sale_dates: Iterable[date]) -> pd.Series:
    return pd.Series(pd.to_datetime(pd.Series(list(sale_dates), dtype=object)).dt.normalize().unique()).sort_values()


def _longest_usual_gap(days: pd.Series) -> int:
    """The second longest gap in days, so that a single closure does not count as the normal rhythm."""
    return int(days.diff().dropna().dt.days.nlargest(2).iloc[-1])


def find_unfinished_month(sale_dates: Iterable[date]) -> UnfinishedMonth | None:
    """Tell whether the last month still had sales to come when the file was exported.

    Sales recorded every day, week or month leave a different number of days empty at the end of a finished month, so
    the last month is compared with the six before it. It is unfinished when both are true:

    * the next sale was due before the month ended, with three days of grace for closing days
    * its sales stop earlier in the month than they usually do

    When the months before it usually have a single date, each row holds a month's sales, whatever its day, so the last
    month is whole.
    """
    days = _sale_days(sale_dates)
    months = days.dt.to_period("M")
    recent = months.unique()[-7:]
    if len(recent) < 2:
        return None
    days = days[months >= recent[0]]
    if days.groupby(months).size().iloc[:-1].median() <= 1:
        return None
    last_sale = days.iloc[-1]
    usual_last_day = float(days.groupby(months).max().iloc[:-1].dt.day.median())
    days_left = last_sale.days_in_month - last_sale.day
    if days_left <= max(3, _longest_usual_gap(days) - 1) or last_sale.day >= usual_last_day:
        return None
    return UnfinishedMonth(month_start(last_sale), last_sale, recent[-2].to_timestamp())


def find_unfinished_first_month(sale_dates: Iterable[date]) -> UnfinishedFirstMonth | None:
    """Tell whether the file starts partway through its first month, as exports such as "the last two years" do.

    The mirror image of ``find_unfinished_month``: the first month is compared with the six after it, and is
    unfinished when both are true:

    * an earlier sale was due after the month began, with three days of grace for closing days
    * its sales start later in the month than they usually do

    When the months after it usually have a single date, each row holds a month's sales, whatever its day, so the first
    month is whole.
    """
    days = _sale_days(sale_dates)
    months = days.dt.to_period("M")
    early = months.unique()[:7]
    if len(early) < 2:
        return None
    days = days[months <= early[-1]]
    if days.groupby(months).size().iloc[1:].median() <= 1:
        return None
    first_sale = days.iloc[0]
    usual_first_day = float(days.groupby(months).min().iloc[1:].dt.day.median())
    days_before = first_sale.day - 1
    if days_before <= max(3, _longest_usual_gap(days) - 1) or first_sale.day <= usual_first_day:
        return None
    return UnfinishedFirstMonth(month_start(first_sale), first_sale, early[1].to_timestamp())


def compute_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict:
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    err = predicted - actual
    nonzero = np.abs(actual) > 1e-9
    mape = float(np.mean(np.abs(err[nonzero]) / np.abs(actual[nonzero])) * 100) if nonzero.any() else None
    denom = np.abs(actual) + np.abs(predicted)
    smape = float(np.mean(np.where(denom > 0, 2 * np.abs(err) / np.where(denom > 0, denom, 1), 0)) * 100)
    result = {
        "mape": round(mape, 3) if mape is not None else None,
        "smape": round(smape, 3),
        "mae": round(float(np.mean(np.abs(err))), 3),
        "rmse": round(float(math.sqrt(np.mean(err**2))), 3),
    }
    result["accuracy"] = round(max(0.0, 100.0 - (mape if mape is not None else smape)), 2)
    return result


def regressor_profile(history: pd.DataFrame, regressors: list[str]) -> dict:
    """Calendar-month averages used as future regressor values."""
    profile: dict[str, dict[str, float]] = {}
    months = history["ds"].dt.month
    for reg in regressors:
        if reg == "disruption_intensity":
            profile[reg] = {str(m): 0.0 for m in range(1, 13)}
            continue
        means = history.groupby(months)[reg].mean()
        overall = float(history[reg].mean())
        profile[reg] = {str(m): round(float(means.get(m, overall)), 6) for m in range(1, 13)}
    return profile


def future_regressors(months: pd.DatetimeIndex, profile: dict) -> pd.DataFrame:
    frame = pd.DataFrame({"ds": months})
    for reg, by_month in profile.items():
        frame[reg] = [float(by_month.get(str(m.month), 0.0)) for m in months]
    return frame


def active_regressors(history: pd.DataFrame, use_llm_features: bool) -> list[str]:
    if not use_llm_features:
        return []
    return [r for r in REGRESSORS if r in history and float(history[r].std(ddof=0) or 0.0) > 1e-9]


# --------------------------------------------------------------------- engines


class ProphetEngine:
    name = "prophet"

    def __init__(self, options: TrainingOptions):
        self.options = options
        self.model = None
        self.regressors: list[str] = []

    @staticmethod
    def _quiet() -> None:
        for name in ("cmdstanpy", "prophet"):
            logging.getLogger(name).setLevel(logging.WARNING)
        logging.getLogger("prophet.plot").setLevel(logging.CRITICAL)

    def fit(self, history: pd.DataFrame, regressors: list[str]) -> ProphetEngine:
        self._quiet()
        from prophet import Prophet  # noqa: PLC0415

        n = len(history)
        if n >= 24:
            yearly = 6
        elif n >= 12:
            yearly = 3
        else:
            yearly = False
        model = Prophet(
            growth="linear",
            yearly_seasonality=yearly,
            weekly_seasonality=False,
            daily_seasonality=False,
            seasonality_mode=self.options.seasonality_mode,
            changepoint_prior_scale=self.options.changepoint_prior_scale,
            interval_width=self.options.interval_width,
            uncertainty_samples=300 if self.options.intervals else 0,
        )
        for reg in regressors:
            model.add_regressor(reg, mode=self.options.seasonality_mode)
        model.fit(history[["ds", "y", *regressors]])
        self.model = model
        self.regressors = list(regressors)
        return self

    def predict(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.model is None:
            raise ForecastingError("Model has not been fitted.")
        out = self.model.predict(frame[["ds", *self.regressors]])
        if "yhat_lower" not in out:  # fitted without intervals for a back-test
            out["yhat_lower"] = out["yhat_upper"] = out["yhat"]
        return out[["ds", "yhat", "yhat_lower", "yhat_upper"]]

    def to_payload(self) -> str:
        from prophet.serialize import model_to_json  # noqa: PLC0415

        return json.dumps({"engine": self.name, "regressors": self.regressors, "model": model_to_json(self.model)})

    @classmethod
    def from_payload(cls, payload: dict, options: TrainingOptions) -> ProphetEngine:
        cls._quiet()
        from prophet.serialize import model_from_json  # noqa: PLC0415

        engine = cls(options)
        engine.model = model_from_json(payload["model"])
        engine.regressors = list(payload.get("regressors", []))
        return engine


# The seasonal-trend engine fits its 11 month-of-year terms from this many months on, and a trend line on fewer.
SEASONAL_TREND_SEASONAL_MONTHS = 18


class SeasonalTrendEngine:
    """Ordinary least squares on linear trend + month-of-year dummies + regressors."""

    name = "seasonal_trend"

    def __init__(self, options: TrainingOptions):
        self.options = options
        self.state: dict | None = None

    def _design(self, ds: pd.Series, extra: pd.DataFrame | None, origin: pd.Timestamp, seasonal: bool) -> np.ndarray:
        t = ((ds.dt.year - origin.year) * 12 + (ds.dt.month - origin.month)).to_numpy(dtype=float)
        cols = [np.ones_like(t), t]
        if seasonal:
            for m in range(2, 13):
                cols.append((ds.dt.month == m).to_numpy(dtype=float))
        if extra is not None:
            for reg in self.state["regressors"] if self.state else []:
                cols.append(extra[reg].to_numpy(dtype=float))
        return np.column_stack(cols)

    def fit(self, history: pd.DataFrame, regressors: list[str]) -> SeasonalTrendEngine:
        origin = month_start(history["ds"].min())
        seasonal = len(history) >= SEASONAL_TREND_SEASONAL_MONTHS
        self.state = {"origin": origin.isoformat(), "seasonal": seasonal, "regressors": list(regressors)}
        X = self._design(history["ds"], history, origin, seasonal)
        y = history["y"].to_numpy(dtype=float)
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        resid = y - X @ coef
        dof = max(1, len(y) - X.shape[1])
        sigma = float(np.sqrt(np.sum(resid**2) / dof)) if len(y) > 1 else float(abs(y[0]) * 0.1)
        self.state.update({"coef": coef.tolist(), "sigma": sigma, "n": int(len(y))})
        return self

    def predict(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.state is None:
            raise ForecastingError("Model has not been fitted.")
        origin = pd.Timestamp(self.state["origin"])
        X = self._design(frame["ds"], frame, origin, self.state["seasonal"])
        yhat = X @ np.asarray(self.state["coef"])
        z = NormalDist().inv_cdf(0.5 + self.options.interval_width / 2)
        steps = np.maximum(
            0, ((frame["ds"].dt.year - origin.year) * 12 + frame["ds"].dt.month - origin.month) - self.state["n"] + 1
        )
        spread = z * self.state["sigma"] * np.sqrt(1 + steps.to_numpy(dtype=float) / max(1, self.state["n"]))
        return pd.DataFrame(
            {"ds": frame["ds"].values, "yhat": yhat, "yhat_lower": yhat - spread, "yhat_upper": yhat + spread}
        )

    def to_payload(self) -> str:
        return json.dumps({"engine": self.name, "state": self.state, "regressors": self.state["regressors"]})

    @classmethod
    def from_payload(cls, payload: dict, options: TrainingOptions) -> SeasonalTrendEngine:
        engine = cls(options)
        engine.state = payload["state"]
        return engine


def _make_engine(name: str, options: TrainingOptions):
    if name == "prophet":
        return ProphetEngine(options)
    if name == "seasonal_trend":
        return SeasonalTrendEngine(options)
    raise ForecastingError(f"Unknown forecasting engine '{name}'.")


def load_engine(payload_text: str, options: TrainingOptions):
    payload = json.loads(payload_text)
    name = payload.get("engine")
    if name == "prophet":
        return ProphetEngine.from_payload(payload, options)
    if name == "seasonal_trend":
        return SeasonalTrendEngine.from_payload(payload, options)
    raise ForecastingError(f"Unknown forecasting engine '{name}' in stored model.")


def _fit_with_fallback(history: pd.DataFrame, regressors: list[str], options: TrainingOptions, warnings: list[str]):
    preferred = options.engine
    if preferred == "auto":
        preferred = "prophet" if prophet_available() else "seasonal_trend"
    try:
        return _make_engine(preferred, options).fit(history, regressors)
    except Exception as exc:
        if preferred == "seasonal_trend" or options.engine == "prophet":
            raise ForecastingError(f"Model training failed: {exc}") from exc
        log.exception("Prophet failed, using seasonal-trend fallback")
        warnings.append(f"Prophet could not fit this series ({type(exc).__name__}); used the seasonal-trend fallback.")
        return SeasonalTrendEngine(options).fit(history, regressors)


def engine_regressors(engine) -> list[str]:
    if isinstance(engine, ProphetEngine):
        return list(engine.regressors)
    return list((engine.state or {}).get("regressors", []))


def _predict_frame(engine, months: pd.DatetimeIndex, profile: dict) -> pd.DataFrame:
    frame = future_regressors(months, profile)
    for reg in engine_regressors(engine):
        if reg not in frame:
            frame[reg] = 0.0
    return frame


def default_holdout(n: int) -> int:
    return int(min(6, max(1, n // 5)))


# The configurations are compared on up to this many windows of hold-out length before the last hold-out months...
MAX_SELECTION_WINDOWS = 3
# ...each with at least a year of history before it, so every comparison sees a full season...
MIN_SELECTION_TRAINING_MONTHS = 12
# ...and with a year and a half when the history has room for two such windows. On less, the seasonal-trend engine
# has no month-of-year terms (see SEASONAL_TREND_SEASONAL_MONTHS) and Prophet fits the year with half its terms, so a
# window trained on 12 to 17 months judges models unlike the one that is finally trained.
FULL_SELECTION_TRAINING_MONTHS = 18
BACKTEST_THREADS = 4


def selection_windows(n: int, holdout: int) -> list[int]:
    """Where the windows that choose the configuration end (exclusive row positions), latest first.

    Each window is *holdout* months long and ends where the next one starts. The last *holdout* months of the series
    are never in one, so the chosen configuration can be scored on months that played no part in choosing it. Every
    window is trained on at least ``FULL_SELECTION_TRAINING_MONTHS`` months when at least two windows can be; shorter
    histories make do with ``MIN_SELECTION_TRAINING_MONTHS``.
    """

    def ends(min_training: int) -> list[int]:
        found: list[int] = []
        end = n - holdout
        while len(found) < MAX_SELECTION_WINDOWS and end - holdout >= min_training:
            found.append(end)
            end -= holdout
        return found

    full = ends(FULL_SELECTION_TRAINING_MONTHS)
    return full if len(full) >= 2 else ends(MIN_SELECTION_TRAINING_MONTHS)


def backtest(history: pd.DataFrame, options: TrainingOptions, holdout: int) -> dict:
    """Fit on all but the last *holdout* months and score on those months.

    ``errors`` holds each month's error relative to the forecast (see ``relative_errors``), for the interval.
    """
    options = replace(options, intervals=False)
    train, test = history.iloc[:-holdout], history.iloc[-holdout:]
    regs = active_regressors(train, options.use_llm_features)
    warnings: list[str] = []
    engine = _fit_with_fallback(train, regs, options, warnings)
    profile = regressor_profile(train, regs)
    pred = engine.predict(_predict_frame(engine, pd.DatetimeIndex(test["ds"]), profile))
    yhat = np.clip(pred["yhat"].to_numpy(), 0, None)
    metrics = compute_metrics(test["y"].to_numpy(), yhat)
    metrics["engine"] = engine.name
    metrics["regressors"] = regs
    metrics["errors"] = relative_errors(test["y"].to_numpy(), yhat, float(train["y"].mean()))
    return metrics


# ------------------------------------------------------------ prediction interval
#
# The engines' own intervals are far narrower than the errors they make: Prophet's comes from how closely it fits the
# months it was trained on, which a yearly-seasonal fit of monthly sales makes very close, so in rolling back-tests on
# the sample data its "80%" interval held the actual sales in about a quarter of the months. Training already
# forecasts months each model has not seen, in the back-tests that choose and score it, so the interval is set from
# those errors instead: wide enough to cover them at the requested width, and never narrower than the engine's own.

# A forecast near zero would make every error look huge, so errors are measured against at least this share of the
# history's mean monthly sales.
ERROR_SCALE_FLOOR = 0.1
# Fewer back-test months than this say too little about the errors, and the engine's own interval is used.
MIN_INTERVAL_ERRORS = 3
# With less than two years of history the engines fit the yearly season with fewer terms, or none, so a back-test
# trained on less makes far larger errors than a final model trained on two years or more: on the sample data 28-43%
# against 3-7%. Such back-tests are left out of the interval when the final model has more history than they had.
FULL_SEASON_MONTHS = 24


def relative_errors(actual: np.ndarray, predicted: np.ndarray, mean_sales: float) -> list[float]:
    """Each month's error as a share of the forecast (of ``ERROR_SCALE_FLOOR`` x the mean sales, if more)."""
    scale = np.maximum(predicted, ERROR_SCALE_FLOOR * max(mean_sales, 0.0))
    known = scale > 0
    return [round(float(e), 6) for e in (actual[known] - predicted[known]) / scale[known]]


def interval_calibration(errors: list[float], holdout: int, mean_sales: float) -> dict | None:
    """What a model's interval is set from: the size of its back-test errors and how far ahead they were made."""
    if len(errors) < MIN_INTERVAL_ERRORS:
        return None
    return {
        "error_rms": round(float(np.sqrt(np.mean(np.square(errors)))), 6),
        "errors": len(errors),
        "holdout_months": int(holdout),
        "mean_sales": round(float(mean_sales), 3),
    }


def _t_quantile(p: float, dof: int) -> float:
    """Student's t quantile (Cornish-Fisher expansion), so a model with few back-test months gets a wider interval."""
    z = NormalDist().inv_cdf(p)
    return (
        z
        + (z**3 + z) / (4 * dof)
        + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * dof**2)
        + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * dof**3)
    )


def months_after(months: pd.Series, last: date | pd.Timestamp) -> np.ndarray:
    """How many months after *last* each month is (1 for the month after it), at least 1."""
    last = pd.Timestamp(last)
    steps = (months.dt.year - last.year) * 12 + (months.dt.month - last.month)
    return np.maximum(steps.to_numpy(dtype=float), 1.0)


def calibrated_half_width(
    yhat: np.ndarray, months_ahead: np.ndarray, calibration: dict, interval_width: float
) -> np.ndarray:
    """Half the width of the interval that covers the model's back-test errors at *interval_width*.

    Within the months ahead the back-tests reached, the errors set the width. Further ahead, where nothing was
    measured, it grows with the square root of the distance, so a forecast years beyond the data is far less certain
    than the next month's.
    """
    spread = _t_quantile(0.5 + interval_width / 2, calibration["errors"]) * calibration["error_rms"]
    scale = np.maximum(yhat, ERROR_SCALE_FLOOR * max(calibration["mean_sales"], 0.0))
    growth = np.sqrt(np.maximum(1.0, months_ahead / max(1, calibration["holdout_months"])))
    return spread * scale * growth


ERROR_KEYS = ("mape", "smape", "mae", "rmse", "accuracy")


def comparison_scale(history: pd.DataFrame) -> float:
    """The mean monthly sales of *history*: what every window's error is measured against."""
    mean = float(history["y"].mean()) if len(history) else 0.0
    return mean if mean > 0 else 1.0


def _mean_metrics(results: list[dict], scale: float) -> dict:
    """The average of each error measure over several windows (MAPE over the windows that have one).

    ``error``, which chooses the configuration, is the mean absolute error of the windows as a percentage of *scale*,
    the mean monthly sales of the history up to the last window. Every window is measured in units against the same
    scale, so a window whose months sold nothing counts for what its forecast would have overstocked, no more and no
    less. (MAPE is
    undefined there, and sMAPE is 200% for any forecast above zero, so a few units forecast in the off-season used to
    decide the choice.)
    """
    mean: dict = {}
    for key in ERROR_KEYS:
        values = [r[key] for r in results if r.get(key) is not None]
        mean[key] = round(float(np.mean(values)), 2 if key == "accuracy" else 3) if values else None
    mean["error"] = round(float(np.mean([r["mae"] for r in results])) / scale * 100, 3)
    return mean


@dataclass(frozen=True)
class Configuration:
    """One model setting that training compares: the engine, its seasonality mode and whether it uses store notes."""

    engine: str  # the engine option: "auto" (Prophet, or the seasonal-trend engine if Prophet fails) or an engine
    seasonality_mode: str
    use_llm_features: bool

    @property
    def engine_name(self) -> str:
        if self.engine == "auto":
            return "prophet" if prophet_available() else "seasonal_trend"
        return self.engine

    def options(self, base: TrainingOptions) -> TrainingOptions:
        return replace(
            base, engine=self.engine, seasonality_mode=self.seasonality_mode, use_llm_features=self.use_llm_features
        )


def configurations(
    options: TrainingOptions, llm_choices: list[bool], seasonal_trend_fits: bool = True
) -> list[Configuration]:
    """The settings automatic training compares.

    Prophet is tried with each seasonality mode asked for. With the engine on automatic, the seasonal-trend engine is
    compared beside it when *seasonal_trend_fits*: every window that compares the configurations trains it on enough
    months for its month-of-year terms. On fewer it is a trend line, which a seasonal series does not follow, and with
    a short history too few months are left to see that. Its month-of-year terms are added to the trend, so it stands
    for additive seasonality and is left out when multiplicative seasonality is asked for. An engine chosen explicitly
    is the only one tried.
    """
    modes = ["additive", "multiplicative"] if options.seasonality_mode == "auto" else [options.seasonality_mode]
    prophet = options.engine == "prophet" or (options.engine == "auto" and prophet_available())
    seasonal_trend = options.engine == "seasonal_trend" or (
        options.engine == "auto" and "additive" in modes and seasonal_trend_fits
    )
    found = []
    for use_llm in llm_choices:
        if prophet:
            found += [Configuration(options.engine, mode, use_llm) for mode in modes]
        if seasonal_trend:
            found.append(Configuration("seasonal_trend", "additive", use_llm))
    # Without Prophet, automatic training falls back to the seasonal-trend engine, whatever mode is asked for.
    return found or [Configuration(options.engine, mode, use_llm) for use_llm in llm_choices for mode in modes[:1]]


def train(history: pd.DataFrame, options: TrainingOptions, min_months: int = 6) -> TrainingResult:
    """Train a model on a monthly series with columns ``ds``, ``y`` and optional regressors.

    Model selection: every candidate configuration (see ``configurations``:
    Prophet with each seasonality mode and, with the engine on automatic, the
    seasonal-trend engine, each with and without the event regressors from
    store notes) is back-tested on up to three rolling windows *before* the
    last hold-out months, and the one with the lowest average error (see
    ``_mean_metrics``) is refitted on the full history; a tie keeps Prophet.
    ``candidates``, ``baseline`` (the best configuration *without* event
    features) and ``llm_improvement_pct`` describe that comparison.

    The reported error measures and accuracy come from the last hold-out
    months, which played no part in the choice, so they are not flattered by
    picking the best of several (``accuracy_on_unseen_months`` is true). When
    the history is too short for that, the configurations are compared on the
    last hold-out months themselves, as before, and the flag is false.
    """
    started = time.perf_counter()
    if history.empty:
        raise ForecastingError("There is no sales history to train on.")
    history = complete_monthly(history)
    n = len(history)
    if n < min_months:
        raise ForecastingError(
            f"At least {min_months} months of sales history are required to train a model; this data covers {n}."
        )
    warnings: list[str] = []
    holdout = options.holdout_months or default_holdout(n)
    holdout = int(max(1, min(holdout, n - min_months // 2 - 1)))

    llm_choices = [True, False] if options.use_llm_features and active_regressors(history, True) else [False]
    available = selection_windows(n, holdout)
    # The seasonal-trend engine is compared only if every window trains it with its month-of-year terms.
    seasonal_trend_fits = bool(available) and min(available) - holdout >= SEASONAL_TREND_SEASONAL_MONTHS
    compared = configurations(options, llm_choices, seasonal_trend_fits)
    chosen = compared[0]
    metrics: dict = {"holdout_months": holdout}
    errors: list[float] = []  # the chosen configuration's back-test errors, which set the interval

    if n - holdout >= 3:
        # One configuration needs no choosing; otherwise choose on earlier windows when the history has room.
        windows = available if len(compared) > 1 else []
        unseen = bool(windows) or len(compared) == 1
        windows = windows or [n]  # too short: compare on the last hold-out months themselves

        jobs = [(configuration, end) for configuration in compared for end in windows]
        # The back-tests are independent and mostly wait for CmdStan, so they run side by side, as in Prophet's own
        # cross-validation with parallel="threads".
        with ThreadPoolExecutor(max_workers=min(BACKTEST_THREADS, len(jobs))) as pool:
            scores = list(
                pool.map(lambda job: backtest(history.iloc[: job[1]], job[0].options(options), holdout), jobs)
            )

        # Measured on the months the windows can see, so the last hold-out months play no part in the choice.
        scale = comparison_scale(history.iloc[: max(windows)])
        seasonal_trend_compared = any(c.engine == "seasonal_trend" for c in compared)
        failed_modes: set[str] = set()
        candidates = []
        for configuration in compared:
            results = [score for (c, _), score in zip(jobs, scores, strict=True) if c == configuration]
            if configuration.use_llm_features and not any(r["regressors"] for r in results):
                continue  # regressors constant inside every training window
            engines = {r["engine"] for r in results}
            if seasonal_trend_compared and engines != {configuration.engine_name}:
                # Prophet could not fit a window and fell back, so these scores are partly the seasonal-trend
                # engine's, which is compared in its own right; a Prophet that was never back-tested must not win.
                failed_modes.add(configuration.seasonality_mode)
                continue
            engine = engines.pop() if len(engines) == 1 else configuration.engine_name
            candidates.append({"configuration": configuration, "engine": engine, **_mean_metrics(results, scale)})
        if failed_modes:
            warnings.append(
                f"Prophet could not fit this series in some back-tests ({' and '.join(sorted(failed_modes))} "
                "seasonality), so those configurations were left out and the seasonal-trend engine was compared "
                "without them."
            )
        best = min(
            candidates,
            key=lambda c: (
                c["error"],
                c["configuration"].engine_name != "prophet",
                not c["configuration"].use_llm_features,
            ),
        )
        chosen = best["configuration"]
        # The last hold-out's model is trained on n - holdout months, so a window trained on that many, or on two
        # years, is a fair sample of the final model's errors.
        fair = min(FULL_SEASON_MONTHS, n - holdout)
        errors = [
            error
            for (configuration, end), score in zip(jobs, scores, strict=True)
            if configuration == chosen and end - holdout >= fair
            for error in score["errors"]
        ]

        if unseen:
            checked = best if windows == [n] else backtest(history, chosen.options(options), holdout)
            if checked is not best:
                errors.extend(checked["errors"])
            metrics.update({k: checked[k] for k in ERROR_KEYS})
        else:
            metrics.update({k: best[k] for k in ERROR_KEYS})
            warnings.append(
                f"The history is too short to keep the last {holdout} months out of choosing the model, so its "
                "accuracy was measured on the same months it was chosen on and is likely better than you will see."
            )
        metrics["accuracy_on_unseen_months"] = unseen
        metrics["selection_windows"] = len(windows) if windows != [n] else 0
        metrics["candidates"] = [
            {
                "engine": c["engine"],
                "seasonality_mode": c["configuration"].seasonality_mode,
                "use_llm_features": c["configuration"].use_llm_features,
                "mape": c["mape"],
                "smape": c["smape"],
                "error": c["error"],
            }
            for c in candidates
        ]
        with_llm = [c for c in candidates if c["configuration"].use_llm_features]
        without = [c for c in candidates if not c["configuration"].use_llm_features]
        if with_llm and without:
            base = min(without, key=lambda c: c["error"])
            llm_best = min(with_llm, key=lambda c: c["error"])
            metrics["baseline"] = {k: base[k] for k in (*ERROR_KEYS, "error")}
            if base["error"]:
                metrics["llm_improvement_pct"] = round((base["error"] - llm_best["error"]) / base["error"] * 100, 2)
            if not chosen.use_llm_features:
                warnings.append(
                    "Event features from store notes did not improve back-tested accuracy for this series, so the "
                    "final model uses sales history only."
                )
    else:  # pragma: no cover - only for very short series
        warnings.append("Series too short for a hold-out evaluation; metrics are unavailable.")

    regs = active_regressors(history, chosen.use_llm_features)
    engine = _fit_with_fallback(history, regs, chosen.options(options), warnings)
    profile = regressor_profile(history, regs)
    metrics["regressors"] = regs
    duration_ms = int((time.perf_counter() - started) * 1000)
    return TrainingResult(
        engine=engine.name,
        payload=engine.to_payload(),
        metrics=metrics,
        params={
            "seasonality_mode": chosen.seasonality_mode,
            "requested_seasonality_mode": options.seasonality_mode,
            "changepoint_prior_scale": options.changepoint_prior_scale,
            "interval_width": options.interval_width,
            "interval_calibration": interval_calibration(errors, holdout, float(history["y"].mean())),
            "holdout_months": holdout,
            "requested_engine": options.engine,
        },
        regressor_profile=profile,
        regressors=regs,
        training_start=history["ds"].min(),
        training_end=history["ds"].max(),
        training_months=n,
        duration_ms=duration_ms,
        warnings=warnings,
    )


def predict(
    payload: str,
    profile: dict,
    start,
    horizon: int,
    interval_width: float = 0.8,
    calibration: dict | None = None,
    training_end: date | pd.Timestamp | None = None,
) -> pd.DataFrame:
    """Predict *horizon* months starting at *start* with a stored model payload.

    With the model's *calibration* and the last month it was trained on, the interval is widened to cover its
    back-test errors (see ``calibrated_half_width``). Models trained by earlier versions have none and keep the
    engine's own interval.
    """
    if horizon < 1:
        raise ForecastingError("Horizon must be at least one month.")
    options = TrainingOptions(interval_width=interval_width)
    engine = load_engine(payload, options)
    months = month_range(start, horizon)
    out = engine.predict(_predict_frame(engine, months, profile))
    out["ds"] = pd.to_datetime(out["ds"])
    out["yhat"] = out["yhat"].clip(lower=0)
    if calibration and training_end is not None:
        half = calibrated_half_width(
            out["yhat"].to_numpy(), months_after(out["ds"], training_end), calibration, interval_width
        )
        out["yhat_lower"] = np.minimum(out["yhat_lower"], out["yhat"] - half)
        out["yhat_upper"] = np.maximum(out["yhat_upper"], out["yhat"] + half)
    out["yhat_lower"] = out["yhat_lower"].clip(lower=0)
    out["yhat_upper"] = np.maximum(out["yhat_upper"], out["yhat"])
    return out.reset_index(drop=True)
