"""Narrow model gateway. One provider (Gemini REST), one test adapter (scripted replay).

* Model id, key and caps come from the environment; there is no paid fallback and no retry storm.
* Requests contain only masked text and tool results (the free tier lets Google use submitted content).
* Every reply is tagged with its mode: LIVE (a real model call) or REPLAY (scripted, for CI and evidence).
  A REPLAY reply must never be presented as LIVE; chat_turns.mode records which one produced each turn.
"""
from __future__ import annotations

import json
import os
import time

import httpx

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class ModelUnavailable(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


class GeminiAdapter:
    mode = "LIVE"
    provider = "google-gemini"

    def __init__(self):
        self.key = os.environ.get("GEMINI_API_KEY", "")
        self.model = os.environ.get("GEMINI_MODEL", "")
        self.timeout = float(os.environ.get("GEMINI_TIMEOUT_S", "20"))
        self.max_tokens = int(os.environ.get("GEMINI_MAX_OUTPUT_TOKENS", "512"))

    @property
    def available(self) -> bool:
        return bool(self.key and self.model)

    def generate(self, system: str, contents: list[dict], tools: list[dict]) -> list[dict]:
        if not self.available:
            raise ModelUnavailable("NO_CREDENTIALS", "GEMINI_API_KEY or GEMINI_MODEL not set")
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": self.max_tokens}}
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        t0 = time.monotonic()
        try:
            r = httpx.post(GEMINI_URL.format(model=self.model), json=body, timeout=self.timeout,
                           headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
        except httpx.TimeoutException:
            raise ModelUnavailable("TIMEOUT", f"no response in {self.timeout}s")
        except httpx.HTTPError as exc:
            raise ModelUnavailable("NETWORK", type(exc).__name__)
        self.last_latency_ms = round((time.monotonic() - t0) * 1000)
        if r.status_code == 429:
            raise ModelUnavailable("QUOTA", "rate limit or free-tier quota exhausted")
        if r.status_code in (401, 403):
            raise ModelUnavailable("AUTH", f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise ModelUnavailable("PROVIDER_ERROR", f"HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        cands = data.get("candidates") or []
        if not cands or "content" not in cands[0]:
            raise ModelUnavailable("EMPTY", str(data.get("promptFeedback", ""))[:200])
        return cands[0]["content"].get("parts", [])     # echoed back verbatim (keeps any thought signatures)


class ScriptedAdapter:
    """Deterministic replay: returns pre-written model outputs in order. The tools still run for real."""
    mode = "REPLAY"
    provider = "replay"

    def __init__(self, script: list[dict], name: str = "scripted"):
        self.script, self.i, self.model = list(script), 0, f"replay:{name}"
        self.available = True
        self.last_latency_ms = 0

    def generate(self, system: str, contents: list[dict], tools: list[dict]) -> list[dict]:
        if self.i >= len(self.script):
            raise ModelUnavailable("REPLAY_EXHAUSTED", "script has no more steps")
        step = self.script[self.i]
        self.i += 1
        if "fail" in step:
            raise ModelUnavailable(step["fail"], "scripted failure")
        allowed = {t["name"] for t in tools}
        if "call" in step and step["call"] not in allowed:
            raise AssertionError(f"replay step calls {step['call']} which is not bound in this state ({sorted(allowed)})")
        return [{"functionCall": {"name": step["call"], "args": step.get("args", {})}}] if "call" in step else [{"text": step["text"]}]


def _lower_types(schema):
    """Gemini-style schema (OBJECT/STRING…) -> JSON Schema (object/string…)."""
    if isinstance(schema, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else _lower_types(v)) for k, v in schema.items()}
    if isinstance(schema, list):
        return [_lower_types(v) for v in schema]
    return schema


class OpenRouterAdapter:
    """OpenRouter chat completions (OpenAI-compatible) behind the same narrow interface.

    Zero-spend guard: every model id (primary and fallbacks) must end in ':free' unless OPENROUTER_ALLOW_PAID=1.
    The engine speaks Gemini-shaped contents; this adapter translates both ways and keeps tool-call ids.
    """
    mode = "LIVE"
    provider = "openrouter"
    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self):
        self.key = os.environ.get("OPENROUTER_API_KEY", "")
        self.model = os.environ.get("OPENROUTER_MODEL", "")
        self.fallbacks = [m.strip() for m in os.environ.get("OPENROUTER_FALLBACK_MODELS", "").split(",") if m.strip()]
        self.timeout = float(os.environ.get("OPENROUTER_TIMEOUT_S", "30"))
        self.max_tokens = int(os.environ.get("OPENROUTER_MAX_OUTPUT_TOKENS", "512"))
        # reasoning models (e.g. the nemotron fallbacks) count hidden reasoning against max_tokens; without a separate
        # budget they can spend all 512 thinking and return no reply (finish_reason=length, seen in live smoke)
        self.reasoning_tokens = int(os.environ.get("OPENROUTER_REASONING_TOKENS", "1024"))
        self.allow_paid = os.environ.get("OPENROUTER_ALLOW_PAID") == "1"
        self.last_latency_ms = 0
        self.served_by = None

    @property
    def available(self) -> bool:
        return bool(self.key and self.model)

    @staticmethod
    def to_messages(system: str, contents: list[dict]) -> list[dict]:
        msgs = [{"role": "system", "content": system}]
        for c in contents:
            texts = [p["text"] for p in c["parts"] if "text" in p]
            calls = [p["functionCall"] for p in c["parts"] if "functionCall" in p]
            results = [p["functionResponse"] for p in c["parts"] if "functionResponse" in p]
            if c["role"] == "model":
                m = {"role": "assistant", "content": " ".join(texts) or None}
                if calls:
                    m["tool_calls"] = [{"id": fc.get("id") or f"call_{i}", "type": "function",
                                        "function": {"name": fc["name"], "arguments": json.dumps(fc.get("args") or {})}}
                                       for i, fc in enumerate(calls)]
                msgs.append(m)
            else:
                for i, fr in enumerate(results):
                    msgs.append({"role": "tool", "tool_call_id": fr.get("id") or f"call_{i}",
                                 "content": json.dumps(fr.get("response", {}), ensure_ascii=False)})
                if texts:
                    msgs.append({"role": "user", "content": "\n".join(texts)})
        return msgs

    def generate(self, system: str, contents: list[dict], tools: list[dict]) -> list[dict]:
        if not self.available:
            raise ModelUnavailable("NO_CREDENTIALS", "OPENROUTER_API_KEY or OPENROUTER_MODEL not set")
        models = [self.model] + [m for m in self.fallbacks if m != self.model]
        if not self.allow_paid and any(not m.endswith(":free") for m in models):
            raise ModelUnavailable("PAID_MODEL_BLOCKED", "only ':free' model ids are allowed (zero-spend guard)")
        body = {"model": models[0], "messages": self.to_messages(system, contents), "temperature": 0.2,
                "max_tokens": self.max_tokens + self.reasoning_tokens,
                "reasoning": {"max_tokens": self.reasoning_tokens, "exclude": True}}
        if len(models) > 1:
            body["models"] = models                      # OpenRouter fallback routing, all ':free'
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": _lower_types(t.get("parameters") or {"type": "OBJECT", "properties": {}})}}
                             for t in tools]
            body["tool_choice"] = "auto"
        t0 = time.monotonic()
        try:
            r = httpx.post(self.URL, json=body, timeout=self.timeout,
                           headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                                    "X-Title": "SetuHaul exception desk (portfolio demo)"})
        except httpx.TimeoutException:
            raise ModelUnavailable("TIMEOUT", f"no response in {self.timeout}s")
        except httpx.HTTPError as exc:
            raise ModelUnavailable("NETWORK", type(exc).__name__)
        self.last_latency_ms = round((time.monotonic() - t0) * 1000)
        if r.status_code == 429:
            raise ModelUnavailable("QUOTA", "free-model rate limit (per minute/day) or upstream limit")
        if r.status_code == 402:
            raise ModelUnavailable("QUOTA", "credit limit")
        if r.status_code in (401, 403):
            raise ModelUnavailable("AUTH", f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise ModelUnavailable("PROVIDER_ERROR", f"HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        if data.get("error"):
            raise ModelUnavailable("PROVIDER_ERROR", str(data["error"])[:200])
        choices = data.get("choices") or []
        if not choices:
            raise ModelUnavailable("EMPTY", "no choices")
        self.served_by = data.get("model")
        msg = choices[0].get("message") or {}
        parts = []
        if msg.get("content"):
            parts.append({"text": msg["content"]})
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparseable": tc["function"].get("arguments", "")[:200]}
            parts.append({"functionCall": {"id": tc.get("id"), "name": tc["function"]["name"], "args": args}})
        if not parts:
            raise ModelUnavailable("EMPTY", f"empty message; served_by={self.served_by} "
                                            f"finish_reason={choices[0].get('finish_reason')} "
                                            f"reasoning_chars={len(msg.get('reasoning') or '')} "
                                            f"completion_tokens={(data.get('usage') or {}).get('completion_tokens')}")
        return parts


class NoModelAdapter:
    mode, provider, model, available = "LIVE", "none", None, False

    def generate(self, system, contents, tools):
        raise ModelUnavailable("NO_CREDENTIALS", "LLM_PROVIDER=none")


def default_adapter():
    """LLM_PROVIDER=openrouter|gemini; otherwise OpenRouter when its key is set, else Gemini."""
    choice = os.environ.get("LLM_PROVIDER", "").lower()
    if choice == "none":                       # tests / keyless runs: always the honest degraded path, never a live call
        return NoModelAdapter()
    if choice == "gemini" or (not choice and not os.environ.get("OPENROUTER_API_KEY")):
        return GeminiAdapter()
    return OpenRouterAdapter()
