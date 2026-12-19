from __future__ import annotations

import json

import httpx
import pytest

from app.services.gpt_client import GptClient, GptError, extract_json, normalize_base_url

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}


def chat_answer(content, finish_reason="stop", **message):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content, **message},
            }
        ],
    }


class FakeServer:
    """Scripted OpenAI-compatible server: each request gets the next response in ``responses``."""

    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


def make_client(server, api_key="sk-test", base_url="https://api.openai.com/v1", model="gpt-test", sleeps=None):
    return GptClient(
        base_url,
        model,
        api_key,
        transport=httpx.MockTransport(server),
        sleep=(sleeps.append if sleeps is not None else lambda _s: None),
    )


def test_asks_for_structured_json_and_returns_the_object():
    server = FakeServer(httpx.Response(200, json=chat_answer('{"answer": "yes"}')))
    client = make_client(server)

    assert client.complete_json("system text", "user text", "reply", SCHEMA) == {"answer": "yes"}

    request = server.requests[0]
    assert request.url == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = server.body()
    assert body["model"] == "gpt-test"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "strict": True, "schema": SCHEMA},
    }
    # Reasoning models refuse a custom temperature, so none is sent.
    assert "temperature" not in body


def test_local_server_without_key_sends_no_authorization():
    server = FakeServer(httpx.Response(200, json=chat_answer('{"answer": "ok"}')))
    client = make_client(server, api_key="  ", base_url="http://localhost:11434")
    client.complete_json("s", "u", "reply", SCHEMA)
    assert "authorization" not in server.requests[0].headers
    assert server.requests[0].url == "http://localhost:11434/v1/chat/completions"
    assert client.server == "localhost:11434" and not client.is_openai and not client.has_api_key


@pytest.mark.parametrize(
    "given,expected",
    [
        ("http://localhost:11434", "http://localhost:11434/v1"),
        ("http://localhost:1234/v1/", "http://localhost:1234/v1"),
        (" https://api.openai.com/v1 ", "https://api.openai.com/v1"),
        ("http://gpu-box:8000/openai/v1", "http://gpu-box:8000/openai/v1"),
    ],
)
def test_base_url_normalisation(given, expected):
    assert normalize_base_url(given) == expected


@pytest.mark.parametrize("bad", ["", "localhost:11434", "ftp://example.com/v1", "http://"])
def test_base_url_must_be_http(bad):
    with pytest.raises(ValueError):
        normalize_base_url(bad)


@pytest.mark.parametrize(
    "content",
    [
        '{"answer": "x"}',
        '```json\n{"answer": "x"}\n```',
        'Here you go:\n{"answer": "x"}\nThanks',
    ],
)
def test_extract_json_tolerates_wrapping(content):
    assert extract_json(content) == {"answer": "x"}


def test_extract_json_rejects_prose():
    with pytest.raises(GptError, match="not the JSON"):
        extract_json("I cannot help with that.")


def test_refused_key_is_permanent():
    server = FakeServer(
        httpx.Response(401, json={"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}})
    )
    with pytest.raises(GptError, match="API key was refused") as info:
        make_client(server).complete_json("s", "u", "reply", SCHEMA)
    assert info.value.permanent and info.value.status_code == 401
    assert len(server.requests) == 1


def test_unknown_model_is_permanent():
    server = FakeServer(httpx.Response(404, json={"error": {"message": "The model `gpt-x` does not exist"}}))
    with pytest.raises(GptError, match="has no model 'gpt-test'") as info:
        make_client(server).complete_json("s", "u", "reply", SCHEMA)
    assert info.value.permanent


def test_rate_limit_is_retried_after_the_advertised_wait():
    sleeps: list[float] = []
    server = FakeServer(
        httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "Rate limit reached"}}),
        httpx.Response(503, text="overloaded"),
        httpx.Response(200, json=chat_answer('{"answer": "late"}')),
    )
    assert make_client(server, sleeps=sleeps).complete_json("s", "u", "reply", SCHEMA) == {"answer": "late"}
    assert sleeps == [3.0, 2.0]


def test_rate_limit_gives_up_after_the_retries():
    server = FakeServer(*[httpx.Response(500, json={"error": "boom"}) for _ in range(3)])
    with pytest.raises(GptError, match="answered 500: boom") as info:
        make_client(server).complete_json("s", "u", "reply", SCHEMA)
    assert not info.value.permanent
    assert len(server.requests) == 3


