"""Owner can inspect local WhatsApp prerequisites without revealing credentials."""

from backend.app.core.config import get_settings


def test_whatsapp_readiness_is_owner_only_and_does_not_claim_live_delivery(demo, monkeypatch):
    client, _db, _sample, demo_headers = demo
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "")
    monkeypatch.setenv("MONGODB_URI", "")
    get_settings.cache_clear()

    endpoint = "/api/integrations/whatsapp/readiness"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=demo_headers).status_code == 403
    signup = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Own Brand",
        "email": "readiness-owner@samplebrand.com", "password": "private-password-123456",
    })
    assert signup.status_code == 201, signup.text
    headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    result = client.get(endpoint, headers=headers)
    assert result.status_code == 200
    assert result.json() == {
        "live_mode_enabled": False,
        "persistent_database_configured": False,
        "webhook_secrets_configured": False,
        "verified_connection": False,
        "local_prerequisites_ready": False,
        "external_meta_subscription_verified": False,
    }
    assert "token_ciphertext" not in result.text and "app_secret" not in result.text
