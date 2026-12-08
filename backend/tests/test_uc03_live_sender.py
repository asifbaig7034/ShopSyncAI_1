"""Opt-in WhatsApp delivery contract with fake Meta responses; no live calls."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, order_service, whatsapp_delivery
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whatsapp


PHONE_ID = "44556677"
PHONE = "923001234567"
WINDOW = timedelta(hours=25)


def _setup(client, db, monkeypatch, *, customer_id=PHONE):
    response = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Own Brand",
        "email": "uc3-sender@samplebrand.com", "password": "private-password-123456",
    })
    assert response.status_code == 201, response.text
    owner = db.owners.find_one({"email": "uc3-sender@samplebrand.com"})
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", encryption_key.decode("ascii"))
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    record = {
        "owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": "33445566", "phone_number_id": PHONE_ID,
        "token_ciphertext": Fernet(encryption_key).encrypt(b"fake-meta-token").decode("ascii"),
        "verified_at": "2026-01-01T00:00:00+00:00",
    }
    db.integration_connections.insert_one(record)
    return owner, record


def _live(db, owner, *, text="Hello", message_id="wamid.in-1", received_at=None,
          customer_id=PHONE, phone_id=PHONE_ID, unsupported_type=None):
    return customer_service.receive_live_message(
        db, owner, customer_id, text, message_id, phone_number_id=phone_id,
        received_at=received_at if received_at is not None else datetime.now(timezone.utc),
        unsupported_type=unsupported_type,
    )


def test_live_inbound_queue_receipt_race_and_replay_cannot_regenerate_reply(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    bsuid = "PK.A1b2C3d4"
    first = _live(db, owner, customer_id=bsuid)
    assert first["channel"] == "whatsapp"
    assert [m["delivery_status"] for m in first["messages"]] == ["received", "queued"]
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 1

    def accepted(**kwargs):
        assert kwargs["recipient"] == bsuid
        assert kwargs["access_token"] == "fake-meta-token"
        # Meta may report delivery before Graph POST response is persisted.
        customer_service.record_delivery_status(db, str(owner["_id"]),
                                                "wamid.out+1/==", "delivered",
                                                phone_number_id=PHONE_ID)
        return "wamid.out+1/=="

    monkeypatch.setattr(whatsapp, "send_text_message", accepted)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    job = db.whatsapp_outbox.find_one({"owner_id": str(owner["_id"])})
    assert job["status"] == "delivered"
    assert customer_service.get_conversation(db, owner, first["id"])["messages"][-1]["delivery_status"] == "delivered"
    customer_service.record_delivery_status(db, str(owner["_id"]), "wamid.out+1/==", "read",
                                            phone_number_id=PHONE_ID)
    assert customer_service.get_conversation(db, owner, first["id"])["messages"][-1]["delivery_status"] == "read"
    customer_service.record_delivery_status(db, str(owner["_id"]), "wamid.out+1/==", "sent",
                                            phone_number_id=PHONE_ID)
    assert db.whatsapp_outbox.find_one({"_id": job["_id"]})["status"] == "read"

    customer_service.change_mode(db, owner, first["id"], "human")
    customer_service.change_mode(db, owner, first["id"], "bot")
    duplicate = _live(db, owner, customer_id=bsuid)
    assert len(duplicate["messages"]) == 2
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0


def test_live_order_guidance_and_old_or_missing_timestamp_hand_over_without_send(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    order = _live(db, owner, text="ORDER TEE-1 1 | Lahore | COD")
    assert order["mode"] == "bot"
    assert "ORDER SKU QUANTITY" in order["messages"][-1]["text"]
    assert order["messages"][-1]["delivery_status"] == "queued"
    assert db.whatsapp_outbox.count_documents({}) == 1
    assert db.orders.count_documents({"owner_id": str(owner["_id"])}) == 0

    # Distinct senders with invalid provider timestamps cannot mutate orders.
    old = _live(db, owner, customer_id="923009999999", received_at=datetime.now(timezone.utc)-WINDOW)
    assert old["mode"] == "human" and len(old["messages"]) == 1
    future = _live(db, owner, customer_id="923008888888", received_at=datetime.now(timezone.utc)+timedelta(hours=1))
    assert future["mode"] == "human" and len(future["messages"]) == 1
    missing = customer_service.receive_live_message(db, owner, "923007777777", "Hi", "wamid.missing",
                                                    phone_number_id=PHONE_ID, received_at=None)
    assert missing["mode"] == "human" and len(missing["messages"]) == 1
    assert db.whatsapp_outbox.count_documents({}) == 1


def test_live_order_replay_confirmation_cancellation_and_owner_return(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    engine = order_service.service_for_owner(owner)
    engine.add_product("TEE-1", "Cotton shirt", 120_000, 4)
    phone = PHONE
    first = _live(db, owner, text="ORDER TEE-1 1 | Main Road, Lahore | COD",
                  message_id="wamid.new-order-1", customer_id=phone)
    assert first["mode"] == "bot"
    assert "Payment method: COD" in first["messages"][-1]["text"]
    order = engine.list_orders()[0]
    assert order["status"] == "DRAFT" and order["channel"] == "whatsapp"
    assert db.whatsapp_outbox.count_documents({}) == 1
    assert engine.list_notifications() == []  # UC-3 Mongo sends the reply once.
    assert _live(db, owner, text="ORDER TEE-1 1 | Main Road, Lahore | COD",
                 message_id="wamid.new-order-1", customer_id=phone)["id"] == first["id"]
    assert len(engine.list_orders()) == 1
    with engine.db.connect() as sqlite:
        link = sqlite.execute("SELECT recipient FROM verified_whatsapp_orders WHERE order_id=?",
                              (order["id"],)).fetchone()
    assert link["recipient"] == phone
    malformed = _live(db, owner, text=f"CONFIRM {order['id']} no",
                      message_id="wamid.bad-confirm", customer_id=phone)
    assert malformed["messages"][-1]["role"] == "assistant"
    assert engine.get_order(order["id"])["status"] == "DRAFT"
    other = _live(db, owner, text=f"CONFIRM {order['id']}",
                  message_id="wamid.wrong-customer", customer_id="923009999999")
    assert "not found" in other["messages"][-1]["text"].lower()
    assert engine.get_order(order["id"])["status"] == "DRAFT"
    confirmed = _live(db, owner, text=f"CONFIRM {order['id']}",
                      message_id="wamid.real-confirm", customer_id=phone)
    assert "confirmed" in confirmed["messages"][-1]["text"].lower()
    assert engine.get_order(order["id"])["status"] == "CONFIRMED"
    assert engine.product_list()[0]["stock_qty"] == 3
    _live(db, owner, text=f"CONFIRM {order['id']}",
          message_id="wamid.real-confirm", customer_id=phone)
    assert engine.product_list()[0]["stock_qty"] == 3
    cancel = _live(db, owner, text=f"CANCEL {order['id']}",
                   message_id="wamid.cancel-one", customer_id=phone)
    assert "cancelled" in cancel["messages"][-1]["text"].lower()
    assert engine.product_list()[0]["stock_qty"] == 4
    _live(db, owner, text=f"CANCEL {order['id']}",
          message_id="wamid.cancel-one", customer_id=phone)
    assert engine.product_list()[0]["stock_qty"] == 4

    another = _live(db, owner, text="ORDER TEE-1 1 | New Road, Lahore | COD",
                    message_id="wamid.new-order-2", customer_id=phone)
    second = engine.list_orders()[0]
    assert second["id"] != order["id"] and "Payment method" in another["messages"][-1]["text"]
    _live(db, owner, text=f"CONFIRM {second['id']}",
          message_id="wamid.second-confirm", customer_id=phone)
    request = _live(db, owner, text=f"RETURN {second['id']} wrong size",
                    message_id="wamid.request-return", customer_id=phone)
    assert request["mode"] == "human"
    assert request["messages"][-1]["role"] == "system"
    assert engine.get_order(second["id"])["return_request"]["status"] == "PENDING"
    assert db.whatsapp_outbox.count_documents({"conversation_id": first["id"]}) == 7


def test_signed_webhook_creates_and_confirms_order_only_once(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    engine = order_service.service_for_owner(owner)
    engine.add_product("TEE-SIGNED", "Signed order shirt", 99_000, 2)
    secret = "only-for-this-signed-inbound-test"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", secret)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "test-signed-inbound-verify-token")
    get_settings.cache_clear()

    def inbound(text, message_id):
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{
            "id": "33445566", "changes": [{"field": "messages", "value": {
                "metadata": {"phone_number_id": PHONE_ID},
                "messages": [{"id": message_id, "from": PHONE, "type": "text",
                              "timestamp": str(int(datetime.now(timezone.utc).timestamp())),
                              "text": {"body": text}}],
            }}],
        }]}, separators=(",", ":")).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return client.post("/api/webhooks/whatsapp", content=body, headers={
            "content-type": "application/json",
            "x-hub-signature-256": "sha256=" + signature,
        })

    first = inbound("ORDER TEE-SIGNED 1 | Main Road, Lahore | COD", "wamid.signed-create")
    assert first.status_code == 200, first.text
    order = engine.list_orders()[0]
    assert order["status"] == "DRAFT" and order["channel"] == "whatsapp"
    assert "Payment method: COD" in db.conversations.find_one({
        "customer_id": PHONE, "channel": "whatsapp",
    })["messages"][-1]["text"]
    confirm = inbound("CONFIRM " + order["id"], "wamid.signed-confirm")
    assert confirm.status_code == 200, confirm.text
    assert engine.get_order(order["id"])["status"] == "CONFIRMED"
    assert engine.product_list()[0]["stock_qty"] == 1
    assert inbound("CONFIRM " + order["id"], "wamid.signed-confirm").status_code == 200
    assert engine.product_list()[0]["stock_qty"] == 1
    assert len(engine.list_orders()) == 1
    assert db.whatsapp_outbox.count_documents({"recipient": PHONE}) == 2
    assert engine.list_notifications() == []


def test_live_high_risk_order_waits_for_owner_and_sends_review_ack(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    engine = order_service.service_for_owner(owner)
    engine.add_product("TEE-RISK", "High-risk shirt", 2_500_000, 2)
    draft = _live(db, owner, text="ORDER TEE-RISK 1 | Main Road, Lahore | COD",
                  message_id="wamid.risk-create")
    order_id = engine.list_orders()[0]["id"]
    assert draft["mode"] == "bot"
    review = _live(db, owner, text=f"CONFIRM {order_id}", message_id="wamid.risk-confirm")
    assert review["mode"] == "human"
    assert review["messages"][-1]["role"] == "system"
    assert "owner approval" in review["messages"][-1]["text"]
    assert engine.get_order(order_id)["status"] == "RISK_HOLD"
    assert engine.product_list()[0]["stock_qty"] == 2
    assert engine.list_notifications() == []
    status = _live(db, owner, text=f"STATUS {order_id}", message_id="wamid.risk-status")
    assert status["mode"] == "human"
    assert status["messages"][-1]["role"] == "system"
    assert "awaiting owner approval" in status["messages"][-1]["text"]
    approved = engine.decide_risk(order_id, True, "Reviewed unusual amount")
    assert approved["status"] == "CONFIRMED"
    assert engine.product_list()[0]["stock_qty"] == 1
    with engine.db.connect() as sqlite:
        row = sqlite.execute("SELECT order_id FROM outbox ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["order_id"] == order_id


def test_sender_expires_and_does_not_retry_unknown_outcome(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    old = _live(db, owner, message_id="wamid.expired")
    job = db.whatsapp_outbox.find_one({"conversation_id": old["id"]})
    db.whatsapp_outbox.update_one({"_id": job["_id"]},
                                  {"$set": {"expires_at": datetime.now(timezone.utc)-timedelta(seconds=1)}})
    calls = []
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **kwargs: calls.append(kwargs))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert not calls
    assert db.whatsapp_outbox.find_one({"_id": job["_id"]})["status"] == "expired"
    expired = db.conversations.find_one({"_id": old["id"]})
    assert expired["mode"] == "human"
    assert expired["delivery_attention"]["reason"] == "service_window_closed"
    assert expired["messages"][-1]["failure_reason"] == "service_window_closed"

    other = _live(db, owner, message_id="wamid.uncertain", customer_id="923008888888")

    def uncertain(**kwargs):
        calls.append(kwargs)
        raise whatsapp.MetaOutcomeUncertain()

    monkeypatch.setattr(whatsapp, "send_text_message", uncertain)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert len(calls) == 1
    assert db.whatsapp_outbox.find_one({"conversation_id": other["id"]})["status"] == "uncertain"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    uncertain_thread = db.conversations.find_one({"_id": other["id"]})
    assert uncertain_thread["mode"] == "human"
    assert uncertain_thread["delivery_attention"]["status"] == "uncertain"
    assert uncertain_thread["delivery_attention"]["reason"] == "meta_outcome_unknown"
    assert uncertain_thread["messages"][-1]["failure_reason"] == "meta_outcome_unknown"


def test_known_429_retries_and_reconnected_same_number_cannot_send_old_queue(demo, monkeypatch):
    client, db, _, _ = demo
    owner, connection = _setup(client, db, monkeypatch)
    first = _live(db, owner, message_id="wamid.retry")
    attempts = []

    def rate_limited(**kwargs):
        attempts.append(kwargs)
        raise whatsapp.MetaRateLimited()

    monkeypatch.setattr(whatsapp, "send_text_message", rate_limited)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    job = db.whatsapp_outbox.find_one({"conversation_id": first["id"]})
    assert job["status"] == "queued" and job["attempts"] == 1

    # Disconnect/reconnect the same phone and install a fresh credential. The
    # old queued message must never be emitted using the new connection.
    db.integration_connections.delete_one({"_id": connection["_id"]})
    db.integration_connections.insert_one({**{k: v for k, v in connection.items() if k != "_id"},
                                           "verified_at": "2026-06-01T00:00:00+00:00"})
    db.whatsapp_outbox.update_one({"_id": job["_id"]},
                                  {"$set": {"next_attempt_at": datetime.now(timezone.utc)-timedelta(seconds=1)}})
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert len(attempts) == 1
    assert db.whatsapp_outbox.find_one({"_id": job["_id"]})["error_code"] == "connection_replaced"

    # A connection failure needs explicit owner review before a new bot reply.
    assert customer_service.get_conversation(db, owner, first["id"])["mode"] == "human"
    customer_service.change_mode(db, owner, first["id"], "bot")
    newest = _live(db, owner, message_id="wamid.after-reconnect")
    assert newest["id"] == first["id"]
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **_: "wamid.new")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.whatsapp_outbox.find_one({"conversation_id": newest["id"],
                                        "message_id": newest["messages"][-1]["id"]})["status"] == "accepted"


def test_known_rate_limit_retry_can_succeed_without_stale_failure_marker(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    thread = _live(db, owner)
    calls = []

    def send(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise whatsapp.MetaRateLimited()
        return "wamid.after-rate-limit"

    monkeypatch.setattr(whatsapp, "send_text_message", send)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    job = db.whatsapp_outbox.find_one({"conversation_id": thread["id"]})
    assert job["status"] == "queued" and job["error_code"] == "meta_rate_limited"
    assert customer_service.get_conversation(db, owner, thread["id"])["mode"] == "bot"
    db.whatsapp_outbox.update_one({"_id": job["_id"]}, {"$set": {
        "next_attempt_at": datetime.now(timezone.utc)-timedelta(seconds=1),
    }})
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    final_job = db.whatsapp_outbox.find_one({"_id": job["_id"]})
    saved = customer_service.get_conversation(db, owner, thread["id"])
    assert len(calls) == 2
    assert final_job["status"] == "accepted" and "error_code" not in final_job
    assert saved["mode"] == "bot" and saved["messages"][-1]["delivery_status"] == "accepted"
    assert saved["messages"][-1]["accepted_at"]
    assert "failure_reason" not in saved["messages"][-1]


def test_meta_send_body_uses_recipient_for_bsuid_and_to_for_phone(monkeypatch):
    payloads = []

    class FakeMeta:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, json, headers):
            assert url == "https://graph.facebook.com/v26.0/44556677/messages"
            assert headers == {"Authorization": "Bearer only-a-fake-token"}
            payloads.append(json)
            return httpx.Response(200, json={"messages": [{"id": "wamid.ok"}]})

    monkeypatch.setattr(whatsapp, "_meta_client", FakeMeta)
    for recipient in ("PK.A1b2C3d4", PHONE):
        assert whatsapp.send_text_message(version="v26.0", phone_number_id=PHONE_ID,
                                          access_token="only-a-fake-token",
                                          recipient=recipient, text="Hello") == "wamid.ok"
    assert payloads[0]["recipient"] == "PK.A1b2C3d4" and "to" not in payloads[0]
    assert payloads[1]["to"] == PHONE and "recipient" not in payloads[1]


def test_receipt_between_accepted_job_and_inbox_update_stays_delivered(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    conversation = _live(db, owner)
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **_: "wamid.interleave")
    original = whatsapp_delivery._set_source_status

    def interleave(database, job, old, new, *, provider_id=None, **kwargs):
        if new == "accepted":
            customer_service.record_delivery_status(database, str(owner["_id"]),
                                                    "wamid.interleave", "delivered",
                                                    phone_number_id=PHONE_ID)
        original(database, job, old, new, provider_id=provider_id, **kwargs)

    monkeypatch.setattr(whatsapp_delivery, "_set_source_status", interleave)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert customer_service.get_conversation(db, owner, conversation["id"])["messages"][-1]["delivery_status"] == "delivered"


def test_definitive_meta_failure_flags_owner_once_and_does_not_resend(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    thread = _live(db, owner)
    calls = []

    def reject(**kwargs):
        calls.append(kwargs)
        raise whatsapp.MetaRejected()

    monkeypatch.setattr(whatsapp, "send_text_message", reject)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    saved = customer_service.get_conversation(db, owner, thread["id"])
    assert saved["mode"] == "human"
    assert saved["messages"][-1]["delivery_status"] == "failed"
    assert saved["messages"][-1]["failure_reason"] == "meta_rejected_message"
    assert db.conversations.find_one({"_id": thread["id"]})["delivery_attention"]["status"] == "failed"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    replay = _live(db, owner)
    assert len(replay["messages"]) == 2
    assert len(calls) == 1


def test_interrupted_send_is_uncertain_and_never_automatically_replayed(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    thread = _live(db, owner)
    job = db.whatsapp_outbox.find_one({"conversation_id": thread["id"]})
    db.whatsapp_outbox.update_one({"_id": job["_id"]}, {"$set": {
        "status": "sending", "claimed_at": datetime.now(timezone.utc)-timedelta(minutes=2),
    }})
    calls = []
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **kwargs: calls.append(kwargs))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert not calls
    saved = db.conversations.find_one({"_id": thread["id"]})
    assert db.whatsapp_outbox.find_one({"_id": job["_id"]})["status"] == "uncertain"
    assert saved["mode"] == "human"
    assert saved["delivery_attention"]["reason"] == "interrupted_send"
    assert saved["messages"][-1]["failure_reason"] == "interrupted_send"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert not calls


def test_worker_crash_after_outbox_finalization_repairs_owner_alert_without_resend(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    thread = _live(db, owner)
    calls = []

    def reject(**kwargs):
        calls.append(kwargs)
        raise whatsapp.MetaOutcomeUncertain()

    monkeypatch.setattr(whatsapp, "send_text_message", reject)
    original = whatsapp_delivery._set_source_status
    failed_once = False

    def interrupted(*args, **kwargs):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RuntimeError("fake DB failure between terminal outbox and inbox")
        return original(*args, **kwargs)

    monkeypatch.setattr(whatsapp_delivery, "_set_source_status", interrupted)
    with pytest.raises(RuntimeError):
        whatsapp_delivery.process_pending_messages(db, get_settings())
    job = db.whatsapp_outbox.find_one({"conversation_id": thread["id"]})
    assert job["status"] == "uncertain"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    saved = db.conversations.find_one({"_id": thread["id"]})
    assert saved["mode"] == "human"
    assert saved["delivery_attention"]["reason"] == "meta_outcome_unknown"
    assert saved["messages"][-1]["failure_reason"] == "meta_outcome_unknown"
    assert len(calls) == 1


def test_delayed_failure_for_old_reply_does_not_raise_stale_owner_alert(demo, monkeypatch):
    client, db, _, _ = demo
    owner, _ = _setup(client, db, monkeypatch)
    first = _live(db, owner, message_id="wamid.first-inbound")
    _live(db, owner, message_id="wamid.second-inbound")
    ids = iter(("wamid.first-outbound", "wamid.second-outbound"))
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **_: next(ids))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 2
    customer_service.record_delivery_status(db, str(owner["_id"]), "wamid.second-outbound",
                                            "delivered", phone_number_id=PHONE_ID)
    customer_service.record_delivery_status(db, str(owner["_id"]), "wamid.first-outbound",
                                            "failed", phone_number_id=PHONE_ID)
    latest = customer_service.get_conversation(db, owner, first["id"])
    assert latest["mode"] == "bot" and latest["messages"][-1]["delivery_status"] == "delivered"
    assert latest["messages"][1]["delivery_status"] == "failed"
    assert "delivery_attention" not in db.conversations.find_one({"_id": first["id"]})


def test_new_business_phone_has_distinct_conversation_for_same_customer(demo, monkeypatch):
    client, db, _, _ = demo
    owner, connection = _setup(client, db, monkeypatch)
    first = _live(db, owner)
    db.integration_connections.update_one({"_id": connection["_id"]},
                                          {"$set": {"phone_number_id": "77889900"}})
    second = _live(db, owner, message_id="wamid.new-number", phone_id="77889900")
    assert first["id"] != second["id"]
    assert first["channel"] == second["channel"] == "whatsapp"
