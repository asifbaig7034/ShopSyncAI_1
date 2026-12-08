"""Whapi channel verification, credential isolation and owner-only setup."""

from __future__ import annotations

import httpx
from bson import ObjectId
from cryptography.fernet import Fernet

from backend.app.application.services import whapi_integration_service
from backend.app.core.config import get_settings


URL = "/api/integrations/whapi"
CHANNEL = "MANTIS-M72HC"
PHONE = "923001234567"
TOKEN = "private-fake-whapi-channel-token-123456"


def _owner(client, email="whapi-owner@example.com"):
    response = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Whapi Store", "email": email,
        "password": "test-owner-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}, response.json()["owner"]["id"]


def _configured(monkeypatch):
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    # Tests inject mongomock; never connect to this illustrative Mongo URI.
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    get_settings.cache_clear()


def _whapi(monkeypatch, handler):
    monkeypatch.setattr(whapi_integration_service, "_health_client", lambda: httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False,
    ))


def _health(request):
    assert request.url.scheme == "https" and request.url.host == "gate.whapi.cloud"
    assert request.url.path == "/health" and request.url.params["wakeup"] == "false"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    return httpx.Response(200, json={
        "channel_id": CHANNEL, "status": {"text": "AUTH"},
        "user": {"id": f"{PHONE}@s.whatsapp.net"},
    })


def test_owner_connect_encrypts_both_credentials_secret_returned_once_and_disconnects(demo, monkeypatch):
    client, db, _, demo_owner = demo
    headers, owner_id = _owner(client)
    _configured(monkeypatch)
    _whapi(monkeypatch, _health)
    db.integration_connections.insert_one({"owner_id": owner_id, "channel": "whatsapp",
                                            "status": "meta_read_verified", "phone_number_id": "987654321098765"})
    assert client.get(URL, headers=headers).json()["status"] == "not_connected"
    result = client.post(f"{URL}/connect", headers=headers, json={"access_token": TOKEN})
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "whapi_connected"
    assert result.json()["whapi_channel_id"] == CHANNEL
    assert result.json()["phone_number_id"] == PHONE
    secret = result.json()["webhook_secret"]
    assert isinstance(secret, str) and len(secret) >= 24
    assert TOKEN not in result.text
    record = db.integration_connections.find_one({"owner_id": owner_id, "channel": "whapi"})
    assert TOKEN not in str(record) and secret not in str(record)
    assert record["token_ciphertext"] != TOKEN
    assert record["webhook_secret_ciphertext"] != secret
    assert TOKEN not in str(db.owners.find_one({"_id": ObjectId(owner_id)}).get("settings_audit"))
    assert secret not in str(db.owners.find_one({"_id": ObjectId(owner_id)}).get("settings_audit"))
    assert client.get(URL, headers=headers).json() == {
        field: value for field, value in result.json().items() if field != "webhook_secret"
    }
    assert secret not in client.get(URL, headers=headers).text
    recheck = client.post(f"{URL}/verify", headers=headers)
    assert recheck.status_code == 200 and recheck.json()["status"] == "whapi_connected"
    assert secret not in recheck.text
    assert client.get(URL, headers=demo_owner).status_code == 403
    assert client.get(URL).status_code == 401
    assert client.delete(URL, headers=headers).json()["status"] == "not_connected"
    assert db.integration_connections.count_documents({"owner_id": owner_id}) == 1
    assert db.integration_connections.find_one({"owner_id": owner_id})["channel"] == "whatsapp"


