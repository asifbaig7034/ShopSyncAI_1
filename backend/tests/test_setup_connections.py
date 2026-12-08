"""Owner-scoped sandbox setup and encrypted real social read-access checks."""
import json
from cryptography.fernet import Fernet
from backend.app.core.config import get_settings
from backend.app.api.routes import setup_connections


def owner(demo):
    client, database, _, demo_headers = demo
    result = client.post('/api/account/signup', json={
        'name': 'Setup Owner', 'business_name': 'Test brand', 'email': 'setup@example.com', 'password': 'setup-private-password-123',
    })
    assert result.status_code == 201
    return client, database, {'Authorization': 'Bearer ' + result.json()['access_token']}, demo_headers


def test_connection_controls_require_owner_and_persist_disconnect(demo):
    client, database, headers, demo_headers = owner(demo)
    assert client.get('/api/setup/connections').status_code == 401
    assert client.get('/api/setup/connections', headers=demo_headers).status_code == 403
    for provider in ('facebook', 'instagram', 'courier', 'payment'):
        response = client.post('/api/setup/connections/' + provider, headers=headers, json={'mode': 'sandbox'})
        assert response.status_code == 200 and response.json()['status'] == 'connected_sandbox'
    assert len(client.get('/api/setup/connections', headers=headers).json()['items']) == 4
    client.delete('/api/setup/connections/courier', headers=headers)
    saved = database.owners.find_one({'email': 'setup@example.com'})
    assert 'courier' not in saved['service_connections']
    assert saved['settings_audit'][-1]['changes'] == ['integrations.courier.disconnected']


def test_social_read_verification_encrypts_token_without_exposing_it(demo, monkeypatch):
    client, database, headers, _ = owner(demo)
    key = Fernet.generate_key()
    monkeypatch.setenv('INTEGRATION_ENCRYPTION_KEY', key.decode())
    get_settings.cache_clear()
    secret = 'synthetic-provider-token-for-verification'
    class Provider:
        def __init__(self, **options):
            assert options['follow_redirects'] is False and options['trust_env'] is False
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def get(self, url, **options):
            assert url.startswith('https://graph.facebook.com/')
            assert options['headers']['Authorization'] == 'Bearer ' + secret
            assert secret not in json.dumps(options['params'])
            class Response:
                status_code = 200
                def json(self): return {'id': '123456789', 'name': 'Test Page', 'instagram_business_account': {'id': '987654321', 'username': 'test-shop'}}
            return Response()
    monkeypatch.setattr(setup_connections.httpx, 'Client', Provider)
    response = client.post('/api/setup/connections/instagram', headers=headers, json={
        'mode': 'live', 'page_id': '123456789', 'access_token': secret,
    })
    assert response.status_code == 200 and response.json()['status'] == 'read_access_verified'
    saved = database.owners.find_one({'email': 'setup@example.com'})
    assert secret not in json.dumps(saved, default=str)
    assert Fernet(key).decrypt(saved['service_connections']['instagram']['token_ciphertext'].encode()).decode() == secret
    assert secret not in response.text
