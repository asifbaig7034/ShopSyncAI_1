"""Customer orders must stay tied to their own signed storefront session."""

from __future__ import annotations

from datetime import datetime, timezone

from cryptography.fernet import Fernet

from backend.app.application.services import order_service, storefront_order_confirmation as confirmation
from backend.app.application.services.order_engine import db as ledger
from backend.app.core.config import get_settings


PHONE = "923001234567"


def _start(demo, monkeypatch):
    client, db, _, _ = demo
    signup = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Sample Shop", "email": "order-actions-owner@example.com",
        "password": "sample-private-password-123",
    })
    assert signup.status_code == 201, signup.text
    owner_headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    owner = db.owners.find_one({"singleton_key": "primary_owner", "demo": False})
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "BAG-STOREFRONT", "name": "Canvas Bag", "price_cents": 50_000, "stock_qty": 12,
    })
    assert product.status_code == 201, product.text
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_ORDER_TEMPLATE_NAME", "shopsync_order_confirmation")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": "33445566", "phone_number_id": "44556677",
        "token_ciphertext": Fernet(key).encrypt(b"fake-meta-token").decode(),
    })
    return client, db, owner, owner_headers, product.json()["id"]


def _visitor(client):
    session = client.post("/api/storefront/sessions")
    assert session.status_code == 201, session.text
    return {"Authorization": "Bearer " + session.json()["access_token"]}


def _request(client, headers, product_id, external_id, *, quantity=1):
    result = client.post("/api/storefront/order-requests", headers=headers, json={
        "items": [{"product_id": product_id, "quantity": quantity}],
        "external_id": external_id, "contact_phone": "+" + PHONE,
        "delivery_address": "Test Street Lahore", "payment_preference": "cash_on_delivery",
        "whatsapp_confirmation_opt_in": True,
    })
    assert result.status_code == 200, result.text
    return result


def test_customer_order_list_and_actions_are_bound_to_the_original_prompt(demo, monkeypatch):
    client, db, owner, owner_headers, product_id = _start(demo, monkeypatch)
    first, stranger = _visitor(client), _visitor(client)
    assert client.get("/api/storefront/orders").status_code == 401
    assert client.get("/api/storefront/orders", headers=owner_headers).status_code == 401
    _request(client, first, product_id, "customer-order-request-a")
    own = client.get("/api/storefront/orders", headers=first)
    assert own.status_code == 200, own.text
    assert len(own.json()["orders"]) == 1
    order_id = own.json()["orders"][0]["id"]
    assert own.json()["orders"][0]["can_discard_draft"] is True
    assert "customer_phone" not in own.text and "risk_reasons" not in own.text
    assert client.get("/api/storefront/orders", headers=stranger).json() == {"orders": []}
    # Both visitors entered the same phone. It is never authorization.
    assert client.get(f"/api/storefront/orders/{order_id}", headers=stranger).status_code == 404
    assert client.post(f"/api/storefront/orders/{order_id}/cancel", headers=stranger).status_code == 404
    assert client.post(f"/api/storefront/orders/{order_id}/returns", headers=stranger,
                       json={"kind": "REFUND", "reason": "Another person's order"}).status_code == 404
    manual = order_service.service_for_owner(owner).create_draft(
        PHONE, "Other customer", [{"product_id": product_id, "quantity": 1}],
        "Test Street Lahore", "COD", "owner-manual-same-phone-0001",
    )
    assert client.get(f"/api/storefront/orders/{manual['id']}", headers=first).status_code == 404
    assert client.post(f"/api/storefront/orders/{manual['id']}/cancel", headers=first).status_code == 404

    cancelled = client.post(f"/api/storefront/orders/{order_id}/cancel", headers=first)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["order"]["status"] == "CANCELLED"
    assert client.post(f"/api/storefront/orders/{order_id}/cancel", headers=first).status_code == 200
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_cancelled"
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "CANCELLED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 12
    with ledger.connect() as conn:
        assert conn.execute("SELECT count(*) FROM financial_entries WHERE order_id=?",
                            (order_id,)).fetchone()[0] == 0