def test_whapi_unpaired_and_missing_key_or_persistent_store_do_not_save(demo, monkeypatch):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    # A developer may have MONGODB_URI in .env. Set an explicit empty value
    # so this first request always exercises the missing-persistent-DB case.
    monkeypatch.setenv("MONGODB_URI", "")
    get_settings.cache_clear()
    _whapi(monkeypatch, lambda request: httpx.Response(200, json={
        "channel_id": CHANNEL, "status": {"text": "QR"},
    }))
    payload = {"access_token": TOKEN}
    assert client.post(f"{URL}/connect", headers=headers, json=payload).status_code == 503
    _configured(monkeypatch)
    for bad_payload in ({"access_token": "tiny-secret"},
                        {"access_token": TOKEN, "unexpected": "private-extra"},
                        {"token": TOKEN}):
        rejected = client.post(f"{URL}/connect", headers=headers, json=bad_payload)
        assert rejected.status_code == 422
        assert TOKEN not in rejected.text and "private-extra" not in rejected.text
        assert "tiny-secret" not in rejected.text
    assert client.post(f"{URL}/connect", headers=headers, json=payload).status_code == 409
    _whapi(monkeypatch, lambda request: httpx.Response(403, json={"token": TOKEN}))
    denied = client.post(f"{URL}/connect", headers=headers, json=payload)
    assert denied.status_code == 400 and TOKEN not in denied.text
    assert db.integration_connections.count_documents({"owner_id": owner_id}) == 0
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", "")
    get_settings.cache_clear()
    assert client.post(f"{URL}/connect", headers=headers, json=payload).status_code == 503


def test_reverify_rejects_swapped_business_phone_and_temporary_health_error_preserves_credentials(demo, monkeypatch):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    _configured(monkeypatch)
    _whapi(monkeypatch, _health)
    assert client.post(f"{URL}/connect", headers=headers,
                       json={"access_token": TOKEN}).status_code == 200
    record = db.integration_connections.find_one({"owner_id": owner_id, "channel": "whapi"})
    ciphertext = record["token_ciphertext"]
    _whapi(monkeypatch, lambda request: httpx.Response(200, json={
        "channel_id": CHANNEL, "status": {"text": "AUTH"},
        "user": {"id": "923009876543@s.whatsapp.net"},
    }))
    assert client.post(f"{URL}/verify", headers=headers).json()["status"] == "needs_attention"
    assert db.integration_connections.find_one({"owner_id": owner_id})["token_ciphertext"] == ciphertext
    _whapi(monkeypatch, lambda request: httpx.Response(502, json={"token": TOKEN}))
    unavailable = client.post(f"{URL}/verify", headers=headers)
    assert unavailable.status_code == 502 and TOKEN not in unavailable.text
    assert db.integration_connections.find_one({"owner_id": owner_id})["token_ciphertext"] == ciphertext
    _whapi(monkeypatch, _health)
    assert client.post(f"{URL}/verify", headers=headers).json()["status"] == "whapi_connected"


def test_channel_cannot_be_connected_to_two_owners_and_invalid_user_identity_is_rejected(demo, monkeypatch):
    client, db, _, _ = demo
    first, first_id = _owner(client, email="first-whapi@example.com")
    _configured(monkeypatch)
    _whapi(monkeypatch, _health)
    assert client.post(f"{URL}/connect", headers=first,
                       json={"access_token": TOKEN}).status_code == 200
    # The single-business signup intentionally forbids a second real owner.
    # Simulate a second owner at service layer to check provider ownership.
    from backend.app.application.services.whapi_integration_service import (
        WhapiOwnershipConflict, connect_whapi,
    )
    import pytest

    with pytest.raises(WhapiOwnershipConflict):
        connect_whapi(db, "000000000000000000000001", get_settings(), access_token=TOKEN)
    _whapi(monkeypatch, lambda request: httpx.Response(200, json={
        "channel_id": "OTHERCHANNEL-123", "status": {"text": "AUTH"},
        "user": {"id": f"{PHONE}@s.whatsapp.net"},
    }))
    with pytest.raises(WhapiOwnershipConflict):
        connect_whapi(db, "000000000000000000000001", get_settings(), access_token=TOKEN)
    assert db.integration_connections.count_documents({"owner_id": first_id, "channel": "whapi"}) == 1
    _whapi(monkeypatch, lambda request: httpx.Response(200, json={
        "channel_id": "OTHERCHANNEL-123", "status": {"text": "AUTH"},
        "user": {"id": "not-a-phone@lid"},
    }))
    assert client.post(f"{URL}/connect", headers=first,
                       json={"access_token": TOKEN}).status_code == 502
    assert db.integration_connections.count_documents({"owner_id": first_id}) == 1
