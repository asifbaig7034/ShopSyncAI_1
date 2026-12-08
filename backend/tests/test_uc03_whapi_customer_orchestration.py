"""Whapi customer questions use safe catalogue routing, never owner-only actions."""

from __future__ import annotations

from datetime import datetime, timezone

from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, order_service
from backend.app.core.config import get_settings


BUSINESS = "923009999999"


def _owner(client, db, monkeypatch):
    created = client.post("/api/account/signup", json={
        "name": "Shopping Owner", "business_name": "Customer Shop",
        "email": "whapi-shopping-owner@example.com", "password": "strong-private-password-123",
    })
    assert created.status_code == 201, created.text
    owner = db.owners.find_one({"email": "whapi-shopping-owner@example.com"})
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode("ascii"))
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whapi", "status": "whapi_connected",
        "whapi_channel_id": "CUSTOMER-SHOP-TEST", "phone_number_id": BUSINESS,
        "token_ciphertext": Fernet(key).encrypt(b"fictional-channel-token").decode("ascii"),
        "webhook_secret_ciphertext": Fernet(key).encrypt(b"fictional-webhook-secret").decode("ascii"),
    })
    return owner


def _ask(db, owner, customer, text, message_id):
    return customer_service.receive_live_message(
        db, owner, customer, text, message_id,
        phone_number_id=BUSINESS, received_at=datetime.now(timezone.utc), provider="whapi",
    )


def test_whapi_shopping_questions_are_grounded_and_sent_once_without_owner_review(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _owner(client, db, monkeypatch)
    ledger = order_service.service_for_owner(owner)
    ledger.add_product("BAG-1", "Canvas Bag", 90_000, 3)
    ledger.add_product("BAG-2", "Old Bag", 40_000, 0)

    # Store discovery must not wait for a model or invoke the privileged
    # owner orchestration graph. Questions stay in each customer's own thread.
    monkeypatch.setattr(customer_service, "classify_intent_language", lambda *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("No model is needed for discovery")))
    for suffix, question, language in (
        ("1", "What do you sell?", "en"),
        ("2", "Mujhe Canvas Bag khareedna hai", "roman_ur"),
        ("3", "مجھے Canvas Bag خریدنا ہے", "ur"),
        ("4", "I want to buy a bag under PKR 1000", "en"),
    ):
        customer = f"92300123456{suffix}"
        thread = _ask(db, owner, customer, question, f"whapi.shopping.{suffix}")
        assert thread["mode"] == "bot"
        assert thread["language"] == language
        assert thread["messages"][0]["text"] == question
        answer = thread["messages"][-1]
        assert answer["role"] == "assistant" and answer["delivery_status"] == "queued"
        assert "Canvas Bag" in answer["text"] and "PKR 900.00" in answer["text"]
        assert "Old Bag" not in answer["text"]
        assert "ORDER SKU QUANTITY" not in answer["text"]
        assert db.whatsapp_outbox.count_documents({"conversation_id": thread["id"]}) == 1
        assert len(_ask(db, owner, customer, question, f"whapi.shopping.{suffix}")["messages"]) == 2
    assert ledger.list_orders() == []


def test_whapi_explicit_order_changes_still_need_owner_and_unknown_questions_handoff(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _owner(client, db, monkeypatch)
    for suffix, question in (("5", "Please cancel my order"),
                             ("6", "I want a refund")):
        thread = _ask(db, owner, f"92300123456{suffix}", question,
                      f"whapi.action.{suffix}")
        assert thread["mode"] == "human"
        assert "owner" in thread["messages"][-1]["text"].lower()
    unknown = _ask(db, owner, "923001234567", "Tell me about your loyalty points",
                   "whapi.unknown.1")
    assert unknown["mode"] == "human"
    assert unknown["messages"][0]["text"] == "Tell me about your loyalty points"
    assert db.whatsapp_outbox.count_documents({"conversation_id": unknown["id"]}) == 1
