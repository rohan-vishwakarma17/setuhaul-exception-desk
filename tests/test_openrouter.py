"""OpenRouter adapter without network: request translation, tool-call id round trip, zero-spend guard, errors,
and a full conversation turn driven through the adapter with a fake transport (real tools, real database)."""
import json
import uuid

import httpx
import pytest
from psycopg_pool import ConnectionPool

from app import conversation, fixture, llm
from app.booking import Ctx
from app.settings import settings
from tests.conftest import q


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENROUTER_MODEL", "google/gemma-4-31b-it:free")
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODELS", "nvidia/nemotron-3.5-lightning:free")
    monkeypatch.delenv("OPENROUTER_ALLOW_PAID", raising=False)


class Fake:
    def __init__(self, replies):
        self.replies, self.bodies = list(replies), []

    def __call__(self, url, json=None, timeout=None, headers=None):
        self.bodies.append(json)
        status, body = self.replies.pop(0)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))


def call(name, args, cid="call_1"):
    return 200, {"model": "google/gemma-4-31b-it:free", "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}


def text(t):
    return 200, {"model": "google/gemma-4-31b-it:free", "choices": [{"message": {"role": "assistant", "content": t}}]}


def test_paid_model_is_blocked(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "anthropic/some-paid-model")
    with pytest.raises(llm.ModelUnavailable) as e:
        llm.OpenRouterAdapter().generate("s", [{"role": "user", "parts": [{"text": "hi"}]}], [])
    assert e.value.reason == "PAID_MODEL_BLOCKED"


@pytest.mark.parametrize("status,reason", [(429, "QUOTA"), (402, "QUOTA"), (401, "AUTH"), (500, "PROVIDER_ERROR")])
def test_errors_map_to_degraded_reasons(env, monkeypatch, status, reason):
    monkeypatch.setattr(llm.httpx, "post", Fake([(status, {"error": {"message": "x"}})]))
    with pytest.raises(llm.ModelUnavailable) as e:
        llm.OpenRouterAdapter().generate("s", [{"role": "user", "parts": [{"text": "hi"}]}], [])
    assert e.value.reason == reason


def test_request_translation(env, monkeypatch):
    fake = Fake([text("ok")])
    monkeypatch.setattr(llm.httpx, "post", fake)
    contents = [{"role": "user", "parts": [{"text": "late"}]},
                {"role": "model", "parts": [{"functionCall": {"id": "call_9", "name": "get_status", "args": {}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "call_9", "name": "get_status", "response": {"result": {"a": 1}}}}]}]
    llm.OpenRouterAdapter().generate("SYS", contents, [conversation.TOOLS["record_eta"]])
    b = fake.bodies[0]
    assert b["model"] == "google/gemma-4-31b-it:free" and b["models"][1] == "nvidia/nemotron-3.5-lightning:free"
    assert [m["role"] for m in b["messages"]] == ["system", "user", "assistant", "tool"]
    assert b["messages"][2]["tool_calls"][0]["id"] == "call_9" and b["messages"][3]["tool_call_id"] == "call_9"
    params = b["tools"][0]["function"]["parameters"]
    assert params["type"] == "object" and params["properties"]["minutes"]["type"] == "integer"


def test_conversation_turn_through_openrouter_adapter(env, monkeypatch, db):
    """The engine + adapter + real tools: ids round-trip, mode LIVE is recorded honestly as provider 'openrouter'."""
    fixture.build("morning")
    fake = Fake([call("get_trip_context", {}, "c1"), call("set_constraints", {"earliest_local": "12"}, "c2"),
                 call("get_options", {"limit": 3}, "c3"), text("Checked at 09:36: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45.")])
    monkeypatch.setattr(llm.httpx, "post", fake)
    ctx = Ctx(q(db, "SELECT * FROM ops.principals WHERE principal_id = 'driver:DRV006'")[0], "or-test")
    with ConnectionPool(settings.database_url, min_size=1, max_size=3) as pool:
        with pool.connection() as conn:
            cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
        v = conversation.handle_message(pool, ctx, cid, "any slot after 12?", uuid.uuid4().hex)
    last = q(db, """SELECT mode, guard, text_raw AS text FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'
                    ORDER BY turn_id DESC LIMIT 1""", cid)[0]
    assert (last["mode"], last["guard"]) == ("LIVE", None) and "D2 13:00" in last["text"]
    assert "guard" not in v["turns"][-1] and "model" not in v["turns"][-1]          # driver view is an allow-list
    assert q(db, "SELECT provider FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", cid)[0]["provider"] == "openrouter"
    final_msgs = fake.bodies[-1]["messages"]
    assert [m.get("tool_call_id") for m in final_msgs if m["role"] == "tool"] == ["c1", "c2", "c3"]
    assert "Manoj" not in json.dumps(fake.bodies)          # masked context only


def test_reasoning_budget_is_separate_and_empty_reply_is_explained(env, monkeypatch):
    # live smoke 2026-11-28: a reasoning fallback spent all max_tokens thinking and returned no content
    monkeypatch.setenv("OPENROUTER_MAX_OUTPUT_TOKENS", "512")
    monkeypatch.setenv("OPENROUTER_REASONING_TOKENS", "1024")
    fake = Fake([(200, {"model": "nvidia/nemotron-3.5-lightning:free", "usage": {"completion_tokens": 1536},
                        "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": None,
                                                                            "reasoning": "x" * 40}}]})])
    monkeypatch.setattr(llm.httpx, "post", fake)
    with pytest.raises(llm.ModelUnavailable) as e:
        llm.OpenRouterAdapter().generate("s", [{"role": "user", "parts": [{"text": "hi"}]}], [])
    b = fake.bodies[0]
    assert b["max_tokens"] == 1536 and b["reasoning"] == {"max_tokens": 1024, "exclude": True}
    assert e.value.reason == "EMPTY" and "finish_reason=length" in e.value.detail and "reasoning_chars=40" in e.value.detail
