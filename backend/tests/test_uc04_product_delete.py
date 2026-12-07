"""Only the real owner can remove a product without destroying order history."""

from __future__ import annotations

import base64
from uuid import uuid4

from backend.app.application.services.order_engine import db as ledger
from backend.app.application.services.order_engine import service


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Test shop",
        "email": "product-deletion-owner@example.com", "password": "password-long-enough-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _product(client, owner):
    response = client.post("/api/products", headers=owner, json={
        "sku": "TEST-BAG", "name": "Canvas bag", "price_cents": 150000, "stock_qty": 2,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _draft(client, owner, product_id):
    return client.post("/api/orders/drafts", headers=owner, json={
        "phone": "923001234567", "name": "Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Test address", "payment_method": "COD",
        "source_key": uuid4().hex,
    })


def test_only_owner_can_remove_product_and_media_is_not_served(demo):
    client, _db, _sample, demo_headers = demo
    owner = _owner(client)
    product = _product(client, owner)
    image_path = f"/api/products/{product['id']}/media/image"
    saved = client.post(image_path, headers={**owner, "Content-Type": "image/png"}, content=PNG)
    assert saved.status_code == 200, saved.text
    with ledger.connect() as conn:
        filename = conn.execute("SELECT image_file FROM products WHERE id=?",
                                (product["id"],)).fetchone()["image_file"]
    saved_file = service._media_path(product["id"], "image", filename)
    assert saved_file.exists()

    customer = client.post("/api/storefront/accounts/signup", json={
        "name": "Customer", "email": "product-deletion-customer@example.com",
        "password": "customer-password-long-123",
    })
    assert customer.status_code == 201, customer.text
    customer_auth = {"Authorization": f"Bearer {customer.json()['access_token']}"}
    delete_path = f"/api/products/{product['id']}"
    assert client.delete(delete_path).status_code == 401
    assert client.delete(delete_path, headers=customer_auth).status_code == 401
    assert client.delete(delete_path, headers=demo_headers).status_code == 403
    removed = client.delete(delete_path, headers=owner)
    assert removed.status_code == 200 and removed.json() == {"id": product["id"], "deleted": True}
    assert client.get("/api/products", headers=owner).json() == []
    assert client.get("/api/storefront").json()["products"] == []
    assert client.get(image_path).status_code == 404
    assert not saved_file.exists()
    assert client.delete(delete_path, headers=owner).status_code == 404
    assert client.post(image_path, headers={**owner, "Content-Type": "image/png"},
                       content=PNG).status_code == 404
    assert client.post(f"{delete_path}/restock", headers=owner,
                       json={"quantity": 1}).status_code == 404
    assert _draft(client, owner, product["id"]).status_code == 404
    with ledger.connect() as conn:
        archived = conn.execute("SELECT id,active FROM products WHERE id=?", (product["id"],)).fetchone()
        assert archived["active"] == 0
        assert conn.execute("SELECT 1 FROM product_ids WHERE id=?",
                            (product["id"],)).fetchone() is not None
    assert client.post("/api/products", headers=owner, json={
        "sku": "TEST-BAG", "name": "Same SKU", "price_cents": 100, "stock_qty": 1,
    }).status_code == 409


def test_remove_preserves_existing_orders_and_draft_cannot_be_confirmed(demo, monkeypatch):
    client, _db, _sample, _demo_headers = demo
    owner = _owner(client)
    product = _product(client, owner)
    confirmed_draft = _draft(client, owner, product["id"])
    assert confirmed_draft.status_code == 201, confirmed_draft.text
    order_id = confirmed_draft.json()["id"]
    confirmed = client.post(f"/api/orders/{order_id}/confirm", headers=owner)
    assert confirmed.status_code == 200, confirmed.text
    stale_draft = _draft(client, owner, product["id"])
    assert stale_draft.status_code == 201, stale_draft.text
    stale_id = stale_draft.json()["id"]
    assert client.delete(f"/api/products/{product['id']}", headers=owner).status_code == 200
    old_order = client.get(f"/api/orders/{order_id}", headers=owner).json()
    assert old_order["status"] == "CONFIRMED"
    assert old_order["items"][0]["name"] == product["name"]
    assert old_order["items"][0]["sku"] == product["sku"]
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "1")
    assert client.post(f"/api/orders/{stale_id}/confirm", headers=owner).status_code == 409
    assert client.get(f"/api/orders/{stale_id}", headers=owner).json()["status"] == "DRAFT"
    cancelled = client.post(f"/api/orders/{order_id}/cancel", headers=owner)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"

    replacement = "F" * 32
    issued = iter([product["id"], replacement])
    monkeypatch.setattr(service, "product_uid", lambda: next(issued))
    new_product = client.post("/api/products", headers=owner, json={
        "name": "Replacement bag", "price_cents": 180000, "stock_qty": 1,
    })
    assert new_product.status_code == 201, new_product.text
    assert new_product.json()["id"] == replacement
