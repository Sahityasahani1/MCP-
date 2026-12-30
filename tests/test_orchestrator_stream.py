"""Failover boundary streaming tests for [P1.5] AgentOrchestrator."""

import asyncio
import json
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
MCP_DIR = PROJECT_ROOT / "mcp_server"
for p in (str(BACKEND_DIR), str(MCP_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.agent.orchestrator import AgentOrchestrator
from app.agent.memory import session_memory
import app.agent.orchestrator as orch_mod


def _create_test_user(label: str) -> str:
    user = orch_mod.amra_db.create_user(
        f"{label}_{uuid.uuid4().hex[:8]}@byok-test.local",
        None,
        f"BYOK {label}",
    )
    return user["id"]


class _FakeFailPreAdapter:
    model_name = "gemini-fake"

    async def generate_stream(self, messages, tools_manifest=None):
        if False:
            yield {}
        raise RuntimeError("Gemini pre-stream 404")


class _FakeMidFailAdapter:
    def __init__(self, name, poison_text):
        self.model_name = name
        self.poison = poison_text

    async def generate_stream(self, messages, tools_manifest=None):
        yield {"type": "delta", "content": self.poison}
        raise RuntimeError("Mid-stream connection reset")


class _FakeHealthyGroqAdapter:
    model_name = "llama-3.3-70b-versatile"

    async def generate_stream(self, messages, tools_manifest=None):
        yield {"type": "delta", "content": "Verified "}
        yield {"type": "delta", "content": "Groq response."}
        yield {
            "type": "meta",
            "provider": "groq",
            "model": self.model_name,
            "prompt_tokens": 12,
            "completion_tokens": 4,
            "cost_usd": 0.0,
            "text": "Verified Groq response.",
        }


def _collect_events(coro):
    async def _run():
        events = []
        async for ch in coro:
            if ch.startswith("data: "):
                events.append(json.loads(ch[6:].strip()))
        return events
    return asyncio.run(_run())


def test_primary_mid_stream_failure_failover_has_no_torn_or_duplicate_deltas(monkeypatch):
    monkeypatch.setattr(orch_mod.settings, "GROQ_API_KEY", "gsk_test_fake")

    def fake_factory(prov=None, api_key_override=None):
        if prov == "groq":
            return _FakeHealthyGroqAdapter()
        return _FakeMidFailAdapter("gemini-fake", "PARTIAL_BROKEN_GEMINI ")

    with patch.object(orch_mod, "get_model_adapter", side_effect=fake_factory):
        events = _collect_events(
            AgentOrchestrator.stream_chat_turn(
                message="How does AMRA work?",
                session_id="sess_stream_test_1",
                provider_override="gemini",
            )
        )

    deltas = [e["content"] for e in events if e["type"] == "text_delta"]
    full = "".join(deltas)
    assert "PARTIAL_BROKEN_GEMINI" not in full
    assert full == "Verified Groq response."

    cost_ev = next(e for e in events if e["type"] == "cost_audit")
    assert cost_ev["provider"] == "groq"
    assert cost_ev["cost_usd"] == 0.0
    assert any(e["type"] == "complete" for e in events)

    hist = session_memory.get_history("sess_stream_test_1", limit=2)
    assert hist[-1]["content"] == full


def test_groq_mid_stream_failure_after_gemini_failure_emits_clean_fallback(monkeypatch):
    monkeypatch.setattr(orch_mod.settings, "GROQ_API_KEY", "gsk_test_fake")

    def fake_factory(prov=None, api_key_override=None):
        if prov == "groq":
            return _FakeMidFailAdapter("groq-fake", "BROKEN_GROQ_PARTIAL ")
        return _FakeFailPreAdapter()

    with patch.object(orch_mod, "get_model_adapter", side_effect=fake_factory):
        events = _collect_events(
            AgentOrchestrator.stream_chat_turn(
                message="How does AMRA work?",
                session_id="sess_stream_test_2",
                provider_override="gemini",
            )
        )

    deltas = [e["content"] for e in events if e["type"] == "text_delta"]
    full = "".join(deltas)
    assert "BROKEN_GROQ_PARTIAL" not in full
    assert len(full.strip()) > 10
    assert any(e["type"] == "cost_audit" for e in events)
    assert any(e["type"] == "complete" for e in events)


def test_missing_byok_key_emits_settings_guidance_without_mock(monkeypatch):
    user_id = _create_test_user("missing")
    monkeypatch.setattr(orch_mod.settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(orch_mod.settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(
        orch_mod.amra_db,
        "get_user_credential",
        lambda user_id, provider: None,
    )

    events = _collect_events(
        AgentOrchestrator.stream_chat_turn(
            message="How does AMRA work?",
            session_id="sess_byok_missing_1",
            provider_override="gemini",
            user_id=user_id,
        )
    )

    full = "".join(e["content"] for e in events if e["type"] == "text_delta")
    assert "API key" in full
    assert "Settings" in full
    assert any(e["type"] == "complete" for e in events)
    assert not any(e.get("provider") == "mock" for e in events)
    assert "No **Gemini** API key" in full


def test_production_rejects_mock_provider_without_silent_fallback(monkeypatch):
    user_id = _create_test_user("prodmock")
    monkeypatch.setattr(orch_mod.settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(orch_mod.settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(orch_mod.settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(
        orch_mod.amra_db,
        "get_user_credential",
        lambda user_id, provider: None,
    )

    events = _collect_events(
        AgentOrchestrator.stream_chat_turn(
            message="How does AMRA work?",
            session_id="sess_byok_prod_mock_1",
            provider_override="mock",
            user_id=user_id,
        )
    )

    full = "".join(e["content"] for e in events if e["type"] == "text_delta")
    assert "not available" in full
    assert "Settings" in full
    assert not any(e.get("provider") == "mock" for e in events)
    assert any(e["type"] == "complete" for e in events)


def test_selected_provider_missing_uses_users_other_byok_key(monkeypatch):
    from app.auth import encrypt_secret

    user_id = _create_test_user("altbyok")
    monkeypatch.setattr(orch_mod.settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(orch_mod.settings, "GROQ_API_KEY", "")
    enc_groq = encrypt_secret("gsk_user_byok_alt")

    def fake_get_cred(user_id, provider):
        return enc_groq if provider == "groq" else None

    monkeypatch.setattr(orch_mod.amra_db, "get_user_credential", fake_get_cred)

    captured = {}

    class _FakeUserKeyAdapter:
        model_name = "llama-3.3-70b-versatile"

        async def generate_stream(self, messages, tools_manifest=None):
            yield {"type": "delta", "content": "BYOK Groq reply."}
            yield {
                "type": "meta",
                "provider": "groq",
                "model": self.model_name,
                "prompt_tokens": 5,
                "completion_tokens": 3,
                "cost_usd": 0.0,
                "text": "BYOK Groq reply.",
            }

    def fake_factory(prov=None, api_key_override=None):
        captured["provider"] = prov
        captured["key"] = api_key_override
        return _FakeUserKeyAdapter()

    with patch.object(orch_mod, "get_model_adapter", side_effect=fake_factory):
        events = _collect_events(
            AgentOrchestrator.stream_chat_turn(
                message="How does AMRA work?",
                session_id="sess_byok_alt_1",
                provider_override="gemini",
                user_id=user_id,
            )
        )

    assert captured == {"provider": "groq", "key": "gsk_user_byok_alt"}
    cost_ev = next(e for e in events if e["type"] == "cost_audit")
    assert cost_ev["provider"] == "groq"
    assert any(e["type"] == "complete" for e in events)
