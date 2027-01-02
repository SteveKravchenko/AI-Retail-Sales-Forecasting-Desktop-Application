# REST API

The forecasting service exposes a JSON API under `/api/v1`. The desktop app is its only client in production, but
the API is complete enough to script uploads and forecasts. While the service runs, interactive documentation
(OpenAPI / Swagger UI) is available at `http://127.0.0.1:8000/docs`.

- Field names are `snake_case`. Dates are ISO `YYYY-MM-DD`, and months are the first day of the month.
- Errors return an HTTP status and `{"detail": "message"}`. For invalid request bodies (422), `detail` is FastAPI's
  list of validation errors.
- Requests addressed to an unknown host name, or sent by a web page on another site (an `Origin` header that is not
  one of the service's own addresses), get `403`. See `RSF_ALLOWED_HOSTS` in the [installation guide](installation.md).

| Method | Path | Purpose |
|---|---|---|
| GET | [`/health`](#get-health) | Service, database and GPT status |
| POST | [`/datasets`](#post-datasets) | Upload a CSV |
| GET | `/datasets` | List datasets (newest first) |
| GET | `/datasets/{id}` | Dataset details incl. column mapping, preprocessing summary, warnings |
| GET | [`/datasets/{id}/monthly?scope=`](#get-datasetsidmonthly) | Monthly series for all products (`scope=`) or one category |
| DELETE | `/datasets/{id}` | Delete a dataset with its models and forecasts |
| POST | [`/models/train`](#post-modelstrain) | Train a model |
| GET | `/models?dataset_id=` | List models |
| GET | `/models/{id}` | Model details |
| DELETE | `/models/{id}` | Delete a model and its forecasts |
| POST | [`/forecasts`](#post-forecasts) | Generate a forecast |
| GET | `/forecasts?dataset_id=&limit=50&offset=0` | Forecast history (`{"items": [...], "total": n}`) |
| GET | `/forecasts/{id}` | Forecast with points, model metrics and recent history |
| GET | [`/forecasts/{id}/export.csv`](#get-forecastsidexportcsv) | Forecast as CSV |
| DELETE | `/forecasts/{id}` | Delete a forecast |
| GET / PUT | [`/settings`](#get--put-settings) | Server-side settings |
| GET | `/dashboard/summary` | Counts and the latest dataset, model and forecast |
| POST | [`/preprocessing/classify-notes`](#post-preprocessingclassify-notes) | Classify store notes with the GPT model |

## GET /health

```json
{
  "status": "ok",
  "version": "1.1.0",
  "app_name": "Retail Sales Forecasting",
  "database": { "connected": true, "engine": "MySQL", "version": "8.0.46", "error": null },
  "llm": {
    "enabled": true, "engine": "gpt2", "provider": "gpt2", "model": "models/gpt2",
    "server": null, "fallback": null, "loaded": true, "error": null
  },
  "forecasting_engine": "prophet",
  "prophet_version": "1.6.0",
  "server_time": "2026-12-16T14:36:37.268943Z"
}
```

`/health` answers 200 whenever the service runs. When MySQL cannot be reached, `status` is `"degraded"` and
`database.connected` is `false`, with the reason in `error`.

`llm.engine` is the engine the next upload will use: `"gpt2"`, `"gpt"` or `"lexicon"`. It is `"lexicon"` when GPT
preprocessing is switched off or GPT-2 could not be loaded. Only switching it off makes `enabled` `false`; when GPT-2
could not be loaded, `provider` stays `"gpt2"` and `error` gives the reason, such as packages that could not be
imported. With `RSF_LLM_PROVIDER=openai` the service uses a GPT
model through an OpenAI-compatible API, and `llm` looks like this:

```json
{
  "enabled": true, "engine": "gpt", "provider": "openai", "model": "gpt-oss:20b",
  "server": "localhost:11434", "fallback": "gpt2", "loaded": true, "error": null
}
```

`loaded` is `true` once the server has confirmed that it offers the model. When the server cannot be reached or
refuses the request, `engine` falls back to `fallback` (`"gpt2"`, or `"lexicon"` without GPT-2) and `error` gives
the reason. `/health` never waits for the GPT server or for GPT-2 to load.

## POST /datasets

`multipart/form-data` with:

| Field | Required | Description |
|---|---|---|
| `file` | yes | `.csv`, `.tsv`, `.txt` or an Excel workbook (`.xlsx`), up to `RSF_MAX_UPLOAD_MB` (50 MB) |
| `name` | no | Display name (default: file name without extension) |
| `column_mapping` | no | JSON object overriding detection, e.g. `{"date": "Day", "units": "Qty"}` |

```bash
curl -F "file=@sample-data/historical_sales_data.csv" http://127.0.0.1:8000/api/v1/datasets
```

Of a workbook, the first visible sheet is read, and the warnings name it when there are others. Cells that Excel holds
as dates or numbers are read as they are; values typed as text are read like a CSV file's. Then
`preprocessing.sheet` names the sheet, and `preprocessing.delimiter` and `preprocessing.encoding` are `null`.
Password-protected workbooks, Excel 97-2003 files (`.xls`) and damaged workbooks are refused with `422` and a message
that says how to save the file instead.

Returns `201` with the dataset details:

```json
{
  "id": 1,
  "name": "historical_sales_data",
  "original_filename": "historical_sales_data.csv",
  "size_bytes": 2171519,
  "row_count": 40907,
  "rejected_rows": 6,
  "product_count": 28,
  "category_count": 6,
  "date_min": "2021-01-01",
  "date_max": "2024-12-31",
  "total_units": 992743.0,
  "month_count": 48,
  "created_at": "2026-12-16T14:32:25",
  "column_mapping": { "date": "Order Date", "units": "Units Sold", "revenue": "Revenue ($)", "...": "..." },
  "preprocessing": { "engine": "gpt2", "...": "column detection, category merges, note labels" },
  "warnings": ["3 row(s) skipped because the date could not be parsed.", "..."],
  "categories": ["Apparel", "Electronics", "..."],
  "next_forecast_month": "2025-01-01"
}
```

`next_forecast_month` is the first month that still needs a forecast: the month after `date_max`, or the month of
`date_max` itself when its sales stop partway through and training leaves it out (see
[POST /models/train](#post-modelstrain)).

`preprocessing.engine` names what preprocessed the file: `"gpt"` (then `preprocessing.model` names the GPT model,
for example `"gpt-oss:20b"`), `"gpt2"` or `"lexicon"`. In `preprocessing.column_mapping_methods`, a column matched
by the language model shows as `"gpt"` or `"gpt2"`; the other methods are `"synonym"`, `"fuzzy"`, `"content"` and
`"override"`.

Errors: `422` when the file cannot be parsed, has no date or units column, or is not a CSV/TSV/TXT file; `413` when
it is too large.

## GET /datasets/{id}/monthly

```json
{
  "dataset_id": 1,
  "scope": "",
  "points": [
    { "month": "2021-02-01", "units": 11147.0, "revenue": 221277.0, "record_count": 784,
      "promo_intensity": 0.045918, "disruption_intensity": 0.0, "holiday_intensity": 0.178571 }
  ]
}
```

The intensities are the share of the month's records whose store note was classified as that event.

## POST /models/train

```json
{
  "dataset_id": 1,
  "scope": "",
  "use_llm_features": true,
  "holdout_months": null,
  "seasonality_mode": "auto",
  "changepoint_prior_scale": 0.05,
  "engine": "auto"
}
```

Only `dataset_id` is required. `scope` is `""` for all products or a category name. `use_llm_features` defaults to
the server setting. `holdout_months` (1 to 24) defaults to up to 6 months. `seasonality_mode` is `auto`, `additive` or
`multiplicative`. `engine` is `auto`, `prophet` or `seasonal_trend`.

Returns `201`:

```json
{
  "id": 1,
  "dataset_id": 1,
  "scope": "Electronics",
  "engine": "prophet",
  "status": "trained",
  "use_llm_features": true,
  "metrics": {
    "accuracy": 96.76, "mape": 3.236, "smape": 3.157, "mae": 118.589, "rmse": 137.67,
    "holdout_months": 6,
    "accuracy_on_unseen_months": true,
    "selection_windows": 3,
    "candidates": [
      { "engine": "prophet", "seasonality_mode": "additive", "use_llm_features": true, "mape": 12.143, "smape": 11.373, "error": 12.33 },
      { "engine": "prophet", "seasonality_mode": "multiplicative", "use_llm_features": true, "mape": 6.665, "smape": 6.398, "error": 6.629 },
      { "engine": "seasonal_trend", "seasonality_mode": "additive", "use_llm_features": true, "mape": 9.561, "smape": 9.111, "error": 9.748 },
      { "engine": "prophet", "seasonality_mode": "additive", "use_llm_features": false, "mape": 11.17, "smape": 10.355, "error": 10.9 },
      { "engine": "prophet", "seasonality_mode": "multiplicative", "use_llm_features": false, "mape": 9.201, "smape": 8.878, "error": 8.833 },
      { "engine": "seasonal_trend", "seasonality_mode": "additive", "use_llm_features": false, "mape": 10.643, "smape": 9.961, "error": 10.509 }
    ],
    "baseline": { "accuracy": 90.8, "mape": 9.201, "mae": 245.385, "rmse": 276.581, "smape": 8.878, "error": 8.833 },
    "llm_improvement_pct": 24.95,
    "regressors": ["promo_intensity", "disruption_intensity"]
  },
  "params": { "seasonality_mode": "multiplicative", "interval_width": 0.8, "holdout_months": 6, "...": "..." },
  "training_start": "2021-01-01",
  "training_end": "2024-12-01",
  "training_months": 48,
  "duration_ms": 1310,
  "warnings": []
}
```

The configurations in `candidates` are compared on `selection_windows` periods of `holdout_months` months each, the
ones just before the last `holdout_months` months; their `mape` and `smape` are averages over those periods, and so
are `baseline` (the best configuration without store-note events) and `llm_improvement_pct`. With `engine` set to
`auto`, the candidates are Prophet with each seasonality mode asked for and the seasonal-trend engine (left out when
`seasonality_mode` is `multiplicative`), each with and without store-note events; an engine set explicitly is the only
one tried. The seasonal-trend engine is compared only when every period trains it on at least 18 months, and a
Prophet configuration that could not be fitted in a period is left out, with a warning. The one with the lowest
`error` is trained, and a tie keeps Prophet: `error` is the mean absolute error of the periods as a percentage of the
mean monthly sales before the last `holdout_months` months (of the whole history when it is too short to keep them
out), so every period counts in units, including one in which nothing sold (where MAPE is undefined and sMAPE is 200%
for any forecast above zero). The model's `engine` says which engine was trained. The error measures at the
top of `metrics` (`accuracy`, `mape`, `smape`, `mae`, `rmse`) are those of the selected configuration on the last
`holdout_months` months, which played no part in choosing it, so `accuracy_on_unseen_months` is `true`. When the
history is too short for a comparison period with a year of history before it, the configurations are compared on the
last months themselves: `selection_windows` is `0`, `accuracy_on_unseen_months` is `false` and `warnings` says the
accuracy is likely optimistic. With a single configuration (one engine and one seasonality mode to try, without
events) there is nothing to choose: `selection_windows` is `0` and the accuracy still comes from the last months.
Models trained by earlier versions have neither field; their candidates were compared on the last months. Models
trained before the seasonal-trend engine was compared have candidates without `engine` and `error`: they were Prophet
configurations compared on MAPE.

A last month whose sales stop well before it ends is left out: `training_end` is then the month before, and `warnings`
says which month was left out and why. Likewise, a first month whose sales start well after it begins is left out, and
`training_start` is then the month after. The same text is in the dataset's `warnings`.

`422` when the dataset or category has fewer than 6 months of history, not counting a month that was left out.

## POST /forecasts

```json
{ "dataset_id": 1, "scope": "", "start_year": 2025, "start_month": 1, "horizon_months": 12 }
```

`horizon_months` must be 3, 6 or 12. The newest model for the dataset and scope is used, or pass `model_id` for a
specific one. The start month must not be before the training data, nor more than a few years beyond it.

Returns `201`:

```json
{
  "id": 3,
  "dataset_id": 1,
  "model_id": 1,
  "scope": "",
  "start_month": "2025-01-01",
  "end_month": "2025-12-01",
  "horizon_months": 12,
  "total_predicted": 334659.0,
  "engine": "prophet",
  "accuracy": 97.36,
  "mape": 2.645,
  "interval_width": 0.8,
  "points": [
    { "month": "2025-01-01", "predicted": 19224.0, "lower": 18910.0, "upper": 19538.0, "actual": null }
  ],
  "model_metrics": { "...": "as in /models/train" },
  "history": [ { "month": "2024-01-01", "units": 16914.0 } ]
}
```

`interval_width` is the prediction interval that `lower` and `upper` cover, from the model's training: `0.95` means
sales are expected to fall between them in 95% of months. It is the `interval_width` setting at the time the model
was trained, and `0.8` for a model that did not record one. The bounds are set from the errors the model made in its
back-tests, which its `params.interval_calibration` describes, and widen beyond the months those back-tests reached; a
model without `interval_calibration` uses the forecasting engine's own interval.

`actual` is filled in when the dataset contains sales for that month. This lets you compare a back-dated forecast
with what really happened. `history` and `actual` cover only the months the model was trained on: a first or last
month that was left out of training has neither, because its units are only part of the month's sales. The same holds
for the CSV export below and for forecasts saved by earlier versions.

## GET /forecasts/{id}/export.csv

```
Month,Predicted Sales (Units),Lower Bound,Upper Bound,Actual Sales (Units)
2025-01,19224,18910,19538,
2025-02,18768,18449,19049,
```

## GET / PUT /settings

```json
{ "llm_enabled": true, "default_horizon_months": 3, "interval_width": 0.8, "history_months_in_chart": 12 }
```

`PUT` accepts any subset of these fields. `interval_width` must be between 0.5 and 0.99 and applies to models trained
afterwards. `history_months_in_chart` (3 to 60) is the number of history months included in forecast responses.

## POST /preprocessing/classify-notes

Classifies store notes without uploading a file. This is useful to see what the GPT model makes of your notes.

```json
{ "notes": ["Spring clearance -30%", "Out of stock, DC delayed", "Black Friday weekend", "Price check completed"] }
```

```json
{
  "engine": "gpt2",
  "results": [
    { "note": "Spring clearance -30%", "label": "promotion", "confidence": 0.95, "source": "lexicon+gpt2" },
    { "note": "Out of stock, DC delayed", "label": "disruption", "confidence": 0.95, "source": "lexicon+gpt2" },
    { "note": "Black Friday weekend", "label": "promotion", "confidence": 0.8, "source": "lexicon+gpt2" },
    { "note": "Price check completed", "label": "other", "confidence": 0.6, "source": "gpt2" }
  ]
}
```
