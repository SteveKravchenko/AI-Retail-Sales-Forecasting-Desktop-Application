"""Client for OpenAI-compatible chat completion APIs.

One API serves both kinds of current GPT model the service can use:

* OpenAI's hosted GPT models, at ``https://api.openai.com/v1`` with an API key;
* OpenAI's open-weight gpt-oss models run on the buyer's own computer by Ollama (``http://localhost:11434/v1``),
  LM Studio (``http://localhost:1234/v1``), llama.cpp's ``llama-server`` or vLLM, usually without a key.

Only ``GET /models`` and ``POST /chat/completions`` are used, with structured JSON answers. The requests carry column
headers, category names and store notes, never sales figures.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .. import __version__

log = logging.getLogger(__name__)

OPENAI_BASE_URL = "https://api.openai.com/v1"
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
MAX_RETRY_WAIT_SECONDS = 20.0


class GptError(RuntimeError):
    """A request to the GPT service failed.

    A ``permanent`` error (a refused API key, an unknown model, an account without credit) fails again on every
    request until the settings change; any other error (a timeout, a rate limit, a server error) may pass.
    """

    def __init__(self, message: str, *, permanent: bool = False, status_code: int | None = None) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.status_code = status_code


@dataclass(frozen=True)
class GptModelInfo:
    id: str
    created: int | None = None
    owned_by: str | None = None


def normalize_base_url(url: str) -> str:
    """Return the API root without a trailing slash, adding ``/v1`` when only a server address was given."""
    url = (url or "").strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"The GPT server address must start with http:// or https://, not '{url}'.")
    return url if parts.path not in ("", "/") else f"{url}/v1"


def extract_json(content: str) -> dict:
    """Parse the JSON object in a model's answer, tolerating code fences or text around it."""
    text = content.strip()
    candidates = [text]
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        candidates.append(fenced.group(1).strip())
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise GptError(f"The model's answer was not the JSON that was asked for: {text[:160]!r}")


