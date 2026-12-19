"""Process-wide application context shared by the API routes."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from .config import Settings
from .database import Database
from .schemas import ServerSettings
from .services.llm_preprocessor import LlmPreprocessor
from .services.settings_service import get_server_settings


@dataclass
class AppContext:
    settings: Settings
    db: Database
    preprocessor: LlmPreprocessor  # GPT-2 or a current GPT model (each falls back internally)
    lexicon: LlmPreprocessor  # rules only, used when GPT preprocessing is switched off in settings

    def default_server_settings(self) -> ServerSettings:
        return ServerSettings(llm_enabled=self.settings.llm_enabled, interval_width=self.settings.interval_width)

    def server_settings(self, session) -> ServerSettings:
        return get_server_settings(session, self.default_server_settings())

    def preprocessor_for(self, llm_enabled: bool) -> LlmPreprocessor:
        return self.preprocessor if llm_enabled and self.preprocessor.enabled else self.lexicon


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx
