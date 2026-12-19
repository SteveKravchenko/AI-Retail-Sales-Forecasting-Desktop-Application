"""FastAPI application factory.

Run with ``uvicorn app.main:create_app --factory`` or ``python run_server.py``.
"""

from __future__ import annotations

import logging
import logging.handlers
import threading
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from . import APP_NAME, __version__
from .api.routes import health, router
from .config import Settings, get_settings
from .context import AppContext
from .database import Database, DatabaseUnavailableError
from .errors import AppError
from .services.gpt_preprocessor import build_configured_preprocessor
from .services.llm_preprocessor import LlmPreprocessor

log = logging.getLogger("app")


def configure_logging(settings: Settings) -> None:
    root = logging.getLogger()
    if getattr(root, "_rsf_configured", False):
        return
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    try:
        log_dir = settings.resolved_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / "backend.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError:  # pragma: no cover - read-only install dir
        log.warning("File logging disabled: data directory is not writable")
    for noisy in ("cmdstanpy", "prophet", "httpx", "urllib3", "filelock", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # The service never plots; without this, importing Prophet logs two errors when matplotlib and
    # plotly are not installed (they are left out of the bundled Windows service).
    logging.getLogger("prophet.plot").setLevel(logging.CRITICAL)
    root._rsf_configured = True  # type: ignore[attr-defined]


def _host_name(netloc: str) -> str | None:
    try:
        name = urlsplit(f"//{netloc}").hostname
    except ValueError:  # e.g. an unclosed IPv6 bracket
        return None
    return name.rstrip(".") if name else None


class LocalRequestsOnly:
    """Refuse requests that a web page on another site could have made.

    The service runs on the buyer's computer with no sign-in, so any page their browser opens could otherwise send it
    requests. A foreign ``Origin`` header is a page on another site; a foreign ``Host`` header is a site whose name was
    pointed at this computer (DNS rebinding) to read the answers. The desktop app sends neither.
    """

    def __init__(self, app: ASGIApp, trusted_hosts: frozenset[str]) -> None:
        self.app = app
        self.trusted_hosts = trusted_hosts

    def refusal(self, host: str | None, origin: str | None) -> str | None:
        if not host:
            return "Request refused: the request has no Host header."
        if _host_name(host) not in self.trusted_hosts:
            return (
                f"Request refused: '{host[:100]}' is not an address of this service. To reach the service by that "
                "name, add it to RSF_ALLOWED_HOSTS."
            )
        if origin is not None:
            parts = urlsplit(origin)
            if parts.scheme not in ("http", "https") or _host_name(parts.netloc) not in self.trusted_hosts:
                return (
                    f"Request refused: the service does not accept requests from web pages at {origin[:100]}. If you "
                    "trust that site, add its host name to RSF_ALLOWED_HOSTS."
                )
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            if problem := self.refusal(headers.get("host"), headers.get("origin")):
                log.warning("%s %s", problem, scope.get("path", ""))
                await JSONResponse(status_code=403, content={"detail": problem})(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(settings: Settings | None = None, preprocessor: LlmPreprocessor | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    db = Database(settings.database_url, auto_create=settings.database_auto_create)
    pre = preprocessor or build_configured_preprocessor(settings)
    ctx = AppContext(settings=settings, db=db, preprocessor=pre, lexicon=LlmPreprocessor(None, enabled=False))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        log.info("%s API v%s starting (database: %s)", APP_NAME, __version__, db.display_name)
        db.initialize(force=True)
        if settings.llm_warmup and pre.enabled:
            threading.Thread(target=pre.warmup, name="llm-warmup", daemon=True).start()
        yield
        db.dispose()

    app = FastAPI(
        title=f"{APP_NAME} API",
        version=__version__,
        description=(
            "Upload historical sales, train Prophet models with GPT preprocessing (GPT-2, or a current GPT model) "
            "and generate forecasts."
        ),
        lifespan=lifespan,
    )
    app.state.ctx = ctx

    @app.exception_handler(AppError)
    async def _app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(DatabaseUnavailableError)
    async def _db_error(_request: Request, exc: DatabaseUnavailableError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": f"The {db.display_name} database is not reachable: {exc}"},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:  # pragma: no cover - safety net
        log.exception("Unhandled error")
        return JSONResponse(status_code=500, content={"detail": f"Internal server error: {type(exc).__name__}"})

    app.include_router(router, prefix="/api/v1")
    app.add_api_route("/health", health, methods=["GET"], include_in_schema=False)
    app.add_middleware(LocalRequestsOnly, trusted_hosts=settings.trusted_hosts)
    return app


def __getattr__(name: str):
    """Allow ``uvicorn app.main:app`` by creating the app lazily on first access."""
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
