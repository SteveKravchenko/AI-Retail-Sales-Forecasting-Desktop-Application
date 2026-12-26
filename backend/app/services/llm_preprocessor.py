"""GPT-2 powered preprocessing of raw retail sales data.

GPT-2 is used as a *semantic text encoder*: every short piece of text found in
an uploaded CSV (column headers, category labels and free-text store notes) is
embedded with the mean-pooled hidden states of GPT-2's middle layers. Raw
GPT-2 embeddings are highly anisotropic (a handful of dimensions dominate the
cosine similarity), so vectors are standardised against a reference corpus of
retail phrases before comparison.

The embeddings drive three preprocessing steps:

1. **Column mapping** - headers such as ``"Qty Shipped"`` or ``"Txn Day"`` are
   matched to the canonical fields (date, units, revenue, ...) when no
   dictionary synonym matches.
2. **Category normalisation** - spelling variants and abbreviations of the same
   category ("Electronics", "ELEC.", "electronic") are merged.
3. **Event extraction from notes** - each store note is classified as a
   *promotion*, *disruption* (stock-out, closure, outage), *holiday* or *other*.
   Monthly promotion / disruption intensities become extra regressors for the
   Prophet model, which is what lifts forecast accuracy.

Each step combines GPT-2 similarity with a deterministic retail lexicon. When
GPT-2 (``torch`` / ``transformers`` or the weights) is unavailable the service
transparently falls back to the lexicon so the application keeps working.
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)

EVENT_LABELS = ("promotion", "disruption", "holiday", "other")

# Prototype sentences describing each event class (used to build GPT-2 centroids).
EVENT_PROTOTYPES: dict[str, list[str]] = {
    "promotion": [
        "promotion discount sale",
        "buy one get one free offer",
        "price reduction marketing campaign",
        "coupon deal clearance markdown",
        "flash sale 20% off everything",
        "weekend special offer for customers",
        "seasonal sale with reduced prices",
        "loyalty members get extra discount",
    ],
    "disruption": [
        "out of stock shortage",
        "store closed for the day",
        "supply chain delivery delay",
        "storm weather forced closure",
        "system outage power failure",
        "shelves empty supplier did not deliver",
        "store shut because of flooding",
        "inventory shortage product unavailable",
    ],
    "holiday": [
        "christmas holiday season",
        "thanksgiving weekend",
        "new year celebration",
        "easter holiday",
        "back to school season",
        "valentines day gifts",
        "halloween week",
        "independence day long weekend",
    ],
    "other": [
        "regular trading day",
        "normal sales",
        "routine restock",
        "inventory count completed",
        "staff meeting",
        "new display installed",
        "price check",
        "shelf reorganised",
    ],
}

# Generic retail phrases used (together with the prototypes) to estimate the
# per-dimension mean / std used for standardising GPT-2 embeddings.
REFERENCE_PHRASES = [
    "customer feedback was positive",
    "sales report reviewed",
    "weather was sunny",
    "new hire training",
    "order date",
    "product name",
    "quantity sold",
    "total revenue",
    "store location",
    "electronics department",
    "home and garden",
    "groceries and beverages",
    "toys and games",
    "clothing apparel",
    "health and beauty",
    "sports equipment",
]

# Deterministic lexicon (lower-case regex fragments) for each event class.
EVENT_LEXICON: dict[str, list[str]] = {
    "promotion": [
        r"\bpromo",
        r"\bdiscount",
        r"\bsale\b",
        r"\bsales event",
        r"% ?off\b",
        r"\boff\b.*\b(all|items|everything|sitewide)",
        r"\bbogo\b",
        r"buy one get one",
        r"\bcoupon",
        r"\bclearance",
        r"\bdeal(s)?\b",
        r"\boffer\b",
        r"\bcampaign",
        r"\bmarkdown",
        r"black friday",
        r"cyber monday",
        r"\bdoorbuster",
        r"\bflyer",
        r"weekly special",
        r"special offer",
        r"\bspecials\b",
        r"double points",
        r"\brebate",
        r"\bbundle",
        r"price cut",
        r"\bflash\b",
    ],
    "disruption": [
        r"out of stock",
        r"\bstock ?out",
        r"\bshortage",
        r"\bclosed\b",
        r"\bclosure",
        r"\bshut\b",
        r"\boutage",
        r"\bdelay",
        r"\bstorm",
        r"\bsnow",
        r"\bflood",
        r"\bstrike\b",
        r"\brecall",
        r"\brenovation",
        r"power (cut|failure|loss)",
        r"\bsystem down",
        r"\bpos\b.*down",
        r"did not arrive",
        r"\bempty shelves",
        r"shelves empty",
        r"\bhurricane",
        r"\bblizzard",
        r"\bunavailable",
        r"\bbackorder",
        r"\bsupply (issue|problem|disruption)",
        r"\bfire\b",
    ],
    "holiday": [
        r"christmas",
        r"\bxmas",
        r"thanksgiving",
        r"new year",
        r"easter",
        r"halloween",
        r"valentine",
        r"mother'?s day",
        r"father'?s day",
        r"back to school",
        r"\bholiday",
        r"independence day",
        r"labor day",
        r"memorial day",
        r"boxing day",
        r"ramadan",
        r"diwali",
        r"lunar new year",
    ],
}
_COMPILED_LEXICON = {k: [re.compile(p) for p in v] for k, v in EVENT_LEXICON.items()}


# Decides whether two category keys name the same category: (key_a, key_b, string similarity) -> same?
CategoryJudge = Callable[[str, str, float], bool]


class TextEncoder(Protocol):
    """Anything that turns text into fixed-size vectors."""

    name: str

    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


class Gpt2Encoder:
    """Mean-pooled GPT-2 hidden states (average of the middle layers)."""

    name = "gpt2"

    def __init__(
        self,
        model_name_or_path: str = "gpt2",
        layers: Sequence[int] = (6, 7, 8),
        max_length: int = 32,
        batch_size: int = 64,
        local_files_only: bool = False,
    ) -> None:
        self.model_name_or_path = model_name_or_path
        self.layers = tuple(layers)
        self.max_length = max_length
        self.batch_size = batch_size
        self.local_files_only = local_files_only
        self._model = None
        self._tokenizer = None
        self._torch = None
        self._lock = threading.Lock()
        self._cache: dict[str, np.ndarray] = {}

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            import torch  # noqa: PLC0415 - heavy optional dependency
            from transformers import AutoModel, AutoTokenizer  # noqa: PLC0415

            log.info("Loading GPT-2 encoder from %s", self.model_name_or_path)
            tokenizer = AutoTokenizer.from_pretrained(self.model_name_or_path, local_files_only=self.local_files_only)
            if tokenizer.pad_token is None:
                tokenizer.pad_token = tokenizer.eos_token
            model = AutoModel.from_pretrained(self.model_name_or_path, local_files_only=self.local_files_only)
            model.eval()
            n_layers = int(getattr(model.config, "n_layer", 12))
            self.layers = tuple(min(max(1, layer), n_layers) for layer in self.layers)
            self._torch = torch
            self._tokenizer = tokenizer
            self._model = model
            log.info("GPT-2 encoder ready (%d layers, pooling layers %s)", n_layers, self.layers)

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        self.load()
        texts = [t if t.strip() else "empty" for t in texts]
        missing = [t for t in dict.fromkeys(texts) if t not in self._cache]
        torch = self._torch
        for start in range(0, len(missing), self.batch_size):
            chunk = missing[start : start + self.batch_size]
            with self._lock:
                batch = self._tokenizer(
                    chunk, padding=True, truncation=True, max_length=self.max_length, return_tensors="pt"
                )
                with torch.no_grad():
                    out = self._model(**batch, output_hidden_states=True)
            mask = batch["attention_mask"].unsqueeze(-1).float()
            hidden = torch.stack([out.hidden_states[layer] for layer in self.layers]).mean(0)
            pooled = ((hidden * mask).sum(1) / mask.sum(1).clamp(min=1.0)).cpu().numpy()
            for text, vec in zip(chunk, pooled, strict=True):
                self._cache[text] = vec.astype(np.float32)
        return np.stack([self._cache[t] for t in texts]) if texts else np.zeros((0, 1), dtype=np.float32)


class SemanticSpace:
    """Standardises encoder vectors so cosine similarity becomes meaningful."""

    def __init__(self, encoder: TextEncoder, reference: Iterable[str]) -> None:
        self.encoder = encoder
        ref = encoder.encode(list(reference))
        self.mean = ref.mean(axis=0)
        self.std = ref.std(axis=0) + 1e-6

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.mean.shape[0]), dtype=np.float32)
        z = (self.encoder.encode(texts) - self.mean) / self.std
        norms = np.linalg.norm(z, axis=1, keepdims=True)
        return z / np.maximum(norms, 1e-9)


@dataclass
class NoteClassification:
    label: str
    confidence: float
    source: str  # "lexicon", "gpt2", "lexicon+gpt2" or "none"


@dataclass
class CategoryNormalization:
    mapping: dict[str, str]
    merges: list[dict] = field(default_factory=list)


def normalize_text(value: str) -> str:
    value = value.lower().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def category_key(value: str) -> str:
    return " ".join(_singular(w) for w in normalize_text(value).split())


def lexicon_matches(text: str) -> Counter:
    lowered = text.lower()
    hits: Counter = Counter()
    for label, patterns in _COMPILED_LEXICON.items():
        for pattern in patterns:
            if pattern.search(lowered):
                hits[label] += 1
    return hits


class LlmPreprocessor:
    """Facade combining the GPT-2 encoder with deterministic rules."""

    # Minimum similarity advantage over the "other" class before a note without
    # any lexicon hit is labelled by GPT-2 alone. Calibrated on held-out store
    # notes: genuine events scored >= 0.15, routine notes ("Busy morning",
    # "Normal day") <= 0.13; generic time phrases drift towards "holiday",
    # hence its stricter margin.
    GPT2_EVENT_MARGIN = {"promotion": 0.14, "disruption": 0.14, "holiday": 0.20}
    # When several lexicon classes match, the most operationally significant
    # wins: a closure on Christmas Eve is a disruption, "Back to school deals"
    # is a promotion.
    LEXICON_PRIORITY = ("disruption", "promotion", "holiday")
    # Similarity thresholds for category merges confirmed by GPT-2.
    CATEGORY_STRING_SIMILARITY = 0.88
    CATEGORY_GPT2_CONFIRM_STRING = 0.70
    CATEGORY_GPT2_SIMILARITY = 0.80
    # A category whose words are all contained in a much larger category
    # ("Toys" -> "Toys & Games") is merged into it.
    CATEGORY_SUBSET_MAX_SHARE = 0.35

    def __init__(self, encoder: TextEncoder | None = None, enabled: bool = True) -> None:
        self._encoder = encoder
        # GPT-2 was asked for but has no model: its packages could not be imported. Uploads use the rules, while
        # status() says GPT-2 is unavailable rather than switched off.
        self.unavailable = enabled and encoder is None
        self.enabled = enabled and encoder is not None
        self._space: SemanticSpace | None = None
        self._centroids: dict[str, np.ndarray] | None = None
        self._lock = threading.Lock()
        self.load_error: str | None = None

    # ------------------------------------------------------------------ status
    @property
    def engine_name(self) -> str:
        return "gpt2" if self._semantic_ready() else "lexicon"

    @property
    def model_loaded(self) -> bool:
        return self._space is not None

    @property
    def active_model(self) -> str | None:
        """Name of the hosted model that did the work, for engines that call one; ``None`` for GPT-2 and the rules."""
        return None

    def status(self) -> dict:
        """Describe the engine without loading it.

        ``engine_name`` loads GPT-2 to answer, and waits while the warm-up thread is loading it, which made health
        checks take seconds at start-up. ``engine`` here is the engine uploads will use: GPT-2 unless it is switched
        off or failed to load.
        """
        encoder = self._encoder
        return {
            "enabled": self.enabled or self.unavailable,
            "engine": "gpt2" if self.enabled and self.load_error is None else "lexicon",
            "provider": "gpt2" if encoder is not None or self.unavailable else None,
            "model": getattr(encoder, "model_name_or_path", getattr(encoder, "name", None)),
            "loaded": self.model_loaded,
            "error": self.load_error,
        }

    def warmup(self) -> bool:
        return self._semantic_ready()

    def _semantic_ready(self) -> bool:
        if not self.enabled or self._encoder is None:
            return False
        if self._space is not None:
            return True
        if self.load_error is not None:
            return False
        with self._lock:
            if self._space is not None:
                return True
            try:
                prototypes = [p for values in EVENT_PROTOTYPES.values() for p in values]
                space = SemanticSpace(self._encoder, prototypes + REFERENCE_PHRASES)
                centroids = {}
                for label, phrases in EVENT_PROTOTYPES.items():
                    centroid = space.embed(phrases).mean(axis=0)
                    centroids[label] = centroid / np.linalg.norm(centroid)
                self._centroids = centroids
                self._space = space
            except Exception as exc:  # the weights cannot be loaded, or the model fails to run
                self.load_error = f"{type(exc).__name__}: {exc}"
                log.warning("GPT-2 unavailable, falling back to lexicon preprocessing: %s", self.load_error)
                return False
        return True

    def embed(self, texts: Sequence[str]) -> np.ndarray | None:
        if not self._semantic_ready():
            return None
        assert self._space is not None
        return self._space.embed(list(texts))

    # ------------------------------------------------------------ similarity
    def best_match(self, text: str, candidates: dict[str, str]) -> tuple[str | None, float]:
        """Return the candidate key whose description is semantically closest to *text*."""
        vectors = self.embed([text] + list(candidates.values()))
        if vectors is None or not candidates:
            return None, 0.0
        sims = vectors[1:] @ vectors[0]
        idx = int(np.argmax(sims))
        return list(candidates.keys())[idx], float(sims[idx])

    # ------------------------------------------------------- note classification
    def classify_notes(self, notes: Sequence[str]) -> dict[str, NoteClassification]:
        """Classify each distinct non-empty note into an event label."""
        unique = [n for n in dict.fromkeys(n.strip() for n in notes if n and n.strip())]
        results: dict[str, NoteClassification] = {}
        if not unique:
            return results
        vectors = self.embed(unique)
        labels = list(EVENT_PROTOTYPES.keys())
        centroid_matrix = (
            np.stack([self._centroids[label] for label in labels]) if vectors is not None and self._centroids else None
        )
        for i, note in enumerate(unique):
            hits = lexicon_matches(note)
            sims = None
            if centroid_matrix is not None:
                sims = dict(zip(labels, (centroid_matrix @ vectors[i]).tolist(), strict=True))
            results[note] = self._decide(hits, sims)
        return results

    def _decide(self, hits: Counter, sims: dict[str, float] | None) -> NoteClassification:
        matched = [label for label in EVENT_LABELS if hits.get(label)]
        if sims is None:
            if not matched:
                return NoteClassification("other", 0.5, "none")
            best = next(label for label in self.LEXICON_PRIORITY if label in matched)
            conf = 0.8 if len(matched) == 1 else 0.6
            return NoteClassification(best, conf, "lexicon")

        gpt_best = max(sims, key=sims.get)
        if matched:
            best = next(label for label in self.LEXICON_PRIORITY if label in matched)
            agrees = best == gpt_best
            conf = 0.95 if agrees else (0.8 if len(matched) == 1 else 0.7)
            return NoteClassification(best, conf, "lexicon+gpt2")

        margin_needed = self.GPT2_EVENT_MARGIN.get(gpt_best)
        if margin_needed is not None and sims[gpt_best] - sims["other"] >= margin_needed:
            ordered = sorted(sims.values(), reverse=True)
            margin = ordered[0] - ordered[1]
            conf = float(min(0.75, 0.5 + margin * 2.5))
            return NoteClassification(gpt_best, conf, "gpt2")
        return NoteClassification("other", 0.6, "gpt2")

    # -------------------------------------------------- category normalisation
    def normalize_categories(self, values: Iterable[str]) -> CategoryNormalization:
        counts = Counter(v.strip() for v in values if v and v.strip())
        if not counts:
            return CategoryNormalization(mapping={})

        # 1) exact key grouping (case, punctuation, "&" vs "and", plural forms)
        groups: dict[str, list[str]] = defaultdict(list)
        for raw in counts:
            groups[category_key(raw) or raw.lower()].append(raw)
        keys = sorted(groups, key=lambda k: -sum(counts[r] for r in groups[k]))
        weights = {k: sum(counts[r] for r in groups[k]) for k in keys}

        # 2) merge abbreviations / typos / semantic near-duplicates into the
        #    most frequent group (union-find over group keys)
        parent = {k: k for k in keys}

        def find(k: str) -> str:
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        judge = self._category_judge({k: groups[k] for k in keys}) if len(keys) > 1 else None
        for i, a in enumerate(keys):
            for b in keys[i + 1 :]:
                ra, rb = find(a), find(b)
                if ra == rb:
                    continue
                if self._same_category(a, b, judge) or self._subset_category(a, b, weights):
                    # keep the heavier group as root
                    if weights[ra] >= weights[rb]:
                        parent[rb] = ra
                    else:
                        parent[ra] = rb

        mapping: dict[str, str] = {}
        merges: list[dict] = []
        clusters: dict[str, list[str]] = defaultdict(list)
        for k in keys:
            clusters[find(k)].extend(groups[k])
        for raws in clusters.values():
            canonical = self._display_name(max(raws, key=lambda r: (counts[r], r)))
            for raw in raws:
                mapping[raw] = canonical
            if len(raws) > 1:
                merges.append({"canonical": canonical, "variants": sorted(raws)})
        merges.sort(key=lambda m: m["canonical"])
        return CategoryNormalization(mapping=mapping, merges=merges)

    def _category_judge(self, groups: Mapping[str, Sequence[str]]) -> CategoryJudge | None:
        """Return the language model's opinion on whether two category keys name the same category.

        *groups* maps every category key, most frequent first, to the spellings found in the file. The judge is
        consulted only for pairs the string rules did not already merge. It receives the two keys and their string
        similarity; ``None`` means no language model is available.
        """
        keys = list(groups)
        vectors = self.embed(keys)
        if vectors is None:
            return None
        index = {k: i for i, k in enumerate(keys)}

        def judge(a: str, b: str, ratio: float) -> bool:
            if ratio < self.CATEGORY_GPT2_CONFIRM_STRING:
                return False
            return float(vectors[index[a]] @ vectors[index[b]]) >= self.CATEGORY_GPT2_SIMILARITY

        return judge

    def _same_category(self, a: str, b: str, judge: CategoryJudge | None) -> bool:
        short, long_ = sorted((a, b), key=len)
        # abbreviation: "elec" -> "electronic", "hh goods" stays separate
        if len(short) >= 3 and " " not in short and long_.startswith(short) and len(short) / len(long_) >= 0.3:
            return True
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        if ratio >= self.CATEGORY_STRING_SIMILARITY:
            return True
        return judge(a, b, ratio) if judge is not None else False

    def _subset_category(self, a: str, b: str, weights: dict[str, int]) -> bool:
        small, large = sorted((a, b), key=lambda k: weights[k])
        small_words, large_words = set(small.split()), set(large.split())
        if not small_words or not small_words < large_words:
            return False
        return weights[small] <= self.CATEGORY_SUBSET_MAX_SHARE * weights[large]

    @staticmethod
    def _display_name(raw: str) -> str:
        cleaned = re.sub(r"\s+", " ", raw.strip().rstrip("."))
        if cleaned.isupper() or cleaned.islower():
            return " ".join(w if w in {"&", "and", "of"} else w.capitalize() for w in cleaned.lower().split())
        return cleaned


def build_preprocessor(enabled: bool, model_name_or_path: str, offline: bool = False) -> LlmPreprocessor:
    """Create the application preprocessor, degrading gracefully without torch."""
    if not enabled:
        return LlmPreprocessor(encoder=None, enabled=False)
    try:
        import torch  # noqa: F401, PLC0415
        import transformers  # noqa: F401, PLC0415
    except Exception as exc:  # not installed, or a PyTorch DLL that fails to load
        pre = LlmPreprocessor(encoder=None, enabled=True)
        pre.load_error = f"GPT-2 packages could not be imported ({type(exc).__name__}: {exc})"
        log.warning(pre.load_error)
        return pre
    return LlmPreprocessor(Gpt2Encoder(model_name_or_path, local_files_only=offline), enabled=True)
