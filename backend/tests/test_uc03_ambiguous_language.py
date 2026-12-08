"""Safe language hints may guide a reply but may never invent product facts."""

from backend.app.application.services import customer_service


def test_ambiguous_customer_hint_uses_saved_price_and_respects_explicit_urdu(demo, monkeypatch):
    client, _db, _sample, _headers = demo
    signed = client.post("/api/account/signup", json={
        "name": "Shop Owner", "business_name": "Sample Shop",
        "email": "uc3-hint-owner@example.com", "password": "private-password-123",
    })
    assert signed.status_code == 201, signed.text
    headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
    product = client.post("/api/products", headers=headers, json={
        "sku": "MUG-UC3", "name": "Sample Mug", "price_cents": 75000,
        "stock_qty": 3,
    })
    assert product.status_code == 201, product.text

    calls = []

    def hint(text, **_kwargs):
        calls.append(text)
        return ("recommendation", "roman_ur") if text == "I want a gift" else ("product", "en")

    monkeypatch.setattr(customer_service, "classify_intent_language", hint)
    first = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "923001234567", "external_id": "gift-1", "text": "I want a gift",
    })
    assert first.status_code == 200, first.text
    chat = first.json()["conversation"]
    assert chat["mode"] == "bot"
    assert chat["language"] == "roman_ur"
    reply = chat["messages"][-1]["text"]
    assert "Sample Mug" in reply
    assert "PKR 750.00" in reply
    assert "Qeemat" in reply

    second = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": "923001234568", "external_id": "urdu-1",
        "text": "Sample Mug کی قیمت کیا ہے؟",
    })
    assert second.status_code == 200, second.text
    chat = second.json()["conversation"]
    assert chat["language"] == "ur"  # The model cannot override explicit script.
    assert "Sample Mug" in chat["messages"][-1]["text"]
    assert "قیمت" in chat["messages"][-1]["text"]
    assert calls == ["I want a gift", "Sample Mug کی قیمت کیا ہے؟"]
