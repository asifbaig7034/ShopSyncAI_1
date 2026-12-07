"""A specialist may propose a business action, but graph chat never executes it."""

from __future__ import annotations

from uuid import uuid4

from bson import ObjectId

from backend.app.application.orchestrator import coordinator


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Action Owner", "business_name": "Action Shop",
        "email": f"actions-{uuid4().hex}@example.com",
        "password": "private-password-for-action-tests-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _product(client, headers):
    result = client.post("/api/products", headers=headers, json={
        "sku": "ACTION-SHIRT", "name": "Action Shirt", "price_cents": 12345,
        "stock_qty": 5,
    })
    assert result.status_code == 201, result.text
    return result.json()["id"]


def _order(client, headers, product_id):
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
    return order_id


def test_ship_proposal_uses_supply_specialist_and_captures_exact_order_state(demo):
    client, db, _, _ = demo
    headers = _owner(client)
    product_id = _product(client, headers)
    order_id = _order(client, headers, product_id)
    response = client.post("/api/owner/chat", headers=headers,
                           json={"message": f"Ship order {order_id}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["routed_agents"] == ["inventory_logistics"]
    assert body["approval_request_id"]
    proposal = db.approval_requests.find_one({"_id": ObjectId(body["approval_request_id"])})
    assert proposal["action_type"] == "ship"
    assert proposal["target"] == order_id
    assert proposal["proposed_changes"]["order_id"] == order_id
    assert proposal["proposed_changes"]["expected_status"] == "CONFIRMED"
    assert proposal["proposed_changes"]["expected_payment_method"] == "COD"
    assert proposal["proposed_changes"]["expected_return_request_id"] is None
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"


def test_price_proposal_is_exact_cents_and_still_does_not_mutate_catalogue(demo):
    client, db, _, _ = demo
    headers = _owner(client)
    product_id = _product(client, headers)
    response = client.post("/api/owner/chat", headers=headers, json={
        "message": f"Set price of product {product_id} to PKR 1,200.50",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["routed_agents"] == ["inventory_logistics"]
    assert body["approval_request_id"]
    proposal = db.approval_requests.find_one({"_id": ObjectId(body["approval_request_id"])})
    assert proposal["action_type"] == "price_change"
    assert proposal["proposed_changes"]["product_id"] == product_id
    assert proposal["proposed_changes"]["expected_price_cents"] == 12345
    assert proposal["proposed_changes"]["new_price_cents"] == 120050
    assert next(row for row in client.get("/api/products", headers=headers).json()
                if row["id"] == product_id)["price_cents"] == 12345


def test_business_action_validation_skips_llm_but_read_only_still_uses_it(demo, monkeypatch):
    client, db, _, _ = demo
    headers = _owner(client)
    product_id = _product(client, headers)
    llm_calls = []

    def classify(message):
        llm_calls.append(message)
        return ["stock"], "ollama"

    monkeypatch.setattr(coordinator, "classify_owner_request", classify)
    missing_id = client.post("/api/owner/chat", headers=headers, json={
        "message": "Set price of product <saved product ID> to PKR 1,200.00",
    })
    assert missing_id.status_code == 200, missing_id.text
    assert missing_id.json()["mode"] == "rule-based-demo"
    assert missing_id.json()["approval_request_id"] is None
    assert "LLM was not called" in " ".join(missing_id.json()["warnings"])
    assert db.approval_requests.count_documents({"action_type": "price_change"}) == 0

    valid = client.post("/api/owner/chat", headers=headers, json={
        "message": f"Set price of product {product_id} to PKR 1,200.00",
    })
    assert valid.status_code == 200, valid.text
    assert valid.json()["mode"] == "rule-based-demo"
    assert valid.json()["approval_request_id"]
    assert llm_calls == []
    assert next(row for row in client.get("/api/products", headers=headers).json()
                if row["id"] == product_id)["price_cents"] == 12345

    read_only = client.post("/api/owner/chat", headers=headers,
                            json={"message": "Show stock"})
    assert read_only.status_code == 200, read_only.text
    assert read_only.json()["mode"] == "ollama"
    assert llm_calls == ["Show stock"]


def test_ambiguous_and_free_text_actions_never_queue(demo):
    client, db, _, _ = demo
    headers = _owner(client)
    product_id = _product(client, headers)
    order_id = _order(client, headers, product_id)
    for message in (
        f"Ship order {order_id} and refund order {order_id}",
        f"Ship order {order_id} and publish a post",
        f"Ship order {order_id} and also change my address",
        f"Set price of product {product_id} to PKR 1,200.00 and publish it",
        f"Set price of product {product_id} to PKR 1,200.001",
        f"Refund order {order_id} and ship order {order_id}",
    ):
        response = client.post("/api/owner/chat", headers=headers, json={"message": message})
        assert response.status_code == 200, response.text
        assert response.json()["approval_request_id"] is None, message
    assert db.approval_requests.count_documents({"action_type": {"$in": ["ship", "refund", "price_change"]}}) == 0


def test_demo_cannot_propose_real_ship_or_price(demo):
    client, db, sample, demo_headers = demo
    real_headers = _owner(client)
    product_id = _product(client, real_headers)
    order_id = _order(client, real_headers, product_id)
    for message in (f"Ship order {order_id}",
                    f"Set price of product {product_id} to PKR 1,200.00"):
        response = client.post("/api/owner/chat", headers=demo_headers, json={"message": message})
        assert response.status_code == 200, response.text
        assert response.json()["approval_request_id"] is None
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 0


def test_rejecting_supply_answer_review_does_not_queue_ship(demo):
    client, db, _, _ = demo
    headers = _owner(client)
    order_id = _order(client, headers, _product(client, headers))
    chat = client.post("/api/owner/chat", headers=headers, json={
        "message": f"Ship order {order_id}", "review_agents": True,
    })
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert body["pending_review"]["agent_code"] == "inventory_logistics"
    assert db.approval_requests.count_documents({"action_type": "ship"}) == 0
    reject = client.post("/api/owner/chat/resume", headers=headers, json={
        "conversation_id": body["conversation_id"], "decision": "reject",
        "agent_code": "inventory_logistics",
    })
    assert reject.status_code == 200, reject.text
    assert reject.json()["approval_request_id"] is None
    assert db.approval_requests.count_documents({"action_type": "ship"}) == 0


def test_disabled_supply_agent_cannot_propose_shipment(demo):
    client, db, _, _ = demo
    headers = _owner(client)
    order_id = _order(client, headers, _product(client, headers))
    owner = client.get("/api/account/me", headers=headers)
    assert owner.status_code == 200, owner.text
    db.owners.update_one({"_id": ObjectId(owner.json()["id"])},
                         {"$set": {"agent_settings.inventory_logistics": False}})
    response = client.post("/api/owner/chat", headers=headers,
                           json={"message": f"Ship order {order_id}"})
    assert response.status_code == 200, response.text
    assert response.json()["approval_request_id"] is None
    assert db.approval_requests.count_documents({"action_type": "ship"}) == 0
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"
