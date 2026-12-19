# AI Retail Sales Forecasting

A Windows desktop application that helps retail buyers plan stock. Upload a CSV export of past sales, train a
forecasting model and get 3-, 6- or 12-month predictions as a chart and a table, ready to export to Excel, CSV, PNG or PDF.

![Forecast Results (dark theme)](docs/images/forecast-results-dark.png)

| | |
|---|---|
| **Desktop client** | C# / .NET 8 WPF, MVVM (CommunityToolkit.Mvvm), OxyPlot charts, light and dark themes |
| **Forecasting service** | Python / FastAPI, started automatically by the desktop app |
| **Forecasting** | Prophet with automatic model selection on a hold-out window |
| **Preprocessing** | GPT-2 semantic analysis: column detection, category clean-up and store-note events |
| **Storage** | MySQL 8 (datasets, monthly series, trained models, forecast history) |

## What it does

1. **Upload CSV.** Drag a sales export onto the dashboard. The service detects the date, units, revenue, product,
   category and notes columns, even when they are named "Txn Day" or "Qty Shipped". It also detects the file's
   encoding, delimiter, date formats and number formats, and reports any rows it had to skip.
2. **GPT-2 preprocessing.** GPT-2 embeddings merge category spellings ("Electronics", "ELEC.", "electronic") and
   classify free-text store notes as *promotion*, *disruption*, *holiday* or *other*. Monthly promotion and
   disruption intensities become extra regressors for the forecasting model.
3. **Train Model.** Prophet is back-tested on the most recent months in several configurations: additive or
   multiplicative seasonality, each with and without the GPT-2 event features. The most accurate one is kept. The
   page shows accuracy, MAPE, MAE and RMSE, and how much the GPT-2 features reduced the error. On the sample data
   they cut the hold-out MAPE from 3.47% to 2.65%.
4. **Generate Forecast.** Choose a start month and a duration of 3, 6 or 12 months, for all products or one
   category. You get a chart of history and forecast, a month-by-month table with prediction intervals (80% by default), and
   one-click export.
5. **Forecast History.** Every forecast is stored in MySQL and can be reopened, searched, exported or deleted.

| Dashboard | Train Model |
|---|---|
| ![Dashboard](docs/images/dashboard-light.png) | ![Train Model](docs/images/train-model.png) |
| **Upload CSV** | **Forecast History** |
| ![Upload CSV](docs/images/upload-csv.png) | ![Forecast History](docs/images/forecast-history.png) |

## Getting started

### Install (end users)

1. Install [MySQL 8](https://dev.mysql.com/downloads/installer/) and create a user for the application
   (see [Installation](docs/installation.md#1-prepare-mysql)).
2. Run `RetailSalesForecasting-Setup-<version>.exe` from the
   [Releases](../../releases) page and enter the MySQL details when asked.
3. Start **Retail Sales Forecasting** from the Start menu and drop `sample-data\historical_sales_data.csv`
   (installed alongside the app) onto the dashboard.

The installer bundles everything else: the .NET runtime, the Python forecasting service and the GPT-2 weights.
No Python or internet connection is needed.

### Run from source (developers)

```bash
# Forecasting service (Python 3.10+, MySQL 8 running locally)
cd backend
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements-dev.txt -r requirements-llm.txt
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
| [Architecture](docs/architecture.md) | Components, data flow, GPT-2 preprocessing, model selection, database schema |
| [REST API](docs/api.md) | Endpoints of the forecasting service with examples |
| [Development](docs/development.md) | Local setup, tests, CI, building the installer, releasing |

## Repository layout

```
backend/            FastAPI forecasting service (Python)
  app/              API, CSV ingestion, GPT-2 preprocessing, Prophet engine, MySQL models
  tests/            pytest suite (SQLite and MySQL, real GPT-2)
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

- **Backend:** 250+ pytest tests covering CSV edge cases, GPT-2 preprocessing with the real model, Prophet training
  and forecasting, the REST API, and MySQL as well as SQLite.
- **Desktop:** 150+ xUnit tests for the API client, view models, chart, exports and settings. A XAML lint checks
  that every resource key exists in both themes, and an end-to-end test drives upload → train → 3/6/12-month
  forecasts → export against the real service.
- **CI:** ruff and pytest against MySQL 8 and real GPT-2. On Windows, a warnings-as-errors build, the unit tests,
  and a UI smoke test that opens every page in both themes and uploads the screenshots. Tagged versions build and
  publish the installer.
