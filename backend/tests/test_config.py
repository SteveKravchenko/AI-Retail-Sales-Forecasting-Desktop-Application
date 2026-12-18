"""Configuration loading, including the ``.env`` file the Windows installer writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import DEFAULT_MYSQL_URL, Settings


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in list(os.environ):
        if key.startswith("RSF_"):
            monkeypatch.delenv(key, raising=False)


def test_defaults_point_at_local_mysql(clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    assert settings.database_url == DEFAULT_MYSQL_URL
    assert not settings.is_sqlite
    assert settings.llm_enabled


@pytest.mark.parametrize("bom", [False, True], ids=["plain", "byte-order-mark"])
def test_env_file_written_by_the_installer_is_read(
    clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bom: bool
) -> None:
    # The setting comes first so that a byte order mark would corrupt its name if it were not handled.
    lines = [
        "RSF_DATABASE_URL=mysql+pymysql://buyer:p%40ss%3Aword@db.local:3307/sales?charset=utf8mb4",
        "RSF_GPT2_MODEL=models/gpt2",
        "RSF_LLM_OFFLINE=true",
        "# Forecasting service configuration written by the installer.",
    ]
    (tmp_path / ".env").write_bytes(("﻿" if bom else "").encode() + "\r\n".join(lines).encode())
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.database_url == "mysql+pymysql://buyer:p%40ss%3Aword@db.local:3307/sales?charset=utf8mb4"
    assert settings.gpt2_model == "models/gpt2"
    assert settings.llm_offline is True


def test_environment_overrides_env_file(clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("RSF_DATABASE_URL=mysql+pymysql://a@b/c\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RSF_DATABASE_URL", "sqlite:///override.db")

    assert Settings().database_url == "sqlite:///override.db"


def test_url_encoded_password_reaches_the_driver() -> None:
    from sqlalchemy.engine import make_url

    url = make_url("mysql+pymysql://buyer:p%40ss%3Aword@db.local:3307/sales?charset=utf8mb4")
    assert url.password == "p@ss:word"
    assert url.host == "db.local"
    assert url.port == 3307


def test_allowed_hosts_are_read_from_the_environment(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RSF_ALLOWED_HOSTS", " Forecast-Server , [fd00::5],")
    monkeypatch.setenv("RSF_HOST", "0.0.0.0")
    assert Settings().trusted_hosts == {"127.0.0.1", "localhost", "::1", "forecast-server", "fd00::5"}
