"""Preprocessing with a current GPT model instead of GPT-2.

GPT-2 can only *embed* text, so its preprocessing compares vectors with prototype sentences and needs hand-tuned
thresholds. A current GPT model reads the text and answers the question itself: which event a store note describes,
which spellings name the same category, which field a column header holds. Two kinds of model are supported, both
through the OpenAI chat API (see :mod:`.gpt_client`):

* OpenAI's hosted GPT models, with an API key;
* OpenAI's open-weight gpt-oss models running on the buyer's computer in Ollama or LM Studio.

Answers are constrained to JSON with fixed labels, the deterministic retail lexicon still runs alongside, and the
category rules (case, plurals, abbreviations, sub-categories) still apply first. When the GPT server cannot be
reached, the work goes to the fallback preprocessor (GPT-2, or the lexicon), so an upload never fails because of it.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor

from .gpt_client import GptClient, GptError
from .llm_preprocessor import (
    EVENT_LABELS,
    CategoryJudge,
    LlmPreprocessor,
    NoteClassification,
    build_preprocessor,
    lexicon_matches,
)

log = logging.getLogger(__name__)

CERTAINTIES = ("high", "medium", "low")

NOTES_PROMPT = """You read short notes that retail store staff wrote next to their sales records and say which event \
each note describes. The labels become inputs to a sales forecast.

