"""Whapi sends are private, owner scoped and never blindly retried.

No test in this module contacts Whapi.Cloud or a real WhatsApp number.
"""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, whatsapp_delivery
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whapi_sender


PHONE = "923001234567"
BUSINESS = "923009876543"
REAL_HTTPX_CLIENT = httpx.Client


def _fake_request(monkeypatch, handler):
    details = []

    def fake_client(**kwargs):
        details.append(kwargs)
        return REAL_HTTPX_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(whapi_sender.httpx, "Client", fake_client)
    return details


def test_whapi_http_send_accepts_id_but_never_uses_group_or_redirect(monkeypatch):
    requests = []

    def accepted(request):
        requests.append(request)
        return httpx.Response(201, json={
            "sent": True, "message": {"id": "whapi.fake-out-1", "status": "pending"},
        })

    client_kwargs = _fake_request(monkeypatch, accepted)
    assert whapi_sender.send_text_message(
        access_token="fictional-token", recipient=PHONE, text="Salam",
    ) == "whapi.fake-out-1"
    assert requests[0].url == "https://gate.whapi.cloud/messages/text"
    assert requests[0].headers["Authorization"] == "Bearer fictional-token"
    assert requests[0].read() == b'{"to":"923001234567","body":"Salam"}'
    assert client_kwargs[0]["follow_redirects"] is False
    assert client_kwargs[0]["trust_env"] is False

    for recipient in ("923001234567@g.us", "923001234567@newsletter", "+923001234567", "PK.ABC"):
        with pytest.raises(whapi_sender.WhapiRejected):
            whapi_sender.send_text_message(
                access_token="fictional-token", recipient=recipient, text="hello",
            )
    assert len(requests) == 1


@pytest.mark.parametrize("status,category", [
    (401, whapi_sender.WhapiAccessDenied),
    (402, whapi_sender.WhapiRejected),
    (429, whapi_sender.WhapiRateLimited),
    (500, whapi_sender.WhapiOutcomeUncertain),
    (307, whapi_sender.WhapiOutcomeUncertain),
])
def test_whapi_http_outcomes_are_classified_without_leaking_provider_body(
        monkeypatch, status, category):
    _fake_request(monkeypatch, lambda _: httpx.Response(status, json={"error": "secret"}))
    with pytest.raises(category) as error:
        whapi_sender.send_text_message(
            access_token="fictional-token", recipient=PHONE, text="Hello",
        )
    assert "secret" not in str(error.value)


def test_whapi_success_without_id_is_uncertain_and_connection_failure_is_safe_to_retry(monkeypatch):
    _fake_request(monkeypatch, lambda _: httpx.Response(200, json={"sent": True}))
    with pytest.raises(whapi_sender.WhapiOutcomeUncertain):
        whapi_sender.send_text_message(
            access_token="fictional-token", recipient=PHONE, text="Hello",
        )
    _fake_request(monkeypatch, lambda _: httpx.Response(200, json={
        "sent": False, "message": {"status": "failed", "id": "whapi.reject"},
    }))
    with pytest.raises(whapi_sender.WhapiRejected):
        whapi_sender.send_text_message(
            access_token="fictional-token", recipient=PHONE, text="Hello",
        )
    _fake_request(monkeypatch, lambda _: (_ for _ in ()).throw(httpx.ConnectTimeout("offline")))
    with pytest.raises(whapi_sender.WhapiUnavailable):
        whapi_sender.send_text_message(
            access_token="fictional-token", recipient=PHONE, text="Hello",
        )
    _fake_request(monkeypatch, lambda _: (_ for _ in ()).throw(httpx.ReadTimeout("uncertain")))
    with pytest.raises(whapi_sender.WhapiOutcomeUncertain):
        whapi_sender.send_text_message(
            access_token="fictional-token", recipient=PHONE, text="Hello",
        )


def _verified_whapi(client, db, monkeypatch):
    response = client.post("/api/account/signup", json={
        "name": "Whapi Shop Owner", "business_name": "Whapi Shop",
        "email": "whapi-send@samplebrand.com", "password": "private-password-123456",
    })
    assert response.status_code == 201, response.text
    owner = db.owners.find_one({"email": "whapi-send@samplebrand.com"})
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whapi", "status": "whapi_connected",
        "whapi_channel_id": "FICTIONAL-CHANNEL-ID", "phone_number_id": BUSINESS,
        "token_ciphertext": Fernet(key).encrypt(b"fictional-token").decode(),
        "webhook_secret_ciphertext": Fernet(key).encrypt(b"fictional-secret").decode(),
    })
    return owner


def _incoming(db, owner):
    return customer_service.receive_live_message(
        db, owner, PHONE, "Hello", "whapi.in-one", provider="whapi",
        phone_number_id=BUSINESS, received_at=datetime.now(timezone.utc),
    )


def test_whapi_outbox_sends_when_meta_live_is_off_and_does_not_replay(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _verified_whapi(client, db, monkeypatch)
    thread = _incoming(db, owner)
    assert thread["provider"] == "whapi"
    queued = db.whatsapp_outbox.find_one({"conversation_id": thread["id"]})
    assert queued["provider"] == "whapi"
    sends = []

    def send(**kwargs):
        sends.append(kwargs)
        return "whapi.out-one"

    monkeypatch.setattr(whapi_sender, "send_text_message", send)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert sends == [{"access_token": "fictional-token", "recipient": PHONE,
                      "text": thread["messages"][-1]["text"]}]
    assert db.whatsapp_outbox.find_one({"_id": queued["_id"]})["status"] == "accepted"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert len(sends) == 1


def test_whapi_unknown_send_and_replaced_connection_never_send_twice(demo, monkeypatch):
    client, db, _, _ = demo
    owner = _verified_whapi(client, db, monkeypatch)
    first = _incoming(db, owner)
    first_job = db.whatsapp_outbox.find_one({"conversation_id": first["id"]})
    sends = []

    def uncertain(**kwargs):
        sends.append(kwargs)
        raise whapi_sender.WhapiOutcomeUncertain()

    monkeypatch.setattr(whapi_sender, "send_text_message", uncertain)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.whatsapp_outbox.find_one({"_id": first_job["_id"]})["status"] == "uncertain"
    assert db.conversations.find_one({"_id": first["id"]})["mode"] == "human"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert len(sends) == 1

    # A changed credential cannot receive a previously queued reply.
    second = customer_service.receive_live_message(
        db, owner, PHONE, "Hi again", "whapi.in-two", provider="whapi",
        phone_number_id=BUSINESS, received_at=datetime.now(timezone.utc),
    )
    # Human takeover does not queue an automatic reply. Add a fresh customer
    # conversation with another recipient to exercise credential replacement.
    next_thread = customer_service.receive_live_message(
        db, owner, "923001234568", "Hello", "whapi.in-three", provider="whapi",
        phone_number_id=BUSINESS, received_at=datetime.now(timezone.utc),
    )
    assert next_thread["id"] != second["id"]
    other_job = db.whatsapp_outbox.find_one({"conversation_id": next_thread["id"]})
    db.integration_connections.update_one(
        {"owner_id": str(owner["_id"]), "channel": "whapi"},
        {"$set": {"token_ciphertext": "changed-credential"}},
    )
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.whatsapp_outbox.find_one({"_id": other_job["_id"]})["error_code"] == "connection_replaced"
    assert len(sends) == 1
