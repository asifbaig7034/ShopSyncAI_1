"""Customer-side LLM outages stay visible without inventing product facts."""

from __future__ import annotations

from types import SimpleNamespace

from backend.app.application.services import customer_intent, customer_service


def _owner(client):
    signed = client.post("/api/account/signup", json={
        "name": "Shop Owner", "business_name": "Fictional Shop",
        "email": "uc3-model-outage@example.com", "password": "private-password-123",
    })
    assert signed.status_code == 201, signed.text
    return {"Authorization": "Bearer " + signed.json()["access_token"]}


def test_model_outage_hands_off_unknown_but_keeps_grounded_product_reply(demo, monkeypatch):
    client, _db, _sample, _headers = demo
    headers = _owner(client)
    saved = client.post("/api/products", headers=headers, json={
        "sku": "UC3-TEE", "name": "Cotton Shirt", "price_cents": 120000,
        "stock_qty": 3,
    })
    assert saved.status_code == 201, saved.text
    monkeypatch.setattr(customer_intent, "get_settings", lambda: SimpleNamespace(
        llm_provider="ollama", ollama_base_url="http://127.0.0.1:11434",
        ollama_model="fictional-model",
    ))
    attempted = []

    def unavailable(_request, timeout):
        assert timeout <= 2.0
        attempted.append(True)
        raise TimeoutError("local model unavailable")

    monkeypatch.setattr(customer_intent, "_open_local", unavailable)
    known = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "known", "external_id": "first",
        "text": "What is the Cotton Shirt price?",
    })
    assert known.status_code == 200, known.text
    thread = known.json()["conversation"]
    assert thread["mode"] == "bot"
    assert "Cotton Shirt" in thread["messages"][-1]["text"]
    assert "PKR 1,200.00" in thread["messages"][-1]["text"]
    assert thread["ai_mode"] == "local_rules"
    assert thread["llm_attention"]["reason"] == "customer_model_unavailable"

    unknown = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "unknown", "external_id": "second",
        "text": "What do you sell?",
    })
    assert unknown.status_code == 200, unknown.text
    thread = unknown.json()["conversation"]
    assert thread["mode"] == "human"
    assert "model unavailable" in thread["handover_reason"].lower()
    assert "temporarily unavailable" in thread["messages"][-1]["text"]
    assert len(attempted) == 2


def test_unknown_roman_urdu_price_asks_for_details_with_in_stock_suggestions(demo):
    client, _db, _sample, _headers = demo
    headers = _owner(client)
    for sku, stock in (("TEE", 3), ("OLD", 0)):
        saved = client.post("/api/products", headers=headers, json={
            "sku": sku, "name": "Cotton Shirt" if stock else "Old Hat",
            "price_cents": 120000, "stock_qty": stock,
        })
        assert saved.status_code == 201, saved.text
    query = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "roman", "external_id": "asking-price",
        "text": "Shoes ki keemat kya hai?",
    })
    assert query.status_code == 200, query.text
    thread = query.json()["conversation"]
    assert thread["mode"] == "bot"
    assert thread["language"] == "roman_ur"
    reply = thread["messages"][-1]["text"]
    assert "naam ya code" in reply and "Cotton Shirt" in reply
    assert "Old Hat" not in reply


def test_customer_privacy_skip_is_not_misreported_as_model_outage(demo, monkeypatch):
    client, _db, _sample, _headers = demo
    headers = _owner(client)
    monkeypatch.setattr(customer_intent, "get_settings", lambda: SimpleNamespace(
        llm_provider="ollama", ollama_base_url="http://127.0.0.1:11434",
        ollama_model="fictional-model",
    ))
    monkeypatch.setattr(customer_intent, "_open_local", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("private prompt sent")))
    query = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "private", "external_id": "asking-price",
        "text": "Please quote price for 14 Main Street",
    })
    assert query.status_code == 200, query.text
    thread = query.json()["conversation"]
    assert thread["ai_mode"] == "local_rules"
    assert "llm_attention" not in thread
    assert "model unavailable" not in (thread.get("handover_reason") or "").lower()
