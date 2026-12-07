"""Signed WhatsApp delivery receipts, timing and owner attention semantics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import mongomock

from backend.app.application.services import customer_service


def _conversation(db, *, messages, status="accepted"):
    cid, owner, number = "cid", "brand-owner", "44556677"
    db.conversations.insert_one({
        "_id": cid, "id": cid, "owner_id": owner, "channel": "whatsapp",
        "customer_id": "923001234567", "customer_name": "Customer", "mode": "bot",
        "language": "en", "updated_at": datetime.now(timezone.utc),
        "messages": messages, "last_message": "Hello",
    })
    for message in messages:
        if message["role"] not in ("assistant", "owner", "system"):
            continue
        db.whatsapp_outbox.insert_one({
            "_id": f"wa:{cid}:{message['id']}", "owner_id": owner,
            "conversation_id": cid, "message_id": message["id"],
            "phone_number_id": number, "provider_message_id": f"wamid.{message['id']}",
            "status": message.get("delivery_status", status),
        })
    return cid, owner, number


def _msg(mid, role, at, status):
    return {"id": mid, "role": role, "text": "fictional", "created_at": at,
            "delivery_status": status}


def test_first_signed_delivery_measures_source_inbound_and_read_race_refines_timestamp():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-one", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-one", "assistant", now - timedelta(seconds=3), "accepted"),
    ])
    wamid = "wamid.out-one"
    customer_service.record_delivery_status(
        db, owner, wamid, "read", phone_number_id=number,
        received_at=now - timedelta(seconds=1),
    )
    doc = db.conversations.find_one({"_id": cid})
    assert doc["messages"][-1]["delivery_status"] == "read"
    assert doc["messages"][-1]["delivery_latency_seconds"] == 4
    customer_service.record_delivery_status(
        db, owner, wamid, "delivered", phone_number_id=number,
        received_at=now - timedelta(seconds=2),
    )
    doc = db.conversations.find_one({"_id": cid})
    assert doc["messages"][-1]["delivery_status"] == "read"
    assert doc["messages"][-1]["delivery_latency_seconds"] == 3
    assert customer_service._public(doc)["messages"][-1]["delivered_at"].endswith("+00:00")
    customer_service.record_delivery_status(
        db, owner, wamid, "read", phone_number_id=number,
        received_at=now - timedelta(seconds=1),
    )
    assert db.conversations.find_one({"_id": cid})["messages"][-1]["delivery_latency_seconds"] == 3
    customer_service.record_delivery_status(db, owner, wamid, "failed", phone_number_id=number)
    assert "delivery_attention" not in db.conversations.find_one({"_id": cid})


def test_failed_receipt_alerts_owner_and_later_signed_delivery_resolves_same_message():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-two", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-two", "assistant", now - timedelta(seconds=3), "accepted"),
    ])
    wamid = "wamid.out-two"
    customer_service.record_delivery_status(db, owner, wamid, "failed", phone_number_id=number)
    doc = db.conversations.find_one({"_id": cid})
    assert doc["mode"] == "human"
    assert doc["delivery_attention"]["reason"] == "meta_delivery_failed"
    assert doc["messages"][-1]["failure_reason"] == "meta_delivery_failed"
    customer_service.record_delivery_status(db, owner, wamid, "delivered",
                                            phone_number_id=number, received_at=now)
    doc = db.conversations.find_one({"_id": cid})
    assert doc["mode"] == "human"  # The owner explicitly decides when bot resumes.
    assert doc["messages"][-1]["delivery_status"] == "delivered"
    assert doc["messages"][-1]["delivery_latency_seconds"] == 5
    assert "failure_reason" not in doc["messages"][-1]
    assert "delivery_attention" not in doc


def test_old_failed_receipt_cannot_reopen_alert_after_newer_reply_delivered():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-old", "customer", now - timedelta(seconds=8), "received"),
        _msg("out-old", "assistant", now - timedelta(seconds=7), "accepted"),
        _msg("customer-new", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-new", "assistant", now - timedelta(seconds=4), "delivered"),
    ])
    customer_service.record_delivery_status(db, owner, "wamid.out-old", "failed",
                                            phone_number_id=number)
    doc = db.conversations.find_one({"_id": cid})
    assert doc["mode"] == "bot" and "delivery_attention" not in doc
    assert doc["messages"][1]["delivery_status"] == "failed"
    assert doc["messages"][1]["failure_reason"] == "meta_delivery_failed"


def test_newer_already_accepted_reply_clears_old_alert_when_signed_delivered_later():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-a", "customer", now - timedelta(seconds=8), "received"),
        _msg("out-a", "assistant", now - timedelta(seconds=7), "accepted"),
        _msg("customer-b", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-b", "assistant", now - timedelta(seconds=4), "accepted"),
    ])
    customer_service.record_delivery_status(db, owner, "wamid.out-a", "failed",
                                            phone_number_id=number)
    assert db.conversations.find_one({"_id": cid})["delivery_attention"]["message_id"] == "out-a"
    customer_service.record_delivery_status(db, owner, "wamid.out-b", "delivered",
                                            phone_number_id=number, received_at=now)
    doc = db.conversations.find_one({"_id": cid})
    assert doc["mode"] == "human"
    assert "delivery_attention" not in doc
    assert doc["messages"][1]["delivery_status"] == "failed"
    assert doc["messages"][3]["delivery_status"] == "delivered"


def test_future_or_missing_signed_timestamp_never_claims_latency():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-four", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-four", "assistant", now - timedelta(seconds=3), "accepted"),
    ])
    customer_service.record_delivery_status(
        db, owner, "wamid.out-four", "delivered", phone_number_id=number,
        received_at=now + timedelta(minutes=5),
    )
    doc = db.conversations.find_one({"_id": cid})
    assert doc["messages"][-1]["delivery_status"] == "delivered"
    assert "delivered_at" not in doc["messages"][-1]
    assert "delivery_latency_seconds" not in doc["messages"][-1]


def test_signed_delivery_without_valid_timestamp_resolves_failure_but_not_latency():
    db = mongomock.MongoClient().uc3
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cid, owner, number = _conversation(db, messages=[
        _msg("customer-five", "customer", now - timedelta(seconds=5), "received"),
        _msg("out-five", "assistant", now - timedelta(seconds=3), "accepted"),
    ])
    wamid = "wamid.out-five"
    customer_service.record_delivery_status(db, owner, wamid, "failed", phone_number_id=number)
    customer_service.record_delivery_status(db, owner, wamid, "delivered", phone_number_id=number)
    doc = db.conversations.find_one({"_id": cid})
    assert doc["messages"][-1]["delivery_status"] == "delivered"
    assert "delivery_attention" not in doc
    assert "failure_reason" not in doc["messages"][-1]
    assert "delivery_latency_seconds" not in doc["messages"][-1]
    assert doc["mode"] == "human"
