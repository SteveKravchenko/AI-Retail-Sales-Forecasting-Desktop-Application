# Architecture

Retail Sales Forecasting has two processes: a WPF desktop client and a local Python service. They talk over HTTP on
`127.0.0.1`. Machine learning lives in Python, where Prophet and GPT-2 are at home, and the user interface lives in
.NET, which gives a native Windows experience. MySQL holds everything that must survive a restart.

```mermaid
flowchart LR
    subgraph PC["Windows PC"]
        subgraph Desktop["RetailSalesForecasting.exe (.NET 8 WPF)"]
            Views["Views & themes"] --> VMs["View models<br/>(RetailForecast.Core)"]
            VMs --> Client["ForecastApiClient"]
            VMs --> Export["Exporters<br/>xlsx / csv / png / pdf"]
            Manager["BackendProcessManager"]
        end
        subgraph Service["RetailForecastApi.exe (Python / FastAPI)"]
            API["REST API /api/v1"] --> Ingest["CSV ingestion"]
            Ingest --> GPT["GPT preprocessing<br/>(GPT-2 built in)"]
            API --> Train["Model training<br/>(Prophet, back-testing)"]
            API --> Forecast["Forecasting"]
        end
        Manager -- "starts / stops" --> Service
        Client -- "HTTP JSON" --> API
        Local["Ollama / LM Studio<br/>(gpt-oss)"]
    end
    Service -- "SQLAlchemy / PyMySQL" --> DB[("MySQL 8")]
    GPT -. "optional, chat API" .-> Local
    GPT -. "optional, HTTPS + API key" .-> OpenAI["OpenAI API<br/>(latest GPT models)"]
```

## Desktop client

| Project | Responsibility |
|---|---|
| `RetailForecast.Core` (`net8.0`) | API client, settings, backend launcher, status, view models, chart builder (OxyPlot), exporters (ClosedXML, SkiaSharp). No WPF references, so the whole library is unit tested on Linux. |
| `RetailForecast.Desktop` (`net8.0-windows`) | WPF views, light/dark resource dictionaries, icon geometries, controls (month picker, drop-down button), converters, Windows services (file dialogs, DPAPI, theme switching). |

**MVVM.** Each sidebar page is a view model implementing `IPageViewModel`: Dashboard, Upload, TrainModel, Forecast,
History, Settings and About. `MainWindow` maps each one to its view with a `DataTemplate`. `MainViewModel` owns
navigation, the *Ready* indicator, the footer status and a health check every 15 seconds. The view models share a
`Workspace` (datasets, active dataset and model, forecast options) and a `StatusService` (busy state and the
footer message; success messages clear themselves, errors stay).

**Dependency injection.** `App.xaml.cs` builds a `Microsoft.Extensions.DependencyInjection` container. Every
Windows-specific piece sits behind an interface (`IDialogService`, `IThemeService`, `ISecretProtector`,
`IShellService`), so tests can swap them for fakes.

**Starting the service.** `BackendProcessManager.EnsureRunningAsync` first checks whether a service already answers
at the configured URL. If none does, it looks for `backend\RetailForecastApi.exe` next to the app, or, in a
development checkout, `backend/run_server.py` in a parent folder. It starts that process hidden and redirects its
output to `backend-console.log`, then polls `/api/v1/health` until the service is ready (90 s timeout, failing early
if the process exits). It passes `RSF_DATA_DIR`, turns on the GPT warm-up, passes the GPT
choice from Settings (`RSF_LLM_PROVIDER`, `RSF_OPENAI_*`, with the API key decrypted with DPAPI) and, when the user
enabled it, passes the MySQL connection from Settings, decrypting the password the same way. The process is stopped when the app exits. A
named mutex keeps a second copy of the app from starting another service.

**Themes.** `Light.xaml` and `Dark.xaml` define the same `Color.*` and `Brush.*` keys. Views use
`DynamicResource`, so switching themes swaps one merged dictionary at run time. The chart is rebuilt with the
matching palette, and the window title bar follows through `DwmSetWindowAttribute`. A unit test checks that both
themes define exactly the same keys.

## Forecasting service

