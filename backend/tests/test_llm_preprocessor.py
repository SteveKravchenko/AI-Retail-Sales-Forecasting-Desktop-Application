from __future__ import annotations

import sys
from collections import Counter

import pytest

from app.services.llm_preprocessor import (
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
