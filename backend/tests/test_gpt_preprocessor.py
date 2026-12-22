"""GPT preprocessing against a scripted OpenAI-compatible server, plus an opt-in run against a real one."""

from __future__ import annotations

import json
import os
import sys
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.csv_ingest import FIELD_SPECS, detect_column_mapping
from app.services.gpt_client import GptClient, GptError
from app.services.gpt_preprocessor import GptPreprocessor, build_configured_preprocessor
from app.services.llm_preprocessor import LlmPreprocessor

from .conftest import HashingEncoder

LIVE_URL = os.environ.get("RSF_TEST_GPT_BASE_URL")
LIVE_MODEL = os.environ.get("RSF_TEST_GPT_MODEL")
LIVE_KEY = os.environ.get("RSF_TEST_GPT_API_KEY")


class FakeGpt:
    """Answers like a GPT model would, from scripted lookup tables, and records every request."""

    def __init__(self, notes=None, groups=(), columns=None, fail=None):
        self.notes = notes or {}
        self.groups = [set(g) for g in groups]
        self.columns = columns or {}
        self.fail = fail  # an httpx.Response to send instead of an answer
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        body = json.loads(request.content)
        self.requests.append(body)
        if self.fail is not None:
            return self.fail
        task = body["response_format"]["json_schema"]["name"]
        user = body["messages"][1]["content"]
        if task == "note_labels":
            items = json.loads(user.split("\n", 1)[1])
            answer = {
                "labels": [
                    {"id": item["id"], "label": self.notes.get(item["note"], "other"), "certainty": "high"}
                    for item in items
                    if item["note"] in self.notes or not self.notes.get("__skip_unknown__")
                ]
            }
        elif task == "category_groups":
            items = json.loads(user.split("\n", 1)[1])
            answer = {"groups": []}
            for group in self.groups:
                ids = [item["id"] for item in items if set(item["names"]) & group]
                if len(ids) >= 2:
                    answer["groups"].append(ids)
        else:  # column_field
            header = json.loads(user.split("\n", 1)[0].split(": ", 1)[1])
            answer = {"field": self.columns.get(header, "none"), "certainty": "high"}
        message = {"role": "assistant", "content": json.dumps(answer)}
        return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop", "message": message}]})

    def count(self, task: str) -> int:
        return sum(1 for r in self.requests if r["response_format"]["json_schema"]["name"] == task)


def gpt_preprocessor(fake: FakeGpt, fallback: LlmPreprocessor | None = None, api_key=None) -> GptPreprocessor:
    client = GptClient(
        "http://localhost:11434/v1", "gpt-test", api_key, transport=httpx.MockTransport(fake), sleep=lambda _s: None
    )
    return GptPreprocessor(client, fallback or LlmPreprocessor(None, enabled=False))


# ------------------------------------------------------------------ notes


def test_notes_are_labelled_by_gpt_and_checked_against_the_lexicon():
    fake = FakeGpt(
        notes={
            "Members-only pricing this week": "promotion",
            "Freezer broke, dairy pulled": "disruption",
            "BOGO weekend": "promotion",
            "No discount this week": "other",
            "Closed early for Christmas Eve": "disruption",
        }
    )
    pre = gpt_preprocessor(fake)
    results = pre.classify_notes(list(fake.notes) + ["  BOGO weekend  ", ""])

    assert {n: r.label for n, r in results.items()} == fake.notes
    # No keyword: GPT alone, at its stated certainty.
    assert results["Members-only pricing this week"].source == "gpt"
    assert results["Members-only pricing this week"].confidence == 0.9
    # Keyword and GPT agree.
    assert results["BOGO weekend"].source == "lexicon+gpt" and results["BOGO weekend"].confidence == 0.95
    # GPT read the whole note and overrules the keyword "discount".
    assert results["No discount this week"].source == "gpt"
    assert pre.engine_name == "gpt" and pre.model_loaded and pre.active_model == "gpt-test"
    assert fake.count("note_labels") == 1


def test_notes_go_in_batches_and_are_remembered():
    notes = [f"Note number {i}" for i in range(95)]
    fake = FakeGpt(notes={n: "other" for n in notes})
    pre = gpt_preprocessor(fake)
    assert len(pre.classify_notes(notes)) == 95
    sizes = sorted(len(json.loads(r["messages"][1]["content"].split("\n", 1)[1])) for r in fake.requests)
    assert sizes == [15, 40, 40]
    pre.classify_notes(notes[:10])
    assert len(fake.requests) == 3  # answered from memory