```
backend/app/
  main.py               create_app(): logging, database, GPT preprocessor, routes, error handlers
  config.py             Settings (RSF_* environment variables / .env)
  api/routes.py         REST endpoints (see api.md)
  services/
    csv_ingest.py       encoding, delimiter, header mapping, date/number parsing, validation
    workbook.py         first sheet of an Excel workbook (.xlsx) as text cells for csv_ingest
    llm_preprocessor.py GPT-2 encoder, column mapping, category merging, note classification
    gpt_preprocessor.py the same steps answered by a GPT chat model, with GPT-2 as the fallback
    gpt_client.py       OpenAI-compatible chat client: JSON answers, retries, model list
    dataset_service.py  upload pipeline -> sales_records + monthly_sales
    forecasting.py      Prophet and seasonal-trend engines, back-testing, model selection
    model_service.py    training orchestration and persistence
    forecast_service.py forecast generation and history
    settings_service.py server-side settings stored in MySQL
  models.py             SQLAlchemy ORM (MySQL 8, also SQLite for tests)
```

### Upload pipeline

```mermaid
flowchart TD
    A["CSV bytes"] --> B["Detect encoding<br/>(UTF-8/BOM, UTF-16/BOM, cp1252, Latin-1)"]
    B --> C["Sniff delimiter<br/>, ; tab |"]
    C --> D["Map headers to fields<br/>synonyms → fuzzy match → GPT match,<br/>checked against column contents"]
    D --> E["Parse dates and numbers<br/>(ISO/US/EU, currencies, separators)"]
    E --> F["Drop invalid rows<br/>(counted as warnings)"]
    F --> G["GPT: merge category spellings"]
    F --> H["GPT: classify store notes<br/>promotion / disruption / holiday / other"]
    G --> I["sales_records"]
    H --> I
    I --> J["monthly_sales per scope<br/>units, revenue, promo_intensity, disruption_intensity"]
```

### GPT preprocessing