def test_storefront_return_request_waits_for_owner_and_cancellation_restores_once(demo, monkeypatch):
    client, db, owner, owner_headers, product_id = _start(demo, monkeypatch)
    visitor, other = _visitor(client), _visitor(client)
    _request(client, visitor, product_id, "customer-order-request-b")
    order_id = client.get("/api/storefront/orders", headers=visitor).json()["orders"][0]["id"]
    confirmed = order_service.confirm_storefront_draft(owner, order_id, PHONE)
    assert confirmed["status"] == "CONFIRMED"
    assert client.get(f"/api/storefront/orders/{order_id}", headers=visitor).json()["order"]["can_request_return"]
    reason = {"kind": "RETURN", "reason": "Item has a torn handle"}
    assert client.post(f"/api/storefront/orders/{order_id}/returns", headers=other,
                       json=reason).status_code == 404
    asked = client.post(f"/api/storefront/orders/{order_id}/returns", headers=visitor, json=reason)
    assert asked.status_code == 200, asked.text
    assert asked.json()["order"]["return_request"]["status"] == "PENDING"
    replay = client.post(f"/api/storefront/orders/{order_id}/returns", headers=visitor, json=reason)
    assert replay.status_code == 200 and replay.json()["order"]["return_request"] == asked.json()["order"]["return_request"]
    customer_thread = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]
    assert sum("your return request" in row["text"] for row in customer_thread["messages"]) == 1
    assert customer_thread["mode"] == "human"
    assert order_service.list_products(owner)[0]["stock_qty"] == 11
    cancelled = client.post(f"/api/storefront/orders/{order_id}/cancel", headers=visitor)
    assert cancelled.status_code == 200, cancelled.text
    assert order_service.list_products(owner)[0]["stock_qty"] == 12
    assert client.post(f"/api/storefront/orders/{order_id}/cancel", headers=visitor).status_code == 200
    assert order_service.list_products(owner)[0]["stock_qty"] == 12
    assert client.post(f"/api/storefront/orders/{order_id}/returns", headers=visitor,
                       json=reason).status_code == 409
    with ledger.connect() as conn:
        assert conn.execute("SELECT count(*) FROM financial_entries WHERE order_id=?",
                            (order_id,)).fetchone()[0] == 2  # One sale and one reversal.


