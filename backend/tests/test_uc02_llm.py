"""Contract and privacy checks for the optional free-tier AI adapter."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

from backend.app.application.orchestrator.intent_router import detect_intents
from backend.app.infrastructure.integrations import llm


def settings(*, key="demo-key", allow=True):
    return SimpleNamespace(
        gemini_api_key=key,
        gemini_synthetic_demo=allow,
        demo_mode=True,
        gemini_model="gemini-3.5-flash-lite",
        gemini_classify_timeout_seconds=8.0,
    )


class FakeResponse:
    def __init__(self, labels):
        self.body = io.BytesIO(json.dumps({
            "status": "completed",
            "steps": [{"type": "model_output", "content": [{
                "type": "text", "text": json.dumps({"intents": labels})
            }]}],
        }).encode())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, count):
        return self.body.read(count)


def test_gemini_classifies_only_known_intents_and_keeps_key_in_header(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    requests = []

    def fake_send(request, timeout):
        requests.append(request)
        assert 0 < timeout <= 8.0
        return FakeResponse(["stock", "orders", "stock"])

    monkeypatch.setattr(llm, "urlopen", fake_send)
    labels, mode = llm.classify_owner_request("Show demo stock and orders")
    assert (labels, mode) == (["stock", "orders"], "gemini")
    assert len(requests) == 1
    payload = json.loads(requests[0].data)
    assert payload["model"] == "gemini-3.5-flash-lite"
    assert payload["input"] == "Show demo stock and orders"
    assert payload["response_format"]["mime_type"] == "application/json"
    assert payload["store"] is False
    assert "demo-key" not in requests[0].data.decode()
    assert requests[0].get_header("X-goog-api-key") == "demo-key"


def test_no_key_or_no_consent_never_contacts_provider(monkeypatch):
    monkeypatch.setattr(llm, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network call")))
    monkeypatch.setattr(llm, "get_settings", lambda: settings(key=""))
    assert llm.classify_owner_request("Show stock") == (None, "unconfigured")
    monkeypatch.setattr(llm, "get_settings", lambda: settings(allow=False))
    assert llm.classify_owner_request("Show stock") == (None, "unconfigured")


def test_contact_details_are_blocked_before_external_call(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    monkeypatch.setattr(llm, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network call")))
    assert llm.classify_owner_request("Check customer maria@example.com") == (None, "blocked")
    assert llm.classify_owner_request("Review order 923001234567") == (None, "blocked")
    # Product/order IDs are business data even without names or phone numbers.
    for saved_id in ("a" * 16, "F" * 24, "b" * 32):
        assert llm.classify_owner_request(f"Review order {saved_id}") == (None, "blocked")


def test_local_ollama_path_keeps_existing_saved_id_filter(monkeypatch):
    from backend.app.infrastructure.integrations import ollama

    configured = settings()
    configured.llm_provider = "ollama"
    monkeypatch.setattr(llm, "get_settings", lambda: configured)
    seen = []

    def fake_local(message, _settings):
        seen.append(message)
        return ["stock"], "ollama"

    monkeypatch.setattr(ollama, "classify_local_request", fake_local)
    for saved_id in ("a" * 16, "b" * 32):
        prompt = f"Show stock for product {saved_id}"
        assert llm._synthetic_text(prompt) == prompt
        assert llm.classify_owner_request(prompt) == (["stock"], "ollama")
        assert seen[-1] == prompt


def test_transient_provider_error_is_retried_and_persistent_failure_reported(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    attempts = []

    def fail(*_args, **_kwargs):
        attempts.append(1)
        raise HTTPError(llm._URL, 503, "unavailable", {}, None)

    monkeypatch.setattr(llm, "urlopen", fail)
    assert llm.classify_owner_request("Show stock") == (None, "failed")
    assert len(attempts) == 2


def test_invalid_model_labels_never_route(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    monkeypatch.setattr(llm, "urlopen", lambda *_args, **_kwargs: FakeResponse(["delete_all_orders"]))
    assert llm.classify_owner_request("Show orders") == (None, "failed")


def test_shipping_is_a_valid_llm_intent_and_local_rules_identify_outside_scope(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    monkeypatch.setattr(llm, "urlopen", lambda *_args, **_kwargs: FakeResponse(["shipping"]))
    assert llm.classify_owner_request("Show shipment status") == (["shipping"], "gemini")
    assert detect_intents("Please tell me a joke") == ["unsupported"]
    assert detect_intents("Show stock and recent orders") == ["stock", "orders"]
    assert detect_intents("Show me") == []


def test_gemini_transient_retries_stay_within_short_routing_budget(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", settings)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    timeouts = []

    def transient(*_args, timeout):
        timeouts.append(timeout)
        raise HTTPError(llm._URL, 503, "unavailable", {}, None)

    monkeypatch.setattr(llm, "urlopen", transient)
    assert llm.classify_owner_request("Show stock") == (None, "failed")
    assert len(timeouts) == 2
    assert all(0 < value <= llm._ROUTING_BUDGET_SECONDS for value in timeouts)