The preprocessing language model is chosen by `RSF_LLM_PROVIDER`. With `gpt2` (the default) the built-in GPT-2 does
the work as described next. With `openai`, a current GPT model does it through a chat API (see
[A GPT model through a chat API](#a-gpt-model-through-a-chat-api)), and GPT-2 stands by. Either way the
deterministic retail lexicon runs alongside, and the string rules for categories apply first.

#### GPT-2 (built in)

GPT-2 is used as a **semantic text encoder**, not as a text generator. Each short text (a header, a category label,
a store note) is embedded as the mean of the hidden states of GPT-2's middle layers (6 to 8). Raw GPT-2 vectors are
dominated by a few dimensions, so they are standardised against a reference corpus of retail phrases before cosine
similarity is used. The embeddings drive three steps:

1. **Column mapping.** Headers with no dictionary match (for example "Qty Shipped" or "Txn Day") are compared with
   descriptions of the canonical fields. While the date or units is still missing, the only column left that the
   content fallback could read as it is not given to a text field such as the category. A header made only of words
   for a store, place, period or trading partner ("Store", "Week No", "Supplier Name") is not compared at all,
   because the closest field always wins and such a column would become the category.
2. **Category normalisation.** Labels are first grouped by a normalised key (case, punctuation, "&" vs "and",
   plurals). Then abbreviations, typos and semantic near-duplicates ("Electronics", "ELEC.", "electronic") are
   merged using GPT-2 similarity and character overlap. Each group is shown under its most frequent spelling.
3. **Store-note events.** Notes are scored against prototype phrases for each event type. A deterministic retail
   lexicon is combined with the GPT-2 scores, with margins to avoid false positives on neutral notes.

The share of each month's records flagged as promotion or disruption becomes `promo_intensity` and
`disruption_intensity` in `monthly_sales`. If `torch`, `transformers` or the weights are missing, the service logs
why and uses the lexicon alone, so uploads never fail because of GPT-2.

#### A GPT model through a chat API

GPT-2 can only embed text, so its steps compare vectors with prototype phrases. A current GPT model reads the text
and answers the question itself. `GptPreprocessor` (`services/gpt_preprocessor.py`) asks it through the OpenAI Chat
Completions API, which OpenAI, Ollama and LM Studio all offer (`services/gpt_client.py`). Every answer must be JSON
that follows a fixed schema (`response_format: json_schema`). Servers that do not support schemas get `json_object` with the schema in the
prompt.

1. **Column mapping.** A header that the dictionary does not know is sent with the field descriptions. The model
   answers with a field, or "none", and its certainty (high, medium or low: confidence 0.9, 0.75 or 0.6). The column
   contents must still agree.
2. **Category normalisation.** Up to three spellings of each category group go out in one request. The model returns
   the groups that name the same department; the prompt forbids merging broader or narrower categories ("Toys"
   and "Toys & Games"). The answer decides the pairs that the string rules leave open.
3. **Store-note events.** Distinct notes go out in batches of 40, at most four requests at a time, each note cut
   to 300 characters. The model labels every note, and its label overrules a keyword hit, so "No discount this
   week" is *other*. Where the model and the lexicon agree, confidence is 0.95.

Only column headers, distinct notes and category names leave the service; sales figures, products and dates do not.
Answers are cached, so a repeated note or header is asked once. Requests are retried on `429` and `5xx`, honouring
`Retry-After`. At start-up the warm-up checks with `GET /models` that the server offers the model. If the server
cannot be reached, the work goes to GPT-2. If the key is refused, the model is unknown or the account has no credit,
no further requests are sent. `/health` reports the model, the server and the fallback.

On the sample file, gpt-oss-20b and GPT-2 produce the same labels, merges and columns, so the models are the same.
In the live tests (`pytest -m gpt_live`), gpt-oss-20b labels notes such as "No discount this week" (*other*) and "Two
for one on pasta sauces" (*promotion*) correctly; GPT-2 does not.

### Training and model selection

```mermaid
flowchart LR
    S["Monthly series<br/>(gaps filled with 0,<br/>unfinished first and last<br/>months left out)"] --> H["Set aside the hold-out<br/>(last ≤ 6 months)"]
    H --> C1["Prophet additive"]
    H --> C2["Prophet multiplicative"]
    H --> C3["seasonal-trend engine"]
    C1 & C2 & C3 --> E["each with and without<br/>event regressors"]
    E --> M["Average units missed per month<br/>(% of mean monthly sales)<br/>on up to 3 rolling windows before it"]
    M --> B["Best configuration"]
    B --> A["Score it on the hold-out<br/>→ reported accuracy"]
    A --> R["Refit on full history → trained_models"]
```

- Exports are often made mid-month. `find_unfinished_month` compares the last month with the six before it and leaves it
  out of training and back-testing when another sale was due before the month ended and its sales stop earlier in the
  month than usual. The dates of the whole file decide, not those of one category, and files with one date per month are
  never affected.
- Exports such as "the last two years" often start mid-month too. `find_unfinished_first_month` is the mirror image: it
  compares the first month with the six after it and leaves it out when an earlier sale was due after the month began
  and its sales start later in the month than usual. When those six months usually have a single date, each row is a
  month's total, so the first month is kept whatever day it is dated.
- The candidates are Prophet models with additive and with multiplicative yearly seasonality (fewer Fourier terms, or
  none, for short histories), no weekly or daily seasonality, and changepoint prior 0.05, and the seasonal-trend
  engine: ordinary least squares on a linear trend and 11 month-of-year terms (from 18 months of history; a trend line
  on fewer). Each is tried with and without the store-note events, whose two intensities are added as extra
  regressors. The seasonal-trend engine is compared only when every window trains it on at least 18 months, so with
  about three years of history or more; on less it would be judged as a trend line. Its seasonality is additive, so it
  is left out when multiplicative seasonality is asked for, and an engine chosen explicitly is the only one tried. A
  Prophet configuration that could not be fitted in a window fell back to the seasonal-trend engine there, so it is left
  out of the comparison, with a warning, rather than win on borrowed scores.
- The seasonal-trend engine matters for products sold only a few months a year. For a category sold only in November
  and December at the same level for four years (`christmas_history` in the tests), the comparison on MAPE chose
  multiplicative Prophet in six runs with different random noise; it forecast the next season 6% to 37% above the
  last one, with a hold-out accuracy of 7% to 94%. The seasonal-trend engine, chosen now in all six, forecast within
  about 5% (95% to 99.6% accuracy).
- The last hold-out months (up to 6) are set aside first. The candidates are back-tested on up to three rolling windows
  of the same length just before them, each with at least a year and a half of history to train on when there is room
  for two such windows, or a year otherwise. On less than 18 months the seasonal-trend engine has no month-of-year terms
  and Prophet fits the year with half its terms, so shorter windows judge models unlike the final one.
- The candidates are compared on their mean absolute error in the windows as a percentage of the mean monthly sales
  before the hold-out, the same scale in every window. Comparing MAPE, as version 1.1 did, left out months without
  sales, and a window in which nothing sold fell back to sMAPE, which is 200% for any forecast above zero, so a few
  units forecast in the off-season decided the choice. The lowest average error wins; ties go to Prophet, then to event
  features. The best configuration *without* event features is stored as the `baseline`, so the app can show how much
  the preprocessing helped on those windows (`llm_improvement_pct`).
- The winner is then fitted on everything before the hold-out and scored on it. That is the reported accuracy, MAPE,
  MAE and RMSE: the hold-out months played no part in the choice, so picking the best of six does not flatter the
  number. Scoring every candidate on the hold-out and reporting the best, as version 1.1 did, made accuracy look
  better than buyers would see. With less history than one rolling window needs (about 18 months by default), the
  candidates are compared on the hold-out itself, `accuracy_on_unseen_months` is false and a warning says so.
- The back-tests are independent, so they run on four threads; most of their time is spent waiting for CmdStan.
  They skip Prophet's prediction intervals, which they do not use.
- Each back-test also records every month's error as a share of its forecast (of a tenth of the mean monthly sales,
  if more). The chosen configuration's errors, from the windows trained on at least two years, or on as many months
  as the last hold-out's model when the history is shorter, are stored in the model's `params` as
  `interval_calibration`: their root mean square, how many there are, the hold-out length and the mean monthly sales.
  Back-tests on less history fit the yearly season with fewer terms, or none, and make far larger errors than the
  final model.
- For future months, `promo_intensity` follows each calendar month's historical average, because promotions are
  largely seasonal and planned. `disruption_intensity` is assumed to be zero.
- The fitted model is serialised with `prophet.serialize.model_to_json` and stored in MySQL, so forecasts need no
  retraining. If Prophet cannot fit a series, the seasonal-trend engine is used instead and a warning is recorded.

On the sample data the event features lower the back-tested error in five of the six categories, for example by 25.0%
for Electronics, whose model reaches a MAPE of 3.24% on the hold-out. For all products together they do not (an error
of 4.13% with them against 3.85% without), so that model is multiplicative Prophet without them and reaches a MAPE of
3.47% (96.5% accuracy) on the hold-out. The seasonal-trend engine is not chosen for any of them: its products sell
all year round. Training on the sample data takes about 1.3 s on two CPU cores, against about 0.9 s when
every candidate was scored on the hold-out.

### Forecasting

`POST /forecasts` loads the newest model for the dataset and scope (or a given `model_id`) and predicts the
requested months with the model's prediction interval. The engines' own intervals are far narrower than their errors
(Prophet's "80%" interval held the actual sales in about a quarter of the months in rolling back-tests on the sample
data), so each half of the interval is widened to t x RMS x the forecast (at least a tenth of the mean monthly sales),
where RMS comes from `interval_calibration` and t is Student's t quantile for the interval width, with one degree of
freedom per back-test error. Beyond the hold-out length it grows with the square root of the months ahead divided by
that length. It is never narrower than the engine's own, and a model without `interval_calibration`, from an earlier
version or with fewer than three back-test errors, keeps the engine's. Predictions are clipped at zero, rounded to
whole units and stored as `forecasts` and `forecast_points`. When a forecast is read back, the service adds the latest
months of history from `monthly_sales`, so the chart can be redrawn.

## Database

```mermaid
erDiagram
    datasets ||--o{ sales_records : contains
    datasets ||--o{ monthly_sales : "aggregated into"
    datasets ||--o{ trained_models : "trains"
    trained_models ||--o{ forecasts : "produces"
    datasets ||--o{ forecasts : ""
    forecasts ||--o{ forecast_points : "has"
    app_settings
```

| Table | Contents |
|---|---|
| `datasets` | One row per upload: file details, row counts, period, column mapping, preprocessing summary (JSON), warnings |
| `sales_records` | Clean rows: date, product, normalised category, units, revenue, note, event label and its confidence |
| `monthly_sales` | Monthly totals per dataset and scope ('' = all products, or a category) with the event intensities |
| `trained_models` | Serialised model, parameters, metrics (incl. candidates and baseline), regressor profile |
| `forecasts` / `forecast_points` | Forecast header (period, horizon, total, accuracy) and one row per month with bounds |
| `app_settings` | Server-side settings (GPT preprocessing on/off, defaults) as key/value pairs |

Deleting a dataset cascades to its records, monthly series, models and forecasts. The SQLAlchemy models create the
schema automatically. `backend/sql/schema.mysql.sql` is the same schema as hand-written DDL.

## Error handling

Service errors are returned as `{"detail": "..."}` with a meaningful HTTP status: 404 for something that does not
exist, 409 for a conflict, 413 for a file that is too large, 422 for an unreadable CSV, invalid options or not enough
history, and 503 when the database is unavailable. That includes a database lost while the service runs: when a
request fails with a connection error, `Database.session()` connects again to tell a lost database from a bad query,
answers 503 with the driver's message and marks the database not ready, so `/health` agrees and the next request
sets it up again (at most every five seconds) once it is back. The desktop client shows `detail` in the footer and, for
actions the user started, in a message box. Unexpected exceptions in the desktop app are logged to
`desktop.log` and shown once, without closing the app.
