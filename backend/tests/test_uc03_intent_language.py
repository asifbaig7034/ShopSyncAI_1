"""UC-3 local language/intent hint preserves the private customer boundary."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from backend.app.application.services import customer_intent


def _settings(provider="groq", url="http://127.0.0.1:11434"):
    return SimpleNamespace(llm_provider=provider, groq_api_key="unit-test-key")


class _Reply:
    def __init__(self, body):
        self.body = io.BytesIO(json.dumps({
            "done": True, "message": {"content": json.dumps(body)},
        }).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size):
        return self.body.read(size)


def test_one_local_call_classifies_generic_shopping_intent_and_language_without_names(monkeypatch):
    sent = []

    def local(messages, schema, **kwargs):
        timeout=kwargs["timeout"]
        assert 0 < timeout <= 8.0
        sent.append({"messages":messages,"format":schema})
        return {"intent": "recommendation", "language": "roman_ur"}

    monkeypatch.setattr(customer_intent, "invoke_json", local)
    result = customer_intent.classify_intent_language(
        "Ali Ahmed mujhe Lahore ke liye gift suggestion chahiye",
        fallback_language="roman_ur", settings=_settings(),
    )
    assert result == ("recommendation", "roman_ur")
    assert len(sent) == 1
    assert sent[0]["messages"][-1]["content"] == "language=roman_ur; words=mujhe ke liye gift suggestion chahiye"
    assert all(name not in json.dumps(sent, ensure_ascii=False) for name in ("Ali", "Ahmed", "Lahore"))
    assert sent[0]["format"]["properties"]["language"]["enum"] == ["roman_ur"]


def test_private_or_unconfigured_requests_never_call_groq(monkeypatch):
    monkeypatch.setattr(customer_intent, "invoke_json", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("customer data sent")))
    fallback = ("unknown", "ur")
    assert customer_intent.classify_intent_language(
        "میرا آرڈر 123456789 کہاں ہے", fallback_language="ur", settings=_settings(),
    ) == fallback
    assert customer_intent.classify_intent_language(
        "Need gift suggestions", fallback_language="ur", settings=_settings(provider="unsupported"),
    ) == fallback
    assert customer_intent.classify_intent_language(
        "Need gift suggestions", fallback_language="ur",
        settings=_settings(provider="unsupported"),
    ) == fallback


def test_incomplete_untrusted_or_unavailable_result_uses_both_fallbacks(monkeypatch):
    fallback = ("product", "ur")
    for reply in (
        {"intent": "product"},
        {"intent": "delete_orders", "language": "ur"},
        {"intent": "product", "language": "hindi"},
        {"intent": "product", "language": "ur", "private": "leak"},
    ):
        monkeypatch.setattr(customer_intent, "invoke_json",
                            lambda *_args, **_kwargs: reply)
        assert customer_intent.classify_intent_language(
            "مجھے مصنوعات بتائیں", fallback_intent="product", fallback_language="ur",
            settings=_settings(),
        ) == fallback
    monkeypatch.setattr(customer_intent, "invoke_json", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(TimeoutError("cold model")))
    assert customer_intent.classify_intent_language(
        "مجھے مصنوعات بتائیں", fallback_intent="product", fallback_language="ur",
        settings=_settings(),
    ) == fallback


def test_customer_model_status_is_distinct_from_privacy_skip(monkeypatch):
    monkeypatch.setattr(customer_intent, "invoke_json", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(TimeoutError("model unavailable")))
    assert customer_intent.classify_intent_language(
        "What do you sell?", settings=_settings(), report_status=True,
    ) == ("unknown", "en", "unavailable")
    assert customer_intent.classify_intent_language(
        "What is the price of order 123456?", settings=_settings(), report_status=True,
    ) == ("unknown", "en", "skipped_private_or_unsupported")
    assert customer_intent.classify_intent_language(
        "What do you sell?", settings=_settings(provider="none"), report_status=True,
    ) == ("unknown", "en", "not_configured")
