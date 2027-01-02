# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Column headers in German, French, Spanish, Italian and Dutch are recognised by name, with or without accents, for
  every field: for example `Datum;Menge;Umsatz;Warengruppe;Artikel` or `Fecha;Cantidad;Importe;Categoría;Producto`.
  The app already read these files' dates and numbers, but only English header names, so without a GPT model a German
  export with `Datum;Menge;Umsatz` was refused for having no units column, and categories named `Kategorie`,
  `Warengruppe` or `Catégorie` were ignored, so no category could be trained. Prices, costs, weeks, years and stores
  named in those languages, such as `Stückpreis`, `Prix` or `Filiale`, are never read as the units, and the foreign
  names are matched whole, never by likeness, so English headers such as `Month` or `Section` are read as before.
- Excel workbooks (`.xlsx`) can be uploaded directly, by dropping them on the dashboard or choosing them in the file
  dialog. The first sheet is read like a CSV file: dates and numbers that Excel holds as such are read exactly, so
  `12.345` stays 12.345 whatever the PC's language, and values typed as text follow the CSV rules. When the workbook
  has other sheets, the warnings say which one was read. Password-protected workbooks, Excel 97-2003 files (`.xls`)
  and damaged workbooks are refused with a message that says how to save them instead. The service needs the
  `openpyxl` package for this.
- Sales files saved with Excel's **Save As → Unicode Text (*.txt)** can be uploaded. Excel writes them in UTF-16, and
  they used to be refused as "a binary file, not a CSV text file" although they hold an ordinary table. UTF-16 is read
  in either byte order when the file starts with a byte order mark, as Excel's files do. Workbooks and other binary
  files are still refused.
- Weekly sales files that label each row with its ISO week, such as `2024-W05` or `2024W05`, are read instead of being
  refused because "too many of its values are not dates". Each week is read as the Monday that starts it, so the file
  gives the same monthly totals as the same sales dated by their Mondays, and a week counts in the month of its Monday.
  Week 53 is read in the years that have one; a week that does not exist, such as `2021-W53`, is skipped and counted
  like any other unreadable date.

### Changed

- Training reports an accuracy you can rely on. The configurations used to be scored on the last hold-out months and
  the best of them shown, so the number was flattered by the choice. Now they are compared on up to three periods
  before those months, and the chosen one is measured on the last months, which played no part in choosing it. On the
  sample data the all-products model now reports 96.5% accuracy instead of 97.4%, and keeps the store-note events out,
  because they did not help on the earlier periods; five of the six categories still use them. The Train Model page
  says which months chose the model, and with less than about a year and a half of history, when the last months
  have to be used for both, the Accuracy tile says so. Training takes up to twice as long.
- Large CSV files take less than half the memory to upload. A 40 MB file with 695,000 rows took the service to 1.1 GB,
  enough to fail or stall an 8 GB office PC that also runs MySQL and GPT-2; it now peaks at about 510 MB, and the
  upload is about a fifth quicker. Values that recur, such as dates, products and categories, are kept once instead of
  in every row, the file is decoded a piece at a time, and rows are prepared for the database a chunk at a time. The
  data read is unchanged.

### Fixed

- Workbooks whose dates or quantities are formulas that were never calculated, as scripts and some ERP exports write
  them, are explained instead of being read as empty cells without a word. Such rows were skipped as "units were
  missing, not numeric or impossibly large", and a column of them was refused as "too many of its values are not
  numbers", with no hint of the cause. The warning or error now says how many of the cells are formulas without a
  saved value, names the first one, such as `C5` with `=SUM(C2:C4)`, and says that opening and saving the workbook in
  Excel fixes it. The formulas are only looked up when cells came back empty, so workbooks saved by Excel are read
  once, as before.
- Categories sold only a few months a year are no longer forecast far above their last season. A category sold only
  in November and December, at the same level for four years, was forecast up to about 40% higher for the next
  season, with a hold-out accuracy as low as 7%, because automatic training compared only Prophet configurations, and
  compared them on MAPE: periods in which nothing sold fell back to sMAPE, which is 200% for any forecast above zero,
  so a few units forecast in the off-season decided the choice. With about three years of history or more, automatic training now
  also back-tests the seasonal-trend engine. Every configuration is compared on the units it missed per month as a
  share of the average monthly sales, and each comparison period is trained on at least a year and a half when the
  history has room, so that both engines learn the whole year. That category now gets the seasonal-trend engine,
  forecast within about 5% of its last season with 95-99.6% accuracy. The sample data's models are unchanged: Prophet
  still wins on every one of them. The Train Model page names the engine of each configuration compared and shows the
  error they were compared on. Choosing an engine, or multiplicative seasonality, still trains that engine alone.
