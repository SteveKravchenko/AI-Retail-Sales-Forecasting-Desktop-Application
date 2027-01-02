# User guide

Retail Sales Forecasting turns a CSV export of past sales into a monthly sales forecast. This guide walks through
every page of the application. Installing it is covered in [Installation](installation.md).

- [The window](#the-window)
- [Dashboard](#dashboard)
- [Preparing your CSV](#preparing-your-csv)
- [Upload CSV](#upload-csv)
- [Train Model](#train-model)
- [Generate Forecast](#generate-forecast)
- [Forecast History](#forecast-history)
- [Settings](#settings)
- [About](#about)
- [Troubleshooting](#troubleshooting)

## The window

The **sidebar** on the left switches between pages. At its bottom you find your user menu (settings, theme, about,
exit) and the **Ready** indicator, which shows what the app is doing while it uploads, trains or forecasts.

The **footer** shows:

- the application version on the left;
- the database connection in the middle. **MySQL Connected** with a green dot means everything is ready.
  **MySQL Disconnected** means the forecasting service is running but cannot reach the database, and
  **Service Offline** means the service is not running (see [Troubleshooting](#troubleshooting));
- the result of the last action on the right, for example *Forecast generated successfully*.

The app starts the forecasting service in the background when it opens and stops it when you close the app.
Loading GPT-2, or checking the GPT server you chose, takes a few seconds the first time.

## Dashboard

![Dashboard](images/dashboard-light.png)

The dashboard is the quickest way from a file to a forecast:

1. **Upload Sales Data:** drag a `.csv` file or an Excel workbook (`.xlsx`) onto the dashed area or click
   **Upload CSV File**. The uploaded file
   appears below with its size, rows, period and number of categories. The trash icon deletes it.
2. **Forecast Options:** choose the **Start Year**, **Start Month** and **Forecast Duration**: 3 months (quarter),
   6 months (half-year) or 12 months (year). The start defaults to the month after your latest sales data.
3. **Actions:** **Train Model** trains a model on the uploaded data. **Generate Forecast** creates the forecast and
   opens the results, training a model first if there is none yet.

The sun/moon icon in the top-right corner switches between the light and dark themes.

## Preparing your CSV

Any export with one row per sale or per product per day/week/month works. A file with rows only every few months, such
as one row per quarter, half-year or year, is refused, because forecasts are made month by month and the months in
between would count as months in which nothing was sold. Export the same sales by month, week or day instead.

Column names do not have to match exactly: the service recognises common names, and the GPT model matches unusual
headers by meaning. It also checks the contents of each column, so a column named "Day" full of numbers is not mistaken
for dates. A column whose name says it holds a price, cost, date, week, year, store or code, such as `Unit Price`,
`Store` or `Week`, is never read as the units sold, even when it is the only column with numbers; `Week Qty` or
`Store Sales` still are. The GPT model also leaves out a column named only for the store, region, period or
supplier, such as `Store`, `Week No` or `Supplier Name`, instead of reading it as the category, product or notes.

| Field | Required | Recognised names (examples) |
|---|---|---|
| Date | yes | date, order date, sale date, transaction date, txn date, invoice date, day, week, month, period |
| Units sold | yes | units, units sold, qty, quantity, quantity sold, sold |
| Revenue | no | revenue, sales amount, amount, total, net sales, gross sales, turnover |
| Product | no | product, product name, item, sku, article, item description |
| Category | no | category, product category, department, dept, class, product group, segment |
| Notes | no | notes, comments, remarks, store notes, event, events |

The usual names in **German, French, Spanish, Italian and Dutch** are recognised too, with or without accents and in
capitals or not: for example `Datum`, `Menge`, `Umsatz`, `Warengruppe` and `Artikel`; `Date de vente`, `Quantité`,
`Chiffre d'affaires`, `Catégorie` and `Produit`; `Fecha`, `Cantidad`, `Importe`, `Familia` and `Producto`; `Data`,
`Quantità`, `Fatturato`, `Reparto` and `Articolo`; `Verkoopdatum`, `Aantal`, `Omzet`, `Productgroep` and
`Omschrijving`. A price, cost, week, year or store in those languages, such as `Stückpreis`, `Prix`, `Kalenderwoche`
or `Filiale`, is never read as the units. `Ventas`, `Ventes`, `Vendite`, `Verkauf` and `Verkoop` are read like
`Sales`: as the units only when no column is named for them.

The parser accepts:

- Excel workbooks (`.xlsx`): the first sheet is read like a CSV file, so put the sales there (move the sheet to the
  front if needed); the warnings name it when the workbook has other sheets. Dates and numbers that Excel shows as
  such are read exactly, whatever the PC's language; values typed as text follow the rules below. Save Excel 97-2003
  files (`.xls`) and password-protected workbooks as an Excel Workbook or as CSV first. Formulas are read by the value
  Excel saved with them: a workbook written by a script or exported by some systems may hold formulas that were never
  calculated, which read as empty cells. The warnings and errors then name the first such cell; opening the workbook
  in Excel and saving it stores the values;
- UTF-8 (with or without BOM), Windows-1252 and Latin-1 encodings, and UTF-16 with a BOM, which is what Excel's
  **Save As → Unicode Text (*.txt)** writes;
- `,` `;` tab or `|` as the delimiter;
- ISO (`2024-03-31`), US (`03/31/2024`), European (`31.03.2024`, `31/03/2024` or `31-03-2024`), two-digit-year
  (`31.03.24`) and month-only (`Mar 2024`) dates. A time after the date, such as `10:00`, `10:00:00.000` or `10:00 PM`,
  and a time zone after it, as in `2024-03-31T18:30:00Z` or `+01:00`, or named in capitals, as in
  `2024-03-31 18:30 EST` or `31.03.2024 18:30 MESZ`, are ignored, so each sale counts on the day written in the file.
  Other text after the time, such as a note, makes the date unreadable;
- ISO weeks (`2024-W05` or `2024W05`), as systems that report sales by week write them. Each week is read as the Monday
  that starts it, so a week counts in the month of its Monday: `2025-W01` starts on 30 December 2024 and counts in
  December. Week 53 is read in the years that have one; a week that does not exist, such as `2021-W53`, is skipped
  like any other date that cannot be read;
- currency symbols, thousands separators, European decimals (`1.234,50`) and accounting negatives (`(12)`).

A number such as `1.250` or `1,250` could be 1250 or 1.25, so each number column is read one way throughout. Its other
values decide first (`12,5` or `1.234,50` show a decimal comma), then the file's other number column, then the
delimiter (`;` files use a decimal comma, `,` files a decimal point) and the date style (`31.03.2024` or `03/31/2024`).
When none of these settles it, the numbers are read with a decimal point and the upload's warnings say so.

When every date fits both day/month/year and month/day/year, a file with one row per month dated on the first is read as
monthly data, and other files are read as month/day/year (day/month/year when the dates use dashes). The upload's warnings
say which order was used. Dates written as `2024-03-31` are never ambiguous.

Rows that cannot be read, such as a missing or invalid date or a non-numeric quantity, are skipped and counted in the
upload's warnings; for a quantity that is empty or cannot be read, the warning names each row's line and what it holds.
So are quantities that cannot be real: `inf`, `Infinity`, and numbers too large to fit, such as
`1e400` or anything above a billion billion (1e18). A revenue value like that is left empty, and the row is kept. A
comma inside text that is not in quotes is handled when its place is clear, for example in a note at the end of the
row. Otherwise the row is skipped and the warning names its line (its row, in a workbook). A few rows dated a year or more away
from the rest of the file, such as `1924` typed for `2024`, are skipped too, and the warning names their dates and lines;
a longer stretch of real history on the far side of a gap is kept. Rows dated after the day of the upload, such as
planned orders or a mistyped year, are skipped and named in the same way, because those sales cannot have happened
yet. At least **6 months** of history are needed to train a model, and 2 years or more give better seasonality. Files
can be up to 50 MB.

**A month with no rows at all** between the first and the last date counts as a month in which nothing was sold, for
training and in the charts. A missed export usually causes it, so the upload's warnings name such months. If rows are
missing, add them and upload the file again; if the store really sold nothing that month, the warning can be ignored.
Months in which only some categories sold nothing are normal and are not named. A month whose rows are all skipped
because their quantities are empty or cannot be read counts as a month with no sales too, but its rows are in the file,
so the warnings name it apart, with the line of its first row: fill in the quantities and upload the file again.

**A category that stopped selling** before the end of the file, such as a discontinued product line, is trained up to
the file's last month all the same: the months after its last sale count as months in which it sold nothing, so its
forecast shows that it stopped instead of carrying on at its old level. Training warns which month it last sold in and
how many months without sales follow, and forecasts show those months in their history with no sales. A category that
started selling after the file's first month is trained from its first sale.

**An unfinished last month** would look like a collapse in sales, so it is left out of training. The app compares where
the sales stop with the months before, for daily and weekly files alike, and the upload's warnings name the month. Its
sales are still stored, and the dataset's date range includes them. Forecasts leave the month out of their history and
actual sales, in the chart and in every export, and **Start Month** defaults to it, because it still needs a forecast.
If the month is in fact complete, add a row with 0 units dated on its last day and upload the file again. A file with
one row per month is always taken as complete, whatever day each row is dated, so leave the current month out of it
until the month is over.

**A first month that starts partway through**, as in an export of "the last two years" made on the 17th, would look like
a slump in sales too, so it is also left out of training, left out of forecast history and named in the upload's
warnings. If nothing was sold before
the first date in the file, add a row with 0 units dated on the 1st of that month and upload the file again.

**Store notes** help the forecast. Short free-text remarks such as "Spring clearance -30%", "Out of stock, DC
delayed" or "Black Friday weekend" are classified by the GPT model as promotions, disruptions or holidays, and the model
learns how much they move sales.

The bundled `sample-data\historical_sales_data.csv` (installed in the application folder) is a realistic 4-year
example with 28 products, 6 categories, inconsistent category spellings and store notes.

## Upload CSV

![Upload CSV](images/upload-csv.png)

This page lists every uploaded dataset with its rows, months, categories and period. **Upload CSV File** adds
another one. Select a dataset to see what preprocessing found:

- **Detected columns:** which CSV column was used for each field, and how it was recognised (header name, similar
  header, GPT semantic match or column contents).
- **Merged categories:** spelling variants that the GPT model and the lexicon merged into one category.
- **Classified store notes:** how many notes were promotions, disruptions, holidays or other, with examples.

The line under the file name says which model preprocessed the file: GPT-2, a GPT model such as `gpt-oss:20b`, or
only the keyword rules.
- **Warnings:** rows that were skipped and why, months with no sales because they have no rows or no readable
  quantities, and a first or last month that looks unfinished.

**Set as active** chooses the dataset used by the Train Model and Generate Forecast pages. **Delete** removes the
dataset together with its models and forecasts.

## Train Model

![Train Model](images/train-model.png)

| Option | Meaning |
|---|---|
| Dataset | The sales data to learn from |
| Products | All products, or one category (each scope has its own model) |
| Seasonality | **Automatic (best fit)** tries additive and multiplicative yearly seasonality and keeps the better one. **Multiplicative** leaves out the seasonal-trend engine, which is additive |
| Test on last | How many recent months are held back to measure accuracy. Automatic uses up to 6 |
| Use events from the store notes | Adds the monthly promotion and disruption intensities from store notes as model inputs |

**Train Model** back-tests every configuration on up to three periods just before the held-back months and keeps the
one with the lowest average error. The configurations are Prophet with each seasonality mode and, with about three
years of history or more, the simpler seasonal-trend engine (a trend line plus a fixed amount for each month of the
year), each with and without the store-note events; when both engines do equally well, Prophet is kept. The error is
the number of units a configuration missed per month, as a percentage of the average monthly sales, so a period in
which nothing sold counts for the stock its forecast would have ordered, like any other. This matters for products
sold only a few months a year: a category sold only in November and December is now forecast within about 5% of its
last season by the seasonal-trend engine, where Prophet forecast up to about 40% more. When the history has room, each
period is trained on at least a year and a half, so that both engines can learn the whole year. Train Model then
measures the chosen configuration on the held-back months, which
played no part in choosing it, and retrains it on all data except an
[unfinished first or last month](#preparing-your-csv).
The results show:

- **Accuracy** (100% − MAPE), **MAPE** (mean absolute percentage error), **MAE** and **RMSE** on the hold-out
  months. MAE and RMSE are in units per month. Because those months were kept out of the choice, these numbers are a
  fair guide to the error of the coming months. With less than about a year and a half of history there is not
  enough to keep them apart: the Accuracy tile then says the months were also used to choose, and the result is
  likely better than you will see;
- **Store-note events impact:** how much the event features reduced the error on the earlier periods compared with
  the best model without them. If they did not help for your data, the app says so and uses sales history only;
- **Configurations compared:** each candidate, with its engine, and its average error on the earlier periods, with the
  selected one marked. Models trained by earlier versions compared Prophet configurations only and show their MAPE;
- **Saved models:** earlier models for the dataset, which can be deleted.

Forecasts always use the newest model for the chosen dataset and products.

## Generate Forecast

![Forecast Results](images/forecast-results-dark.png)

1. Pick the **Start Month** (click it to open a month grid with year arrows), the **Duration** (3, 6 or 12 months)
   and the **Products** (all, or one category). The Start Month begins at the first month that still needs a
   forecast: the month after the last sale, or an unfinished last month.
2. Click **Generate**.

The **Sales Forecast** chart shows recent history as a solid blue line and the forecast as a dashed green line,
with the prediction interval shaded. The number of history months shown can be changed in Settings. The table
below lists the predicted units for each month. Hover over a row to see its prediction interval. The page, the chart
image and the Excel and PDF exports name the interval the model was trained with, such as "95% prediction interval".

The interval comes from the errors the model made during training on months it had not seen: each back-test
forecasts the months after its training data, and the interval is made wide enough to hold the actual sales of those
months as often as it says, for example in 8 months out of 10 for an 80% interval. Beyond the months the back-tests
reached (up to 6), it widens with the distance, so a forecast years after the last sale is far less certain than next
month's. On the sample data the 80% interval for January 2025 is 18,067 to 20,219 units, and for December 2029
49,364 to 70,704. Models trained by earlier versions keep the narrower interval they had until they are trained again.

**Export** saves the forecast as:

| Format | Contents |
|---|---|
| Excel (.xlsx) | *Forecast* sheet (details, then month, predicted, lower and upper bounds, actual) and *History* sheet |
| CSV | The same table, for other tools |
| PNG | The chart as an image |
| PDF | A one-page report with the summary, chart and table |

The main button exports to Excel; the arrow next to it offers the other formats. After saving, the app offers to
open the file.

## Forecast History

![Forecast History](images/forecast-history.png)

Every generated forecast is stored in MySQL. The list shows when it was created, the dataset, products, period,
duration, total predicted units and the model's accuracy. Type in the search box to filter by any of these.
Double-click a forecast (or select it and click **Open**) to show it again on the Forecast Results page, where you
can export it. **Delete** removes it.

## Settings

![Settings](images/settings.png)

- **Appearance & forecasting:** theme (light or dark), default duration, prediction interval (80%, 90% or 95%;
  applies to models trained afterwards) and months of history shown in the chart.
- **GPT preprocessing:** whether a GPT model reads new uploads, and which one (see
  [Choosing a GPT model](#choosing-a-gpt-model)). When it is off, keyword rules are used instead.
- **Forecasting service:** the service URL (default `http://127.0.0.1:8000/`) and whether the app starts the
  service itself. When another program already uses port 8000, the app starts the service on a free port instead and
  About shows the address in use. A URL you typed is always used as it is: if its port is taken, the app says so.
  You can also set a different service executable or a Python interpreter (developers only).
  **Test connection** checks the service and database, **Restart service** restarts it, and **Open log folder**
  shows the logs.
- **MySQL database:** with *Use this connection when starting the service* switched on, the app passes these
  connection details to the service instead of the ones chosen during installation. The password is encrypted for
  your Windows account (DPAPI).

**Save** applies the changes. A restart of the service is offered when a change needs one.
**Reset to defaults** restores the original values.

## Choosing a GPT model

**Settings → GPT preprocessing → GPT model** has three choices. Each one does the same three jobs: it matches
unusual column headers, merges category spellings and classifies store notes.

| | GPT-2 (default) | gpt-oss on this computer | Latest GPT through the OpenAI API |
|---|---|---|---|
| Runs | Inside the app | On your PC, in Ollama or LM Studio | At OpenAI |
| Needs | Nothing | About 16 GB of memory and a 12–14 GB download | An OpenAI API key and internet |
| Cost | Free | Free (Apache 2.0) | Paid per use |
| Data leaves the PC | No | No | Column headers, distinct store notes and category names |
| Reads notes | By comparing them with examples | By understanding them | By understanding them |

GPT-2 reads text by comparing it with examples, so unusual wording can fool it. For example, it labels "No discount
this week" as a promotion. In testing, gpt-oss-20b labelled it correctly as *other*.

### gpt-oss on this computer

gpt-oss-20b is the newest GPT model that OpenAI publishes for download.

1. Install [Ollama](https://ollama.com) and run `ollama pull gpt-oss:20b`. Or install
   [LM Studio](https://lmstudio.ai), download `openai/gpt-oss-20b`, and start its local server.
2. In Settings, choose **gpt-oss · on this computer (Ollama or LM Studio)**. The defaults suit Ollama:
   `http://localhost:11434/v1` and `gpt-oss:20b`. For LM Studio, use `http://localhost:1234/v1` and
   `openai/gpt-oss-20b`.
3. Click **Load models** to check that the server answers, and pick the model from the list.
4. Click **Save** and let the app restart the service.

Without a graphics card, gpt-oss is slower than GPT-2. On a 4-core CPU it took about 100 seconds to read the sample
file; GPT-2 took 4 seconds. Each distinct note, category and header is read only once, so a long file with
repetitive notes does not take much longer.

### Latest GPT through the OpenAI API

The newest GPT models run only at OpenAI.

1. Create an API key at [platform.openai.com](https://platform.openai.com/api-keys). The account needs credit.
2. In Settings, choose **Latest GPT · OpenAI API (API key and internet)** and paste the key.
3. Click **Load models** and pick a model. The list shows the chat models your key can use, newest first.
4. Click **Save** and let the app restart the service.

The key is encrypted for your Windows account (DPAPI). Sales figures, product names and dates are never sent.

### When the GPT model cannot be reached

If the server is not running, the key is refused or the account has no credit left, GPT-2 does the work and the
upload still succeeds. **Test connection** and the About page then show *GPT-2 until the GPT model … answers*,
followed by the reason. The Upload page names the model that preprocessed each file.

## About

Shows the versions of the application, the forecasting service, Prophet, the preprocessing model and MySQL, and
where the logs are.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Footer shows **Service Offline** | Open Settings → **Restart service**. If it still fails, read `%LOCALAPPDATA%\RetailSalesForecasting\backend\logs\backend-console.log`. |
| "Port … is in use by another program" | The service URL you entered in Settings names a port that another program holds. Close that program, or enter another port (for example `http://127.0.0.1:8001/`) and click **Restart service**. |
| Footer shows **MySQL Disconnected** | Make sure the MySQL service is running (Windows Services → *MySQL80*) and that the details in Settings or `backend\.env` are correct. Click **Test connection**. |
| "Could not find a date column" (or units column) | The file has no recognisable date or quantity column. Rename the headers (see [Preparing your CSV](#preparing-your-csv)) and upload again. A price, store, week or year column is never used as the units; the message names any it passed over. Add the quantity sold to the export. |
| "The '…' column was found, but too many of its values are not dates" (or numbers) | The column has the right name, but most of its values cannot be read; the message shows a few. Numbers such as `45296` in a date column are dates as Excel stores them: format the column as dates in Excel and save the file again. Quantities must be plain numbers, such as `12` rather than `12 pcs`. |
| "The workbook holds formulas without a saved value" | The dates or quantities are formulas that were never calculated, as in workbooks written by scripts and some ERP exports, so their cells read as empty. Open the workbook in Excel, save it, and upload it again. |
| "The file holds quarterly sales" (or half-yearly, yearly) | Every row of the file falls in one month out of every few, so the months in between would be trained on as months with no sales. Export the sales by month, week or day and upload that file. |
| "At least 6 months of sales history are required" | The selected dataset or category covers fewer than 6 months, not counting an unfinished first or last month. Use more history or choose *All products*. |
| About shows "keyword rules" for Preprocessing | GPT-2 could not be loaded; the reason follows in brackets, and `backend.log` has the details. Forecasts still work using keyword rules. "GPT switched off" appears only when *Use GPT to read the sales file* is off in Settings. |
| About shows "GPT-2 until the GPT model … answers" | The chosen GPT server did not answer or refused the request; the reason follows. Start Ollama or LM Studio, or check the API key and the account's credit, then **Restart service**. GPT-2 does the work meanwhile. |
| **Load models** says "Nothing answers at …" | Ollama or LM Studio is not running, or its server address differs. In LM Studio, start the server on the Developer tab. |
| "Settings were reset" when the app opens | The settings file could not be read, for example after a crash or a disk error, so the app started with the default settings. The old file is kept next to it as `settings.unreadable-<date>-<time>.json` in `%APPDATA%\RetailSalesForecasting`. Open it in Notepad to see your old settings and enter them again in Settings. The database password and API key in it are encrypted, so type those again. |
| Anything else | Logs are in `%LOCALAPPDATA%\RetailSalesForecasting\logs` (desktop) and `%LOCALAPPDATA%\RetailSalesForecasting\backend\logs` (service). |