def test_account_without_credit_is_not_retried():
    server = FakeServer(
        httpx.Response(
            429, json={"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}
        )
    )
    with pytest.raises(GptError, match="no credit") as info:
        make_client(server).complete_json("s", "u", "reply", SCHEMA)
    assert info.value.permanent and len(server.requests) == 1


def test_server_without_structured_outputs_gets_plain_json_mode():
    server = FakeServer(
        httpx.Response(400, json={"error": {"message": "response_format json_schema is not supported"}}),
        httpx.Response(200, json=chat_answer('{"answer": "plain"}')),
        httpx.Response(200, json=chat_answer('{"answer": "again"}')),
    )
    client = make_client(server, api_key=None, base_url="http://localhost:1234/v1")
    assert client.complete_json("Label notes.", "u", "reply", SCHEMA) == {"answer": "plain"}
    retry = server.body(1)
    assert retry["response_format"] == {"type": "json_object"}
    assert '"required": ["answer"]' in retry["messages"][0]["content"]  # the schema moves into the prompt
    # Later requests go straight to plain JSON mode.
    client.complete_json("Label notes.", "u", "reply", SCHEMA)
    assert server.body(2)["response_format"] == {"type": "json_object"}


def test_unreachable_server_is_a_temporary_error():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = GptClient("http://localhost:11434/v1", "gpt-oss:20b", transport=httpx.MockTransport(refuse))
    with pytest.raises(GptError, match="Cannot reach the GPT server localhost:11434") as info:
        client.complete_json("s", "u", "reply", SCHEMA)
    assert not info.value.permanent


def test_timeout_names_the_limit():
    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    client = GptClient("http://localhost:11434/v1", "m", timeout=42, transport=httpx.MockTransport(slow))
    with pytest.raises(GptError, match="did not answer within 42 seconds"):
        client.complete_json("s", "u", "reply", SCHEMA)


@pytest.mark.parametrize(
    "answer,match",
    [
        (chat_answer(None, refusal="I can't help with that."), "declined"),
        (chat_answer('{"answer": "trunc', finish_reason="length"), "cut off"),
        (chat_answer(""), "empty"),
        ({"choices": []}, "no choices"),
    ],
)
def test_unusable_answers(answer, match):
    server = FakeServer(httpx.Response(200, json=answer))
    with pytest.raises(GptError, match=match):
        make_client(server).complete_json("s", "u", "reply", SCHEMA)


def test_list_and_check_models():
    listing = {
        "object": "list",
        "data": [
            {"id": "gpt-test", "object": "model", "created": 1765000000, "owned_by": "openai"},
            {"id": "other-model", "object": "model"},
        ],
    }
    server = FakeServer(httpx.Response(200, json=listing), httpx.Response(200, json=listing))
    client = make_client(server)
    models = client.list_models()
    assert [m.id for m in models] == ["gpt-test", "other-model"]
    assert models[0].created == 1765000000 and models[1].created is None
    client.check_model()  # offered: no error
    assert server.requests[0].url == "https://api.openai.com/v1/models"


def test_check_model_names_what_the_server_offers():
    listing = {"data": [{"id": "gpt-oss:20b"}, {"id": "llama3.2"}]}
    server = FakeServer(httpx.Response(200, json=listing))
    client = make_client(server, api_key=None, base_url="http://localhost:11434/v1", model="gpt-oss:120b")
    with pytest.raises(
        GptError, match="does not offer the model 'gpt-oss:120b'. It offers: gpt-oss:20b, llama3.2"
    ) as info:
        client.check_model()
    assert info.value.permanent


def test_check_model_skips_servers_without_a_model_list():
    server = FakeServer(httpx.Response(404, text="Not Found"))
    make_client(server, base_url="http://localhost:8080/v1").check_model()


def test_missing_model_name_is_permanent():
    client = make_client(FakeServer(), model=" ")
    with pytest.raises(GptError, match="No GPT model is chosen") as info:
        client.complete_json("s", "u", "reply", SCHEMA)
    assert info.value.permanent
    with pytest.raises(GptError, match="No GPT model is chosen"):
        client.check_model()
