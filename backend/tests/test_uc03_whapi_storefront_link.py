"""Only a verified business number may appear on the public WhatsApp link."""

from __future__ import annotations

import httpx
from cryptography.fernet import Fernet

from backend.app.application.services import whapi_integration_service
from backend.app.core.config import get_settings


def _owner(client):
    created = client.post("/api/account/signup", json={
        "name": "Store owner", "business_name": "Public WhatsApp Store",
        "email": "whapi-public-link@example.com", "password": "private-password-123",
    })
    assert created.status_code == 201, created.text
    return {"Authorization": "Bearer " + created.json()["access_token"]}, created.json()["owner"]["id"]


def test_public_link_requires_verified_whapi_phone_and_usable_credentials(demo, monkeypatch):
    client, db, _, _ = demo
    private = "private-fake-whapi-channel-token-123456"
    disconnected = {"available": False, "phone_number": None}
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected

    headers, owner_id = _owner(client)
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    get_settings.cache_clear()

    def healthy_channel(request):
        assert request.url.host == "gate.whapi.cloud"
        assert request.headers["Authorization"] == f"Bearer {private}"
        return httpx.Response(200, json={
            "channel_id": "PUBLIC-CHANNEL-123", "status": {"text": "AUTH"},
            "user": {"id": "923001234567@s.whatsapp.net"},
        })

    monkeypatch.setattr(whapi_integration_service, "_health_client", lambda: httpx.Client(
        transport=httpx.MockTransport(healthy_channel), follow_redirects=False, trust_env=False,
    ))
    connected = client.post("/api/integrations/whapi/connect", headers=headers,
                            json={"access_token": private})
    assert connected.status_code == 200, connected.text
    public = client.get("/api/storefront")
    assert public.status_code == 200, public.text
    assert public.json()["whatsapp_chat"] == {"available": True, "phone_number": "923001234567"}
    assert public.json()["whatsapp_confirmation_available"] is False
    assert private not in public.text and connected.json()["webhook_secret"] not in public.text
    assert "ciphertext" not in public.text and "whapi_channel_id" not in public.text

    record = {"owner_id": owner_id, "channel": "whapi"}
    db.integration_connections.update_one(record, {"$set": {"status": "needs_attention"}})
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected

    db.integration_connections.update_one(record, {
        "$set": {"status": "whapi_connected", "phone_number_id": "+923001234567"},
    })
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected

    db.integration_connections.update_one(record, {"$set": {"phone_number_id": "923001234567"}})
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    get_settings.cache_clear()
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected

    assert client.delete("/api/integrations/whapi", headers=headers).status_code == 200
    assert client.get("/api/storefront").json()["whatsapp_chat"] == disconnected


def test_public_link_supports_verified_meta_business_number(demo, monkeypatch):
    client, db, _, _ = demo
    _, owner_id = _owner(client)
    key = Fernet.generate_key()
    monkeypatch.setenv('INTEGRATION_ENCRYPTION_KEY', key.decode())
    get_settings.cache_clear()
    private = 'private-fake-meta-token-never-public'
    record = {'owner_id': owner_id, 'channel': 'whatsapp'}
    db.integration_connections.insert_one({**record, 'status': 'meta_read_verified',
        'display_phone_number': '+92 (300) 123-4567', 'phone_number_id': '1429410410263181',
        'token_ciphertext': Fernet(key).encrypt(private.encode()).decode()})
    public = client.get('/api/storefront')
    assert public.json()['whatsapp_chat'] == {'available': True, 'phone_number': '923001234567'}
    assert private not in public.text and '1429410410263181' not in public.text
    for values in ({'status':'needs_attention'},
                   {'status':'meta_read_verified', 'display_phone_number':'javascript:alert(1)'},
                   {'display_phone_number':'123'}):
        db.integration_connections.update_one(record, {'$set':values})
        assert client.get('/api/storefront').json()['whatsapp_chat']['available'] is False
