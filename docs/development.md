# Development

## Prerequisites

| Tool | Version | Used for |
|---|---|---|
| Python | 3.12 or 3.13 (3.10 and 3.11 without the lock files) | Forecasting service |
| MySQL | 8.0 | Database (SQLite works for quick experiments and the tests) |
| .NET SDK | 8.0 | Desktop app. The WPF project builds on Windows; the core library and tests also on Linux and macOS |
| Inno Setup | 6 | Installer (Windows only) |

## Forecasting service

```bash
cd backend
python -m venv .venv
. .venv/bin/activate                      # Windows: .venv\Scripts\activate
# CPU-only PyTorch is enough. On Windows use locks/windows.txt instead of locks/linux.txt.
pip install torch --no-deps --index-url https://download.pytorch.org/whl/cpu -c locks/linux.txt
pip install -r requirements-dev.txt -r requirements-llm.txt -c locks/linux.txt
cp .env.example .env                      # then edit RSF_DATABASE_URL
python run_server.py --port 8000
```

Create the database user once (see [Installation](installation.md#1-prepare-mysql)), or point the service at SQLite:

```bash
RSF_DATABASE_URL=sqlite:///data/dev.db python run_server.py
```

GPT-2 weights (about 550 MB) are downloaded from Hugging Face the first time they are needed. To keep them in a
folder instead:

```bash
python scripts/download_gpt2.py --output models/gpt2
# .env: RSF_GPT2_MODEL=models/gpt2 and RSF_LLM_OFFLINE=true
```

Without `torch` and `transformers` the service still works. It uses the keyword lexicon instead of GPT-2.

`scripts/generate_sample_data.py` regenerates `sample-data/historical_sales_data.csv` (deterministic seed).

### Locked package versions

The `requirements*.txt` files name the packages and the oldest versions that work. The exact versions that are
tested and bundled are in `locks/linux.txt` and `locks/windows.txt`, passed with `-c` as in the setup above:
Backend CI uses the Linux file, and the installer and the Windows UI smoke test use the Windows file. A new release
of Prophet, pandas or PyTorch therefore reaches users only through a change to these files.

Both files are made with [uv](https://docs.astral.sh/uv/) from the same requirements, for Python 3.12. The command is
at the top of each file. To update them:

```bash
cd backend
pip install uv
uv pip compile requirements-dev.txt requirements-llm.txt requirements-build.txt --python-version 3.12 \
    --python-platform x86_64-manylinux_2_28 --annotation-style line -o locks/linux.txt --upgrade
uv pip compile requirements-dev.txt requirements-llm.txt requirements-build.txt --python-version 3.12 \
    --python-platform x86_64-pc-windows-msvc --annotation-style line -o locks/windows.txt --upgrade
```

`--upgrade` moves every package to its newest version; `--upgrade-package pandas` moves one, and without either
option uv only adds what a changed requirement needs. Update both files in the same change, so that the versions CI
tests are the versions the installer bundles. The Linux file also lists the CUDA packages of PyPI's PyTorch; they are
not installed, because CI and developers take the CPU-only build from the PyTorch index.

### Tests and linting

```bash
ruff check . && ruff format --check .
pytest -q
```

By default the tests use SQLite and a stub text encoder. They can also run against a real MySQL server and the real
GPT-2 model:

```bash
export RSF_TEST_MYSQL_URL="mysql+pymysql://rsf:rsf_password@127.0.0.1:3306/retail_forecast_test?charset=utf8mb4"
export RSF_TEST_GPT2_MODEL=gpt2           # or a local folder
pytest -q
```

One MySQL test also creates and drops the `retail_forecast_autocreate` database to check automatic database
creation. Grant the user rights on it, for example `GRANT ALL ON retail_forecast_autocreate.* TO 'rsf'@'localhost';`
as a MySQL administrator, or that test is skipped with the reason.

The GPT preprocessor and its chat client are tested against a scripted fake server, so no GPT server or key is
needed. Three `gpt_live` tests also put real notes, categories and column headers to a real GPT model when one is
configured. To run them against gpt-oss in Ollama (any OpenAI-compatible server works):

```bash
ollama pull gpt-oss:20b
export RSF_TEST_GPT_BASE_URL=http://localhost:11434/v1
export RSF_TEST_GPT_MODEL=gpt-oss:20b
# export RSF_TEST_GPT_API_KEY=...         # only for api.openai.com, with e.g. RSF_TEST_GPT_MODEL set to a GPT model id
pytest -q -m gpt_live
```

On a CPU without a graphics card the three tests take about two minutes with gpt-oss-20b.

## Desktop app

```bash
cd desktop
dotnet build RetailSalesForecasting.sln
dotnet test tests/RetailForecast.Core.Tests
dotnet run --project src/RetailForecast.Desktop          # Windows
```

When no service answers at the configured URL (Settings → Forecasting service, default `http://127.0.0.1:8000/`),
the app looks for `backend/run_server.py` in a parent folder and starts it with `python`. If another program holds
port 8000, the default URL moves to a free port for that session; a URL set in Settings or with `--api-url` is
never moved, and the app reports the conflict instead. Activate the backend's
virtual environment in the same terminal first, or set the interpreter under Settings → Python interpreter.

Useful command-line options:

| Option | Effect |
|---|---|
| `--api-url URL` | Connect to a service at another address |
| `--theme light\|dark` | Start with a theme |
| `--settings FILE` | Use another settings file (tests, demos) |
| `--capture FOLDER` | Open every page in both themes, save PNG screenshots to `FOLDER` and exit |
| `--multi-instance` | Allow a second copy of the app to run |

### Tests

`RetailForecast.Core.Tests` contains:

- API client tests against recorded responses of the real service (`Fixtures/*.json`);
- view model tests for every page, with fake dialogs, shell and backend;
- chart, export (xlsx/csv/png/pdf), settings and backend-launcher tests;
- `XamlResourceTests`, which read the WPF project's XAML and check that every resource key used exists, that the
  light and dark themes define the same keys, and that every page has a view;
- integration tests that are skipped unless configured:

```bash
# End-to-end against a running service: upload -> train -> 3/6/12-month forecasts -> export
RSF_API_URL=http://127.0.0.1:8000/ dotnet test tests/RetailForecast.Core.Tests

# Launch the real service through the desktop's backend launcher (needs MySQL as configured in backend/.env)
RSF_TEST_PYTHON=/path/to/backend/.venv/bin/python dotnet test tests/RetailForecast.Core.Tests

# The same, with the GPT choice from Settings: the service must report the GPT model at this server as ready.
# Without these two variables the test points the service at a dead port and expects GPT-2 to stand in.
RSF_TEST_PYTHON=/path/to/backend/.venv/bin/python RSF_TEST_GPT_BASE_URL=http://localhost:11434/v1 \
  RSF_TEST_GPT_MODEL=gpt-oss:20b dotnet test tests/RetailForecast.Core.Tests
```

## Continuous integration

| Workflow | Runs on | Steps |
|---|---|---|
| `backend.yml` | Ubuntu, MySQL 8 service | ruff, pytest with MySQL and the real GPT-2 model |
| `desktop.yml` | Ubuntu | core library tests and XAML lint |
| | Windows | build (warnings are errors), tests, self-contained publish, UI smoke test: starts the service on SQLite, uploads the sample CSV, runs `RetailSalesForecasting.exe --capture` and requires all 14 screenshots. The screenshots are uploaded as an artifact |
| `release.yml` | Windows, on `v*` tags | builds the installer with `installer/build.ps1` and publishes a GitHub release |

## Daily autopilot

A scheduled Claude run takes tasks from [`.autopilot/plan.json`](../.autopilot/plan.json), opens a pull request for each
one and merges it when every check passes. Risky changes wait for the owner. See
[`.autopilot/README.md`](../.autopilot/README.md) for the rules and settings.

## Building the installer

On Windows with Python 3.12, the .NET 8 SDK and Inno Setup 6:

```powershell
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Version 1.1.0
```

The script:

1. runs the desktop tests;
2. publishes the desktop app as a self-contained win-x64 folder;
3. creates `artifacts\venv`, installs the service with CPU-only PyTorch and bundles it with
   `backend/packaging/RetailForecastApi.spec` (PyInstaller, one-folder build);
4. starts the bundled `RetailForecastApi.exe` once and checks `/health`;
5. downloads GPT-2 into the staging folder;
6. compiles `installer\RetailSalesForecasting.iss`.

The result is `artifacts\installer\RetailSalesForecasting-Setup-1.1.0.exe`. Use `-SkipTests` to save time, or
`-SkipInstaller` to stop after staging.

## Releasing

1. Update `<Version>` in `desktop/Directory.Build.props`, `version` in `backend/pyproject.toml` and `__version__`
   in `backend/app/__init__.py`.
2. Add a section to `CHANGELOG.md`.
3. Merge to `main`, then tag: `git tag v1.1.0 && git push origin v1.1.0`.

The release workflow checks that the tag matches the desktop version, builds the installer, and publishes it with
its SHA-256 checksum and the changelog section as release notes.

## Conventions

- Branches: `feature/…`, `fix/…`, `ci/…`, `build/…`, `docs/…`, merged through pull requests.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(api): …`, `fix: …`).
- C#: nullable reference types, warnings as errors, `.editorconfig` formatting. Python: ruff (lint and format).
