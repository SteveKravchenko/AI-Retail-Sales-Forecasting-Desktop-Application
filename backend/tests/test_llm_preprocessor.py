from __future__ import annotations

import contextlib
import sys
import types
import zlib
from collections import Counter

import numpy as np
import pytest

from app.services.llm_preprocessor import (
    Gpt2Encoder,
    LlmPreprocessor,
    build_preprocessor,
    category_key,
    lexicon_matches,
)

from .conftest import FailingEncoder, HashingEncoder

LEXICON_CASES = [
    ("Summer sale - 20% off", "promotion"),
    ("BOGO weekend", "promotion"),
    ("Black Friday doorbusters", "promotion"),
    ("Loyalty members double points", "promotion"),
    ("Supplier delay, shelves empty", "disruption"),
    ("Store closed due to snowstorm", "disruption"),
    ("POS system down most of day", "disruption"),
    ("Christmas rush", "holiday"),
    ("Valentine's Day gifts", "holiday"),
    ("Back to school deals", "promotion"),  # promotion beats holiday
    ("Closed for Christmas Day", "disruption"),  # disruption beats holiday
    ("Shelf reorganised", "other"),
]


@pytest.mark.parametrize("note,label", LEXICON_CASES)
def test_lexicon_classification(lexicon_preprocessor, note, label):
    result = lexicon_preprocessor.classify_notes([note])[note]
    assert result.label == label
    assert result.source in {"lexicon", "none"}


def test_special_order_is_not_a_promotion():
    assert not lexicon_matches("Special order arrived for customer")


def test_classify_notes_deduplicates_and_skips_blank(lexicon_preprocessor):
    results = lexicon_preprocessor.classify_notes(["BOGO weekend", "  BOGO weekend ", "", None, "  "])
    assert list(results) == ["BOGO weekend"]


def test_semantic_decision_rules():
    pre = LlmPreprocessor(HashingEncoder(), enabled=True)
    sims = {"promotion": 0.30, "disruption": 0.0, "holiday": 0.05, "other": 0.10}
    # no lexicon hit: GPT-2 margin over "other" must exceed the class threshold
    assert pre._decide(Counter(), sims).label == "promotion"
    assert pre._decide(Counter(), {**sims, "promotion": 0.2}).label == "other"
    # holiday needs a larger margin
    assert pre._decide(Counter(), {"promotion": 0, "disruption": 0, "holiday": 0.25, "other": 0.1}).label == "other"
    assert pre._decide(Counter(), {"promotion": 0, "disruption": 0, "holiday": 0.35, "other": 0.1}).label == "holiday"
    # lexicon hits use the priority order and GPT-2 agreement raises confidence
    both = Counter({"promotion": 1, "holiday": 1})
    decision = pre._decide(both, {"promotion": 0.1, "disruption": 0, "holiday": 0.4, "other": 0})
    assert decision.label == "promotion" and decision.source == "lexicon+gpt2"
    agree = pre._decide(Counter({"promotion": 1}), {"promotion": 0.5, "disruption": 0, "holiday": 0, "other": 0})
    disagree = pre._decide(Counter({"promotion": 1}), {"promotion": 0.0, "disruption": 0, "holiday": 0.5, "other": 0})
    assert agree.confidence > disagree.confidence


def test_category_key_normalises_variants():
    assert category_key("Home & Garden") == category_key("home and garden") == "home and garden"
    assert category_key("Groceries") == category_key("GROCERY") == "grocery"
    assert category_key("ELEC.") == "elec"


def test_category_normalisation_merges_variants(lexicon_preprocessor):
    values = (
        ["Electronics"] * 50
        + ["electronics"] * 5
        + ["ELEC."] * 3
        + ["Electornics"] * 2
        + ["Home & Garden"] * 40
        + ["Home and Garden"] * 4
        + ["Toys & Games"] * 30
        + ["Toys"] * 3
        + ["Grocery"] * 20
        + ["Groceries"] * 2
        + ["Apparel"] * 25
    )
    result = lexicon_preprocessor.normalize_categories(values)
    assert set(result.mapping.values()) == {"Electronics", "Home & Garden", "Toys & Games", "Grocery", "Apparel"}
    assert result.mapping["ELEC."] == "Electronics"
    assert result.mapping["Electornics"] == "Electronics"  # typo
    assert result.mapping["Toys"] == "Toys & Games"
    canonical = {m["canonical"] for m in result.merges}
    assert "Apparel" not in canonical