- promotion: the store did something to lower prices or push sales: a sale, discount, coupon, price cut, multi-buy \
or BOGO, clearance, loyalty or points offer, advertised special, flyer, marketing campaign, Black Friday deals.
- disruption: something stopped or limited trading: the store or a department was closed, stock ran out, a delivery \
failed, a recall, an outage (power, tills, card payments, website), severe weather, flooding, fire, a strike, \
building or road works that kept customers away.
- holiday: the note is about a public holiday, festival or seasonal shopping period (Christmas, Thanksgiving, Easter, \
Ramadan, back to school, Valentine's Day ...) and no promotion or disruption.
- other: anything else: routine work, staff matters, remarks about footfall or weather that did not stop trading, \
a note saying an event did NOT happen ("no promo this week"), or a note too vague to tell.

Rules: a holiday sale is a promotion; closing for a holiday is a disruption. Judge what happened, not the words used.
Answer for every note, using its id, with your certainty: high, medium or low."""

CATEGORIES_PROMPT = """You tidy the product category column of a retail sales file. Some categories were written in \
more than one way. Group the entries that name the same category: different spellings, abbreviations, typing \
mistakes, singular and plural, "&" and "and", or two common names for the same department (for example "Apparel" \
and "Clothing").

Do not group a category with a broader or narrower one ("Toys" and "Toys & Games", "Shoes" and "Women's Shoes"), \
nor two different departments that are merely related ("Garden" and "Hardware", "Beer" and "Wine"). When unsure, \
keep entries apart. Return only groups of two or more entries, by id. An id may appear in one group at most."""

COLUMN_PROMPT = """You map the columns of a retail sales CSV file to the fields a sales forecasting tool reads. Given \
one column header, answer which field the column holds, or "none" when it holds none of them, with your certainty: \
high, medium or low."""


def _schema(properties: dict, required: Sequence[str] | None = None) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(required or properties),
        "properties": properties,
    }


NOTES_SCHEMA = _schema(
    {
        "labels": {
            "type": "array",
            "items": _schema(
                {
                    "id": {"type": "integer"},
                    "label": {"type": "string", "enum": list(EVENT_LABELS)},
                    "certainty": {"type": "string", "enum": list(CERTAINTIES)},
                }
            ),
        }
    }
)
CATEGORIES_SCHEMA = _schema({"groups": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}}})


class GptPreprocessor(LlmPreprocessor):
    """Note classification, category merging and column matching by a current GPT model."""

    ENGINE = "gpt"
    NOTE_BATCH = 40  # notes per request
    MAX_NOTE_CHARS = 300
    MAX_CATEGORIES = 300  # beyond this the fallback judges category merges
    PARALLEL_REQUESTS = 4
    CERTAINTY_CONFIDENCE = {"high": 0.9, "medium": 0.75, "low": 0.6}
    AGREEMENT_CONFIDENCE = 0.95  # the GPT label and the retail lexicon agree
    MAX_CACHE = 20_000

    def __init__(self, client: GptClient, fallback: LlmPreprocessor) -> None:
        super().__init__(encoder=None, enabled=False)
        self.enabled = True
        self.client = client
        self.fallback = fallback
        self._state_lock = threading.Lock()
        self._connected: bool | None = None  # None until the first request
        self._permanent_error: str | None = None
        self._note_cache: dict[str, tuple[str, str]] = {}
        self._column_cache: dict[tuple, tuple[str | None, float]] = {}

    # ------------------------------------------------------------------ status
    @property
    def usable(self) -> bool:
        """False after a failure that will repeat (a refused key, an unknown model) or while the server is down."""
        return self._permanent_error is None and self._connected is not False

    @property
    def engine_name(self) -> str:
        return self.ENGINE if self.usable else self._fallback_engine()

    def _fallback_engine(self) -> str:
        """The engine the fallback works with, named without loading GPT-2 just to report it.

        Asking the fallback itself would load GPT-2 inside whatever request asked: a health check would then take
        seconds while the GPT server is down.
        """
        fallback = self.fallback
        return "gpt2" if fallback.enabled and fallback.load_error is None else "lexicon"

    @property
    def model_loaded(self) -> bool:
        return self._connected is True

    @property
    def active_model(self) -> str | None:
        return self.client.model if self.usable else self.fallback.active_model

    def status(self) -> dict:
        return {
            "enabled": True,
            "engine": self.engine_name,
            "provider": "openai",
            "model": self.client.model or None,
            "server": self.client.server,
            "fallback": self._fallback_engine(),
            "loaded": self.model_loaded,
            "error": self._permanent_error or self.load_error,
        }

    def warmup(self) -> bool:
        """Check that the server answers and offers the configured model (``GET /models``, which costs nothing).

        When it does not, the fallback is loaded now, in the warm-up thread, so the first upload does not wait for it.
        """
        try:
            self._guard()
            self.client.check_model()
        except GptError as exc:
            self._failed(exc)
            self.fallback.warmup()
            return False
        self._succeeded()
        return True

    def _guard(self) -> None:
        if self._permanent_error is not None:
            raise GptError(self._permanent_error, permanent=True)

    def _succeeded(self) -> None:
        with self._state_lock:
            self._connected = True
            self.load_error = None

    def _failed(self, exc: GptError) -> None:
        message = str(exc)
        with self._state_lock:
            repeated = message == self.load_error
            self._connected = False
            self.load_error = message
            if exc.permanent:
                self._permanent_error = message
        if not repeated:
            log.warning("GPT preprocessing unavailable, using %s instead: %s", self._fallback_engine(), message)

    # ------------------------------------------------------- note classification
    def classify_notes(self, notes: Sequence[str]) -> dict[str, NoteClassification]:
        unique = [n for n in dict.fromkeys(n.strip() for n in notes if n and n.strip())]
        if not unique:
            return {}
        try:
            self._guard()
            answers = self._label_notes(unique)
        except GptError as exc:
            self._failed(exc)
            return self.fallback.classify_notes(unique)
        self._succeeded()
        return {note: self._decide_with_gpt(lexicon_matches(note), answers.get(note)) for note in unique}

    def _label_notes(self, notes: list[str]) -> dict[str, tuple[str, str]]:
        missing = [n for n in notes if n not in self._note_cache]
        batches = [missing[i : i + self.NOTE_BATCH] for i in range(0, len(missing), self.NOTE_BATCH)]
        if len(batches) == 1:
            results = [self._label_batch(batches[0])]
        elif batches:
            with ThreadPoolExecutor(max_workers=min(self.PARALLEL_REQUESTS, len(batches))) as pool:
                results = list(pool.map(self._label_batch, batches))  # re-raises the first GptError
        else:
            results = []
        if len(self._note_cache) > self.MAX_CACHE:
            self._note_cache.clear()
        for answer in results:
            self._note_cache.update(answer)
        return {n: self._note_cache[n] for n in notes if n in self._note_cache}

    def _label_batch(self, batch: list[str]) -> dict[str, tuple[str, str]]:
        items = [{"id": i, "note": note[: self.MAX_NOTE_CHARS]} for i, note in enumerate(batch)]
        user = "Notes:\n" + json.dumps(items, ensure_ascii=False)
        answer = self.client.complete_json(NOTES_PROMPT, user, "note_labels", NOTES_SCHEMA)
        labelled: dict[str, tuple[str, str]] = {}
        for item in answer.get("labels") or []:
            if not isinstance(item, dict):
                continue
            index, label, certainty = item.get("id"), item.get("label"), item.get("certainty")
            if isinstance(index, int) and 0 <= index < len(batch) and label in EVENT_LABELS:
                labelled.setdefault(batch[index], (label, certainty if certainty in CERTAINTIES else "low"))
        if len(labelled) < len(batch):
            log.info("The GPT model labelled %d of %d notes; the rest use the lexicon", len(labelled), len(batch))
        return labelled

    def _decide_with_gpt(self, hits, answer: tuple[str, str] | None) -> NoteClassification:
        if answer is None:  # the model skipped this note
            return self._decide(hits, None)
        label, certainty = answer
        matched = [lbl for lbl in EVENT_LABELS if hits.get(lbl)]
        if matched and next(lbl for lbl in self.LEXICON_PRIORITY if lbl in matched) == label:
            return NoteClassification(label, self.AGREEMENT_CONFIDENCE, f"lexicon+{self.ENGINE}")
        # The model read the whole note, so it overrules a keyword hit ("No discount this week" is no promotion).
        return NoteClassification(label, self.CERTAINTY_CONFIDENCE[certainty], self.ENGINE)

    # -------------------------------------------------- category normalisation
    def _category_judge(self, groups: Mapping[str, Sequence[str]]) -> CategoryJudge | None:
        keys = list(groups)
        if len(keys) > self.MAX_CATEGORIES:
            return self.fallback._category_judge(groups)
        items = [{"id": i, "names": list(dict.fromkeys(groups[k]))[:3]} for i, k in enumerate(keys)]
        try:
            self._guard()
            answer = self.client.complete_json(
                CATEGORIES_PROMPT,
                "Categories:\n" + json.dumps(items, ensure_ascii=False),
                "category_groups",
                CATEGORIES_SCHEMA,
            )
        except GptError as exc:
            self._failed(exc)
            return self.fallback._category_judge(groups)
        self._succeeded()

        group_of: dict[str, int] = {}
        for number, ids in enumerate(answer.get("groups") or []):
            if not isinstance(ids, list):
                continue
            members = [keys[i] for i in dict.fromkeys(ids) if isinstance(i, int) and 0 <= i < len(keys)]
            members = [k for k in members if k not in group_of]  # an id counts in its first group only
            if len(members) >= 2:
                group_of.update(dict.fromkeys(members, number))

        def judge(a: str, b: str, _ratio: float) -> bool:
            return a in group_of and group_of.get(a) == group_of.get(b)

        return judge

    # ------------------------------------------------------------ column match
    def best_match(self, text: str, candidates: dict[str, str]) -> tuple[str | None, float]:
        if not candidates:
            return None, 0.0
        key = (text, tuple(candidates.items()))
        if key in self._column_cache:
            return self._column_cache[key]
        fields = "\n".join(f'- "{name}": {description}' for name, description in candidates.items())
        schema = _schema(
            {
                "field": {"type": "string", "enum": [*candidates, "none"]},
                "certainty": {"type": "string", "enum": list(CERTAINTIES)},
            }
        )
        try:
            self._guard()
            answer = self.client.complete_json(
                COLUMN_PROMPT, f"Column header: {json.dumps(text)}\n\nFields:\n{fields}", "column_field", schema
            )
        except GptError as exc:
            self._failed(exc)
            return self.fallback.best_match(text, candidates)
        self._succeeded()
        name, certainty = answer.get("field"), answer.get("certainty")
        result = (name, self.CERTAINTY_CONFIDENCE.get(certainty, 0.6)) if name in candidates else (None, 0.0)
        self._column_cache[key] = result
        return result


def build_configured_preprocessor(settings) -> LlmPreprocessor:
    """The preprocessor *settings* ask for: GPT-2, or a current GPT model with GPT-2 as its fallback."""
    gpt2 = build_preprocessor(settings.llm_enabled, settings.gpt2_model, settings.llm_offline)
    if not settings.llm_enabled or settings.llm_provider != "openai":
        return gpt2
    key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
    client = GptClient(settings.openai_base_url, settings.openai_model, key, timeout=settings.openai_timeout)
    log.info("Preprocessing with GPT model '%s' at %s (fallback: GPT-2)", client.model or "(none)", client.server)
    return GptPreprocessor(client, fallback=gpt2)
