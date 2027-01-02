# Installation

Retail Sales Forecasting runs on **Windows 10 (1809) or Windows 11, 64-bit**, with **MySQL 8** on the same PC or
on a server it can reach. The installer contains everything else: the .NET runtime, the forecasting service and
the GPT-2 model. Allow about 2 GB of disk space and 4 GB of RAM.

## 1. Prepare MySQL

Skip this step if your IT team already provides a MySQL 8 database and user.

1. Download **MySQL Installer** from <https://dev.mysql.com/downloads/installer/> and install *MySQL Server 8.0*
   with the default options (service name *MySQL80*, port 3306). Remember the root password you choose.
2. Open *MySQL 8.0 Command Line Client* (or MySQL Workbench), log in as root and create a user for the application:

   ```sql
   CREATE USER 'rsf'@'localhost' IDENTIFIED BY 'choose-a-strong-password';
   CREATE DATABASE retail_forecast CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   GRANT ALL PRIVILEGES ON retail_forecast.* TO 'rsf'@'localhost';
   FLUSH PRIVILEGES;
   ```

   For a MySQL server on another machine, use `'rsf'@'%'` (or the client's address) instead of `'rsf'@'localhost'`,
   and open port 3306 in that server's firewall.

The tables are created automatically the first time the forecasting service connects. `backend\sql\schema.mysql.sql`
in the installation folder contains the same schema for DBAs who prefer to create it by hand.

## 2. Run the installer

1. Run `RetailSalesForecasting-Setup-<version>.exe`. It can install for all users (administrator rights,
   `C:\Program Files\Retail Sales Forecasting`) or only for you (no administrator rights needed).
2. On the **MySQL database** page, enter the host, port, database, user and password from step 1.
3. Finish the wizard and start the application.

The installer writes the connection details to `backend\.env` in the installation folder:

```ini
RSF_DATABASE_URL=mysql+pymysql://rsf:<password>@127.0.0.1:3306/retail_forecast?charset=utf8mb4
RSF_GPT2_MODEL=models/gpt2
RSF_LLM_OFFLINE=true
```

Special characters in the user name and password are URL-encoded. The file is readable by users of the PC. If that
is a concern, leave the password empty in the installer and enter it in the app under **Settings → MySQL database**
instead. There it is encrypted for your Windows account.

Upgrading to a newer version keeps the existing `backend\.env` and does not ask for the database again. The first
time the new version connects, it upgrades the tables of the existing database and keeps the uploads, models and
forecast history in them. If that fails, the data stays in the database and **About** shows the reason (so does the
tooltip of the database status at the bottom of the window). Do not go back to an older version after an upgrade: it
refuses a database that a newer version has upgraded.

### Silent installation

```bat
RetailSalesForecasting-Setup-1.1.0.exe /VERYSILENT /SUPPRESSMSGBOXES /ALLUSERS
```

A silent first installation uses the default connection (`rsf` without a password on `127.0.0.1:3306`, database
`retail_forecast`). Edit `backend\.env` afterwards, or configure the database in the app.

## 3. First start

When the app opens it starts the forecasting service (`backend\RetailForecastApi.exe`) in the background, and
the footer changes from *Connecting…* to **MySQL Connected**. Drop `sample-data\historical_sales_data.csv` from the
installation folder onto the dashboard to try it out, then continue with the [User guide](user-guide.md).

## 4. Optional: a newer GPT model

GPT-2 is installed with the app and needs nothing else. You can use a newer GPT model instead; see
[Choosing a GPT model](user-guide.md#choosing-a-gpt-model). In short:

- **gpt-oss on this PC:** install [Ollama](https://ollama.com) and run `ollama pull gpt-oss:20b`, or use
  [LM Studio](https://lmstudio.ai) with `openai/gpt-oss-20b`. The model needs about 16 GB of memory and a 12–14 GB download.
- **Latest GPT through the OpenAI API:** an OpenAI API key on an account with credit, and HTTPS access to
  `api.openai.com` from the PC.

Then choose it in **Settings → GPT preprocessing**. The desktop app passes the choice to the service when it starts
the service. If you start the service yourself, set the `RSF_LLM_PROVIDER` and `RSF_OPENAI_*` settings below.

## Configuration reference

Every service setting can be put in `backend\.env` or set as an environment variable.

| Setting | Default | Meaning |
|---|---|---|
| `RSF_DATABASE_URL` | `mysql+pymysql://rsf:rsf_password@127.0.0.1:3306/retail_forecast?charset=utf8mb4` | SQLAlchemy connection URL |
| `RSF_DATABASE_AUTO_CREATE` | `true` | Create the database if it does not exist (needs the privilege) |
| `RSF_HOST` / `RSF_PORT` | `127.0.0.1` / `8000` | Address the service listens on (the desktop app passes its own) |
| `RSF_ALLOWED_HOSTS` | *(empty)* | Extra host names or addresses the service may be reached by, separated by commas |
| `RSF_DATA_DIR` | `data` | Logs folder of the service (the desktop app uses `%LOCALAPPDATA%\RetailSalesForecasting\backend`) |
| `RSF_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `RSF_MAX_UPLOAD_MB` | `50` | Largest CSV accepted |
| `RSF_LLM_ENABLED` | `true` | Use GPT preprocessing (otherwise keyword rules) |
| `RSF_LLM_PROVIDER` | `gpt2` | `gpt2` (built in) or `openai`: a GPT model behind an OpenAI-compatible API (OpenAI, Ollama, LM Studio), with GPT-2 as the fallback |
| `RSF_GPT2_MODEL` | `gpt2` | Hugging Face model id or a folder with the weights |
| `RSF_LLM_OFFLINE` | `false` | Never download weights; use local files only |
| `RSF_LLM_WARMUP` | `false` | Load GPT-2, or check the GPT server, in the background at start-up (the desktop app turns this on) |
| `RSF_OPENAI_BASE_URL` | `https://api.openai.com/v1` | API root of the GPT server, e.g. `http://localhost:11434/v1` (Ollama) or `http://localhost:1234/v1` (LM Studio) |
| `RSF_OPENAI_MODEL` | *(empty)* | GPT model to use, e.g. `gpt-oss:20b`. Without one, GPT-2 does the work |
| `RSF_OPENAI_API_KEY` | *(empty)* | API key for OpenAI; local servers need none. The desktop app stores it encrypted and passes it to the service |
| `RSF_OPENAI_TIMEOUT` | `180` | Seconds to wait for one answer from the GPT server |
| `RSF_MIN_TRAINING_MONTHS` | `6` | Shortest history a model can be trained on |
| `RSF_INTERVAL_WIDTH` | `0.8` | Default prediction interval |

The service has no sign-in, so it refuses requests that a web page could have sent: those addressed to a host name it
does not know, and those sent by a page on another site. It answers to `127.0.0.1`, `localhost`, `::1` and the address it
listens on. To run it on a server that other computers reach as, say, `http://forecast-server:8000/`, set
`RSF_HOST=0.0.0.0` and `RSF_ALLOWED_HOSTS=forecast-server` (add the server's IP address too if it is used). Other names
get `403` with a message that names the setting.

The desktop app keeps its own settings in `%APPDATA%\RetailSalesForecasting\settings.json`. If that file cannot
be read, the app starts with the default settings, keeps the file next to it as
`settings.unreadable-<date>-<time>.json` and says so when it opens.

## Files and logs

| What | Where |
|---|---|
| Application | `C:\Program Files\Retail Sales Forecasting` (or `%LOCALAPPDATA%\Programs\Retail Sales Forecasting` for a per-user install) |
| Desktop settings | `%APPDATA%\RetailSalesForecasting\settings.json` |
| Desktop log | `%LOCALAPPDATA%\RetailSalesForecasting\logs\desktop.log` |
| Service logs | `%LOCALAPPDATA%\RetailSalesForecasting\backend\logs\backend.log` and `backend-console.log` |
| Data | In MySQL: datasets, sales records, monthly series, models and forecasts |

## Uninstalling

Use *Settings → Apps* in Windows. This removes the application and `backend\.env`, but keeps the MySQL database and
your settings and logs. To remove everything, also delete the two `RetailSalesForecasting` folders above and drop
the database (`DROP DATABASE retail_forecast;`).
