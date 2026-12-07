"""UC-3 local-only intent hint cannot expose raw customer details or facts."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from backend.app.application.services import customer_intent


def settings(provider="ollama", url="http://127.0.0.1:11434"):
    return SimpleNamespace(llm_provider=provider, ollama_base_url=url,
                           ollama_model="qwen2.5:1.5b")


class FakeResponse:
    def __init__(self, label):
        self.body = io.BytesIO(json.dumps({
            "done": True, "message": {"content": json.dumps({"intent": label})},
        }).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit):
        return self.body.read(limit)


def test_local_customer_prompt_contains_only_allowlisted_generic_words(monkeypatch):
    sent = []

    def local(request, timeout):
        assert 0 < timeout <= 2.0
        sent.append(json.loads(request.data))
        return FakeResponse("recommendation")

    monkeypatch.setattr(customer_intent, "_open_local", local)
    response = customer_intent.classify_intent(
        "Ali Ahmed needs a gift suggestion for Lahore", settings=settings(),
    )
    assert response == "recommendation"
    assert len(sent) == 1
    assert sent[0]["messages"][-1]["content"] == "needs a gift suggestion for"
    serialized = json.dumps(sent)
    assert "Ali" not in serialized and "Ahmed" not in serialized and "Lahore" not in serialized
    assert sent[0]["format"]["properties"]["intent"]["enum"] == [
        "delivery", "product", "recommendation", "unknown",
    ]


def test_pii_blocks_model_call_and_uses_deterministic_fallback(monkeypatch):
    monkeypatch.setattr(customer_intent, "_open_local", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("private data sent")))
    for unsafe in (
        "Please deliver to 14 Main Street for me",
        "My email ali@example.com need a gift",
        "My order is 1234567 and I want a refund",
        "Need to update shipping address",
    ):
        assert customer_intent.classify_intent(unsafe, settings=settings()) == "unknown"


def test_external_provider_or_non_loopback_endpoint_never_sees_customer_text(monkeypatch):
    monkeypatch.setattr(customer_intent, "_open_local", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("unexpected network request")))
    assert customer_intent.classify_intent("Need gift suggestions", settings=settings("gemini")) == "unknown"
    assert customer_intent.classify_intent("Need gift suggestions",
                                           settings=settings(url="https://untrusted.example")) == "unknown"


def test_local_failure_or_untrusted_model_label_falls_back(monkeypatch):
    monkeypatch.setattr(customer_intent, "_open_local", lambda *_args, **_kwargs: FakeResponse("delete_orders"))
    assert customer_intent.classify_intent("Need gift suggestions", settings=settings()) == "unknown"
    monkeypatch.setattr(customer_intent, "_open_local", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(TimeoutError("model unavailable")))
    assert customer_intent.classify_intent("Need gift suggestions", fallback="product",
                                           settings=settings()) == "product"
