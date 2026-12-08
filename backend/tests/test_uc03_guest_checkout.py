"""Guest cart requests remain allowed, but private questions require sign-in."""


def test_guest_order_request_owner_reply_and_account_privacy(demo):
    client, db, _sample, _demo_headers = demo
    owner = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Guest Shop", "email": "guest-owner@example.com",
        "password": "a-private-password-123",
    })
    assert owner.status_code == 201, owner.text
    owner_headers = {"Authorization": "Bearer " + owner.json()["access_token"]}
    item = client.post("/api/products", headers=owner_headers, json={
        "sku": "GUEST-BAG", "name": "Canvas bag", "price_cents": 80000,
        "stock_qty": 3,
    })
    assert item.status_code == 201, item.text

    first = client.post("/api/storefront/sessions")
    second = client.post("/api/storefront/sessions")
    assert first.status_code == second.status_code == 201
    guest = {"Authorization": "Bearer " + first.json()["access_token"]}
    stranger = {"Authorization": "Bearer " + second.json()["access_token"]}
    assert db.storefront_customers.count_documents({}) == 0
    assert client.post("/api/storefront/messages", headers=guest, json={
        "text": "Do you have this bag in blue?", "external_id": "guest-enquiry-blue-01",
    }).status_code == 401
    assert client.post("/api/storefront/assistant/messages", headers=guest, json={
        "kind": "query", "text": "Which bag is available?", "external_id": "guest-assistant-block-01",
    }).status_code == 401

    request = {
        "external_id": "guest-order-request-01",
        "items": [{"product_id": item.json()["id"], "quantity": 1}],
        "contact_phone": "+44 7700 900123",
        "delivery_address": "10 Test Road, London",
        "payment_preference": "cash_on_delivery",
    }
    assert client.post("/api/storefront/order-requests", json=request).status_code == 401
    placed = client.post("/api/storefront/order-requests", headers=guest, json=request)
    assert placed.status_code == 200, placed.text
    summary = placed.json()["conversation"]["messages"][-1]["text"]
    assert "owner review required" in summary
    assert "+44 7700 900123" in summary
    assert "10 Test Road, London" in summary
    thread_id = placed.json()["conversation"]["id"]
    owner_inbox = client.get("/api/conversations", headers=owner_headers)
    assert owner_inbox.status_code == 200
    assert any(row["id"] == thread_id for row in owner_inbox.json()["items"])
    assert client.get("/api/storefront/conversation", headers=stranger).json() == {
        "conversation": None,
    }
    answer = client.post(f"/api/conversations/{thread_id}/messages",
                         headers=owner_headers, json={
                             "external_id": "owner-guest-answer-01",
                             "text": "Your request is under review.",
                         })
    assert answer.status_code == 200, answer.text
    private_thread = client.get("/api/storefront/conversation", headers=guest)
    assert [msg["role"] for msg in private_thread.json()["conversation"]["messages"]] == [
        "customer", "owner",
    ]
    assert client.get("/api/storefront/conversation", headers=stranger).json() == {
        "conversation": None,
    }
    replay = client.post("/api/storefront/order-requests", headers=guest, json=request)
    assert replay.status_code == 200 and replay.json()["conversation"] == private_thread.json()["conversation"]
    changed = {**request, "delivery_address": "11 Test Road, London"}
    assert client.post("/api/storefront/order-requests", headers=guest, json=changed).status_code == 409

    # Another customer providing the same unverified phone never inherits this thread.
    registered = client.post("/api/storefront/accounts/signup", json={
        "name": "Another Buyer", "email": "another-buyer@example.com",
        "password": "another-private-password-123",
    })
    assert registered.status_code == 201, registered.text
    registered_headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
    assert client.get("/api/storefront/conversation", headers=registered_headers).json() == {
        "conversation": None,
    }
    own = client.post("/api/storefront/order-requests", headers=registered_headers, json={
        **request, "external_id": "registered-same-phone-01",
    })
    assert own.status_code == 200, own.text
    assert own.json()["conversation"]["id"] != thread_id
    assert len(own.json()["conversation"]["messages"]) == 1
    assert db.storefront_customers.count_documents({}) == 1
    assert db.whatsapp_outbox.count_documents({}) == 0
    assert client.get("/api/orders", headers=owner_headers).json() == []
    assert client.get("/api/products", headers=owner_headers).json()[0]["stock_qty"] == 3
    owner_thread = client.get(f"/api/conversations/{thread_id}", headers=owner_headers)
    assert owner_thread.status_code == 200
    assert "+44 7700 900123" in str(owner_thread.json())
    assert first.json()["access_token"] not in str(owner_thread.json())
    assert client.post("/api/storefront/sessions/logout", headers=registered_headers).status_code == 401
    assert client.post("/api/storefront/sessions/logout", headers=guest).status_code == 204
    assert client.get("/api/storefront/conversation", headers=guest).status_code == 401
    assert client.get("/api/storefront/conversation", headers=registered_headers).status_code == 200
    assert client.get("/api/storefront/conversation", headers=stranger).status_code == 200
    assert client.get(f"/api/conversations/{thread_id}", headers=owner_headers).status_code == 200