- The upload's warnings name the rows skipped because their quantity is empty or cannot be read, with each row's line
  and what it holds, as they already did for rows dated in the future. A month whose rows were all skipped this way is
  no longer said to have "no rows at all": a monthly file with an empty quantity for June sent the buyer looking for a
  June row that was in the file. Such months are now named apart, with the line of their first row, and the warning
  says they count as months with no sales until the quantities are filled in.
- A category that stopped selling is no longer forecast as if it still sold. Its model used to be trained only up to
  its own last sale, so in a file running to December 2024 whose category last sold in June 2023, the forecast for
  January to March 2025 was over 6,300 units a month, with no warning. The months after its last sale, up to the
  file's last trained month, now count as months with no sales, as the months without rows between its first and last
  sale already did: the forecast is 0, training warns which month the category last sold in and how many months
  without sales follow, and the forecast's history and actual sales show those months with no sales. A category that
  sells to the end of the file, or started selling late, is trained as before.
- Prediction intervals hold the actual sales about as often as they say. They came from how closely the model fit the
  months it was trained on, which is far closer than it forecasts: in rolling back-tests on the sample data, the 80%
  interval held the actual sales in about a quarter of the months for all products and in at most 69% for any
  category, so stock ordered to the upper bound ran short far more often than the interval suggested. It barely
  widened with distance either: December 2029, five years after the sample's last sale, had a narrower interval than
  January 2025. The interval is now set from the errors each model made in its training back-tests on months it had
  not seen, and widens beyond the months those back-tests reached. In the same rolling back-tests, 80% intervals now
  hold the actual sales in 76-93% of months for each scope (83% overall), and 90% and 95% intervals in 90-94% and
  94-99% overall. On the sample data
  January 2025's 80% interval is now ±5.6% instead of ±3.2%, and December 2029's ±18% instead of ±0.9%. Forecasts
  themselves do not change. Models trained by earlier versions keep the interval they had until they are trained again.
- Sales files with ISO timestamps that carry a time zone, such as `2024-01-05T10:00:00Z` or
  `2024-01-05T10:00:00+01:00` from a web shop or payment system, are read instead of failing the upload with
  "Internal server error". A European shop's export over a year, with `+01:00` in winter and `+02:00` in summer, and
  files that mix zoned and plain dates are read too. Each sale stays on the day written in the file: the zone is not
  converted, so an order at 23:30 at `-05:00` is not moved to the next day.
- Dates written with dots and a time, such as `01.02.2023 00:00:00` or `01.02.2023 00:00` from a German or Swiss ERP
  export, are read day first. They were read month first, so a monthly file from January 2023 to December 2024 became
  1 to 12 January of each year, with only a warning that 11 months had no rows, and a model trained on it saw two
  months of sales. In a daily file a third of the days landed in the wrong month. They now read like `01.02.2023`
  without a time, which also settles numbers such as `1.250` as 1250 in the same file.
- Day-first dates with a time in the other styles are read day first too: `31/01/2024 00:00:00`,
  `31/01/2024 10:00:00.000` from SQL Server, `31/01/2024 12:00:00 AM`, `31/01/24 10:00` from Excel in the UK,
  `31-01-2024 10:00` and `31-01-2024 10:00 PM`, and so are dotted and dashed dates with a two-digit year, such as
  `31.01.24` and `31-01-24`. They were read month first in the same way as the dotted dates above. The time of day is
  now set aside before the date's style is chosen, as it already was for Excel workbooks, so every date style reads
  the same with or without a time, and a column with times on only some rows is read with one date style. US dates
  with a time, such as `01/31/2024 12:00:00 AM`, are still read month first.
- Dates whose time is followed by a zone name, such as `2024-01-05 10:00:00 EST`, `05.01.2024 10:00 CET`,
  `05.01.2024 10:00:00 MESZ` or `01/05/2024 10:00 PM EST` from a till or ERP export, are read instead of the file being
  refused because "too many of its values are not dates". The name, two to five capital letters, is set aside with
  the time, so each sale stays on the day written in the file, whatever the abbreviation means where the file was made.
  Other text after the time, such as a note typed into the date cell, still makes the date unreadable.
