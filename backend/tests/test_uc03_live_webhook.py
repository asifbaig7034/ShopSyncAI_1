"""Meta callback authentication and routing tests; no external Meta calls."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone

from backend.app.application.services import customer_service
from backend.app.core.config import get_settings


VERIFY_TOKEN = "verification-token-for-tests-keep-private"
APP_SECRET = "app-secret-for-tests-keep-private-12345"
WABA_ID = "33445566"
BUSINESS_NUMBER_ID = "44556677"
ENDPOINT = "/api/webhooks/whatsapp"


def _enable(monkeypatch):
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", VERIFY_TOKEN)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET)
    get_settings.cache_clear()


def _connected(client, db):
    response = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Own Brand",
        "email": "uc3-live-owner@samplebrand.com", "password": "private-password-123456",
    })
    assert response.status_code == 201, response.text
    owner_id = response.json()["owner"]["id"]
    db.integration_connections.insert_one({
        "owner_id": owner_id, "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": WABA_ID, "phone_number_id": BUSINESS_NUMBER_ID,
        "token_ciphertext": "only-a-test-fixture-not-a-real-token",
    })
    return owner_id


def _payload(*, messages=None, statuses=None, waba_id=WABA_ID, phone_number_id=BUSINESS_NUMBER_ID):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": phone_number_id}}
    if messages is not None:
        value["messages"] = messages
    if statuses is not None:
        value["statuses"] = statuses
    return {"object": "whatsapp_business_account", "entry": [{
        "id": waba_id, "changes": [{"field": "messages", "value": value}],
    }]}


def _post(client, payload, *, secret=APP_SECRET):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return client.post(ENDPOINT, content=body, headers={
        "content-type": "application/json", "X-Hub-Signature-256": f"sha256={signature}",
    })


def test_webhook_off_by_default_even_if_a_valid_signature_is_present(demo, monkeypatch):
    client, db, _, _headers = demo
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    _connected(client, db)
    assert client.get(ENDPOINT, params={
        "hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "12345",
    }).status_code == 503
    assert _post(client, _payload(messages=[])).status_code == 503
    assert db.conversations.count_documents({"channel": "whatsapp"}) == 0


def test_challenge_rejects_wrong_or_ambiguous_token_without_leaking_secret(demo, monkeypatch):
    client, db, _, _headers = demo
    _enable(monkeypatch)
    ok = client.get(ENDPOINT, params={
        "hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "123456",
    })
    assert ok.status_code == 200 and ok.text == "123456"
    assert ok.headers["content-type"].startswith("text/plain")
    wrong = client.get(ENDPOINT, params={
        "hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "123456",
    })
    assert wrong.status_code == 403 and VERIFY_TOKEN not in wrong.text
    duplicate = client.get(ENDPOINT + "?hub.mode=subscribe&hub.verify_token=" + VERIFY_TOKEN
                           + "&hub.verify_token=wrong&hub.challenge=123456")
    assert duplicate.status_code == 403
    assert client.get(ENDPOINT, params={
        "hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "bad\nchallenge",
    }).status_code == 400


def test_only_signed_matching_account_notifications_reach_customer_service(demo, monkeypatch):
    client, db, _, _headers = demo
    _enable(monkeypatch)
    owner_id = _connected(client, db)
    calls = []

    def receive(db_arg, owner, customer_id, text, external_id, *, phone_number_id, received_at, unsupported_type):
        calls.append((db_arg, str(owner["_id"]), customer_id, text, external_id,
                      phone_number_id, received_at, unsupported_type))
        return {}

    monkeypatch.setattr(customer_service, "receive_live_message", receive)
    message = {"id": "wamid.HBg1234==", "from": "923001234567", "type": "text",
               "text": {"body": "Cotton Shirt ki qeemat kya hai?"}, "timestamp": "1760000000"}
    payload = _payload(messages=[message])
    bad = _post(client, payload, secret="wrong-secret-for-tests-and-not-a-key")
    assert bad.status_code == 403 and APP_SECRET not in bad.text
    unsigned = client.post(ENDPOINT, json=payload)
    assert unsigned.status_code == 403 and not calls
    assert _post(client, _payload(messages=[message], waba_id="other-waba")).status_code == 200
    assert _post(client, _payload(messages=[message], phone_number_id="other-phone")).status_code == 200
    assert not calls
    valid = _post(client, payload)
    assert valid.status_code == 200 and valid.json() == {"accepted": True}
    assert len(calls) == 1
    call = calls[0]
    assert call[:6] == (db, owner_id, "923001234567", "Cotton Shirt ki qeemat kya hai?",
                        "wamid.HBg1234==", BUSINESS_NUMBER_ID)
    assert call[6] == datetime.fromtimestamp(1760000000, tz=timezone.utc)
    assert call[7] is None


def test_status_receipts_route_only_to_verified_owner_and_malformed_sender_does_not_send(demo, monkeypatch):
    client, db, _, _headers = demo
    _enable(monkeypatch)
    owner_id = _connected(client, db)
    inbound, receipts = [], []
    monkeypatch.setattr(customer_service, "receive_live_message",
                        lambda _db, _owner, customer_id, _text, external_id, **kwargs:
                        inbound.append((customer_id, external_id, kwargs)))
    monkeypatch.setattr(customer_service, "record_delivery_status",
                        lambda _db, oid, wamid, state, **kwargs:
                        receipts.append((oid, wamid, state, kwargs)))
    status = {"id": "wamid.STATUS+1234/==", "status": "delivered"}
    assert _post(client, _payload(statuses=[status], waba_id="other-waba")).status_code == 200
    assert not receipts
    assert _post(client, _payload(statuses=[status])).status_code == 200
    assert receipts == [(owner_id, status["id"], "delivered", {"phone_number_id": BUSINESS_NUMBER_ID})]

    customer_messages = [
        {"id": "wamid.BSUID==", "from_user_id": "AB.CustomerToken123", "type": "text",
         "text": {"body": "Kya available hai?"}, "timestamp": "1760000001"},
        {"id": "wamid.IMG==", "from": "923001234567", "type": "image", "timestamp": "1760000002"},
        {"id": "wamid.UNSAFE==", "from_user_id": "evil-username", "type": "text",
         "text": {"body": "Make an order"}},
    ]
    assert _post(client, _payload(messages=customer_messages)).status_code == 200
    assert [(person, mid) for person, mid, _ in inbound] == [
        ("AB.CustomerToken123", "wamid.BSUID=="), ("923001234567", "wamid.IMG=="),
    ]
    assert inbound[1][2]["unsupported_type"] == "image"
    metadata_message = {"id": "wamid.CONTACT==", "type": "text", "text": {"body": "Hi"},
                        "timestamp": "1760000003"}
    single_contact = _payload(messages=[metadata_message])
    single_contact["entry"][0]["changes"][0]["value"]["contacts"] = [
        {"user_id": "AB.OneSafeRecipient"},
    ]
    assert _post(client, single_contact).status_code == 200
    assert inbound[-1][0] == "AB.OneSafeRecipient"
    two_contacts = _payload(messages=[{**metadata_message, "id": "wamid.AMBIGUOUS=="}])
    two_contacts["entry"][0]["changes"][0]["value"]["contacts"] = [
        {"user_id": "AB.PersonOne"}, {"user_id": "AB.PersonTwo"},
    ]
    assert _post(client, two_contacts).status_code == 200
    assert len(inbound) == 3
    two_messages_one_contact = _payload(messages=[
        {**metadata_message, "id": "wamid.BATCH1=="},
        {**metadata_message, "id": "wamid.BATCH2=="},
    ])
    two_messages_one_contact["entry"][0]["changes"][0]["value"]["contacts"] = [
        {"user_id": "AB.CannotMapToBoth"},
    ]
    assert _post(client, two_messages_one_contact).status_code == 200
    assert len(inbound) == 3


def test_unsupported_payloads_do_not_make_order_and_failures_retry_without_leaks(demo, monkeypatch):
    client, db, _, _headers = demo
    _enable(monkeypatch)
    owner_id = _connected(client, db)
    message = {"id": "wamid.RETRY==", "from": "923001234567", "type": "text",
               "text": {"body": "Hello"}}
    call_count = 0

    def receive(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("private-key-must-not-be-shown")

    monkeypatch.setattr(customer_service, "receive_live_message", receive)
    first = _post(client, _payload(messages=[message]))
    assert first.status_code == 503
    assert "private-key" not in first.text and APP_SECRET not in first.text
    assert _post(client, _payload(messages=[message])).status_code == 200
    assert call_count == 2

    db.integration_connections.delete_one({"owner_id": owner_id, "channel": "whatsapp"})
    assert _post(client, _payload(messages=[message])).status_code == 200
    assert call_count == 2


def test_valid_signature_is_required_before_parsing_or_processing(demo, monkeypatch):
    client, db, _, _headers = demo
    _enable(monkeypatch)
    _connected(client, db)
    missing = client.post(ENDPOINT, content=b"not-json")
    assert missing.status_code == 403
    raw = b"{"  # Signed but invalid JSON cannot be silently acknowledged.
    signature = hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    malformed = client.post(ENDPOINT, content=raw, headers={"X-Hub-Signature-256": "sha256=" + signature})
    assert malformed.status_code == 400
    oversized = client.post(ENDPOINT, content=b"x" * (4 * 1024 * 1024 + 1), headers={
        "X-Hub-Signature-256": "sha256=" + "0" * 64,
    })
    assert oversized.status_code == 413