def test_draft_replacement_needs_new_consent_and_fresh_order_reference(demo, monkeypatch):
    client, db, owner, _, product_id = _start(demo, monkeypatch)
    visitor = _visitor(client)
    _request(client, visitor, product_id, "first-customer-request")
    old_id = client.get("/api/storefront/orders", headers=visitor).json()["orders"][0]["id"]
    body = {"items": [{"product_id": product_id, "quantity": 2}],
            "delivery_address": "Another Street Lahore", "payment_preference": "bank_transfer",
            "external_id": "changed-customer-request", "whatsapp_confirmation_opt_in": True}
    assert client.patch(f"/api/storefront/orders/{old_id}/draft", headers=visitor,
                        json={**body, "whatsapp_confirmation_opt_in": False}).status_code == 422
    assert order_service.service_for_owner(owner).get_order(old_id)["status"] == "DRAFT"
    assert client.get(f"/api/storefront/orders/{old_id}", headers=visitor).json()["order"]["can_start_new_edit"]
    now = datetime.now(timezone.utc)
    # Model a previously accepted template, then replace the immutable quote.
    db.storefront_order_prompts.update_one({"_id": old_id}, {"$set": {
        "status": "accepted", "provider_message_id": "wamid.old-template", "accepted_at": now,
    }})
    edited = client.patch(f"/api/storefront/orders/{old_id}/draft", headers=visitor, json=body)
    assert edited.status_code == 200, edited.text
    new_id = edited.json()["order"]["id"]
    assert new_id != old_id and edited.json()["replaced_order_id"] == old_id
    assert edited.json()["order"]["status"] == "DRAFT"
    assert edited.json()["order"]["items"][0]["quantity"] == 2
    assert order_service.service_for_owner(owner).get_order(old_id)["status"] == "CANCELLED"
    assert client.get(f"/api/storefront/orders/{old_id}", headers=visitor).json()["order"]["replacement_in_progress"]
    assert db.storefront_order_prompts.find_one({"_id": old_id})["status"] == "owner_cancelled"
    late = confirmation.process_signed_decision(
        db, owner, PHONE, "44556677", "YES " + old_id, "wamid.late-yes",
        context_id="wamid.old-template", received_at=datetime.now(timezone.utc),
    )
    assert late is not None and "cancelled" in late[0]
    assert order_service.service_for_owner(owner).get_order(old_id)["status"] == "CANCELLED"
    assert order_service.service_for_owner(owner).financial_summary()["booked_net_cents"] == 0
    replay = client.patch(f"/api/storefront/orders/{old_id}/draft", headers=visitor, json=body)
    assert replay.status_code == 200 and replay.json()["order"]["id"] == new_id
    assert len(client.get("/api/storefront/orders", headers=visitor).json()["orders"]) == 2
    assert client.patch(f"/api/storefront/orders/{new_id}/draft", headers=visitor,
                        json=body).status_code == 409  # Old external ID cannot replace another draft.
    assert order_service.service_for_owner(owner).get_order(new_id)["status"] == "DRAFT"
    assert client.post(f"/api/storefront/orders/{old_id}/discard", headers=visitor).status_code == 409
    declined = client.post(f"/api/storefront/orders/{new_id}/discard", headers=visitor)
    assert declined.status_code == 200 and declined.json()["order"]["status"] == "CANCELLED"
    assert client.post(f"/api/storefront/orders/{new_id}/discard", headers=visitor).status_code == 200
    assert order_service.list_products(owner)[0]["stock_qty"] == 12


def test_signed_in_customer_recovers_only_own_order_after_login_and_erasure(demo, monkeypatch):
    client, db, _, owner_headers, product_id = _start(demo, monkeypatch)
    signup = client.post("/api/storefront/accounts/signup", json={
        "name": "Returning Buyer", "email": "uc4-buyer@example.com",
        "password": "buyer-secret-password-123",
    })
    assert signup.status_code == 201, signup.text
    account = {"Authorization": "Bearer " + signup.json()["access_token"]}
    other = client.post("/api/storefront/accounts/signup", json={
        "name": "Other Buyer", "email": "uc4-other@example.com",
        "password": "other-secret-password-123",
    })
    assert other.status_code == 201, other.text
    other_headers = {"Authorization": "Bearer " + other.json()["access_token"]}
    _request(client, account, product_id, "registered-buyer-order-1")
    original = client.get("/api/storefront/orders", headers=account).json()["orders"]
    assert len(original) == 1
    order_id = original[0]["id"]
    assert client.get(f"/api/storefront/orders/{order_id}", headers=other_headers).status_code == 404
    assert client.post("/api/storefront/accounts/logout", headers=account).status_code == 204
    assert client.get("/api/storefront/orders", headers=account).status_code == 401
    login = client.post("/api/storefront/accounts/login", json={
        "email": "uc4-buyer@example.com", "password": "buyer-secret-password-123",
    })
    assert login.status_code == 200, login.text
    returned = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert client.get("/api/storefront/orders", headers=returned).json()["orders"][0]["id"] == order_id
    thread_id = client.get("/api/storefront/conversation", headers=returned).json()["conversation"]["id"]
    assert client.post(f"/api/conversations/{thread_id}/erase", headers=owner_headers,
                       json={"confirmation": "ERASE"}).status_code == 200
    assert client.get("/api/storefront/orders", headers=returned).json() == {"orders": []}
    assert client.get(f"/api/storefront/orders/{order_id}", headers=returned).status_code == 404
