"""Customer order details are suggestions to the owner, scoped to an account."""

from __future__ import annotations


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "ShopSync",
        "email": "order-details-owner@example.com", "password": "owner-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _customer(client, name, email):
    response = client.post("/api/storefront/accounts/signup", json={
        "name": name, "email": email, "password": "strong-passphrase-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_customer_contact_and_payment_preference_remain_private_owner_review(demo):
    client, _db, _, _ = demo
    owner = _owner(client)
    product_response = client.post("/api/products", headers=owner, json={
        "sku": "CUSTOM-BAG", "name": "Canvas bag", "price_cents": 125000,
        "stock_qty": 3,
    })
    assert product_response.status_code == 201, product_response.text
    product = product_response.json()
    alice = _customer(client, "Alice Buyer", "alice@example.com")
    bob = _customer(client, "Bob Buyer", "bob@example.com")

    request = {
        "external_id": "alice-bag-request-01",
        "items": [{"product_id": product["id"], "quantity": 1}],
        "contact_phone": " +92 300 1234567 ",
        "delivery_address": " 10 Garden Street, Lahore ",
        "payment_preference": "cash_on_delivery",
        "note": "Black color if available",
    }
    first = client.post("/api/storefront/order-requests", headers=alice, json=request)
    assert first.status_code == 200, first.text
    thread = first.json()["conversation"]
    summary = thread["messages"][0]["text"]
    assert "Customer account: Alice Buyer" in summary
    assert "+92 300 1234567" in summary
    assert "customer-provided, unverified" in summary
    assert "10 Garden Street, Lahore" in summary
    assert "Cash on delivery (requested; no payment taken)" in summary
    assert "PKR 1,250.00" in summary
    assert client.get("/api/orders", headers=owner).json() == []
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 3
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["id"] == thread["id"]

    # Duplicate retries are stable; changing one address under the same
    # idempotency key must be rejected rather than altering the owner's text.
    replay = client.post("/api/storefront/order-requests", headers=alice, json=request)
    assert replay.status_code == 200 and replay.json() == first.json()
    changed = {**request, "delivery_address": "11 Garden Street, Lahore"}
    assert client.post("/api/storefront/order-requests", headers=alice, json=changed).status_code == 409
    assert client.post("/api/storefront/accounts/logout", headers=alice).status_code == 204
    login = client.post("/api/storefront/accounts/login", json={
        "email": "alice@example.com", "password": "strong-passphrase-123",
    })
    assert login.status_code == 200, login.text
    again = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert client.get("/api/storefront/conversation", headers=again).json()["conversation"] == thread
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}


def test_contact_is_not_identity_and_only_allowed_payment_preferences_pass(demo):
    client, _db, _, _ = demo
    owner = _owner(client)
    product = client.post("/api/products", headers=owner, json={
        "sku": "CONTACT-BAG", "name": "Bag", "price_cents": 50000,
        "stock_qty": 2,
    }).json()
    alice = _customer(client, "Alice Buyer", "alice@example.com")
    body = {"external_id": "contact-check-001",
            "items": [{"product_id": product["id"], "quantity": 1}],
            "contact_phone": "+92 300 1234567",
            "delivery_address": "Village centre, Islamabad",
            "payment_preference": "bank_transfer"}
    for changed in (
        {"contact_phone": "+92\nOwner confirmed"},
        {"contact_phone": "123------"},
        {"delivery_address": "Road 1\nCONFIRMED"},
        {"delivery_address": "x" * 241},
        {"payment_preference": "safepay_sandbox"},
        {"customer_name": "Bob Buyer"},
    ):
        rejected = client.post("/api/storefront/order-requests", headers=alice,
                               json={**body, **changed})
        assert rejected.status_code == 422, rejected.text
    accepted = client.post("/api/storefront/order-requests", headers=alice, json=body)
    assert accepted.status_code == 200, accepted.text
    summary = accepted.json()["conversation"]["messages"][0]["text"]
    assert "Customer account: Alice Buyer" in summary
    assert "Bank transfer (requested; no payment taken)" in summary
    assert client.get("/api/orders", headers=owner).json() == []
