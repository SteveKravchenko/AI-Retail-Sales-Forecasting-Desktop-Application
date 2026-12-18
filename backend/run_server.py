"""Entry point for the forecasting service.

Used directly (``python run_server.py``) during development and as the
PyInstaller entry point for the bundled ``RetailForecastApi.exe`` that the
desktop client starts automatically.
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retail Sales Forecasting API server")
    parser.add_argument("--host", default=None, help="Bind address (default: RSF_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Port (default: RSF_PORT or 8000)")
    parser.add_argument("--database-url", default=None, help="SQLAlchemy URL (default: RSF_DATABASE_URL)")
    parser.add_argument("--data-dir", default=None, help="Directory for logs and caches")
    args = parser.parse_args(argv)

    if args.host:
        os.environ["RSF_HOST"] = args.host  # the service also answers to the address it listens on
    if args.database_url:
        os.environ["RSF_DATABASE_URL"] = args.database_url
    if args.data_dir:
        os.environ["RSF_DATA_DIR"] = args.data_dir

    import uvicorn

    from app.config import get_settings
    from app.main import create_app

    settings = get_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    uvicorn.run(create_app(settings), host=host, port=port, log_level=settings.log_level.lower(), access_log=False)
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()  # required for PyInstaller on Windows
    sys.exit(main())
