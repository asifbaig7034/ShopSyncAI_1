"""Owner chat proposes ledger actions; a distinct explicit decision performs them."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from bson import ObjectId

from backend.app.application.services.order_engine import service as order_engine
from backend.app.application.services.owner_action_decisions import _result_order


@pytest.fixture
def action_owner(demo):
    client, db, sample, demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Test Brand",
        "email": f"action-owner-{uuid4().hex}@example.com",
        "password": "local-test-password-123",
    })
    assert signup.status_code == 201, signup.text
    token = {"Authorization": f"Bearer {signup.json()['access_token']}"}
    return client, db, token, demo_headers, signup.json()["owner"]["id"]


def _product(client, headers, *, price=120_000, stock=4):
    created = client.post("/api/products", headers=headers, json={
        "name": "Example Shirt", "sku": "EX-" + uuid4().hex[:12],
        "price_cents": price, "stock_qty": stock,
    })
    assert created.status_code == 201, created.text
    return created.json()


def _order(client, headers, product_id, *, method="COD", paid=False):
    draft = client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Example Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Example Street", "payment_method": method,
        "source_key": uuid4().hex,
    })
    assert draft.status_code == 201, draft.text
    order_id = draft.json()["id"]
    confirmed = client.post(f"/api/orders/{order_id}/confirm", headers=headers)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "CONFIRMED", confirmed.text
    if paid:
        attempt = client.post(f"/api/orders/{order_id}/sandbox-payment", headers=headers,
                              json={"outcome": "success", "attempt_key": uuid4().hex})
        assert attempt.status_code == 200 and attempt.json()["order"]["payment_status"] == "PAID_SANDBOX", attempt.text
    return order_id


def _propose(client, headers, text, conversation_id=None):
    body = {"message": text}
    if conversation_id:
        body["conversation_id"] = conversation_id
    sent = client.post("/api/owner/chat", headers=headers, json=body)
    assert sent.status_code == 200, sent.text
    response = sent.json()
    assert response["approval_request_id"], response
    return response


def _decision(client, headers, approval_id, decision="approve", reason=None):
    body = {"decision": decision}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"/api/owner/chat/approvals/{approval_id}/decision",
                       headers=headers, json=body)


def test_ship_needs_owner_decision_and_replay_is_idempotent(action_owner):
    client, db, headers, demo_headers, _owner_id = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"])
    proposal = _propose(client, headers, f"Ship order {order_id}")
    approval_id = proposal["approval_request_id"]
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"
    assert client.get("/api/owner/chat/approvals", params={"conversation_id": proposal["conversation_id"]}).status_code == 401
    assert client.get("/api/owner/chat/approvals", headers=demo_headers,
                      params={"conversation_id": proposal["conversation_id"]}).json()["approvals"] == []
    listed = client.get("/api/owner/chat/approvals", headers=headers,
                        params={"conversation_id": proposal["conversation_id"]}).json()["approvals"]
    assert len(listed) == 1 and listed[0]["executable"] is True
    assert listed[0]["action_type"] == "ship" and listed[0]["target"] == order_id
    assert _decision(client, demo_headers, approval_id).status_code == 403
    accepted = _decision(client, headers, approval_id)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"
    assert "courier" in accepted.json()["message"].lower()
    assert accepted.json()["result"]["order_status"] == "SHIPPED"
    repeated = _decision(client, headers, approval_id)
    assert repeated.status_code == 200 and repeated.json()["result"] == accepted.json()["result"]
    assert db.approval_requests.find_one({"owner_id": _owner_id})["status"] == "completed"
    assert sum(e["event"] == "order_shipped" for e in client.get("/api/audit", headers=headers).json()) == 1


def test_stale_ship_and_wrong_owner_cannot_execute(action_owner):
    client, db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"])
    proposal = _propose(client, headers, f"Ship order {order_id}")
    # This is a single-brand app: signup correctly rejects a second real owner.
    # A foreign-owner proposal in the test database still must remain invisible
    # and undecidable to the authenticated owner, even with its exact ID.
    foreign = dict(db.approval_requests.find_one({"_id": ObjectId(proposal["approval_request_id"])}))
    foreign["_id"] = ObjectId()
    foreign["owner_id"] = str(ObjectId())
    foreign.pop("request_key", None)  # The proposal request key has a unique index.
    foreign.pop("run_id", None)
    db.approval_requests.insert_one(foreign)
    assert _decision(client, headers, str(foreign["_id"])).status_code == 404
    owned = client.get("/api/owner/chat/approvals", headers=headers,
                       params={"conversation_id": proposal["conversation_id"]}).json()["approvals"]
    assert {item["id"] for item in owned} == {proposal["approval_request_id"]}
    cancelled = client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert _decision(client, headers, proposal["approval_request_id"]).status_code == 409
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CANCELLED"
    assert db.approval_requests.find_one({"_id": ObjectId(proposal["approval_request_id"])})["status"] == "failed"


def test_owner_can_reject_business_action_without_shipping(action_owner):
    client, _db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"])
    proposal = _propose(client, headers, f"Ship order {order_id}")
    approval_id = proposal["approval_request_id"]
    rejected = _decision(client, headers, approval_id, "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert _decision(client, headers, approval_id, "reject").status_code == 200
    assert _decision(client, headers, approval_id, "approve").status_code == 409
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"


def test_price_change_needs_decision_cas_and_preserves_order_history(action_owner):
    client, _db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"])
    proposal = _propose(client, headers, f"Set price of product {product['id']} to PKR 1,375.00")
    old_unit = client.get(f"/api/orders/{order_id}", headers=headers).json()["items"][0]["unit_price_cents"]
    assert old_unit == product["price_cents"]
    accepted = _decision(client, headers, proposal["approval_request_id"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["result"]["price_cents"] == 137_500
    assert _decision(client, headers, proposal["approval_request_id"]).status_code == 200
    new_product = next(p for p in client.get("/api/products", headers=headers).json() if p["id"] == product["id"])
    assert new_product["price_cents"] == 137_500
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["items"][0]["unit_price_cents"] == old_unit

    next_proposal = _propose(client, headers,
                             f"Set price of product {product['id']} to PKR 1,450.00",
                             proposal["conversation_id"])
    order_engine.update_product_price(product["id"], 140_000, 137_500)
    stale = _decision(client, headers, next_proposal["approval_request_id"])
    assert stale.status_code == 409
    assert next(p for p in client.get("/api/products", headers=headers).json() if p["id"] == product["id"])["price_cents"] == 140_000


def test_refund_requires_reason_and_verified_payment_before_local_bookkeeping(action_owner):
    client, _db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"], method="SANDBOX_CARD", paid=True)
    proposal = _propose(client, headers, f"Refund order {order_id}")
    approval_id = proposal["approval_request_id"]
    assert _decision(client, headers, approval_id).status_code == 400
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["return_request"] is None
    accepted = _decision(client, headers, approval_id, reason="Customer requested cancellation")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"
    assert accepted.json()["result"]["payment_status"] == "REFUNDED_SANDBOX"
    assert accepted.json()["result"]["manual_provider_action_required"] is False
    assert _decision(client, headers, approval_id, reason="Customer requested cancellation").status_code == 200
    order = client.get(f"/api/orders/{order_id}", headers=headers).json()
    assert order["return_request"]["status"] == "COMPLETED"
    assert order["return_request"]["reason"] == "Customer requested cancellation"
    finance = client.get("/api/finance", headers=headers).json()
    assert sum(entry["kind"] == "REFUND" and entry["order_id"] == order_id
               for entry in finance["entries"]) == 1


def test_cash_refund_has_no_verified_payment_for_agent_execution(action_owner):
    client, _db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"], method="COD")
    proposal = _propose(client, headers, f"Refund order {order_id}")
    listed = client.get("/api/owner/chat/approvals", headers=headers,
                        params={"conversation_id": proposal["conversation_id"]}).json()["approvals"]
    assert listed[0]["executable"] is False
    refused = _decision(client, headers, proposal["approval_request_id"], reason="Customer requested refund")
    assert refused.status_code == 409
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["return_request"] is None


def test_existing_customer_refund_request_needs_same_pending_snapshot(action_owner):
    client, _db, headers, _demo_headers, _ = action_owner
    product = _product(client, headers)
    first_id = _order(client, headers, product["id"], method="SANDBOX_CARD", paid=True)
    requested = client.post(f"/api/orders/{first_id}/returns", headers=headers,
                            json={"kind": "REFUND", "reason": "Customer complaint"})
    assert requested.status_code == 201
    first = _propose(client, headers, f"Refund order {first_id}")
    accepted = _decision(client, headers, first["approval_request_id"], reason="Owner checked the complaint")
    assert accepted.status_code == 200, accepted.text
    order = client.get(f"/api/orders/{first_id}", headers=headers).json()
    assert order["return_request"]["reason"] == "Customer complaint"
    assert order["return_request"]["owner_reason"] == "Owner checked the complaint"
    assert order["return_request"]["status"] == "COMPLETED"

    second_id = _order(client, headers, product["id"], method="SANDBOX_CARD", paid=True)
    second = _propose(client, headers, f"Refund order {second_id}", first["conversation_id"])
    changed = client.post(f"/api/orders/{second_id}/returns", headers=headers,
                          json={"kind": "REFUND", "reason": "Another customer request"})
    assert changed.status_code == 201
    stale = _decision(client, headers, second["approval_request_id"], reason="Owner approved now")
    assert stale.status_code == 409
    assert client.get(f"/api/orders/{second_id}", headers=headers).json()["return_request"]["status"] == "PENDING"


def test_forged_unpaid_card_proposal_cannot_ship(action_owner):
    client, db, headers, _demo_headers, owner_id = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"], method="SANDBOX_CARD")
    order = client.get(f"/api/orders/{order_id}", headers=headers).json()
    assert order["payment_status"] == "UNPAID"
    proposal = db.approval_requests.insert_one({
        "owner_id": owner_id, "conversation_id": "forged",
        "action_type": "ship", "target": order_id, "status": "pending",
        "created_at": datetime.now(timezone.utc),
        "proposed_changes": {
            "order_id": order_id,
            "expected_status": order["status"],
            "expected_payment_status": order["payment_status"],
            "expected_payment_method": order["payment_method"],
            "expected_total_cents": order["total_cents"],
            "expected_return_request_id": None,
            "expected_return_request_status": None,
        },
    }).inserted_id
    assert _decision(client, headers, str(proposal)).status_code == 409
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"


def test_resume_claimed_shipment_after_lost_response_is_exactly_once(action_owner):
    client, db, headers, _demo_headers, owner_id = action_owner
    product = _product(client, headers)
    order_id = _order(client, headers, product["id"])
    proposal = _propose(client, headers, f"Ship order {order_id}")
    approval_id = proposal["approval_request_id"]
    document = db.approval_requests.find_one({"_id": ObjectId(approval_id)})
    # Simulate SQLite commit followed by a lost response before Mongo completed.
    order_engine.mark_shipped(order_id, actor="owner-chat", action_key=approval_id,
                              expected_snapshot=document["proposed_changes"])
    db.approval_requests.update_one({"_id": ObjectId(approval_id)}, {"$set": {
        "status": "processing", "decision_reason": "",
        "processing_started_at": datetime.now(timezone.utc) - timedelta(minutes=3),
    }})
    recovered = _decision(client, headers, approval_id)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "completed"
    assert sum(e["event"] == "order_shipped" for e in client.get("/api/audit", headers=headers).json()) == 1
    assert db.approval_requests.find_one({"owner_id": owner_id})["status"] == "completed"


def test_safepay_result_never_claims_provider_money_was_refunded():
    message, result = _result_order({
        "id": "AABBCCDDEEFF0011", "status": "CONFIRMED",
        "payment_status": "REFUND_REQUIRES_MANUAL_ACTION",
    }, "refund")
    assert result["manual_provider_action_required"] is True
    assert "manually" in message.lower() and "provider" in message.lower()
