# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security

- The forecasting service refuses requests from other websites. A web page open in the buyer's browser could upload,
  change or delete their data through it, and a site pointed at their computer could read it. Requests addressed to an
  unknown host name or sent from a page on another site now get `403`. Extra names for a shared server are set with
  `RSF_ALLOWED_HOSTS`.

### Fixed

- Monthly files with day-first dates such as `01/02/2024` for 1 February no longer lose most of their months. When the
  day order is not certain, the upload says how the dates were read.
- Rows with an unquoted comma are repaired when only one reading makes sense, and otherwise counted and explained. They
  used to disappear without a trace.
- A file is no longer refused when its first row holds an unquoted comma or its lines end with extra commas.
- An unfinished last month no longer distorts the forecast. When a file is exported mid-month, that month is left out of
  training and back-testing, and the upload and training warnings name it. On the sample data cut off at 12 December, the
  hold-out error falls from 26% to 3.5%.
- A file that starts partway through its first month, such as an export of "the last two years" made on the 17th, no
  longer drags the forecast down. That month is left out of training and back-testing in the same way, and the warnings
  name it. For daily sales starting on 28 January, the next January forecast was 13% too low and is now within 1% of
  the one from a file that starts on 1 January. Files with one row per month are not affected, whatever day the rows
  are dated.
- Quantities such as `inf`, `Infinity` or `1e400` no longer get into a dataset. They left its total units empty, were
  trained on, made the upload fail when a file held both `inf` and `-inf`, and would not fit the MySQL database. Like
  numbers above a billion billion, they now count as missing: the row is skipped with the usual warning, or its revenue
  is left empty.
- Files with European numbers no longer shrink thousands to decimals: `1.250` in a German file is 1250 units, not 1.25.
  Each number column is read one way throughout, decided by its other values, the delimiter and the date style. When
  nothing settles it, the upload says how the numbers were read. `0,750` is now 0.75 instead of 750, and `1.234.567`
  is read instead of skipped.
- A row with a mistyped year, such as 1924 for 2024, no longer stretches the history over a century of zero sales. Up to
  three months of rows set apart from the rest of the file by a year or more without sales are skipped, and the upload
  names their dates and lines. Longer stretches of real history on either side of a gap are kept.

## [1.0.0] - 2026-12-16

First release: a Windows desktop application for retail buyers that forecasts monthly sales 3, 6 or 12 months
ahead from a CSV of historical sales.

### Desktop application (.NET 8 WPF)

- Dashboard with drag-and-drop CSV upload, forecast options (start year, start month, 3/6/12-month duration) and
  Train Model / Generate Forecast actions.
- Upload CSV page: datasets, detected columns, merged category spellings, store notes classified by GPT-2, and
  warnings for skipped rows.
- Train Model page: hold-out accuracy, MAPE, MAE and RMSE, the measured benefit of the GPT-2 features, and the
  configurations compared.
- Forecast Results page: month picker, historical (solid) and forecast (dashed) chart with prediction interval,
  month/units table, and export to Excel, CSV, PNG and PDF.
- Forecast History with search, reopen, export and delete; Settings; About.
- Light and dark themes, footer with MySQL connection status, and automatic start and stop of the forecasting
  service.

### Forecasting service (Python / FastAPI)

- Tolerant CSV ingestion: encoding and delimiter detection, header mapping by synonyms, fuzzy matching and GPT-2
  similarity, and many date and number formats.
- GPT-2 preprocessing: column detection, category normalisation and store-note events (promotion, disruption,
  holiday) that become Prophet regressors. Falls back to a keyword lexicon when GPT-2 is unavailable.
- Prophet training with automatic selection between additive/multiplicative seasonality, with and without GPT-2
  features, on a hold-out window. On the sample data the GPT-2 features reduce the hold-out error by 23.7%.
- MySQL 8 storage for datasets, monthly series, models and forecast history; REST API documented with OpenAPI.

### Delivery

- Windows installer (Inno Setup) bundling the self-contained app, the PyInstaller-built service and the GPT-2
  weights, with a MySQL configuration page.
- CI: backend tests against MySQL 8 and real GPT-2; desktop build, tests, XAML lint and a Windows UI smoke test;
  a release workflow that builds and publishes the installer for version tags.
- Documentation: user guide, installation, architecture, REST API and development guides.

[1.0.0]: ../../releases/tag/v1.0.0
