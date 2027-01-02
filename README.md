# AI Retail Sales Forecasting

[![Version 1.1.0](https://img.shields.io/badge/version-1.1.0-2563eb)](CHANGELOG.md#110---2026-12-19)
[![Backend CI](https://github.com/SteveKravchenko/AI-Retail-Sales-Forecasting-Desktop-Application/actions/workflows/backend.yml/badge.svg)](https://github.com/SteveKravchenko/AI-Retail-Sales-Forecasting-Desktop-Application/actions/workflows/backend.yml)
[![Desktop CI](https://github.com/SteveKravchenko/AI-Retail-Sales-Forecasting-Desktop-Application/actions/workflows/desktop.yml/badge.svg)](https://github.com/SteveKravchenko/AI-Retail-Sales-Forecasting-Desktop-Application/actions/workflows/desktop.yml)

A Windows desktop application that helps retail buyers plan stock. Upload a CSV export or Excel workbook of past
sales, train a forecasting model and get 3-, 6- or 12-month predictions as a chart and a table, ready to export to
Excel, CSV, PNG or PDF.

![Forecast Results (dark theme)](docs/images/forecast-results-dark.png)

| | |
|---|---|
| **Desktop client** | C# / .NET 8 WPF, MVVM (CommunityToolkit.Mvvm), OxyPlot charts, light and dark themes |
| **Forecasting service** | Python / FastAPI, started automatically by the desktop app |
| **Forecasting** | Prophet with automatic model selection on rolling back-tests, and accuracy measured on months the selection never saw |
| **Preprocessing** | GPT: column detection, category clean-up and store-note events. GPT-2 is built in; gpt-oss or the latest OpenAI GPT models can be chosen in Settings |
| **Storage** | MySQL 8 (datasets, monthly series, trained models, forecast history) |

## What's new in 1.1.0

Version 1.1.0 (19 December 2026) is the latest version. The [changelog](CHANGELOG.md) lists every change.

- **Newer GPT models.** In Settings, choose gpt-oss on your PC (through Ollama or LM Studio) or the latest GPT models
  through the OpenAI API. In testing, gpt-oss correctly labelled store notes that GPT-2 mislabels. GPT-2 stays built
  in, as the default and as the fallback when the chosen model cannot be reached. See [GPT models](#gpt-models).
- **Safer local service.** The forecasting service refuses requests sent by other websites, so a web page open in
  the browser cannot read or change your data through it.
- **Sturdier CSV import.** Day-first dates, European number formats, unquoted commas, `inf` values and mistyped
  years are handled correctly. A first or last month that the file covers only partly is left out of training, so it
  cannot drag the forecast down.
- **Fixes.** Health checks answer at once while GPT-2 loads. When the service crashes at start-up, its log always
  keeps the error.

## What it does

1. **Upload CSV.** Drag a sales export or an Excel workbook onto the dashboard. The service detects the date, units,
   revenue, product, category and notes columns, even when they are named "Txn Day" or "Qty Shipped". It also detects
   the file's encoding, delimiter, date formats and number formats, and reports any rows it had to skip.
2. **GPT preprocessing.** A GPT model merges category spellings ("Electronics", "ELEC.", "electronic") and
   classifies free-text store notes as *promotion*, *disruption*, *holiday* or *other*. Monthly promotion and
   disruption intensities become extra regressors for the forecasting model. GPT-2 is built in and works offline;
   newer GPT models can be chosen in Settings (see [GPT models](#gpt-models)).
3. **Train Model.** Prophet, with additive or multiplicative seasonality, and a simpler seasonal-trend engine are
   back-tested, each with and without the store-note events. The one that missed the fewest units on the periods
   before the last months is kept, and its accuracy, MAPE, MAE and RMSE are measured on the last months, which played
   no part in the choice. Products sold only a few months a year, such as Christmas lines, get the seasonal-trend
   engine when it forecasts them better. The page also shows how much the events reduced the error. On the sample
   data they lower it in five of the six categories (Electronics by 25.0%), and the all-products model is 96.5%
   accurate on the last six months.
4. **Generate Forecast.** Choose a start month and a duration of 3, 6 or 12 months, for all products or one
   category. You get a chart of history and forecast, a month-by-month table with prediction intervals (80% by default), and
   one-click export.
5. **Forecast History.** Every forecast is stored in MySQL and can be reopened, searched, exported or deleted.

| Dashboard | Train Model |
|---|---|
| ![Dashboard](docs/images/dashboard-light.png) | ![Train Model](docs/images/train-model.png) |
| **Upload CSV** | **Forecast History** |
| ![Upload CSV](docs/images/upload-csv.png) | ![Forecast History](docs/images/forecast-history.png) |

## GPT models

**Settings → GPT preprocessing** chooses which GPT reads the sales file:

| Choice | Runs | Needs | Good to know |
|---|---|---|---|
| **GPT-2** (default) | Inside the app | Nothing | Installed with the app and works offline. |
| **gpt-oss** | On your PC, through [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai) | About 16 GB of memory and a 12–14 GB download | OpenAI's newest open-weight GPT (Apache 2.0). Nothing leaves the PC. |
| **Latest GPT** | At OpenAI, through the API | An OpenAI API key and internet | Paid per use. Column headers, distinct store notes and category names are sent to OpenAI; sales figures are not. |

The newest GPT models (the GPT-5 and later families) are offered only through OpenAI's API, so they cannot be
built into the installer. gpt-oss is the newest GPT that OpenAI publishes for download, and runs on a PC through
Ollama or LM Studio. **Load models** lists the models your key or server offers. If the chosen model cannot be
reached, GPT-2 does the work, and the upload never fails because of it.

On the sample file, GPT-2 and gpt-oss-20b give the same labels, so the forecast is the same. On harder notes
gpt-oss is right where GPT-2 is not: "No discount this week" is *other*, not a promotion, and "Two for one on pasta
sauces" is a *promotion*. On a 4-core CPU, gpt-oss-20b took 100 seconds to read the sample file; GPT-2 took 4 seconds.
See [Choosing a GPT model](docs/user-guide.md#choosing-a-gpt-model).

## Getting started

### Install (end users)

1. Install [MySQL 8](https://dev.mysql.com/downloads/installer/) and create a user for the application
   (see [Installation](docs/installation.md#1-prepare-mysql)).
2. Run `RetailSalesForecasting-Setup-1.1.0.exe` from the
   [Releases](../../releases) page and enter the MySQL details when asked.
3. Start **Retail Sales Forecasting** from the Start menu and drop `sample-data\historical_sales_data.csv`
   (installed alongside the app) onto the dashboard.

The installer bundles everything else: the .NET runtime, the Python forecasting service and the GPT-2 weights.
No Python or internet connection is needed.

### Run from source (developers)

```bash
# Forecasting service (Python 3.12 or 3.13 for the locked versions, MySQL 8 running locally)
cd backend
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install torch --no-deps --index-url https://download.pytorch.org/whl/cpu -c locks/linux.txt   # Windows: locks/windows.txt
pip install -r requirements-dev.txt -r requirements-llm.txt -c locks/linux.txt
cp .env.example .env                                  # adjust RSF_DATABASE_URL
python run_server.py                                  # http://127.0.0.1:8000/docs
```

```bash
# Desktop app (Windows, .NET 8 SDK). It finds and starts backend/run_server.py automatically.
dotnet run --project desktop/src/RetailForecast.Desktop
```

See [Development](docs/development.md) for tests, the database setup and building the installer.

## Documentation

| Document | Contents |
|---|---|
| [User guide](docs/user-guide.md) | Every page of the app, the CSV format, exports and troubleshooting |
| [Installation](docs/installation.md) | MySQL preparation, installer, configuration, uninstalling |
| [Architecture](docs/architecture.md) | Components, data flow, GPT preprocessing, model selection, database schema |
| [REST API](docs/api.md) | Endpoints of the forecasting service with examples |
| [Development](docs/development.md) | Local setup, tests, CI, building the installer, releasing |
| [Changelog](CHANGELOG.md) | What changed in each version |

## Repository layout

```
backend/            FastAPI forecasting service (Python)
  app/              API, CSV ingestion, GPT preprocessing, Prophet engine, MySQL models
  tests/            pytest suite (SQLite and MySQL, real GPT-2, optional live GPT server)
  packaging/        PyInstaller spec for the bundled RetailForecastApi.exe
  sql/              MySQL 8 schema (reference DDL)
desktop/            .NET 8 solution
  src/RetailForecast.Core/      API client, view models, chart builder, exporters (UI-free, tested on Linux)
  src/RetailForecast.Desktop/   WPF views, themes, controls
  tests/                        xUnit tests, XAML lint, end-to-end test against the real service
installer/          Inno Setup script and build.ps1
sample-data/        historical_sales_data.csv (4 years, 28 products, 6 categories)
docs/               Documentation and screenshots
```

## Quality

- **Backend:** 320+ pytest tests covering CSV edge cases, GPT-2 preprocessing with the real model, GPT preprocessing
  against a scripted GPT server, Prophet training and forecasting, the REST API, and MySQL as well as SQLite.
  Optional live tests put real notes, categories and headers to a GPT model such as gpt-oss-20b.
- **Desktop:** 180+ xUnit tests for the API client, view models, chart, exports, settings, the GPT model list and
  the service launcher. A XAML lint checks
  that every resource key exists in both themes, and an end-to-end test drives upload → train → 3/6/12-month
  forecasts → export against the real service.
- **CI:** ruff and pytest against MySQL 8 and real GPT-2. On Windows, a warnings-as-errors build, the unit tests,
  and a UI smoke test that opens every page in both themes and uploads the screenshots. Tagged versions build and
  publish the installer.