class GptClient:
    """Calls one GPT model through an OpenAI-compatible API."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        *,
        timeout: float = 180.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.model = (model or "").strip()
        self.timeout = timeout
        self.max_retries = max_retries
        self._api_key = (api_key or "").strip() or None
        self._sleep = sleep
        self._response_format = "json_schema"  # becomes "json_object" for servers without structured outputs
        self._http = httpx.Client(
            base_url=self.base_url + "/",
            timeout=httpx.Timeout(timeout, connect=10.0),
            transport=transport,
            headers={"User-Agent": f"RetailSalesForecasting/{__version__}"},
        )

    # ------------------------------------------------------------------ info
    @property
    def server(self) -> str:
        """Host (and port) of the API, for messages and the status display."""
        return urlsplit(self.base_url).netloc

    @property
    def is_openai(self) -> bool:
        return urlsplit(self.base_url).hostname == "api.openai.com"

    @property
    def has_api_key(self) -> bool:
        return self._api_key is not None

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ calls
    def list_models(self) -> list[GptModelInfo]:
        data = self._request("GET", "models")
        models = []
        for item in data.get("data") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                created = item.get("created")
                models.append(
                    GptModelInfo(
                        id=item["id"],
                        created=created if isinstance(created, int) else None,
                        owned_by=item.get("owned_by") if isinstance(item.get("owned_by"), str) else None,
                    )
                )
        return models

    def check_model(self) -> None:
        """Raise a permanent :class:`GptError` unless the server offers the configured model."""
        if not self.model:
            raise GptError("No GPT model is chosen. Choose one in Settings or set RSF_OPENAI_MODEL.", permanent=True)
        try:
            available = [m.id for m in self.list_models()]
        except GptError as exc:
            if exc.status_code == 404:  # the server has no model list; the first request will tell
                return
            raise
        if available and self.model not in available:
            shown = ", ".join(sorted(available)[:8]) + (" ..." if len(available) > 8 else "")
            raise GptError(f"{self.server} does not offer the model '{self.model}'. It offers: {shown}", permanent=True)

    def complete_json(self, system: str, user: str, schema_name: str, schema: dict) -> dict:
        """Ask the model for a JSON object that follows *schema*."""
        if not self.model:
            raise GptError("No GPT model is chosen. Choose one in Settings or set RSF_OPENAI_MODEL.", permanent=True)
        while True:
            json_schema = self._response_format == "json_schema"
            payload = {
                "model": self.model,
                "messages": [
                    {
                        "role": "system",
                        "content": system
                        if json_schema
                        else f"{system}\n\nReply with one JSON object that follows this JSON schema:\n{json.dumps(schema)}",
                    },
                    {"role": "user", "content": user},
                ],
                "response_format": (
                    {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}}
                    if json_schema
                    else {"type": "json_object"}
                ),
            }
            try:
                data = self._request("POST", "chat/completions", payload)
            except GptError as exc:
                if json_schema and exc.status_code in (400, 422) and _mentions_response_format(str(exc)):
                    log.info("%s has no structured outputs; asking for plain JSON instead", self.server)
                    self._response_format = "json_object"
                    continue
                raise
            return _answer_json(data)

    # --------------------------------------------------------------- plumbing
    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        error: GptError | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._http.request(method, path, json=payload, headers=headers)
            except httpx.TimeoutException:
                raise GptError(f"{self.server} did not answer within {self.timeout:.0f} seconds.") from None
            except httpx.HTTPError as exc:
                raise GptError(f"Cannot reach the GPT server {self.server}: {exc}") from None
            if response.status_code < 400:
                try:
                    data = response.json()
                except ValueError:
                    raise GptError(f"{self.server} answered with something other than JSON.") from None
                if not isinstance(data, dict):
                    raise GptError(f"{self.server} answered with unexpected JSON.")
                return data
            error = self._http_error(response)
            if error.permanent or response.status_code not in RETRY_STATUSES or attempt == self.max_retries:
                raise error
            wait = _retry_after(response) or float(2**attempt)
            log.info("%s answered %d; retrying in %.0f s", self.server, response.status_code, wait)
            self._sleep(min(wait, MAX_RETRY_WAIT_SECONDS))
        raise error or GptError("The request was not sent.")  # pragma: no cover - loop always returns or raises

    def _http_error(self, response: httpx.Response) -> GptError:
        code = response.status_code
        message, kind = _error_details(response)
        if code == 401:
            hint = "The API key was refused." if self._api_key else "The server needs an API key."
            return GptError(f"{hint} ({message})", permanent=True, status_code=code)
        if code == 403:
            return GptError(f"{self.server} refused access: {message}", permanent=True, status_code=code)
        if code == 404:
            return GptError(
                f"{self.server} has no model '{self.model}', or the server address is wrong: {message}",
                permanent=True,
                status_code=code,
            )
        if code == 429 and kind == "insufficient_quota":
            return GptError(f"The account has no credit left: {message}", permanent=True, status_code=code)
        return GptError(f"{self.server} answered {code}: {message}", status_code=code)


def _error_details(response: httpx.Response) -> tuple[str, str | None]:
    """The server's error message and type from OpenAI-style, Ollama-style or FastAPI-style bodies."""
    try:
        body = response.json()
    except ValueError:
        return (response.text.strip()[:300] or response.reason_phrase), None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)[:300], error.get("code") or error.get("type")
    if isinstance(error, str):
        return error[:300], None
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])[:300], None
    return str(body)[:300], None


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def _mentions_response_format(message: str) -> bool:
    lowered = message.lower()
    return any(word in lowered for word in ("response_format", "json_schema", "structured output", "schema"))


def _answer_json(data: dict) -> dict:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise GptError("The GPT server's answer had no choices.")
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, list):  # content parts
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not content or not str(content).strip():
        if message.get("refusal"):
            raise GptError(f"The model declined: {message['refusal']}")
        if choice.get("finish_reason") == "length":
            raise GptError("The model ran out of output tokens before answering.")
        raise GptError("The model's answer was empty.")
    if choice.get("finish_reason") == "length":
        raise GptError("The model's answer was cut off (it ran out of output tokens).")
    return extract_json(str(content))