def test_distinct_categories_stay_separate(lexicon_preprocessor):
    values = ["Home"] * 50 + ["Home & Garden"] * 50 + ["Toys"] * 10 + ["Tools"] * 10
    mapping = lexicon_preprocessor.normalize_categories(values).mapping
    assert len(set(mapping.values())) == 4


def test_display_name_title_cases_shouting():
    result = LlmPreprocessor(None, enabled=False).normalize_categories(["HEALTH & BEAUTY"] * 3)
    assert result.mapping["HEALTH & BEAUTY"] == "Health & Beauty"


def test_semantic_engine_with_encoder(hashing_preprocessor):
    assert hashing_preprocessor.engine_name == "gpt2"
    assert hashing_preprocessor.model_loaded
    key, sim = hashing_preprocessor.best_match("order date", {"date": "order date of sale", "units": "quantity sold"})
    assert key == "date" and sim > 0
    status = hashing_preprocessor.status()
    assert status["enabled"] and status["loaded"] and status["error"] is None


def test_status_answers_while_the_model_is_loading():
    import threading

    release = threading.Event()

    class SlowEncoder(HashingEncoder):
        def encode(self, texts):
            release.wait(10)
            return super().encode(texts)

    pre = LlmPreprocessor(SlowEncoder(), enabled=True)
    warmup = threading.Thread(target=pre.warmup)
    warmup.start()
    try:
        status = pre.status()  # must not wait for the warm-up
        assert (status["engine"], status["loaded"], status["error"]) == ("gpt2", False, None)
    finally:
        release.set()
        warmup.join()
    assert pre.status()["loaded"]


def test_encoder_failure_falls_back_to_lexicon():
    pre = LlmPreprocessor(FailingEncoder(), enabled=True)
    assert pre.engine_name == "lexicon"
    assert "weights not available" in pre.status()["error"]
    assert pre.classify_notes(["BOGO weekend"])["BOGO weekend"].label == "promotion"


def test_disabled_preprocessor_reports_lexicon():
    pre = build_preprocessor(False, "gpt2")
    assert not pre.enabled
    assert pre.engine_name == "lexicon"
    assert pre.embed(["x"]) is None
    status = pre.status()
    assert (status["enabled"], status["engine"], status["provider"], status["error"]) == (False, "lexicon", None, None)


def test_gpt2_that_cannot_be_imported_is_reported_as_unavailable_not_switched_off(monkeypatch):
    # As without the GPT-2 packages, or when a PyTorch DLL fails to load on a PC.
    monkeypatch.setitem(sys.modules, "torch", None)
    pre = build_preprocessor(True, "gpt2")

    assert not pre.enabled  # uploads use the rules
    assert pre.engine_name == "lexicon"
    status = pre.status()
    assert (status["enabled"], status["provider"]) == (True, "gpt2")  # GPT is still on, and GPT-2 is the choice
    assert (status["engine"], status["loaded"]) == ("lexicon", False)
    assert status["error"].startswith("GPT-2 packages could not be imported (")
    assert "torch" in status["error"]
    assert pre.classify_notes(["BOGO weekend"])["BOGO weekend"].label == "promotion"


def test_empty_inputs_give_empty_results(hashing_preprocessor):
    assert hashing_preprocessor.embed([]).shape == (0, 256)
    assert hashing_preprocessor.best_match("order date", {}) == (None, 0.0)
    assert hashing_preprocessor.classify_notes(["", "  "]) == {}
    assert hashing_preprocessor.normalize_categories(["", " "]).mapping == {}


