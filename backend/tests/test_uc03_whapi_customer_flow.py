"""Whapi customer conversations reuse the inbox without Meta order privileges."""

from __future__ import annotations

from datetime import datetime, timezone

from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, order_service, whatsapp_delivery
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whapi_sender


BUSINESS = "923009999999"
CUSTOMER = "923001234567"


def _owner(client, db, monkeypatch):
    signup = client.post("/api/account/signup", json={
        "name": "Whapi Owner", "business_name": "Whapi Shop",
        "email": "whapi-customer-flow@example.com", "password": "private-password-123456",
    })
    assert signup.status_code == 201, signup.text
    owner = db.owners.find_one({"email": "whapi-customer-flow@example.com"})
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode("ascii"))
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whapi", "status": "whapi_connected",
        "whapi_channel_id": "TEST-CHANNEL-WHAPI", "phone_number_id": BUSINESS,
        "whapi_phone_number": BUSINESS,
        "token_ciphertext": Fernet(key).encrypt(b"fictional-whapi-token").decode("ascii"),
        "webhook_secret_ciphertext": Fernet(key).encrypt(b"fictional-webhook-secret").decode("ascii"),
    })
    return owner


def _inbound(db, owner, text, key, *, customer=CUSTOMER):
    return customer_service.receive_live_message(
        db, owner, customer, text, key, phone_number_id=BUSINESS,
        received_at=datetime.now(timezone.utc), provider="whapi",
    )


def test_whapi_product_answer_and_owner_reply_are_queued_once(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _owner(client, db, monkeypatch)
    order_service.service_for_owner(owner).add_product("TEE-1", "Cotton Shirt", 120_000, 4)
    first = _inbound(db, owner, "Cotton Shirt ki qeemat kya hai?", "whapi.in.1")
    assert first["channel"] == "whatsapp" and first["provider"] == "whapi"
    assert "Cotton Shirt" in first["messages"][-1]["text"]
    assert [msg["delivery_status"] for msg in first["messages"]] == ["received", "queued"]
    assert db.whatsapp_outbox.count_documents({"conversation_id": first["id"]}) == 1
    assert len(_inbound(db, owner, "Cotton Shirt ki qeemat kya hai?", "whapi.in.1")["messages"]) == 2

    sends = []
    def accepted(**kwargs):
        sends.append(kwargs)
        # Provider receipt can arrive before an HTTP send returns.
        customer_service.record_delivery_status(
            db, str(owner["_id"]), "whapi.out.1", "delivered",
            phone_number_id=BUSINESS, provider="whapi",
        )
        return "whapi.out.1"

    monkeypatch.setattr(whapi_sender, "send_text_message", accepted)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert len(sends) == 1
    job = db.whatsapp_outbox.find_one({"conversation_id": first["id"]})
    assert job["status"] == "delivered"

    customer_service.change_mode(db, owner, first["id"], "human")
    answer = customer_service.owner_reply(db, owner, first["id"], "Yes, available hai.", "owner.reply.1")
    assert answer["messages"][-1]["role"] == "owner"
    assert answer["messages"][-1]["delivery_status"] == "queued"
    assert len(customer_service.owner_reply(db, owner, first["id"],
                                            "Yes, available hai.", "owner.reply.1")["messages"]) == 3
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert len(sends) == 2


def test_whapi_order_mutations_require_owner_and_do_not_create_orders(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _owner(client, db, monkeypatch)
    engine = order_service.service_for_owner(owner)
    engine.add_product("TEE-1", "Cotton Shirt", 120_000, 4)
    for index, command in enumerate((
        "ORDER TEE-1 1 | Lahore | COD", "CONFIRM ABCDEF0123456789",
        "CANCEL ABCDEF0123456789", "RETURN ABCDEF0123456789 wrong size",
    ), 1):
        thread = _inbound(db, owner, command, f"whapi.order.{index}",
                          customer=f"92300123456{index}")
        assert thread["mode"] == "human"
        assert thread["messages"][0]["text"] == command
        assert "owner" in thread["messages"][-1]["text"].lower()
    assert engine.list_orders() == []
    assert engine.product_list()[0]["stock_qty"] == 4


def test_whapi_receipt_cannot_mark_meta_job_with_same_provider_message_id(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _owner(client, db, monkeypatch)
    first = _inbound(db, owner, "Hello", "whapi.in.receipt")
    whapi_job = db.whatsapp_outbox.find_one({"conversation_id": first["id"]})
    db.whatsapp_outbox.update_one({"_id": whapi_job["_id"]}, {"$set": {
        "provider_message_id": "same.out.id", "status": "accepted",
    }})
    db.whatsapp_outbox.insert_one({
        "_id": "fictional-meta-job", "owner_id": str(owner["_id"]),
        "phone_number_id": BUSINESS, "provider_message_id": "same.out.id",
        "provider": "meta", "status": "accepted",
    })
    customer_service.record_delivery_status(
        db, str(owner["_id"]), "same.out.id", "delivered",
        phone_number_id=BUSINESS, provider="whapi",
    )
    assert db.whatsapp_outbox.find_one({"_id": whapi_job["_id"]})["status"] == "delivered"
    assert db.whatsapp_outbox.find_one({"_id": "fictional-meta-job"})["status"] == "accepted"
