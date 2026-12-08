"""Owner configures Whapi callbacks without exposing provider credentials.

The provider is mocked; these tests do not need a live Whapi account or tunnel.
"""

from __future__ import annotations

import json

import httpx
from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, whapi_integration_service
from backend.app.core.config import get_settings


SETUP = "/api/integrations/whapi/webhook"
CALLBACK = "/api/webhooks/whapi"
PUBLIC_URL = "https://store.example.org/api/webhooks/whapi"
CHANNEL = "MANTIS-M72HC"
BUSINESS_PHONE = "923001234567"
CUSTOMER_PHONE = "923009876543"
TOKEN = "private-fake-whapi-token-123456"
SECRET = "private-fake-whapi-webhook-secret-123456"


def _connected(demo, monkeypatch):
    client, db, _, demo_owner_headers = demo
    created = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Test shop", "email": "setup-whapi@example.org",
        "password": "private-password-123456",
    })
    assert created.status_code == 201, created.text
    owner_id = created.json()["owner"]["id"]
    headers = {"Authorization": "Bearer " + created.json()["access_token"]}
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode("ascii"))
    # Injected mongomock handles requests; never connect to this illustrative URI.
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": owner_id, "channel": "whapi", "status": "whapi_connected",
        "whapi_channel_id": CHANNEL, "phone_number_id": BUSINESS_PHONE,
        "token_ciphertext": Fernet(key).encrypt(TOKEN.encode()).decode("ascii"),
        "webhook_secret_ciphertext": Fernet(key).encrypt(SECRET.encode()).decode("ascii"),
    })
    return client, db, owner_id, headers, demo_owner_headers


def _mock_settings(monkeypatch, *, get_status=200, patch_status=200):
    other_hook = {"url": "https://crm.example.org/webhook", "mode": "body",
                  "events": [{"type": "messages", "method": "post"}],
                  "headers": {"X-CRM-Key": "crm-only-secret"}}
    provider = {"pdo_sync": False, "offline_mode": True, "webhooks": [other_hook]}
    calls = []

    def respond(request):
        calls.append(request.method)
        assert request.url.scheme == "https" and request.url.host == "gate.whapi.cloud"
        assert request.url.path == "/settings"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.method == "GET":
            return httpx.Response(get_status, json=provider)
        assert request.method == "PATCH"
        submitted = json.loads(request.content)
        assert submitted["pdo_sync"] is False and submitted["offline_mode"] is True
        assert submitted["webhooks"][0] == other_hook
        ours = [hook for hook in submitted["webhooks"] if hook["url"] == PUBLIC_URL]
        assert len(ours) == 1
        assert ours[0]["mode"] == "body"
        assert {(event["type"], event["method"]) for event in ours[0]["events"]} == {
            ("messages", "post"), ("statuses", "post")}
        assert ours[0]["headers"]["X-ShopSync-Whapi-Secret"] == SECRET
        if patch_status == 200:
            provider.clear()
            provider.update(submitted)
        return httpx.Response(patch_status, json=provider)

    monkeypatch.setattr(whapi_integration_service, "_settings_client", lambda: httpx.Client(
        transport=httpx.MockTransport(respond), follow_redirects=False, trust_env=False,
    ))
    return provider, other_hook, calls


def _message():
    return {"channel_id": CHANNEL, "event": {"type": "messages", "event": "post"},
            "messages": [{"id": "p.customer-setup-1", "from_me": False,
                          "from": CUSTOMER_PHONE,
                          "chat_id": f"{CUSTOMER_PHONE}@s.whatsapp.net",
                          "type": "text", "text": {"body": "Hello, what is available?"}}]}


def test_owner_registers_and_rechecks_whapi_webhook_without_exposing_secret(demo, monkeypatch):
    client, db, owner_id, headers, demo_headers = _connected(demo, monkeypatch)
    provider, other_hook, calls = _mock_settings(monkeypatch)
    before = client.get(SETUP, headers=headers)
    assert before.status_code == 200 and before.json() == {
        "webhook_url": None, "provider_configured": False,
        "last_received_at": None, "delivery_verified": False,
    }
    assert client.get(SETUP).status_code == 401
    assert client.post(SETUP, json={"webhook_url": PUBLIC_URL}).status_code == 401
    assert client.get(SETUP, headers=demo_headers).status_code == 403
    assert client.post(SETUP, headers=demo_headers,
                       json={"webhook_url": PUBLIC_URL}).status_code == 403
    registered = client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL})
    assert registered.status_code == 200, registered.text
    assert registered.json() == {
        "webhook_url": PUBLIC_URL, "provider_configured": True,
        "last_received_at": None, "delivery_verified": False,
    }
    assert calls == ["GET", "PATCH", "GET"]
    assert provider["webhooks"][0] == other_hook
    assert len(provider["webhooks"]) == 2
    record = db.integration_connections.find_one({"owner_id": owner_id, "channel": "whapi"})
    assert record["whapi_webhook_url"] == PUBLIC_URL
    for response in (registered, client.get(SETUP, headers=headers),
                     client.get("/api/integrations/whapi/readiness", headers=headers)):
        assert TOKEN not in response.text and SECRET not in response.text
        assert "ciphertext" not in response.text
    assert client.get(SETUP, headers=headers).json() == registered.json()

    # Re-registering at the same URL should not duplicate or remove other hooks.
    again = client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL})
    assert again.status_code == 200 and again.json() == registered.json()
    assert len(provider["webhooks"]) == 2


