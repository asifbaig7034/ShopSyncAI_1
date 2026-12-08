"""UC-3 answers use real owner settings and catalogue, with safe replay recovery."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.application.services import complaint_service, customer_service
from backend.app.core.config import get_settings


def _signup(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Own Brand", "email": "delivery-owner@example.com",
        "password": "a-private-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _demo(client, headers, customer, text, message_id="first"):
    response = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": customer, "text": text, "external_id": message_id,
    })
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def test_owner_delivery_policy_is_the_only_source_of_shipping_terms(demo):
    client, db, _sample, _headers = demo
    headers = _signup(client)
    unknown = _demo(client, headers, "unknown-delivery", "What are your delivery options?")
    assert unknown["mode"] == "human"
    assert "PKR" not in str(unknown["messages"][-1])

    saved = client.patch("/api/account/settings", headers=headers, json={
        "business_profile": {"delivery_options": "  Lahore: 3 days, PKR 250. Other cities: ask owner.  "},
    })
    assert saved.status_code == 200, saved.text
    policy = "Lahore: 3 days, PKR 250. Other cities: ask owner."
    assert saved.json()["business_profile"]["delivery_options"] == policy
    assert db.owners.find_one({"email": "delivery-owner@example.com"})["business_profile"]["delivery_options"] == policy
    for customer, question in (
        ("en", "What are your delivery options?"),
        ("roman", "delivery kitne din mein hogi?"),
        ("urdu", "ڈیلیوری کے اختیارات کیا ہیں؟"),
    ):
        result = _demo(client, headers, customer, question)
        assert result["mode"] == "bot"
        assert policy in result["messages"][-1]["text"]

    # Generic terms are no evidence of this particular customer's ETA.
    for customer, question in (
        ("eta", "When will my parcel arrive?"),
        ("roman-eta", "meri delivery kahan hai?"),
        ("urdu-eta", "میرا پارسل کب پہنچے گا؟"),
    ):
        result = _demo(client, headers, customer, question)
        assert result["mode"] == "human"
        assert policy not in result["messages"][-1]["text"]

    assert client.patch("/api/account/settings", headers=headers,
                        json={"business_profile": {"delivery_options": "x" * 501}}).status_code == 422
    assert client.patch("/api/account/settings", headers=headers,
                        json={"business_profile": {"delivery_options": None}}).status_code == 422


def test_recommendations_use_same_customers_product_interest_and_live_catalogue(demo):
    client, db, _sample, _headers = demo
    headers = _signup(client)
    for sku, name, stock in (
        ("COT-1", "Cotton Shirt", 4), ("LIN-1", "Linen Shirt", 2),
        ("BAG-1", "Canvas Bag", 3), ("SIL-1", "Silk Shirt", 0),
    ):
        created = client.post("/api/products", headers=headers, json={
            "sku": sku, "name": name, "price_cents": 120000, "stock_qty": stock,
        })
        assert created.status_code == 201, created.text

    first = _demo(client, headers, "alice", "Cotton Shirt price?")
    assert "Cotton Shirt" in first["messages"][-1]["text"]
    suggestion = _demo(client, headers, "alice", "Recommend another similar product", "second")
    answer = suggestion["messages"][-1]["text"]
    assert suggestion["mode"] == "bot"
    assert "Linen Shirt" in answer and "PKR 1,200.00" in answer
    assert "Cotton Shirt" not in answer and "Canvas Bag" not in answer and "Silk Shirt" not in answer
    assert "similar" in answer
    # A different customer has no access to the first customer's preference.
    other = _demo(client, headers, "bob", "Suggest a product")
    assert "pichli pasand" not in other["messages"][-1]["text"]
    assert "similar" not in other["messages"][-1]["text"]
    assert other["mode"] == "bot"
    assert db.conversations.count_documents({"owner_id": suggestion["business_id"]}) == 2


def test_live_replay_finishes_answer_after_crash_without_duplicate_outbound(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _signup(client)
    owner = db.owners.find_one({"email": "delivery-owner@example.com"})
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp",
        "status": "meta_read_verified", "phone_number_id": "44556677",
        "waba_id": "33445566", "token_ciphertext": "fake-token-test-only",
    })
    original = customer_service._live_message
    count = 0

    def fail_once(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            raise RuntimeError("simulated interruption after inbound persisted")
        return original(*args, **kwargs)

    monkeypatch.setattr(customer_service, "_live_message", fail_once)
    args = (db, owner, "923001234567", "Hi", "wamid.replay-1")
    options = {"phone_number_id": "44556677", "received_at": datetime.now(timezone.utc)}
    with pytest.raises(RuntimeError):
        customer_service.receive_live_message(*args, **options)
    stored = db.conversations.find_one({"owner_id": str(owner["_id"]), "channel": "whatsapp"})
    assert len(stored["messages"]) == 1
    retried = customer_service.receive_live_message(*args, **options)
    again = customer_service.receive_live_message(*args, **options)
    assert [msg["role"] for msg in retried["messages"]] == ["customer", "assistant"]
    assert retried["messages"] == again["messages"]
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 1


def test_live_complaint_replay_recovers_case_after_handover(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _signup(client)
    owner = db.owners.find_one({"email": "delivery-owner@example.com"})
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp",
        "status": "meta_read_verified", "phone_number_id": "44556677",
        "waba_id": "33445566", "token_ciphertext": "fake-token-test-only",
    })
    original = complaint_service.flag_complaint
    count = 0

    def fail_once(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            raise RuntimeError("simulated interruption after owner handover")
        return original(*args, **kwargs)

    monkeypatch.setattr(complaint_service, "flag_complaint", fail_once)
    args = (db, owner, "923001234567", "My delivery is late", "wamid.complaint-replay")
    options = {"phone_number_id": "44556677", "received_at": datetime.now(timezone.utc)}
    with pytest.raises(RuntimeError):
        customer_service.receive_live_message(*args, **options)
    restored = customer_service.receive_live_message(*args, **options)
    same = customer_service.receive_live_message(*args, **options)
    assert restored["mode"] == "human" and restored["messages"] == same["messages"]
    assert db.customer_complaints.count_documents({"conversation_id": restored["id"]}) == 1
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 1


def test_demo_complaint_replay_recovers_missing_case_without_duplicate(demo, monkeypatch):
    client, db, _sample, _headers = demo
    headers = _signup(client)
    original = complaint_service.flag_complaint
    count = 0

    def fail_once(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            raise RuntimeError("simulated interruption after demo handover")
        return original(*args, **kwargs)

    monkeypatch.setattr(complaint_service, "flag_complaint", fail_once)
    payload = {"customer_id": "delivery-complaint", "text": "My parcel is missing",
               "external_id": "missing-parcel-1"}
    with pytest.raises(RuntimeError, match="simulated interruption"):
        client.post("/api/demo/messages", headers=headers, json=payload)
    restored = client.post("/api/demo/messages", headers=headers, json=payload)
    assert restored.status_code == 200, restored.text
    replay = client.post("/api/demo/messages", headers=headers, json=payload)
    assert replay.status_code == 200
    thread = restored.json()["conversation"]
    assert thread["mode"] == "human" and len(thread["messages"]) == 2
    assert replay.json()["conversation"]["messages"] == thread["messages"]
    assert db.customer_complaints.count_documents({"conversation_id": thread["id"]}) == 1
    assert db.system_events.count_documents({
        "owner_id": thread["business_id"], "event_type": "customer.complaint",
    }) == 1