def test_notes_the_model_skipped_fall_back_to_the_lexicon():
    fake = FakeGpt(notes={"__skip_unknown__": "yes", "Members-only pricing": "promotion"})
    pre = gpt_preprocessor(fake)
    results = pre.classify_notes(["Members-only pricing", "Summer sale - 20% off", "Shelf reorganised"])
    assert results["Members-only pricing"].source == "gpt"
    assert (results["Summer sale - 20% off"].label, results["Summer sale - 20% off"].source) == ("promotion", "lexicon")
    assert results["Shelf reorganised"].label == "other"


def test_server_errors_hand_the_work_to_the_fallback_until_the_server_recovers():
    fake = FakeGpt(notes={"BOGO weekend": "promotion"}, fail=httpx.Response(503, text="busy"))
    fallback = LlmPreprocessor(HashingEncoder(), enabled=True)
    pre = gpt_preprocessor(fake, fallback)

    results = pre.classify_notes(["BOGO weekend"])
    assert results["BOGO weekend"].label == "promotion"
    assert results["BOGO weekend"].source == "lexicon+gpt2"  # from the GPT-2 fallback
    assert pre.engine_name == "gpt2"
    status = pre.status()
    assert status["engine"] == "gpt2" and not status["loaded"] and "503" in status["error"]
    assert len(fake.requests) == 3  # the first try and two retries

    fake.fail = None
    assert pre.classify_notes(["BOGO weekend"])["BOGO weekend"].source == "lexicon+gpt"
    assert pre.engine_name == "gpt" and pre.status()["error"] is None


def test_a_refused_key_stops_further_requests():
    fake = FakeGpt(fail=httpx.Response(401, json={"error": {"message": "Incorrect API key provided"}}))
    pre = gpt_preprocessor(fake, api_key="sk-wrong")
    assert pre.classify_notes(["BOGO weekend"])["BOGO weekend"].source == "lexicon"
    assert pre.classify_notes(["Christmas rush"])["Christmas rush"].label == "holiday"
    assert len(fake.requests) == 1
    assert "API key was refused" in pre.status()["error"]
    assert pre.engine_name == "lexicon" and not pre.warmup()


def test_reporting_on_the_fallback_does_not_load_it():
    encoder = HashingEncoder()
    pre = gpt_preprocessor(
        FakeGpt(fail=httpx.Response(401, json={"error": "no"})), LlmPreprocessor(encoder, enabled=True)
    )
    pre._failed(GptError("refused", permanent=True))

    assert pre.engine_name == "gpt2"
    status = pre.status()
    assert (status["engine"], status["fallback"], status["loaded"]) == ("gpt2", "gpt2", False)
    assert encoder.calls == 0  # health checks stay instant while the GPT server is down

    assert not pre.warmup()
    assert encoder.calls > 0 and pre.fallback.model_loaded  # a failed warm-up prepares GPT-2 instead


def test_a_fallback_that_cannot_load_is_reported_as_the_lexicon():
    from .conftest import FailingEncoder

    pre = gpt_preprocessor(
        FakeGpt(fail=httpx.Response(503, text="down")), LlmPreprocessor(FailingEncoder(), enabled=True)
    )
    results = pre.classify_notes(["BOGO weekend"])
    assert results["BOGO weekend"].source == "lexicon"
    assert pre.engine_name == "lexicon" and pre.status()["fallback"] == "lexicon"


# ------------------------------------------------------------- categories


def test_categories_merge_synonyms_the_model_groups():
    fake = FakeGpt(groups=[{"Clothing", "Apparel"}])
    pre = gpt_preprocessor(fake)
    values = ["Clothing"] * 40 + ["Apparel"] * 10 + ["Electronics"] * 30 + ["ELEC."] * 2 + ["Garden"] * 20
    values += ["Toys & Games"] * 30 + ["Toys"] * 3
    mapping = pre.normalize_categories(values).mapping
    assert mapping["Apparel"] == "Clothing"  # grouped by the model
    assert mapping["ELEC."] == "Electronics"  # string rule
    assert mapping["Toys"] == "Toys & Games"  # sub-category rule
    assert mapping["Garden"] == "Garden"
    sent = json.loads(fake.requests[0]["messages"][1]["content"].split("\n", 1)[1])
    assert {"id": 0, "names": ["Clothing"]} in sent  # original spellings, not normalised keys


