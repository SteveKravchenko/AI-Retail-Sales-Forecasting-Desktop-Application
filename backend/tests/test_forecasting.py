from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services import forecasting
from app.services.csv_ingest import parse_sales_csv
from app.services.forecasting import (
    ForecastingError,
    TrainingOptions,
    backtest,
    complete_monthly,
    compute_metrics,
    find_unfinished_first_month,
    find_unfinished_month,
    predict,
    regressor_profile,
    selection_windows,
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


def test_one_row_per_month_on_varying_days_keeps_the_last_month():
    # Each row holds a month's total, dated on whichever day the month was booked.
    earlier = [pd.Timestamp(2022 + m // 12, m % 12 + 1, 15) for m in range(29)]
    recent = ["2024-06-27", "2024-07-20", "2024-08-10", "2024-09-03", "2024-10-19", "2024-11-18", "2024-12-01"]
    assert find_unfinished_month([*earlier, *map(pd.Timestamp, recent)]) is None


def one_random_date_per_month(seed: int, months: int = 36) -> list[pd.Timestamp]:
    rng = np.random.default_rng(seed)
    starts = pd.date_range("2022-01-01", periods=months, freq="MS")
    return [start + pd.Timedelta(days=int(rng.integers(0, start.days_in_month))) for start in starts]


def test_one_random_date_per_month_is_never_unfinished_at_any_cut_off():
    for seed in range(60):
        dates = one_random_date_per_month(seed)
        for count in range(2, len(dates) + 1):
            assert find_unfinished_month(dates[:count]) is None, (seed, dates[count - 1])
            assert find_unfinished_first_month(dates[-count:]) is None, (seed, dates[-count])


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


@pytest.mark.parametrize(
    "sale_dates,month,first_sale,next_month",
    [
        (days("2024-01-28", "2025-01-31"), "2024-01-01", "2024-01-28", "2024-02-01"),
        (days("2024-01-05", "2025-01-31"), "2024-01-01", "2024-01-05", "2024-02-01"),
        (days("2024-01-15", "2025-01-31", "B"), "2024-01-01", "2024-01-15", "2024-02-01"),
        # weekly: the Monday before 15 January also belongs to January, so a week is missing
        (days("2024-01-15", "2025-01-31", "W-MON"), "2024-01-01", "2024-01-15", "2024-02-01"),
        (days("2024-01-29", "2025-01-31", "W-MON"), "2024-01-01", "2024-01-29", "2024-02-01"),
        # nothing was sold in February and March, so April is the first month that is known to be whole
        ([pd.Timestamp("2024-01-20"), *days("2024-04-01", "2025-01-31")], "2024-01-01", "2024-01-20", "2024-04-01"),
        # sold on the second half of every month only
        ([d for d in days("2024-01-25", "2025-01-31") if d.day >= 16], "2024-01-01", "2024-01-25", "2024-02-01"),
    ],
)
def test_unfinished_first_month_is_found(sale_dates, month, first_sale, next_month):
    found = find_unfinished_first_month(sale_dates)
    assert found is not None
    assert (found.month, found.first_sale, found.next_month) == tuple(
        pd.Timestamp(value) for value in (month, first_sale, next_month)
    )


@pytest.mark.parametrize(
    "sale_dates",
    [
        days("2024-01-01", "2024-12-31"),
        days("2024-01-04", "2024-12-31"),  # the first days of the month without a sale
        days("2024-06-03", "2024-12-31", "B"),  # closed at the weekend, and June starts on a Saturday
        days("2022-01-01", "2025-01-01", "MS"),
        days("2022-01-31", "2025-01-31", "ME"),
        days("2022-01-31", "2022-02-28", "ME"),  # January is longer than the February that follows it
        [d + pd.Timedelta(days=14) for d in days("2022-01-01", "2025-01-01", "MS")],
        days("2024-01-01", "2024-12-15", "SMS"),
        days("2024-01-15", "2024-12-31", "SMS"),  # twice a month: a row dated the 15th may hold the first half
        [d for d in days("2024-01-16", "2024-12-31") if d.day >= 16],
        # one line per month, dated on its last day, until the summer, and daily since then
        [*days("2023-01-31", "2023-06-30", "ME"), *days("2023-07-01", "2024-01-31")],
        days("2025-01-15", "2025-01-20"),  # a single month has nothing to be compared with
        [],
    ],
)
def test_whole_first_month_is_kept(sale_dates):
    assert find_unfinished_first_month(sale_dates) is None


@pytest.mark.parametrize("weekday", ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"])
def test_weekly_data_starts_unfinished_only_when_an_earlier_week_fits(weekday):
    weeks = days("2023-01-01", "2025-12-31", f"W-{weekday}")
    for count in range(1, len(weeks) - 26):
        week_missing = weeks[count - 1].month == weeks[count].month
        assert (find_unfinished_first_month(weeks[count:]) is not None) == week_missing, weeks[count]


@pytest.mark.parametrize("seed", range(20))
def test_one_date_per_month_on_any_day_is_a_whole_first_month(seed):
    rng = np.random.default_rng(seed)
    months = pd.date_range("2022-01-01", "2024-12-01", freq="MS")
    dates = [m + pd.Timedelta(days=int(rng.integers(0, m.days_in_month))) for m in months]
    for start in range(len(dates) - 1):
        assert find_unfinished_first_month(dates[start:]) is None, dates[start:][:7]


def test_unfinished_first_month_explains_itself():
    text = str(find_unfinished_first_month(days("2024-02-10", "2025-01-31")))
    assert "February 2024 is left out of training because its sales start on 10 February" in text
    assert "0 units dated 1 February 2024" in text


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


def _selected(result) -> dict:
    """The candidate that was chosen, with its errors on the months the candidates were compared on."""
    (chosen,) = [
        c
        for c in result.metrics["candidates"]
        if c["engine"] == result.engine
        and c["seasonality_mode"] == result.params["seasonality_mode"]
        and c["use_llm_features"] == bool(result.regressors)
    ]
    return chosen


def test_llm_regressors_improve_accuracy_when_events_drive_sales():
    hist = synthetic_history(60, seed=0, promo_effect=0.8, disruptions=True)
    with_llm = train(hist, TrainingOptions(use_llm_features=True))
    assert with_llm.regressors == ["promo_intensity", "disruption_intensity"]
    assert "baseline" in with_llm.metrics
    assert _selected(with_llm)["mape"] < with_llm.metrics["baseline"]["mape"]
    assert with_llm.metrics["llm_improvement_pct"] > 0
    assert not with_llm.warnings


def test_model_selection_never_worse_than_baseline():
    for seed in (2, 3):
        result = train(synthetic_history(60, seed=seed, promo_effect=0.8, disruptions=True), TrainingOptions())
        metrics = result.metrics
        # Prophet with 2 seasonality modes, and the seasonal-trend engine, each with and without GPT-2 features
        assert [(c["engine"], c["seasonality_mode"], c["use_llm_features"]) for c in metrics["candidates"]] == [
            ("prophet", "additive", True),
            ("prophet", "multiplicative", True),
            ("seasonal_trend", "additive", True),
            ("prophet", "additive", False),
            ("prophet", "multiplicative", False),
            ("seasonal_trend", "additive", False),
        ]
        without = [c for c in metrics["candidates"] if not c["use_llm_features"]]
        assert _selected(result)["error"] <= min(c["error"] for c in without)
        assert _selected(result)["error"] == min(c["error"] for c in metrics["candidates"])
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
    # The back-tests fell back too, so Prophet is left out of the comparison instead of winning on borrowed scores.
    assert [c["engine"] for c in result.metrics["candidates"]] == ["seasonal_trend"]
    assert any("Prophet could not fit this series in some back-tests" in w for w in result.warnings)
    # Without the seasonal-trend engine to compare, the final model falls back as before.
    short = train(synthetic_history(24), TrainingOptions(use_llm_features=False))
    assert short.engine == "seasonal_trend"
    assert any("fallback" in w for w in short.warnings)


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


@pytest.mark.parametrize(
    ("months", "holdout", "ends"),
    [
        (48, 6, [42, 36, 30]),
        (36, 6, [30, 24]),
        (30, 6, [24, 18]),
        (24, 4, [20, 16]),
        (18, 3, [15]),
        (14, 2, []),
        (8, 1, []),
    ],
)
def test_selection_windows_come_before_the_last_months(months, holdout, ends):
    assert selection_windows(months, holdout) == ends


def test_the_last_months_play_no_part_in_choosing_the_configuration():
    hist = synthetic_history(48, seed=1, promo_effect=0.8, disruptions=True)
    shocked = hist.copy()
    shocked.loc[shocked.index[-6:], "y"] *= 1.6  # the last six months look nothing like the rest

    usual, after_shock = train(hist, TrainingOptions()), train(shocked, TrainingOptions())

    for key in ("candidates", "baseline", "llm_improvement_pct", "selection_windows"):
        assert usual.metrics[key] == after_shock.metrics[key], key
    assert usual.params["seasonality_mode"] == after_shock.params["seasonality_mode"]
    assert usual.regressors == after_shock.regressors
    assert usual.metrics["selection_windows"] == 3
    assert usual.metrics["accuracy_on_unseen_months"] is True
    # Only the reported accuracy, which comes from those months, sees the shock.
    assert after_shock.metrics["mape"] > usual.metrics["mape"] + 20


def test_reported_accuracy_is_the_chosen_configuration_on_the_last_months():
    hist = synthetic_history(48, seed=4, promo_effect=0.8, disruptions=True)
    result = train(hist, TrainingOptions())

    chosen = TrainingOptions(
        engine=result.engine,
        seasonality_mode=result.params["seasonality_mode"],
        use_llm_features=bool(result.regressors),
    )
    on_last_months = backtest(complete_monthly(hist), chosen, result.metrics["holdout_months"])
    assert {k: result.metrics[k] for k in ("mape", "smape", "mae", "rmse", "accuracy")} == {
        k: on_last_months[k] for k in ("mape", "smape", "mae", "rmse", "accuracy")
    }


def test_short_history_says_its_accuracy_is_optimistic():
    result = train(synthetic_history(14, promo_effect=0.8), TrainingOptions())

    assert result.metrics["accuracy_on_unseen_months"] is False
    assert result.metrics["selection_windows"] == 0
    assert result.metrics["mape"] == _selected(result)["mape"]
    assert any("too short to keep the last 2 months out of choosing" in w for w in result.warnings)


def test_a_single_configuration_is_scored_on_the_last_months_without_a_choice():
    hist = synthetic_history(48)
    result = train(hist, TrainingOptions(seasonality_mode="multiplicative", use_llm_features=False))

    assert result.metrics["accuracy_on_unseen_months"] is True
    assert result.metrics["selection_windows"] == 0
    assert len(result.metrics["candidates"]) == 1
    expected = backtest(
        complete_monthly(hist), TrainingOptions(seasonality_mode="multiplicative", use_llm_features=False), 6
    )
    assert result.metrics["mape"] == expected["mape"]
    assert not any("too short" in w for w in result.warnings)


def christmas_history(seed: int = 0) -> pd.DataFrame:
    """A category sold only from 1 November to 24 December, at the same level every year from 2021 to 2024."""
    rng = np.random.default_rng(seed)
    ds = pd.date_range("2021-11-01", "2024-12-01", freq="MS")
    level = np.select([ds.month == 11, ds.month == 12], [1463.0, 2180.0], 0.0)
    y = np.where(level > 0, level + rng.normal(0, 30, len(ds)), 0.0)
    return pd.DataFrame({"ds": ds, "y": y})


def test_a_category_sold_a_few_months_a_year_is_forecast_like_its_last_season():
    hist = christmas_history()
    result = train(hist, TrainingOptions(use_llm_features=False))

    # Prophet, chosen on MAPE, forecast 36% more than last season here (multiplicative, hold-out MAPE 93%).
    assert result.engine == "seasonal_trend"
    assert result.params["requested_engine"] == "auto"
    assert result.metrics["selection_windows"] == 2  # both trained on at least 18 months
    next_season = predict(result.payload, result.regressor_profile, "2025-11-01", 2)["yhat"].to_numpy()
    last_season = hist["y"].to_numpy()[-2:]
    assert np.all(np.abs(next_season / last_season - 1) < 0.1)
    assert result.metrics["accuracy"] > 95  # the hold-out months include November and December 2024
    assert _selected(result)["error"] == min(c["error"] for c in result.metrics["candidates"])
    assert {c["engine"] for c in result.metrics["candidates"]} == {"prophet", "seasonal_trend"}


def test_months_without_sales_count_for_the_units_forecast_in_them():
    """Configurations are compared in units, against the same scale in every window."""
    season = np.array([0, 0, 0, 0, 1500, 2200.0])
    # A: 3 units a month forecast in a window that sold nothing, and 1% out in season.
    a = [compute_metrics(np.zeros(6), np.full(6, 3.0)), compute_metrics(season, season * 1.01)]
    # B: nothing forecast in that window, but 30% out in season.
    b = [compute_metrics(np.zeros(6), np.zeros(6)), compute_metrics(season, season * 1.3)]
    assert a[0]["mape"] is None and a[0]["smape"] == 200  # what used to decide: 100.5% for A against 15% for B

    scale = 300.0
    error_a, error_b = forecasting._mean_metrics(a, scale)["error"], forecasting._mean_metrics(b, scale)["error"]
    assert error_a == round((3 + a[1]["mae"]) / 2 / scale * 100, 3)
    assert error_a < error_b


def test_the_comparison_scale_comes_from_the_months_before_the_last_hold_out():
    hist = synthetic_history(48, seed=5)
    result = train(hist, TrainingOptions(use_llm_features=False, seasonality_mode="additive"))
    scale = float(hist["y"].iloc[:42].mean())
    for candidate in result.metrics["candidates"]:
        options = TrainingOptions(use_llm_features=False, engine=candidate["engine"], seasonality_mode="additive")
        windows = [backtest(complete_monthly(hist).iloc[:end], options, 6) for end in (42, 36, 30)]
        assert candidate["error"] == round(float(np.mean([w["mae"] for w in windows])) / scale * 100, 3)


def test_a_steady_seasonal_series_keeps_its_model(sample_monthly):
    # The sample file's products sell all year round: Prophet with multiplicative seasonality still wins on them.
    result = train(sample_monthly["all products"], TrainingOptions(use_llm_features=False))
    assert (result.engine, result.params["seasonality_mode"]) == ("prophet", "multiplicative")
    assert result.metrics["selection_windows"] == 3
    assert result.metrics["accuracy"] >= 96
    assert len(result.metrics["candidates"]) == 3


@pytest.mark.parametrize("engine", ["prophet", "seasonal_trend"])
def test_an_engine_chosen_explicitly_is_the_only_one_tried(engine):
    result = train(christmas_history(), TrainingOptions(use_llm_features=False, engine=engine))
    assert result.engine == engine
    assert {c["engine"] for c in result.metrics["candidates"]} == {engine}
    modes = ["additive", "multiplicative"] if engine == "prophet" else ["additive"]
    assert [c["seasonality_mode"] for c in result.metrics["candidates"]] == modes


def test_multiplicative_seasonality_asked_for_leaves_out_the_seasonal_trend_engine():
    result = train(christmas_history(), TrainingOptions(use_llm_features=False, seasonality_mode="multiplicative"))
    assert result.engine == "prophet"
    assert [(c["engine"], c["seasonality_mode"]) for c in result.metrics["candidates"]] == [
        ("prophet", "multiplicative")
    ]


def test_prophet_failing_only_on_short_windows_does_not_win_untested(monkeypatch):
    fit = forecasting.ProphetEngine.fit

    def fails_on_short_histories(self, history, regressors):
        if len(history) < 40:
            raise RuntimeError("stan failed")
        return fit(self, history, regressors)

    monkeypatch.setattr(forecasting.ProphetEngine, "fit", fails_on_short_histories)
    result = train(synthetic_history(48), TrainingOptions(use_llm_features=False))
    assert result.engine == "seasonal_trend"
    assert [c["engine"] for c in result.metrics["candidates"]] == ["seasonal_trend"]


@pytest.mark.parametrize("months", [13, 15, 24, 30])
def test_short_histories_compare_prophet_only(months):
    # Their windows train the seasonal-trend engine on less than 18 months, where it is a trend line.
    result = train(synthetic_history(months), TrainingOptions(use_llm_features=False))
    assert result.engine == "prophet"
    assert {c["engine"] for c in result.metrics["candidates"]} == {"prophet"}


def test_without_prophet_only_the_seasonal_trend_engine_is_compared(monkeypatch):
    monkeypatch.setattr(forecasting, "prophet_available", lambda: False)
    result = train(synthetic_history(48), TrainingOptions())
    assert result.engine == "seasonal_trend"
    assert [(c["engine"], c["use_llm_features"]) for c in result.metrics["candidates"]] == [
        ("seasonal_trend", True),
        ("seasonal_trend", False),
    ]


# ------------------------------------------------------------ prediction interval


@pytest.fixture(scope="module")
def sample_monthly(shipped_sample_csv) -> dict[str, pd.DataFrame]:
    """Monthly units of the sample file shipped with the app, for all products and three of its categories."""
    frame = parse_sales_csv(shipped_sample_csv).frame
    category = frame["category"].str.lower()
    scopes = {"all products": frame}
    # The file spells each category several ways, such as GROCERY, Groceries and grocery.
    scopes |= {name: frame[category.str.startswith(name[:4].lower())] for name in ("Apparel", "Electronics", "Grocery")}
    return {
        name: pd.DataFrame({"ds": months.index.to_timestamp(), "y": months.to_numpy(dtype=float)})
        for name, months in (
            (name, rows.groupby(rows["date"].dt.to_period("M"))["units"].sum()) for name, rows in scopes.items()
        )
    }


def _forecast(result, start, horizon: int, width: float = 0.8, calibrated: bool = True) -> pd.DataFrame:
    calibration = result.params["interval_calibration"] if calibrated else None
    return predict(result.payload, result.regressor_profile, start, horizon, width, calibration, result.training_end)


@pytest.mark.parametrize("engine", ["prophet", "seasonal_trend"])
def test_the_interval_holds_the_actual_sales_as_often_as_it_says(engine, sample_monthly):
    # Rolling back-tests: train at every third month from the 24th and forecast the next six months. The engines' own
    # 80% intervals held the actual sales in 26-69% of these months.
    np.random.seed(0)  # Prophet draws its own interval at random
    every = []
    for name, history in sample_monthly.items():
        inside = []
        for cut in range(24, len(history) - 5, 3):
            result = train(history.iloc[:cut], TrainingOptions(use_llm_features=False, engine=engine))
            actual = history["y"].iloc[cut : cut + 6].to_numpy()
            out = _forecast(result, history["ds"].iloc[cut], 6)
            inside += list((out["yhat_lower"] <= actual) & (actual <= out["yhat_upper"]))
        assert np.mean(inside) >= 0.7, name
        every += inside
    assert np.mean(every) <= 0.92  # not so wide that it says nothing


def test_the_interval_widens_with_the_distance_from_the_data():
    result = train(synthetic_history(48), TrainingOptions(use_llm_features=False, engine="seasonal_trend"))
    assert result.training_end == pd.Timestamp("2023-12-01")

    def relative_width(month: str) -> float:
        out = _forecast(result, month, 1)
        return float((out["yhat_upper"] - out["yhat_lower"]).iloc[0] / out["yhat"].iloc[0])

    assert relative_width("2028-12-01") > 2.5 * relative_width("2024-01-01")


def test_a_wider_interval_asked_for_is_wider():
    result = train(synthetic_history(48), TrainingOptions(use_llm_features=False, engine="seasonal_trend"))
    spans = [
        (out["yhat_upper"] - out["yhat_lower"]).to_numpy()
        for out in (_forecast(result, "2024-01-01", 12, w) for w in (0.8, 0.9, 0.95))
    ]
    assert (spans[0] < spans[1]).all() and (spans[1] < spans[2]).all()


def test_the_interval_is_never_narrower_than_the_engines_own():
    result = train(synthetic_history(48), TrainingOptions(use_llm_features=False, engine="seasonal_trend"))
    own = _forecast(result, "2024-01-01", 12, calibrated=False)
    calibrated = _forecast(result, "2024-01-01", 12)
    assert calibrated["yhat"].tolist() == own["yhat"].tolist()
    assert (calibrated["yhat_lower"] <= own["yhat_lower"]).all() and (
        calibrated["yhat_upper"] >= own["yhat_upper"]
    ).all()
    assert (calibrated["yhat_upper"] - calibrated["yhat_lower"]).sum() > (own["yhat_upper"] - own["yhat_lower"]).sum()


def test_too_few_back_test_months_keep_the_engines_interval():
    # Ten months leave two back-test months, too few to say how large the errors are.
    result = train(synthetic_history(10), TrainingOptions(use_llm_features=False, engine="seasonal_trend"))
    assert result.params["interval_calibration"] is None
    assert _forecast(result, "2020-11-01", 3).equals(_forecast(result, "2020-11-01", 3, calibrated=False))


def test_back_tests_on_less_than_two_years_are_left_out_of_the_interval():
    # 36 months: the back-tests trained on 24 and 30 months are used, the one trained on 18 is not.
    result = train(synthetic_history(36), TrainingOptions(engine="seasonal_trend"))
    assert result.metrics["holdout_months"] == 6 and result.metrics["selection_windows"] == 2
    assert result.params["interval_calibration"]["errors"] == 12