# ------------------------------------------------- the GPT-2 encoder, without PyTorch or weights


class _Tensor:
    """The few torch tensor operations Gpt2Encoder uses, on a numpy array."""

    def __init__(self, values) -> None:
        self.values = np.asarray(values, dtype=np.float64)

    def unsqueeze(self, dim):
        return _Tensor(np.expand_dims(self.values, dim))

    def float(self):
        return self

    def __mul__(self, other):
        return _Tensor(self.values * other.values)

    def __truediv__(self, other):
        return _Tensor(self.values / other.values)

    def sum(self, dim):
        return _Tensor(self.values.sum(dim))

    def mean(self, dim):
        return _Tensor(self.values.mean(dim))

    def clamp(self, min):
        return _Tensor(np.maximum(self.values, min))

    def cpu(self):
        return self

    def numpy(self):
        return self.values


class _Tokenizer:
    """One token per word; padding repeats the pad token, which GPT-2 does not have until the encoder sets one."""

    eos_token = "<eos>"

    def __init__(self) -> None:
        self.pad_token = None

    @staticmethod
    def token_id(word: str) -> int:
        return 0 if word == "<eos>" else zlib.crc32(word.encode()) % 1000 + 1

    def __call__(self, texts, padding, truncation, max_length, return_tensors):
        assert (padding, truncation, return_tensors) == (True, True, "pt")
        rows = [[self.token_id(word) for word in text.split()][:max_length] for text in texts]
        width = max(len(row) for row in rows)
        pad = self.token_id(self.pad_token)
        ids = [row + [pad] * (width - len(row)) for row in rows]
        mask = [[1] * len(row) + [0] * (width - len(row)) for row in rows]
        return {"input_ids": _Tensor(ids), "attention_mask": _Tensor(mask)}


class _Model:
    """Two layers. A token's hidden state depends only on the token and the layer, and is never zero."""

    config = types.SimpleNamespace(n_layer=2)

    def __init__(self) -> None:
        self.calls = 0

    def eval(self):
        return self

    def __call__(self, input_ids, attention_mask, output_hidden_states):
        assert output_hidden_states
        self.calls += 1
        ids = input_ids.values[..., None]
        states = [_Tensor(np.concatenate([ids * (layer + 1), np.cos(ids + layer)], axis=-1)) for layer in range(3)]
        return types.SimpleNamespace(hidden_states=tuple(states))


@pytest.fixture
def fake_gpt2(monkeypatch):
    """torch and transformers stand-ins that load the model above, recording each load."""
    model = _Model()
    loads: list[tuple[str, str, bool]] = []

    def loader(kind, made):
        def from_pretrained(name, local_files_only):
            loads.append((kind, name, local_files_only))
            return made()

        return types.SimpleNamespace(from_pretrained=from_pretrained)

    torch = types.ModuleType("torch")
    torch.no_grad = contextlib.nullcontext
    torch.stack = lambda tensors: _Tensor(np.stack([t.values for t in tensors]))
    transformers = types.ModuleType("transformers")
    transformers.AutoTokenizer = loader("tokenizer", _Tokenizer)
    transformers.AutoModel = loader("model", lambda: model)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    return types.SimpleNamespace(model=model, loads=loads, transformers=transformers)


def test_gpt2_encoder_averages_only_the_real_tokens(fake_gpt2):
    encoder = Gpt2Encoder("gpt2", local_files_only=True)
    assert not encoder.loaded

    together = encoder.encode(["Summer sale this week", "sale"])  # "sale" is padded to four tokens
    alone = Gpt2Encoder("gpt2").encode(["sale"])

    assert encoder.loaded
    assert fake_gpt2.loads[:2] == [("tokenizer", "gpt2", True), ("model", "gpt2", True)]
    assert encoder.layers == (2, 2, 2)  # layers 6 to 8 were asked for; the model has two
    assert together.dtype == np.float32 and together.shape == (2, 2)
    np.testing.assert_allclose(together[1], alone[0], rtol=1e-6)


