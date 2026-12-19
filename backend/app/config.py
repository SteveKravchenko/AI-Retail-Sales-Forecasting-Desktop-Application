"""Application configuration loaded from environment variables / ``.env``.

Every setting can be overridden with an environment variable prefixed with
``RSF_`` (for example ``RSF_DATABASE_URL``). The desktop client passes these
variables when it launches the bundled backend process.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .services.gpt_client import OPENAI_BASE_URL, normalize_base_url

DEFAULT_MYSQL_URL = "mysql+pymysql://rsf:rsf_password@127.0.0.1:3306/retail_forecast?charset=utf8mb4"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RSF_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Server -----------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    data_dir: Path = Path("data")
    allowed_hosts: str = Field(
        default="",
        description=(
            "Comma-separated host names or addresses the service may be reached by, besides 127.0.0.1, localhost, "
            "::1 and the address it listens on. Requests for other hosts, or from web pages on other hosts, are refused."
        ),
    )

    # --- Database ---------------------------------------------------------
    database_url: str = DEFAULT_MYSQL_URL
    database_auto_create: bool = Field(
        default=True,
        description="Create the MySQL schema (database) automatically if it does not exist.",
    )

    # --- Uploads ----------------------------------------------------------
    max_upload_mb: int = 50

    # --- Language-model preprocessing ------------------------------------
    llm_enabled: bool = True
    llm_provider: Literal["gpt2", "openai"] = Field(
        default="gpt2",
        description=(
            "gpt2: the bundled GPT-2, which works offline. openai: a current GPT model through an OpenAI-compatible "
            "API (OpenAI's hosted models, or gpt-oss in Ollama or LM Studio), with GPT-2 as the fallback."
        ),
    )
    gpt2_model: str = Field(
        default="gpt2",
        description="Hugging Face model id or local directory containing GPT-2 weights.",
    )
    llm_warmup: bool = Field(
        default=False, description="Load GPT-2, or check the GPT server, in the background at startup."
    )
    llm_offline: bool = Field(default=False, description="Never download weights; use local files only.")
    openai_base_url: str = Field(
        default=OPENAI_BASE_URL,
        description="OpenAI-compatible API root, e.g. http://localhost:11434/v1 for Ollama or :1234/v1 for LM Studio.",
    )
    openai_model: str = Field(default="", description="GPT model to use, e.g. gpt-oss:20b in Ollama.")
    openai_api_key: SecretStr | None = Field(default=None, description="API key; local servers usually need none.")
    openai_timeout: float = Field(default=180.0, gt=0, description="Seconds to wait for one answer.")

    # --- Forecasting -----------------------------------------------------
    min_training_months: int = 6
    interval_width: float = 0.8

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _provider(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("openai_base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def trusted_hosts(self) -> frozenset[str]:
        """Host names the service answers to: loopback, the address it listens on and ``allowed_hosts``."""
        names = {"127.0.0.1", "localhost", "::1", self.host, *self.allowed_hosts.split(",")}
        names = {name.strip().strip("[]").rstrip(".").lower() for name in names}
        return frozenset(names - {"", "0.0.0.0", "::"})  # listening on every address names none of them

    def resolved_data_dir(self) -> Path:
        path = self.data_dir.expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()
