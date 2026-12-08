"""Whapi callbacks stay isolated from Meta and require owner-scoped secrets.

All requests are local TestClient calls. No provider account, token or network
access is required.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from pymongo.errors import DuplicateKeyError

from backend.app.application.services import customer_service, storefront_order_confirmation
from backend.app.core.config import get_settings


ENDPOINT = "/api/webhooks/whapi"
CHANNEL = "MANTIS-M72HC"
BUSINESS_NUMBER = "923001234567"
CUSTOMER_NUMBER = "923009876543"
SECRET = "whapi-local-webhook-secret-keep-private-123456"


def _connected(client, db, monkeypatch):
    signup = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Own Brand",
        "email": "whapi-owner@example.com", "password": "private-password-123456",
    })
    assert signup.status_code == 201, signup.text
    owner_id = signup.json()["owner"]["id"]
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", encryption_key.decode("ascii"))
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": owner_id, "channel": "whapi", "status": "whapi_connected",
        "whapi_channel_id": CHANNEL, "phone_number_id": BUSINESS_NUMBER,
        "token_ciphertext": Fernet(encryption_key).encrypt(b"fake-channel-token").decode("ascii"),
        "webhook_secret_ciphertext": Fernet(encryption_key).encrypt(
            SECRET.encode("utf-8")
        ).decode("ascii"),
    })
    return owner_id


def _payload(*, channel_id=CHANNEL, event_type="messages", event="post", entries=None):
    return {
        "channel_id": channel_id, "event": {"type": event_type, "event": event},
        event_type: entries if entries is not None else [],
    }


def _text(message_id="p.inbound-1", *, chat_id=None, from_me=False, text="Kya available hai?"):
    return {"id": message_id, "from_me": from_me, "type": "text",
            "chat_id": chat_id or f"{CUSTOMER_NUMBER}@s.whatsapp.net",
            "from": CUSTOMER_NUMBER, "timestamp": 1790000000,
            "text": {"body": text}}


def _post(client, payload, *, secret=SECRET):
    headers = {} if secret is None else {"X-ShopSync-Whapi-Secret": secret}
    return client.post(ENDPOINT, json=payload, headers=headers)


def test_whapi_inbound_requires_private_owner_connection_and_matching_header(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _connected(client, db, monkeypatch)
    calls = []
    monkeypatch.setattr(customer_service, "receive_live_message",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    message = _payload(entries=[_text()])
    assert _post(client, message, secret=None).status_code == 403
    bad = _post(client, message, secret="wrong-whapi-local-webhook-secret-123456")
    assert bad.status_code == 403 and SECRET not in bad.text
    duplicate_header = client.post(ENDPOINT, json=message, headers=[
        ("X-ShopSync-Whapi-Secret", SECRET),
        ("X-ShopSync-Whapi-Secret", "wrong-whapi-local-webhook-secret-123456"),
    ])
    assert duplicate_header.status_code == 403
    assert _post(client, _payload(channel_id="FOREIGN-CHANNEL", entries=[_text()])).status_code == 403
    assert calls == []
    accepted = _post(client, message)
    assert accepted.status_code == 200 and accepted.json() == {"accepted": True}
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] is db and args[2:5] == (CUSTOMER_NUMBER, "Kya available hai?", "p.inbound-1")
    assert str(args[1]["_id"]) == db.integration_connections.find_one({"channel": "whapi"})["owner_id"]
    assert kwargs == {
        "phone_number_id": BUSINESS_NUMBER,
        "received_at": datetime.fromtimestamp(1790000000, tz=timezone.utc),
        "unsupported_type": None, "provider": "whapi",
    }
    db.integration_connections.delete_one({"channel": "whapi"})
    assert _post(client, message).status_code == 403 and len(calls) == 1


def test_whapi_untrusted_sender_group_and_duplicate_channel_rejected(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _connected(client, db, monkeypatch)
    calls = []
    monkeypatch.setattr(customer_service, "receive_live_message",
                        lambda _db, _owner, _number, _text, mid, **kwargs: calls.append((mid, kwargs)))
    group = _text("group-msg", chat_id="120363000000000000@g.us")
    missing_sender = {**_text("missing-from"), "from": None}
    lid = _text("lid-msg", chat_id="123456789012345@lid")
    outgoing = _text("outgoing-msg", from_me=True)
    mismatch = {**_text("spoof-msg"), "from": "923001111111"}
    malformed = {**_text("bad-id"), "id": "../../danger\n"}
    valid = _text("valid-msg")
    accepted = _post(client, _payload(entries=[group, missing_sender, lid, outgoing,
                                                mismatch, malformed, valid]))
    assert accepted.status_code == 200 and [mid for mid, _kwargs in calls] == ["valid-msg"]
    with pytest.raises(DuplicateKeyError):
        db.integration_connections.insert_one({
            "owner_id": "foreign-owner", "channel": "whapi", "status": "whapi_connected",
            "whapi_channel_id": CHANNEL, "phone_number_id": "923001112222",
        })
    assert len(calls) == 1


def test_whapi_buttons_cannot_be_interpreted_as_signed_meta_order_decision(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _connected(client, db, monkeypatch)
    calls = []
    monkeypatch.setattr(storefront_order_confirmation, "process_signed_decision",
                        lambda *args, **kwargs: (_ for _ in ()).throw(
                            AssertionError("Whapi does not support Meta signed confirmation")))
    monkeypatch.setattr(customer_service, "receive_live_message",
                        lambda _db, _owner, _sender, text, _mid, **kwargs:
                        calls.append((text, kwargs)))
    button = {**_text("reply-button"), "type": "reply", "reply": {
        "type": "buttons_reply", "buttons_reply": {"id": "unsafe", "title": "YES"},
    }}
    answer = _text("bare-yes", text="YES")
    accepted = _post(client, _payload(entries=[button, answer]))
    assert accepted.status_code == 200
    assert calls[0][0] == "" and calls[0][1]["unsupported_type"] == "reply"
    assert calls[1][0] == "YES" and calls[1][1]["provider"] == "whapi"
    assert all("order_confirmation_reply" not in kwargs for _text, kwargs in calls)


def test_whapi_receipts_match_provider_and_channel_and_ignore_pending(demo, monkeypatch):
    client, db, _sample, _headers = demo
    owner_id = _connected(client, db, monkeypatch)
    calls = []
    monkeypatch.setattr(customer_service, "record_delivery_status",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    receipts = [{"id": "YhNqCveDWW90_t8lzrW25w-wO4Twl0rVw",
                 "status": "delivered", "timestamp": "1790000001"},
                {"id": "pending-id", "status": "pending"},
                {"id": "bogus\n", "status": "read"}]
    foreign = _payload(channel_id="UNKNOWN", event_type="statuses", entries=receipts)
    assert _post(client, foreign).status_code == 403 and not calls
    # Whapi statuses.put reports group delivery, which is out of scope.
    assert _post(client, _payload(event_type="statuses", event="put", entries=receipts)).status_code == 200
    assert not calls
    valid = _payload(event_type="statuses", event="post", entries=receipts)
    assert _post(client, valid).status_code == 200
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (db, owner_id, receipts[0]["id"], "delivered")
    assert kwargs == {
        "phone_number_id": BUSINESS_NUMBER,
        "received_at": datetime.fromtimestamp(1790000001, tz=timezone.utc),
        "provider": "whapi",
    }


def test_whapi_invalid_payload_and_failed_processing_can_retry_without_leaking_secret(demo, monkeypatch):
    client, db, _sample, _headers = demo
    _connected(client, db, monkeypatch)
    assert client.post(ENDPOINT, content=b"bad json", headers={
        "X-ShopSync-Whapi-Secret": SECRET,
    }).status_code == 400
    assert client.post(ENDPOINT, content=b"x" * (4 * 1024 * 1024 + 1), headers={
        "X-ShopSync-Whapi-Secret": SECRET,
    }).status_code == 413
    attempts = []

    def failing_once(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("secret-do-not-echo")

    monkeypatch.setattr(customer_service, "receive_live_message", failing_once)
    payload = _payload(entries=[_text("retry-msg")])
    failed = _post(client, payload)
    assert failed.status_code == 503
    assert SECRET not in failed.text and "secret-do-not-echo" not in failed.text
    assert _post(client, payload).status_code == 200 and len(attempts) == 2