- A store, region, week, weekday, year or supplier column is no longer read as the category when GPT column detection
  is on. GPT gave every column left over to the field it was closest to, with no way to say "none", so in a file with
  `Date`, `Store`, `Item` and `Units` the store numbers became the categories, and one model was trained per store or
  per week number and listed as a category on the Train Model page. A column named only for the store, place, period
  or supplier, such as `Store`, `StoreID`, `Week No` or `Supplier Name`, is now left out, as it is with GPT off.
  Headers that also say what they hold, such as `Store Category` or `Week Qty`, are read as before.
- A date or units column with an unusual name, such as `When`, `Quarter` or `Shipped`, is read the same with GPT
  column detection on as with it off. GPT matches a header by its meaning, whatever the column holds, and it could give
  the only column of dates, or the only column that can be the units, to the category, product or notes, so a file
  that read correctly without GPT was refused with "Could not find a date column". While the date or units is still
  missing, the last column that can be it is now kept for it.
- A price, year, week, store number or code is no longer read as the units sold. When a file had no column recognised
  as the units, a column named like `Unit Price` was taken for them because of the word "unit", and otherwise the only
  column with numbers was, whatever it held: store numbers, years and week numbers were trained on as sales without a
  warning. Such columns are now passed over, and the message names them when no units column is left. A file with a
  store number next to an unusually named quantity column, such as `Shipped`, is now read instead of refused.
- When the date or units column has the right name but values that cannot be read, the upload says so, names the
  column and shows a few of the values, instead of asking for a column that is already there to be renamed or for a
  column mapping the app cannot give. Dates that Excel wrote as numbers, such as `45296`, are recognised as such and the
  message says to format the column as dates in Excel. A units column written as `3 pcs` is no longer passed over for
  another number column: with a price column in the file, the prices used to be read as the units sold.
- Sales files with rows only every few months, such as one row per quarter, half-year or year, are refused at upload.
  Forecasts are made month by month, so the months in between were stored as months with no sales: a quarterly file
  for 2019 to 2024 trained a model that reported 99.96% accuracy and forecast about 3,700 units for January and April
  and 0 to 19 units for the months between. The message names the cadence, for example "The file holds quarterly
  sales", and asks for monthly, weekly or daily sales. Files with a missing month, a closed season or a category sold
  only in some months are still accepted.
- A month with no rows at all between the first and the last date of a sales file is named in the upload's warnings.
  It counts as a month with no sales, and nothing said so: a daily file with March 2023 missing showed 0 units for
  March between months of about 5,000, and the model trained on it had a MAPE of 13.9%. The warning lists the months,
  for example "November 2022 to January 2023 and June 2023", and says to add the missing rows. Months in which only
  some categories sold nothing are not named.
- Rows dated after the day of the upload are no longer taken as sales. Only rows more than a year ahead were skipped,
  so a planned order or a mistyped year a few months ahead became part of the history: in a file that ended in
  November, three rows dated February and March turned December and January into months with no sales, training ran
  to February with a MAPE of 56%, and **Start Month** moved to March. Such rows are now skipped, and the upload's
  warnings give their number and the first few dates with their lines. Rows dated on the day of the upload are kept.
- When MySQL stops or the connection to it drops while the app is open, uploads, training, forecasts and the other
  pages say so straight away: "The MySQL database is not reachable:" followed by MySQL's own message, as they already
  did when the service started without the database. They used to fail with "Internal server error:
  OperationalError" until the next health check, up to 15 seconds later, noticed the database was gone. The service
  tries the database again at most every five seconds and carries on by itself once it is back; errors that are not
  about the connection are reported as before.
- A settings file that cannot be read is no longer lost. The app started with the default settings and overwrote the
  file at the next save, so the database connection and the saved password were gone without a word. Now the file is
  kept next to it as `settings.unreadable-<date>-<time>.json`, and when the app opens a message says that the
  settings were reset and where the old file is.