def test_gpt2_encoder_runs_the_model_once_for_each_new_text(fake_gpt2):
    encoder = Gpt2Encoder("gpt2", batch_size=2)

    vectors = encoder.encode(["promo", "closed", "promo", "flyer", "  ", "event"])
    assert fake_gpt2.model.calls == 3  # five distinct texts, two at a time
    again = encoder.encode(["closed", "promo", ""])

    assert fake_gpt2.model.calls == 3
    assert len(fake_gpt2.loads) == 2  # loaded once
    np.testing.assert_array_equal(vectors[0], vectors[2])
    np.testing.assert_array_equal(again, vectors[[1, 0, 4]])  # a blank note is read as "empty"
    np.testing.assert_array_equal(vectors[4], encoder.encode(["empty"])[0])


def test_gpt2_whose_weights_cannot_be_loaded_falls_back_to_the_rules(fake_gpt2, monkeypatch):
    # As on a PC without internet where the GPT-2 weights were never downloaded.
    attempts = []

    def offline(name, local_files_only):
        attempts.append(name)
        raise OSError("We couldn't connect to 'https://huggingface.co' to load the files of gpt2.")

    monkeypatch.setattr(fake_gpt2.transformers.AutoTokenizer, "from_pretrained", offline)
    pre = LlmPreprocessor(Gpt2Encoder("gpt2", local_files_only=True), enabled=True)

    assert pre.warmup() is False
    assert pre.engine_name == "lexicon"
    status = pre.status()
    assert (status["engine"], status["model"], status["loaded"]) == ("lexicon", "gpt2", False)
    assert status["error"] == "OSError: We couldn't connect to 'https://huggingface.co' to load the files of gpt2."
    note = pre.classify_notes(["BOGO weekend"])["BOGO weekend"]
    assert (note.label, note.source) == ("promotion", "lexicon")
    assert pre.best_match("order date", {"date": "order date of sale"}) == (None, 0.0)
    assert attempts == ["gpt2"]  # not tried again for every upload


# ------------------------------------------------------------------ real GPT-2


@pytest.mark.gpt2
def test_gpt2_classifies_notes_without_keywords(gpt2_preprocessor):
    cases = {
        "Members-only pricing this week": "promotion",
        "Half price on all candles": "promotion",
        "Freezer broke, dairy pulled": "disruption",
        "Road works blocked entrance": "disruption",
        "Festive season shopping": "holiday",
        "Normal day": "other",
        "Busy morning": "other",
        "Inventory audit": "other",
    }
    results = gpt2_preprocessor.classify_notes(list(cases))
    for note, expected in cases.items():
        assert results[note].label == expected, note
        assert results[note].source == "gpt2"


@pytest.mark.gpt2
def test_gpt2_category_normalisation(gpt2_preprocessor):
    values = ["Electronics"] * 30 + ["ELEC."] * 3 + ["Health & Beauty"] * 20 + ["Beauty"] * 2 + ["Grocery"] * 10
    mapping = gpt2_preprocessor.normalize_categories(values).mapping
    assert mapping["ELEC."] == "Electronics"
    assert mapping["Beauty"] == "Health & Beauty"
    assert mapping["Grocery"] == "Grocery"


def test_category_judge_is_asked_only_about_pairs_the_string_rules_leave_open():
    asked: list[tuple[str, str]] = []

    class SynonymJudge(LlmPreprocessor):
        def _category_judge(self, groups):
            def judge(a, b, ratio):
                asked.append(tuple(sorted((a, b))))
                return {a, b} == {"apparel", "clothing"}

            return judge

    values = ["Clothing"] * 40 + ["Apparel"] * 10 + ["Electronics"] * 30 + ["ELEC."] * 2
    result = SynonymJudge(None, enabled=False).normalize_categories(values)
    assert result.mapping["Apparel"] == "Clothing"
    assert result.mapping["ELEC."] == "Electronics"
    assert ("elec", "electronic") not in asked  # merged by the abbreviation rule first
