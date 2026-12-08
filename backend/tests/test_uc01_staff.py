"""Staff invitations and permissions never grant an owner session."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bson import ObjectId

from backend.app.application.services import staff_service
from backend.app.core.config import get_settings


OWNER_PASSWORD = "a-strong-owner-password-123"
STAFF_PASSWORD = "a-strong-staff-password-123"


def owner_signup(client, email="brand-owner@example.com") -> dict:
    result = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "My Brand", "email": email,
        "password": OWNER_PASSWORD,
    })
    assert result.status_code == 201, result.text
    return {"Authorization": f"Bearer {result.json()['access_token']}"}


def invite(client, headers, email="staff@example.com", permissions=None) -> dict:
    result = client.post("/api/staff/invitations", headers=headers, json={
        "email": email, "permissions": permissions or ["inventory"],
    })
    assert result.status_code == 201, result.text
    return result.json()


def staff_signup(client, invitation, email="staff@example.com", password=STAFF_PASSWORD) -> dict:
    result = client.post("/api/staff/signup", json={
        "invite_code": invitation["invite_code"], "name": "Inventory Helper",
        "email": email, "password": password,
    })
    assert result.status_code == 201, result.text
    return {"Authorization": f"Bearer {result.json()['access_token']}"}


def test_invitation_is_one_use_bound_to_email_and_owner_only(demo):
    client, db, _, demo_headers = demo
    assert client.post("/api/staff/invitations", json={
        "email": "staff@example.com", "permissions": ["inventory"],
    }).status_code == 401
    assert client.post("/api/staff/invitations", headers=demo_headers, json={
        "email": "staff@example.com", "permissions": ["inventory"],
    }).status_code == 403
    owner_headers = owner_signup(client)
    for permissions in ([], ["admin"], ["inventory", "inventory"]):
        bad = client.post("/api/staff/invitations", headers=owner_headers, json={
            "email": "staff@example.com", "permissions": permissions,
        })
        assert bad.status_code == 422
    invitation = invite(client, owner_headers)
    assert len(invitation["invite_code"]) >= 32
    assert "staff@example.com" in invitation["email"]
    assert invitation["invite_code"] not in str(db.staff_invites.find_one())
    assert client.get("/api/staff", headers=owner_headers).json() == {"items": []}
    wrong = client.post("/api/staff/signup", json={
        "invite_code": invitation["invite_code"], "name": "Wrong Email",
        "email": "other@example.com", "password": STAFF_PASSWORD,
    })
    assert wrong.status_code == 400
    staff_headers = staff_signup(client, invitation)
    assert client.post("/api/staff/signup", json={
        "invite_code": invitation["invite_code"], "name": "Replay",
        "email": "staff@example.com", "password": STAFF_PASSWORD,
    }).status_code == 400
    assert client.post("/api/staff/invitations", headers=owner_headers, json={
        "email": "staff@example.com", "permissions": ["orders"],
    }).status_code == 409
    profile = client.get("/api/staff/me", headers=staff_headers)
    assert profile.status_code == 200
    assert profile.json()["staff"]["permissions"] == ["inventory"]
    assert "password_hash" not in profile.text
    assert "invite_code" not in client.get("/api/staff", headers=owner_headers).text


def test_expired_invite_and_cross_role_access_are_rejected(demo):
    client, db, _, _ = demo
    owner_headers = owner_signup(client)
    expired = invite(client, owner_headers, "expired@example.com")
    db.staff_invites.update_one({}, {"$set": {"expires_at": datetime.now(timezone.utc)-timedelta(seconds=5)}})
    assert client.post("/api/staff/signup", json={
        "invite_code": expired["invite_code"], "email": "expired@example.com",
        "name": "Too Late", "password": STAFF_PASSWORD,
    }).status_code == 400
    staff_headers = staff_signup(client, invite(client, owner_headers))
    protected = [("get", "/api/account/settings"), ("get", "/api/staff"),
                 ("get", "/api/orders"), ("get", "/api/products"),
                 ("get", "/api/account/me"), ("get", "/api/owner/approvals")]
    for method, route in protected:
        assert getattr(client, method)(route, headers=staff_headers).status_code in (401, 403, 404), route
    assert client.get("/api/staff/me", headers=owner_headers).status_code == 401
    assert client.post("/api/staff/login", json={
        "email": "staff@example.com", "password": STAFF_PASSWORD,
    }).status_code == 200
    assert client.post("/api/staff/logout", headers=staff_headers).status_code == 204
    assert client.get("/api/staff/me", headers=staff_headers).status_code == 401


def test_limited_staff_can_only_restock_or_ship_their_granted_area(demo):
    client, db, _, _ = demo
    owner_headers = owner_signup(client)
    created = client.post("/api/products", headers=owner_headers, json={
        "sku": "SKU1", "name": "Tee", "price_cents": 1200, "stock_qty": 5,
    })
    assert created.status_code == 201, created.text
    product_id = created.json()["id"]
    draft = client.post("/api/orders/drafts", headers=owner_headers, json={
        "phone": "923001234567", "name": "Test Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Private customer address", "payment_method": "COD",
        "source_key": "staff-test-order-1",
    })
    assert draft.status_code == 201, draft.text
    order_id = draft.json()["id"]
    assert client.post(f"/api/orders/{order_id}/confirm", headers=owner_headers).status_code == 200
    inventory = staff_signup(client, invite(client, owner_headers, permissions=["inventory"]))
    orders = staff_signup(client, invite(client, owner_headers,
                                        email="orders@example.com", permissions=["orders"]),
                          email="orders@example.com")
    assert client.get("/api/staff/products", headers=orders).status_code == 403
    assert client.get("/api/staff/orders", headers=inventory).status_code == 403
    stock = client.get("/api/staff/products", headers=inventory)
    assert stock.status_code == 200
    assert stock.json()["items"][0]["id"] == product_id
    assert "price_cents" not in stock.text
    assert client.post(f"/api/staff/orders/{order_id}/ship", headers=inventory).status_code == 403
    assert client.post(f"/api/staff/products/{product_id}/restock", headers=orders,
                       json={"quantity": 1}).status_code == 403
    updated = client.post(f"/api/staff/products/{product_id}/restock", headers=inventory,
                          json={"quantity": 2})
    assert updated.status_code == 200, updated.text
    assert "price_cents" not in updated.text
    assert updated.json()["stock_qty"] == 6
    minimal_orders = client.get("/api/staff/orders", headers=orders)
    assert minimal_orders.status_code == 200
    assert minimal_orders.json()["items"][0]["id"] == order_id
    assert "Private customer address" not in minimal_orders.text
    assert "923001234567" not in minimal_orders.text
    shipped = client.post(f"/api/staff/orders/{order_id}/ship", headers=orders)
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["status"] == "SHIPPED"
    assert "customer_phone" not in shipped.text
    audit = client.get("/api/audit", headers=owner_headers).json()
    actions = [entry for entry in audit if entry["event"] in ("manual_restock", "order_shipped")]
    assert actions and all(entry["actor"].startswith("staff:") for entry in actions)


def test_owner_deactivation_revokes_staff_token_and_login(demo):
    client, _, _, _ = demo
    owner_headers = owner_signup(client)
    staff_headers = staff_signup(client, invite(client, owner_headers))
    row = client.get("/api/staff", headers=owner_headers).json()["items"][0]
    assert row["active"] is True and row["status"] == "active"
    assert client.post(f"/api/staff/{row['id']}/deactivate", headers=staff_headers).status_code == 401
    disabled = client.post(f"/api/staff/{row['id']}/deactivate", headers=owner_headers)
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "inactive"
    assert client.get("/api/staff/me", headers=staff_headers).status_code == 401
    assert client.post("/api/staff/login", json={
        "email": "staff@example.com", "password": STAFF_PASSWORD,
    }).status_code == 401
    assert client.get("/api/account/settings", headers=owner_headers).status_code == 200


def test_staff_reset_is_email_only_generic_one_use_and_revokes_sessions(demo, monkeypatch):
    client, _, _, _ = demo
    owner_headers = owner_signup(client)
    staff_headers = staff_signup(client, invite(client, owner_headers))
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    get_settings.cache_clear()
    outgoing = []
    monkeypatch.setattr(staff_service, "send_staff_reset_email",
                        lambda settings, address, code: outgoing.append((address, code)))
    known = client.post("/api/staff/password-reset/request", json={"email": "staff@example.com"})
    unknown = client.post("/api/staff/password-reset/request", json={"email": "nobody@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert len(outgoing) == 1 and outgoing[0][0] == "staff@example.com"
    code = outgoing[0][1]
    assert code not in known.text and code not in unknown.text
    invalid = client.post("/api/staff/password-reset/confirm", json={
        "email": "staff@example.com", "code": "X" * 43, "password": "replaced-password-1234",
    })
    assert invalid.status_code == 400
    for _ in range(staff_service.LOGIN_LIMIT):
        assert client.post("/api/staff/login", json={
            "email": "staff@example.com", "password": "wrong-password",
        }).status_code == 401
    assert client.post("/api/staff/login", json={
        "email": "staff@example.com", "password": STAFF_PASSWORD,
    }).status_code == 429
    success = client.post("/api/staff/password-reset/confirm", json={
        "email": "staff@example.com", "code": code, "password": "replaced-password-1234",
    })
    assert success.status_code == 200
    assert client.get("/api/staff/me", headers=staff_headers).status_code == 401
    assert client.post("/api/staff/password-reset/confirm", json={
        "email": "staff@example.com", "code": code, "password": "another-password-1234",
    }).status_code == 400
    assert client.post("/api/staff/login", json={
        "email": "staff@example.com", "password": "replaced-password-1234",
    }).status_code == 200


def test_staff_login_rate_limit_rejects_wrong_passwords(demo):
    client, _, _, _ = demo
    owner_headers = owner_signup(client)
    staff_signup(client, invite(client, owner_headers))
    for _ in range(staff_service.LOGIN_LIMIT):
        assert client.post("/api/staff/login", json={
            "email": "staff@example.com", "password": "wrong-password",
        }).status_code == 401
    assert client.post("/api/staff/login", json={
        "email": "staff@example.com", "password": STAFF_PASSWORD,
    }).status_code == 429