def test_webhook_delivery_is_verified_only_after_authenticated_customer_event(demo, monkeypatch):
    client, db, owner_id, headers, _ = _connected(demo, monkeypatch)
    _mock_settings(monkeypatch)
    assert client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL}).status_code == 200
    seen = []
    monkeypatch.setattr(customer_service, "receive_live_message",
                        lambda _db, _owner, sender, text, _event_id, **kwargs:
                        seen.append((sender, text, kwargs["provider"])))
    bad = client.post(CALLBACK, json=_message(), headers={
        "X-ShopSync-Whapi-Secret": "wrong-fake-secret-1234567890",
    })
    assert bad.status_code == 403
    assert client.get(SETUP, headers=headers).json()["delivery_verified"] is False
    assert seen == []
    accepted = client.post(CALLBACK, json=_message(), headers={"X-ShopSync-Whapi-Secret": SECRET})
    assert accepted.status_code == 200 and accepted.json() == {"accepted": True}
    assert seen == [(CUSTOMER_PHONE, "Hello, what is available?", "whapi")]
    status = client.get(SETUP, headers=headers).json()
    assert status["webhook_url"] == PUBLIC_URL
    assert status["provider_configured"] is True
    assert status["last_received_at"]
    assert status["delivery_verified"] is True
    assert SECRET not in json.dumps(status)
    assert db.integration_connections.find_one({"owner_id": owner_id})["whapi_webhook_last_received_at"]


def test_invalid_webhook_urls_and_provider_errors_never_mark_configured(demo, monkeypatch):
    client, db, owner_id, headers, _ = _connected(demo, monkeypatch)
    provider, other_hook, calls = _mock_settings(monkeypatch)
    invalid = (
        "http://store.example.org/api/webhooks/whapi",
        "https://127.0.0.1/api/webhooks/whapi",
        "https://localhost/api/webhooks/whapi",
        "https://store.example.org/not-a-webhook",
        "https://owner:pass@store.example.org/api/webhooks/whapi",
        "https://store.example.org:8080/api/webhooks/whapi",
        "https://store.example.org/api/webhooks/whapi?secret=leak",
    )
    for url in invalid:
        response = client.post(SETUP, headers=headers, json={"webhook_url": url})
        assert response.status_code in (400, 422), (url, response.text)
        assert db.integration_connections.find_one({"owner_id": owner_id}).get("whapi_webhook_url") is None
    assert calls == []

    monkeypatch.setattr(whapi_integration_service, "_settings_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(503, json={
            "private_token": TOKEN, "webhook_secret": SECRET,
        })), follow_redirects=False, trust_env=False,
    ))
    failed = client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL})
    assert failed.status_code in (502, 503) and TOKEN not in failed.text and SECRET not in failed.text
    assert db.integration_connections.find_one({"owner_id": owner_id}).get("whapi_webhook_url") is None
    assert provider["webhooks"] == [other_hook]


def test_missing_whapi_channel_cannot_register_public_webhook(demo, monkeypatch):
    client, db, owner_id, headers, _ = _connected(demo, monkeypatch)
    db.integration_connections.delete_one({"owner_id": owner_id, "channel": "whapi"})
    status = client.get(SETUP, headers=headers)
    assert status.status_code == 200
    assert status.json()["provider_configured"] is False
    assert client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL}).status_code in (404, 409)


def test_provider_settings_without_webhooks_do_not_replace_any_hooks(demo, monkeypatch):
    client, db, owner_id, headers, _ = _connected(demo, monkeypatch)
    calls = []

    def respond(request):
        calls.append(request.method)
        assert request.method == "GET"
        return httpx.Response(200, json={"pdo_sync": False})

    monkeypatch.setattr(whapi_integration_service, "_settings_client", lambda: httpx.Client(
        transport=httpx.MockTransport(respond), follow_redirects=False, trust_env=False,
    ))
    attempt = client.post(SETUP, headers=headers, json={"webhook_url": PUBLIC_URL})
    assert attempt.status_code == 502
    assert calls == ["GET"]
    assert db.integration_connections.find_one({"owner_id": owner_id}).get("whapi_webhook_url") is None
