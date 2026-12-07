"""UC-2 approval routing against a real signed-in owner's UC-4 order ledger."""

from __future__ import annotations

from uuid import uuid4

from bson import ObjectId


def _owner(client) -> tuple[dict[str, str], str]:
    response = client.post("/api/account/signup", json={
        "name": "Example Owner",
        "business_name": "Example Brand",
        "email": "uc2-real-refund@example.com",
        "password": "private-password-for-tests-123",
    })
    assert response.status_code == 201, response.text
    return ({"Authorization": "Bearer " + response.json()["access_token"]},
            response.json()["owner"]["id"])


def _confirmed_order(client, headers: dict[str, str]) -> tuple[str, str]:
    item = client.post("/api/products", headers=headers, json={
        "sku": "REFUND-UC2", "name": "Example Shirt", "price_cents": 48_000,
        "stock_qty": 5,
    })
    assert item.status_code == 201, item.text
    product_id = item.json()["id"]
    draft = client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Example Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Example Street", "payment_method": "COD",
        "source_key": uuid4().hex,
    })
    assert draft.status_code == 201, draft.text
    order_id = draft.json()["id"]
    confirmed = client.post(f"/api/orders/{order_id}/confirm", headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "CONFIRMED"
    return order_id, product_id


def test_real_owner_refund_queues_one_targeted_approval_without_changing_order_or_stock(demo):
    client, db, _sample, demo_headers = demo
    headers, owner_id = _owner(client)
    order_id, product_id = _confirmed_order(client, headers)
    before_order = client.get(f"/api/orders/{order_id}", headers=headers)
    assert before_order.status_code == 200, before_order.text
    before_stock = next(row["stock_qty"] for row in client.get(
        "/api/products", headers=headers).json() if row["id"] == product_id)
    assert before_stock == 4

    request = {"message": f"Refund order {order_id}"}
    assert client.post("/api/owner/chat", json=request).status_code == 401
    # A synthetic owner cannot queue approval for this real owner's order.
    demo_attempt = client.post("/api/owner/chat", headers=demo_headers, json=request)
    assert demo_attempt.status_code == 200, demo_attempt.text
    assert demo_attempt.json()["approval_request_id"] is None

    first = client.post("/api/owner/chat", headers=headers, json=request)
    assert first.status_code == 200, first.text
    response = first.json()
    assert response["needs_clarification"] is False
    assert response["approval_request_id"] is not None
    assert "refund" in response["reply"].lower()
    approval = db.approval_requests.find_one({"_id": ObjectId(response["approval_request_id"])})
    assert approval is not None
    assert approval["owner_id"] == owner_id
    assert approval["action_type"] == "refund"
    assert approval["status"] == "pending"
    assert approval["target"] == order_id

    repeated = client.post("/api/owner/chat", headers=headers, json={
        **request, "conversation_id": response["conversation_id"],
    })
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["approval_request_id"] == response["approval_request_id"]
    assert db.approval_requests.count_documents({"owner_id": owner_id}) == 1
    assert client.get(f"/api/orders/{order_id}", headers=headers).json() == before_order.json()
    assert next(row["stock_qty"] for row in client.get(
        "/api/products", headers=headers).json() if row["id"] == product_id) == before_stock


def test_real_owner_unknown_order_and_mongo_spoof_never_queue_refund(demo):
    client, db, sample, demo_headers = demo
    headers, owner_id = _owner(client)
    saved_order_id, product_id = _confirmed_order(client, headers)
    spoof_id = "DEADBEEFDEADBEEF"
    assert spoof_id != saved_order_id
    db.orders.insert_one({
        "owner_id": owner_id, "order_number": spoof_id,
        "status": "confirmed", "total": 480.0,
    })

    response = client.post("/api/owner/chat", headers=headers, json={
        "message": f"Refund order {spoof_id}",
    })
    assert response.status_code == 200, response.text
    assert response.json()["needs_clarification"] is True
    assert response.json()["approval_request_id"] is None
    assert db.approval_requests.count_documents({"owner_id": owner_id}) == 0
    assert client.get(f"/api/orders/{saved_order_id}", headers=headers).json()["status"] == "CONFIRMED"
    assert next(row["stock_qty"] for row in client.get(
        "/api/products", headers=headers).json() if row["id"] == product_id) == 4

    ambiguous = client.post("/api/owner/chat", headers=headers, json={
        "message": f"Refund order {saved_order_id} or {spoof_id}",
    })
    assert ambiguous.status_code == 200, ambiguous.text
    assert ambiguous.json()["needs_clarification"] is True
    assert db.approval_requests.count_documents({"owner_id": owner_id}) == 0

    # The existing fictional Mongo order remains valid for the demo owner.
    demo_reply = client.post("/api/owner/chat", headers=demo_headers, json={
        "message": "Refund order DEMO-1001",
    })
    assert demo_reply.status_code == 200, demo_reply.text
    assert demo_reply.json()["approval_request_id"] is not None
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 1