def test_category_grouping_ignores_nonsense_ids():
    pre = gpt_preprocessor(FakeGpt())
    pre.client.complete_json = lambda *a: {"groups": [[0, 99], [-1, 0], "x", [1, 1]]}
    mapping = pre.normalize_categories(["Clothing"] * 5 + ["Apparel"] * 5).mapping
    assert len(set(mapping.values())) == 2


def test_category_grouping_falls_back_when_the_server_is_down():
    fake = FakeGpt(groups=[{"Clothing", "Apparel"}], fail=httpx.Response(500, text="down"))
    pre = gpt_preprocessor(fake)
    mapping = pre.normalize_categories(["Clothing"] * 5 + ["Apparel"] * 5 + ["ELEC."] + ["Electronics"] * 5).mapping
    assert mapping["Apparel"] == "Apparel" and mapping["ELEC."] == "Electronics"


# ---------------------------------------------------------------- columns


def test_column_headers_are_matched_by_the_model():
    fake = FakeGpt(columns={"Txn Day": "date", "Throughput": "units", "Remarks": "notes"})
    pre = gpt_preprocessor(fake)
    fields = {f: FIELD_SPECS[f].description for f in FIELD_SPECS}
    assert pre.best_match("Throughput", fields) == ("units", 0.9)
    assert pre.best_match("Region", fields) == (None, 0.0)
    assert pre.best_match("Throughput", fields) == ("units", 0.9)
    assert fake.count("column_field") == 2  # the repeat came from memory

    import pandas as pd

    frame = pd.DataFrame(
        {
            "Txn Day": ["2024-01-05", "2024-02-05", "2024-03-05"],
            "Throughput": ["10", "12", "9"],
            "Remarks": ["Promo", "", "Storm"],
        }
    )
    mapping, methods = detect_column_mapping(frame, pre)
    assert mapping["units"] == "Throughput" and methods["units"] == "gpt"  # the rules would only guess from its numbers


# ------------------------------------------------------------- set-up & API


def test_warmup_checks_the_model_is_offered():
    pre = gpt_preprocessor(FakeGpt())
    assert pre.warmup() and pre.status()["loaded"]

    client = GptClient(
        "http://localhost:11434/v1",
        "gpt-oss:120b",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": [{"id": "gpt-oss:20b"}]})),
    )
    pre = GptPreprocessor(client, LlmPreprocessor(None, enabled=False))
    assert not pre.warmup()
    assert "does not offer the model 'gpt-oss:120b'" in pre.status()["error"]


