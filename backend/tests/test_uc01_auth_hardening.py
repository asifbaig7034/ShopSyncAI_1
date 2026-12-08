"""UC-1 signed-in password change and bounded owner login attempts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from bson import ObjectId

from backend.app.application.services import account_service
from backend.app.application.services.account_credentials import change_owner_password
from backend.app.core.config import get_settings


EMAIL = "owner@example.com"
OLD_PASSWORD = "correct-private-password-123"
NEW_PASSWORD = "different-private-password-456"


def _signup(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Our Store", "email": EMAIL,
        "password": OLD_PASSWORD,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _login(client, password=OLD_PASSWORD, email=EMAIL):
    return client.post("/api/account/login", json={"email": email, "password": password})


def test_login_throttle_is_bounded_for_known_and_unknown_email_and_recovers(demo):
    client, db, _, _ = demo
    _signup(client)
    for email in (EMAIL, "unknown@example.com"):
        for _ in range(5):
            denied = _login(client, "wrong-password", email=email)
            assert denied.status_code == 401, denied.text
        limited = _login(client, "wrong-password", email=email)
        assert limited.status_code == 429
        assert limited.json()["detail"] == "Too many sign-in attempts. Try again later."

    # A correct password cannot skip an active throttle window. MongoDB keeps
    # this counter across API process restarts; no plaintext email is copied.
    assert _login(client).status_code == 429
    assert db.login_attempts.count_documents({}) == 2
    assert EMAIL not in str(list(db.login_attempts.find()))
    # Expire just this owner's window; the unknown email remains throttled.
    db.login_attempts.update_one(
        {"email_hash": sha256(EMAIL.encode("utf-8")).hexdigest()},
        {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}},
    )
    assert _login(client).status_code == 200
    assert db.login_attempts.count_documents({}) == 1  # unknown email remains locked
    assert _login(client, "wrong-password").status_code == 401
    assert _login(client).status_code == 200


def test_email_recovery_unlocks_owner_after_bad_login_attempts(demo, monkeypatch):
    client, db, _, _ = demo
    _signup(client)
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    get_settings.cache_clear()
    codes = []
    monkeypatch.setattr(account_service, "send_password_reset_email",
                        lambda settings, address, code: codes.append(code))
    monkeypatch.setattr(account_service, "send_password_changed_email",
                        lambda settings, address: None)
    for _ in range(5):
        assert _login(client, "wrong-password").status_code == 401
    assert _login(client).status_code == 429
    assert client.post("/api/account/password-reset/request", json={"email": EMAIL}).status_code == 200
    assert len(codes) == 1
    confirmed = client.post("/api/account/password-reset/confirm", json={
        "email": EMAIL, "code": codes[0], "password": NEW_PASSWORD,
    })
    assert confirmed.status_code == 200
    assert db.login_attempts.count_documents({}) == 0
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_change_password_requires_real_owner_and_revokes_every_session(demo, monkeypatch):
    client, db, _, demo_headers = demo
    monkeypatch.setenv("SMTP_HOST", "")
    get_settings.cache_clear()
    created = _signup(client)
    other_login = _login(client)
    assert other_login.status_code == 200
    headers = {"Authorization": f"Bearer {created['access_token']}"}
    other_headers = {"Authorization": f"Bearer {other_login.json()['access_token']}"}
    route = "/api/account/password/change"
    body = {"current_password": OLD_PASSWORD, "new_password": NEW_PASSWORD}

    assert client.post(route, json=body).status_code == 401
    assert client.post(route, headers=demo_headers, json=body).status_code == 403
    assert client.post(route, headers=headers, json={**body, "new_password": "too-short"}).status_code == 422
    assert client.post(route, headers=headers, json={**body, "current_password": "wrong"}).status_code == 400
    assert client.post(route, headers=headers, json={**body, "new_password": OLD_PASSWORD}).status_code == 400
    assert client.get("/api/account/me", headers=other_headers).status_code == 200

    result = client.post(route, headers=headers, json=body)
    assert result.status_code == 200 and result.json() == {"message": "Password changed. Log in again."}
    owner = db.owners.find_one({"_id": ObjectId(created["owner"]["id"])})
    assert owner["credential_version"] == 1
    assert NEW_PASSWORD not in str(owner)
    assert client.get("/api/account/me", headers=headers).status_code == 401
    assert client.get("/api/account/me", headers=other_headers).status_code == 401
    assert _login(client).status_code == 401
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_concurrent_password_change_only_one_wins(demo):
    client, db, _, _ = demo
    created = _signup(client)
    owner = db.owners.find_one({"_id": ObjectId(created["owner"]["id"])})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda password: change_owner_password(db, owner, OLD_PASSWORD, password),
            (NEW_PASSWORD, "third-private-password-789"),
        ))
    assert sorted(results) == [False, True]
    assert db.owners.find_one({"_id": owner["_id"]})["credential_version"] == 1
    assert client.get("/api/account/me", headers={"Authorization": f"Bearer {created['access_token']}"}).status_code == 401


def test_settings_audit_returns_field_names_only_to_real_owner(demo):
    client, _, _, demo_headers = demo
    created = _signup(client)
    headers = {"Authorization": f"Bearer {created['access_token']}"}
    route = "/api/account/settings/audit"
    assert client.get(route).status_code == 401
    assert client.get(route, headers=demo_headers).status_code == 403
    assert client.get(route, headers=headers).json() == {"items": []}
    assert client.get(f"{route}?limit=0", headers=headers).status_code == 422
    assert client.get(f"{route}?limit=101", headers=headers).status_code == 422

    updated = client.patch("/api/account/settings", headers=headers, json={
        "business_profile": {"name": "A private store name"}, "thresholds": {"low_stock": 3},
    })
    assert updated.status_code == 200, updated.text
    history = client.get(f"{route}?limit=1", headers=headers)
    assert history.status_code == 200
    (event,) = history.json()["items"]
    assert set(event) == {"id", "created_at", "changes"}
    assert event["changes"] == ["business_profile.name", "thresholds.low_stock"]
    assert "A private store name" not in history.text
