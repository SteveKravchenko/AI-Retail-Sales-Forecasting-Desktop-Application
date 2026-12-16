"""Shared pytest fixtures.

Environment variables that enable optional integration suites:

``RSF_TEST_MYSQL_URL``   run the API tests a second time against MySQL
                         (e.g. ``mysql+pymysql://rsf:rsf_password@127.0.0.1/retail_forecast_test``)
``RSF_TEST_GPT2_MODEL``  run tests with real GPT-2 weights (model id or local folder)
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "scripts"))

from app.services.llm_preprocessor import LlmPreprocessor  # noqa: E402

MYSQL_URL = os.environ.get("RSF_TEST_MYSQL_URL")
GPT2_MODEL = os.environ.get("RSF_TEST_GPT2_MODEL")


class HashingEncoder:
    """Deterministic, dependency-free stand-in for GPT-2 (character trigram hashing)."""

    name = "hashing"

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            padded = f"  {text.lower()}  "
            for i in range(len(padded) - 2):
                h = int(hashlib.md5(padded[i : i + 3].encode()).hexdigest(), 16)
                out[row, h % self.dim] += 1.0
        return out


class FailingEncoder:
    name = "failing"

    def encode(self, texts):
        raise RuntimeError("weights not available")


@pytest.fixture()
def hashing_preprocessor() -> LlmPreprocessor:
    return LlmPreprocessor(HashingEncoder(), enabled=True)


@pytest.fixture()
def lexicon_preprocessor() -> LlmPreprocessor:
    return LlmPreprocessor(None, enabled=False)


@pytest.fixture(scope="session")
def gpt2_preprocessor() -> LlmPreprocessor:
    if not GPT2_MODEL:
        pytest.skip("RSF_TEST_GPT2_MODEL not set")
    from app.services.llm_preprocessor import build_preprocessor

    pre = build_preprocessor(True, GPT2_MODEL)
    if not pre.warmup():
        pytest.skip(f"GPT-2 could not be loaded: {pre.load_error}")
    return pre