def test_settings_choose_the_engine(tmp_path, monkeypatch):
    # GPT-2 is only named here, never loaded, so the choice is the same whether or not its packages are installed.
    # Without them, the GPT-2 engine reports itself unavailable (see test_llm_preprocessor) and the fallback is "lexicon".
    for name in ("torch", "transformers"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    base = {"_env_file": None, "llm_offline": True, "gpt2_model": str(tmp_path / "missing")}
    gpt2 = build_configured_preprocessor(Settings(**base))
    assert type(gpt2) is LlmPreprocessor and gpt2.status()["provider"] == "gpt2"

    gpt = build_configured_preprocessor(
        Settings(**base, llm_provider="OpenAI", openai_model="gpt-oss:20b", openai_base_url="http://localhost:11434")
    )
    assert isinstance(gpt, GptPreprocessor)
    status = gpt.status()
    assert status == {
        "enabled": True,
        "engine": "gpt",
        "provider": "openai",
        "model": "gpt-oss:20b",
        "server": "localhost:11434",
        "fallback": "gpt2",
        "loaded": False,
        "error": None,
    }
    assert not gpt.client.has_api_key

    off = build_configured_preprocessor(Settings(**base, llm_enabled=False, llm_provider="openai"))
    assert not off.enabled


def test_settings_keep_the_key_secret_and_check_the_address():
    settings = Settings(_env_file=None, openai_api_key="sk-very-secret")
    assert "sk-very-secret" not in repr(settings) and "sk-very-secret" not in str(settings.model_dump())
    assert settings.openai_base_url == "https://api.openai.com/v1"
    with pytest.raises(ValueError, match="must start with http"):
        Settings(_env_file=None, openai_base_url="localhost:11434")
    with pytest.raises(ValueError):
        Settings(_env_file=None, llm_provider="gpt-7")


def test_environment_variables_select_gpt(monkeypatch):
    monkeypatch.setenv("RSF_LLM_PROVIDER", "openai")
    monkeypatch.setenv("RSF_OPENAI_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("RSF_OPENAI_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("RSF_OPENAI_API_KEY", "lm-studio")
    settings = Settings(_env_file=None)
    assert (settings.llm_provider, settings.openai_model) == ("openai", "openai/gpt-oss-20b")
    assert settings.openai_api_key.get_secret_value() == "lm-studio"


def test_upload_through_the_api_uses_gpt(tmp_path, sample_csv):
    fake = FakeGpt(notes={"Store closed due to snowstorm": "disruption"})
    pre = gpt_preprocessor(fake, LlmPreprocessor(HashingEncoder(), enabled=True))
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'gpt.db'}", data_dir=tmp_path / "data")
    with TestClient(create_app(settings, preprocessor=pre), base_url="http://127.0.0.1:8000") as client:
        llm = client.get("/health").json()["llm"]
        assert (llm["engine"], llm["provider"], llm["model"], llm["fallback"]) == ("gpt", "openai", "gpt-test", "gpt2")

        response = client.post(
            "/api/v1/datasets", files={"file": ("sales.csv", sample_csv, "text/csv")}, data={"name": "GPT run"}
        )
        assert response.status_code == 201, response.text
        summary = response.json()["preprocessing"]
        assert summary["engine"] == "gpt" and summary["model"] == "gpt-test"
        assert set(summary["notes"]["sources"]) <= {"gpt", "lexicon+gpt"}
        assert fake.count("note_labels") >= 1 and fake.count("category_groups") == 1

        classified = client.post(
            "/api/v1/preprocessing/classify-notes", json={"notes": ["Store closed due to snowstorm"]}
        ).json()
        assert classified["engine"] == "gpt"
        assert classified["results"][0]["label"] == "disruption"


# ------------------------------------------------------------ real server


@pytest.fixture(scope="module")
def live_gpt():
    if not (LIVE_URL and LIVE_MODEL):
        pytest.skip("RSF_TEST_GPT_BASE_URL and RSF_TEST_GPT_MODEL not set")
    client = GptClient(LIVE_URL, LIVE_MODEL, LIVE_KEY, timeout=900)
    pre = GptPreprocessor(client, LlmPreprocessor(None, enabled=False))
    if not pre.warmup():
        pytest.skip(f"GPT server not usable: {pre.status()['error']}")
    return pre


@pytest.mark.gpt_live
def test_live_gpt_classifies_notes(live_gpt):
    cases = {
        # The notes GPT-2 is tested on.
        "Members-only pricing this week": "promotion",
        "Half price on all candles": "promotion",
        "Freezer broke, dairy pulled": "disruption",
        "Road works blocked entrance": "disruption",
        "Festive season shopping": "holiday",
        "Normal day": "other",
        "Busy morning": "other",
        "Inventory audit": "other",
        # Harder notes: GPT-2 calls the first a promotion and the last a disruption.
        "No discount this week": "other",
        "Closed early for Christmas Eve": "disruption",
        "Card terminals offline all afternoon": "disruption",
        "Two for one on pasta sauces": "promotion",
    }
    results = live_gpt.classify_notes(list(cases))
    wrong = {note: results[note].label for note, label in cases.items() if results[note].label != label}
    assert not wrong, wrong
    assert {r.source for r in results.values()} <= {"gpt", "lexicon+gpt"}


@pytest.mark.gpt_live
def test_live_gpt_groups_categories(live_gpt):
    values = (
        ["Clothing"] * 40
        + ["Apparel"] * 6
        + ["Mobile Phones"] * 30
        + ["Cell Phones"] * 3
        + ["Grocery"] * 20
        + ["Garden"] * 10
        + ["Hardware"] * 10
    )
    mapping = live_gpt.normalize_categories(values).mapping
    assert mapping["Apparel"] == "Clothing"
    assert mapping["Cell Phones"] == "Mobile Phones"
    assert len({mapping["Grocery"], mapping["Garden"], mapping["Hardware"], mapping["Clothing"]}) == 4


@pytest.mark.gpt_live
def test_live_gpt_matches_column_headers(live_gpt):
    fields = {f: FIELD_SPECS[f].description for f in FIELD_SPECS}
    assert live_gpt.best_match("Qty Shipped", fields)[0] == "units"
    assert live_gpt.best_match("Txn Day", fields)[0] == "date"
    assert live_gpt.best_match("Net Takings", fields)[0] == "revenue"
