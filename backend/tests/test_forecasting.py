from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services import forecasting
from app.services.forecasting import (
    ForecastingError,
    TrainingOptions,
    complete_monthly,
    compute_metrics,
    find_unfinished_month,
    predict,
    regressor_profile,
    train,
)


def synthetic_history(
    months: int = 48, seed: int = 0, promo_effect: float = 0.0, disruptions: bool = False
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    ds = pd.date_range("2020-01-01", periods=months, freq="MS")
    t = np.arange(months)
    season = 1 + 0.25 * np.sin(2 * np.pi * (ds.month - 1) / 12) + 0.35 * (ds.month == 12)
    promo = np.where(np.isin(ds.month, [7, 11]), 0.3, 0.0) + rng.choice([0, 0.2], size=months, p=[0.85, 0.15])
    disruption = np.zeros(months)
    if disruptions:
        disruption[rng.choice(months - 6, size=6, replace=False)] = 0.4
    y = (10000 + 150 * t) * season * (1 + promo_effect * promo) * (1 - 0.6 * disruption)
    y = y + rng.normal(0, 150, months)
    return pd.DataFrame({"ds": ds, "y": y, "promo_intensity": promo, "disruption_intensity": disruption})


def test_compute_metrics_basic():
    m = compute_metrics(np.array([100, 200, 0]), np.array([110, 180, 5]))
    assert m["mape"] == pytest.approx(10.0)  # zeros excluded from MAPE
    assert m["mae"] == pytest.approx((10 + 20 + 5) / 3, rel=1e-3)
    assert m["accuracy"] == pytest.approx(90.0)
    assert m["rmse"] > m["mae"]


def test_complete_monthly_fills_gaps():
    frame = pd.DataFrame({"ds": pd.to_datetime(["2024-01-15", "2024-01-20", "2024-03-02"]), "y": [1.0, 2.0, 5.0]})
    full = complete_monthly(frame)
    assert full["ds"].dt.strftime("%Y-%m").tolist() == ["2024-01", "2024-02", "2024-03"]
    assert full["y"].tolist() == [3.0, 0.0, 5.0]


def days(start: str, end: str, freq: str = "D") -> list[pd.Timestamp]:
    return list(pd.date_range(start, end, freq=freq))


@pytest.mark.parametrize(
    "sale_dates,month,last_sale,previous_month",
    [
        (days("2024-01-01", "2025-01-02"), "2025-01-01", "2025-01-02", "2024-12-01"),
        (days("2024-01-01", "2025-01-20"), "2025-01-01", "2025-01-20", "2024-12-01"),
        (days("2024-01-01", "2025-01-17", "B"), "2025-01-01", "2025-01-17", "2024-12-01"),
        # weekly: the Monday after 20 January also belongs to January, so a week is missing
        (days("2024-01-01", "2025-01-20", "W-MON"), "2025-01-01", "2025-01-20", "2024-12-01"),
        (days("2024-01-01", "2025-01-06", "W-MON"), "2025-01-01", "2025-01-06", "2024-12-01"),
        # twice a month, with the second half still to come
        (days("2024-01-01", "2025-01-01", "SMS"), "2025-01-01", "2025-01-01", "2024-12-01"),
        # nothing was sold in January and February, so December is the last month that is known to be whole
        ([*days("2024-01-01", "2024-12-31"), pd.Timestamp("2025-03-02")], "2025-03-01", "2025-03-02", "2024-12-01"),
        # sold on the first half of every month only
        ([d for d in days("2024-01-01", "2025-01-06") if d.day <= 15], "2025-01-01", "2025-01-06", "2024-12-01"),
    ],
)
def test_unfinished_last_month_is_found(sale_dates, month, last_sale, previous_month):
    found = find_unfinished_month(sale_dates)
    assert found is not None
    assert (found.month, found.last_sale, found.previous_month) == tuple(
        pd.Timestamp(value) for value in (month, last_sale, previous_month)
    )


@pytest.mark.parametrize(
    "sale_dates",
    [
        days("2024-01-01", "2024-12-31"),
        days("2024-01-01", "2024-12-28"),  # the last days of the month without a sale
        days("2024-01-01", "2024-11-29", "B"),  # closed at the weekend, and November ends on a Saturday
        days("2022-01-01", "2025-01-01", "MS"),
        days("2022-02-01", "2022-03-01", "MS"),  # February is shorter than the March that follows it
        days("2022-01-31", "2025-01-31", "ME"),
        [d + pd.Timedelta(days=14) for d in days("2022-01-01", "2025-01-01", "MS")],
        days("2024-01-01", "2024-12-15", "SMS"),
        [d for d in days("2024-01-01", "2024-12-15") if d.day <= 15],
        # daily until the summer, one line per month since then
        [*days("2024-01-01", "2024-06-30"), *days("2024-07-01", "2025-01-01", "MS")],
        days("2025-01-01", "2025-01-02"),  # a single month has nothing to be compared with
        [],
    ],
)
def test_finished_last_month_is_kept(sale_dates):
    assert find_unfinished_month(sale_dates) is None


@pytest.mark.parametrize("weekday", ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"])
def test_weekly_data_is_unfinished_only_while_another_week_fits(weekday):
    weeks = days("2023-01-01", "2025-12-31", f"W-{weekday}")
    for count in range(26, len(weeks)):
        more_to_come = weeks[count].month == weeks[count - 1].month
        assert (find_unfinished_month(weeks[:count]) is not None) == more_to_come, weeks[count - 1]


def test_unfinished_month_explains_itself():
    text = str(find_unfinished_month(days("2023-01-01", "2024-02-02")))
    assert "February 2024 is left out of training because its sales stop on 2 February" in text
    assert "0 units dated 29 February 2024" in text


def test_regressor_profile_uses_calendar_months_and_zero_disruption():
    hist = synthetic_history(24)
    profile = regressor_profile(hist, ["promo_intensity", "disruption_intensity"])
    assert set(profile["promo_intensity"]) == {str(m) for m in range(1, 13)}
    assert profile["promo_intensity"]["7"] >= 0.3
    assert all(v == 0.0 for v in profile["disruption_intensity"].values())


@pytest.mark.parametrize("engine", ["prophet", "seasonal_trend"])
def test_train_and_predict_round_trip(engine):
    hist = synthetic_history(48)
    result = train(hist, TrainingOptions(use_llm_features=False, engine=engine))
    assert result.engine == engine
    assert result.training_months == 48
    assert result.metrics["holdout_months"] == 6
    assert result.metrics["mape"] < 12
    for horizon in (3, 6, 12):
        out = predict(result.payload, result.regressor_profile, "2024-01-01", horizon)
        assert len(out) == horizon
        assert out["ds"].iloc[0] == pd.Timestamp("2024-01-01")
        assert (out["yhat"] >= 0).all()
        assert (out["yhat_lower"] <= out["yhat"]).all() and (out["yhat"] <= out["yhat_upper"]).all()


def test_llm_regressors_improve_accuracy_when_events_drive_sales():
    hist = synthetic_history(60, seed=0, promo_effect=0.8, disruptions=True)
    with_llm = train(hist, TrainingOptions(use_llm_features=True))
    assert with_llm.regressors == ["promo_intensity", "disruption_intensity"]
    assert "baseline" in with_llm.metrics
    assert with_llm.metrics["mape"] < with_llm.metrics["baseline"]["mape"]
    assert with_llm.metrics["llm_improvement_pct"] > 0
    assert not with_llm.warnings


def test_model_selection_never_worse_than_baseline():
    for seed in (2, 3):
        result = train(synthetic_history(60, seed=seed, promo_effect=0.8, disruptions=True), TrainingOptions())
        metrics = result.metrics
        assert len(metrics["candidates"]) == 4  # 2 seasonality modes x with/without GPT-2 features
        assert metrics["mape"] <= metrics["baseline"]["mape"]
        assert metrics["mape"] == min(c["mape"] for c in metrics["candidates"])
        assert result.params["requested_seasonality_mode"] == "auto"
        assert result.params["seasonality_mode"] in {"additive", "multiplicative"}
        if not result.regressors:
            assert any("did not improve" in w for w in result.warnings)


def test_constant_regressors_are_ignored():
    hist = synthetic_history(36)
    hist["promo_intensity"] = 0.0
    hist["disruption_intensity"] = 0.0
    result = train(hist, TrainingOptions(use_llm_features=True))
    assert result.regressors == []
    assert "baseline" not in result.metrics


def test_too_little_history_rejected():
    with pytest.raises(ForecastingError, match="At least 6 months"):
        train(synthetic_history(4), TrainingOptions())
    with pytest.raises(ForecastingError, match="no sales history"):
        train(pd.DataFrame(columns=["ds", "y"]), TrainingOptions())


def test_short_series_trains_without_yearly_seasonality():
    result = train(synthetic_history(8), TrainingOptions(use_llm_features=False))
    assert result.training_months == 8
    assert len(predict(result.payload, result.regressor_profile, "2020-09-01", 3)) == 3


def test_prophet_failure_falls_back(monkeypatch):
    def boom(self, history, regressors):
        raise RuntimeError("stan failed")

    monkeypatch.setattr(forecasting.ProphetEngine, "fit", boom)
    result = train(synthetic_history(36), TrainingOptions(use_llm_features=False))
    assert result.engine == "seasonal_trend"
    assert any("fallback" in w for w in result.warnings)


def test_explicit_prophet_failure_is_reported(monkeypatch):
    monkeypatch.setattr(forecasting.ProphetEngine, "fit", lambda *a: (_ for _ in ()).throw(RuntimeError("bad")))
    with pytest.raises(ForecastingError, match="Model training failed"):
        train(synthetic_history(36), TrainingOptions(engine="prophet"))


def test_invalid_payload_and_horizon():
    with pytest.raises(ForecastingError):
        predict('{"engine": "unknown"}', {}, "2024-01-01", 3)
    hist = synthetic_history(24)
    result = train(hist, TrainingOptions(use_llm_features=False, engine="seasonal_trend"))
    with pytest.raises(ForecastingError):
        predict(result.payload, {}, "2024-01-01", 0)


def test_multiplicative_seasonality_option():
    result = train(synthetic_history(36), TrainingOptions(seasonality_mode="multiplicative", use_llm_features=True))
    assert result.params["seasonality_mode"] == "multiplicative"
    out = predict(result.payload, result.regressor_profile, "2023-01-01", 6)
    assert len(out) == 6
