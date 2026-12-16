"""Shared pytest fixtures.

Environment variables that enable optional integration suites:

``RSF_TEST_MYSQL_URL``   run the API tests a second time against MySQL
                         (e.g. ``mysql+pymysql://rsf:rsf_password@127.0.0.1/retail_forecast_test``)
``RSF_TEST_GPT2_MODEL``  run tests with real GPT-2 weights (model id or local folder)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "scripts"))

MYSQL_URL = os.environ.get("RSF_TEST_MYSQL_URL")
GPT2_MODEL = os.environ.get("RSF_TEST_GPT2_MODEL")
