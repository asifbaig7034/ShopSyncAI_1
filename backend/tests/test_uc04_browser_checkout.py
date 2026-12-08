"""A browser customer reviews the actual UC-4 quote before booking stock."""

from __future__ import annotations

from uuid import uuid4

import pytest

from backend.app.application.services.order_engine import db as ledger


PHONE = "+923001234567"


def _shop(demo):
    client, db, _, _ = demo
    result = client.post("/api/account/signup", json={
        "name": "Local Owner", "business_name": "Example Brand",
        "email": "browser-checkout@example.com", "password": "local-owner-password-123",
    })
    assert result.status_code == 201, result.text
    owner_headers = {"Authorization": "Bearer " + result.json()["access_token"]}
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "BAG-BROWSER", "name": "Browser Canvas Bag",
        "price_cents": 100_000, "stock_qty": 5,
    })
    assert product.status_code == 201, product.text
    visitor = client.post("/api/storefront/sessions")
    assert visitor.status_code == 201, visitor.text
    visitor_headers = {"Authorization": "Bearer " + visitor.json()["access_token"]}
    return client, db, owner_headers, product.json()["id"], visitor_headers


def _body(product_id, **override):
    return {
        "items": [{"product_id": product_id, "quantity": 1}],
        "contact_phone": PHONE, "delivery_address": "Test Street, Lahore",
        "payment_preference": "cash_on_delivery", "external_id": uuid4().hex,
        **override,
    }


def test_browser_checkout_is_session_scoped_explicit_and_idempotent(demo):
    client, db, owner, product_id, visitor = _shop(demo)
    stranger = client.post("/api/storefront/sessions").json()
    other = {"Authorization": "Bearer " + stranger["access_token"]}
    assert client.get("/api/storefront").json()["whatsapp_confirmation_available"] is False
    body = _body(product_id)
    created = client.post("/api/storefront/checkout/drafts", headers=visitor, json=body)
    assert created.status_code == 201, created.text
    order = created.json()["order"]
    order_id = order["id"]
    assert order["status"] == "DRAFT"
    assert order["confirmation_channel"] == "browser" and order["can_confirm_browser"] is True
    assert order["items"][0]["unit_price_cents"] == 100_000
    assert order["total_cents"] == 100_000
    assert order["payment_method"] == "COD" and order["delivery_address"] == "Test Street, Lahore"
    assert order["whatsapp_confirmation_status"] is None
    assert "No WhatsApp message or payment was sent" in created.json()["conversation"]["messages"][0]["text"]
    assert client.post("/api/storefront/checkout/drafts", headers=visitor,
                       json=body).json()["order"]["id"] == order_id
    assert client.post("/api/storefront/checkout/drafts", headers=visitor,
                       json={**body, "delivery_address": "Other Street"}).status_code == 409
    assert client.get("/api/storefront/orders", headers=other).json() == {"orders": []}
    assert client.get(f"/api/storefront/orders/{order_id}", headers=other).status_code == 404
    assert client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=other).status_code == 404
    assert client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=owner).status_code == 401
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 5
    with ledger.connect() as connection:
        assert connection.execute("SELECT count(*) FROM financial_entries").fetchone()[0] == 0
    assert db.whatsapp_outbox.count_documents({}) == 0
    confirmed = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["order"]["status"] == "CONFIRMED"
    assert confirmed.json()["order"]["can_confirm_browser"] is False
    assert client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor).status_code == 200
    assert client.get("/api/storefront/orders", headers=visitor).json()["orders"][0]["id"] == order_id
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 4
    assert db.whatsapp_outbox.count_documents({}) == 0
    with ledger.connect() as connection:
        assert connection.execute("SELECT count(*) FROM financial_entries WHERE order_id=? AND kind='SALE'",
                                  (order_id,)).fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM stock_movements WHERE order_id=? AND kind='CONFIRM'",
                                  (order_id,)).fetchone()[0] == 1


@pytest.mark.parametrize(("threshold", "status"), [(61, "CONFIRMED"), (60, "CONFIRMED"), (59, "RISK_HOLD")])
def test_browser_checkout_risk_is_strictly_above_threshold(demo, monkeypatch, threshold, status):
    client, db, owner, product_id, visitor = _shop(demo)
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    changed = client.patch("/api/account/settings", headers=owner, json={
        "thresholds": {"high_risk_score": threshold},
        "approval_rules": {"review_all_orders": False},
    })
    assert changed.status_code == 200, changed.text
    created = client.post("/api/storefront/checkout/drafts", headers=visitor, json=_body(product_id))
    assert created.status_code == 201, created.text
    order_id = created.json()["order"]["id"]
    result = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert result.status_code == 200, result.text
    assert result.json()["order"]["status"] == status
    owner_order = client.get(f"/api/orders/{order_id}", headers=owner).json()
    assert owner_order["risk_score"] == 60
    assert (owner_order["approval"] is not None) == (status == "RISK_HOLD")
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == (
        5 if status == "RISK_HOLD" else 4)
    assert db.whatsapp_outbox.count_documents({}) == 0
    with ledger.connect() as connection:
        assert connection.execute("SELECT count(*) FROM financial_entries WHERE order_id=? AND kind='SALE'",
                                  (order_id,)).fetchone()[0] == (0 if status == "RISK_HOLD" else 1)
    if status == "RISK_HOLD":
        assert result.json()["conversation"]["mode"] == "human"
        approval = client.post(f"/api/orders/{order_id}/risk-decision", headers=owner,
                               json={"approve": True, "reason": "Risk verified"})
        assert approval.status_code == 200, approval.text
        assert client.get(f"/api/storefront/orders/{order_id}", headers=visitor).json()["order"]["status"] == "CONFIRMED"
        assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 4
        assert db.whatsapp_outbox.count_documents({}) == 0


def test_browser_checkout_rechecks_price_and_does_not_book_stale_draft(demo):
    client, db, owner, product_id, visitor = _shop(demo)
    draft = client.post("/api/storefront/checkout/drafts", headers=visitor, json=_body(product_id))
    assert draft.status_code == 201, draft.text
    order_id = draft.json()["order"]["id"]
    from backend.app.application.services import order_service

    owner_doc = db.owners.find_one({"singleton_key": "primary_owner", "role": "owner", "demo": False})
    order_service.service_for_owner(owner_doc).update_product_price(product_id, 120_000, 100_000)
    rejected = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert rejected.status_code == 409
    assert "price changed" in rejected.text.lower()
    assert client.get(f"/api/storefront/orders/{order_id}", headers=visitor).json()["order"]["status"] == "DRAFT"
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 5