- The PDF report names the model that made the forecast. Its last line always said "Prophet time-series model with
  GPT preprocessing", also for forecasts from the seasonal-trend model, which is used when Prophet cannot fit the
  sales, and when GPT was switched off. It now says, for example, "Seasonal trend model" or "Prophet model with
  store-note events", as the Model line of the report and of the Excel export already did.
- The Forecast page and exports name the prediction interval the forecast's model was trained with. With 90% or 95%
  chosen in Settings, the bands were that wide, but the tooltips and the note under the table still said "80%
  prediction interval" and the legend of the exported chart said "Confidence interval". Now the tooltips, the note,
  the chart legend, the Excel *Forecast* sheet (a new *Prediction interval* row) and the PDF table headings say, for
  example, "95%". Forecast responses have a new `interval_width` field; models that did not record a width read as 80%,
  the width they were trained with.
- A month that is left out of training because its sales stop (or start) partway through no longer shows as a drop
  in sales. Forecasts used to return it as ordinary history and as an actual: with sales up to 10 January, a forecast
  from January compared 18,564 predicted units with 6,002 "actual" ones. Now the history and actual sales of a
  forecast, in the chart, the table and every export, cover only the months the model was trained on, also for
  forecasts saved earlier. **Start Month** defaults to the unfinished month, which still needs a forecast, instead of
  the month after it; the dataset's `next_forecast_month` names it.
- A file with one row per month, each holding the month's total, no longer loses its newest month when the rows are
  dated on varying days. A last row dated early in the month, such as 1 December after rows dated 18 November and
  19 October, was taken for an unfinished month and left out of training, and the buyer was told to add a row they did
  not need. When the months before it usually have a single date, the last month is now always whole, as the first
  month already was. In a simulation of one random date per month, 4 of 1,000 three-year files and 203 of 7,000
  shorter ones used to lose their last month; none do now. Daily and weekly files that stop partway through a month
  are still caught.
- The app starts the forecasting service even when another program uses port 8000. The service used to exit at once,
  and the buyer was only told that it "exited with code 1" and to read a log file. With the default address the app
  now picks a free port on the computer and connects there; About shows the address in use. An address typed in
  Settings is never changed: when its port is taken, the message names the port and how to free it.
- When GPT-2 cannot be loaded because its packages fail to import (left out of an install, or a PyTorch library that
  does not load on the PC), About and Settings no longer say "GPT switched off". They say that keyword rules are in
  use and why, and `/health` reports GPT as on, with `provider` `"gpt2"` and the import error.

## [1.1.0] - 2026-12-19

### Added

- Newer GPT models for preprocessing. **Settings → GPT preprocessing** chooses which GPT reads the sales file:
  - the built-in GPT-2, which works offline and stays the default;
  - gpt-oss, OpenAI's newest downloadable GPT, running on the buyer's PC in Ollama or LM Studio;
  - the latest GPT models through the OpenAI API, with an API key stored encrypted with DPAPI.
- **Load models** lists the models that the key or server offers.
- A current GPT model reads the column headers, category names and store notes itself, and answers in JSON with
  fixed labels. GPT-2 compares them with examples, so wording such as "No discount this week" no longer counts as a
  promotion.
- If the GPT server cannot be reached, GPT-2 does the work, so an upload never fails because of it.
- The service is configured with `RSF_LLM_PROVIDER` and `RSF_OPENAI_*`.
- `/health` reports the GPT model, its server and the fallback.
- The upload summary names the model that preprocessed the file.

### Changed

- Pages, exports and the About text no longer call every preprocessing step "GPT-2". Event features are
  "store-note events", and the Upload page names the model that actually read the file.

### Security

- The forecasting service refuses requests from other websites. A web page open in the buyer's browser could upload,
  change or delete their data through it, and a site pointed at their computer could read it. Requests addressed to an
  unknown host name or sent from a page on another site now get `403`. Extra names for a shared server are set with
  `RSF_ALLOWED_HOSTS`.

### Fixed

- When the forecasting service crashes at start-up, its log now always holds the error that explains the crash. The
  app reported the crash as soon as the process ended, before the last lines reached the log. About 1 in 50 crashes
  lost them, and with them the reason.
- Health checks answer at once while GPT-2 is loading. They used to wait for the load, about 4.5 seconds at start-up,
  longer than the desktop app's 3-second timeout.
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

[1.1.0]: ../../releases/tag/v1.1.0
[1.0.0]: ../../releases/tag/v1.0.0
