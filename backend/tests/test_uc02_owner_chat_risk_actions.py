"""Only a real owner's explicit chat command can decide a pending risk order."""

from __future__ import annotations

from uuid import uuid4

from backend.app.application.services.order_engine import db as ledger
from backend.tests.test_uc04_browser_checkout import _body as browser_body, _shop as browser_shop


def _owner(demo, monkeypatch):
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, _sample, demo_headers = demo
    signed = client.post("/api/account/signup", json={
        "name": "Risk Owner", "business_name": "Risk Shop",
        "email": "risk-chat@example.com", "password": "test-owner-password-123",
    })
    assert signed.status_code == 201, signed.text
    owner_headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
    set_policy = client.patch("/api/account/settings", headers=owner_headers, json={
        "thresholds": {"high_risk_score": 59},
    })
    assert set_policy.status_code == 200, set_policy.text
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "RISK-CHECK", "name": "Test risk item", "price_cents": 100_000,
        "stock_qty": 8,
    })
    assert product.status_code == 201, product.text
    return client, db, owner_headers, demo_headers, product.json()["id"]


def _held(client, headers, product_id):
    draft = client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Test Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Test Street, Lahore", "payment_method": "COD",
        "source_key": uuid4().hex,
    })
    assert draft.status_code == 201, draft.text
    order_id = draft.json()["id"]
    hold = client.post(f"/api/orders/{order_id}/confirm", headers=headers)
    assert hold.status_code == 200 and hold.json()["status"] == "RISK_HOLD", hold.text
    return order_id


def _chat(client, headers, message, *, conversation_id=None, request_id=None, review=False):
    body = {"message": message, "client_request_id": request_id or uuid4().hex,
            "review_agents": review}
    if conversation_id:
        body["conversation_id"] = conversation_id
    return client.post("/api/owner/chat", headers=headers, json=body)


def test_owner_chat_counts_then_contextually_approves_only_displayed_risk_order(demo, monkeypatch):
    client, db, headers, _demo, product_id = _owner(demo, monkeypatch)
    order_id = _held(client, headers, product_id)
    first = _chat(client, headers, "How many orders have arrived? Show recent orders")
    assert first.status_code == 200, first.text
    summary = first.json()
    assert "Orders received: 1" in summary["reply"]
    assert "Orders awaiting risk approval:" in summary["reply"]
    assert order_id in summary["reply"]
    assert summary["displayed_risk_order_ids"] == [order_id]
    conversation_id = summary["conversation_id"]

    approval_key = uuid4().hex
    approved = _chat(client, headers, "isko approve karo",
                     conversation_id=conversation_id, request_id=approval_key)
    assert approved.status_code == 200 and order_id in approved.json()["reply"], approved.text
    assert "confirmed" in approved.json()["reply"]
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "CONFIRMED"
    repeated = _chat(client, headers, "isko approve karo",
                     conversation_id=conversation_id, request_id=approval_key)
    assert repeated.status_code == 200 and repeated.json() == approved.json()
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 7
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM financial_entries WHERE order_id=? AND kind='SALE'",
                                  (order_id,)).fetchone()[0] == 1
    history = client.get("/api/owner/chat/history", headers=headers,
                         params={"conversation_id": conversation_id})
    assert history.status_code == 200 and len(history.json()["messages"]) == 2
    assert db.system_events.count_documents({"owner_id": str(db.owners.find_one({
        "email": "risk-chat@example.com"})["_id"]), "event_type": "audit.uc2.request"}) == 2


def test_risk_chat_rejects_ambiguous_and_reused_ids_before_any_second_decision(demo, monkeypatch):
    client, _db, headers, demo_headers, product_id = _owner(demo, monkeypatch)
    first_id = _held(client, headers, product_id)
    second_id = _held(client, headers, product_id)
    shown = _chat(client, headers, "Show recent orders and approvals")
    assert shown.status_code == 200 and first_id in shown.json()["reply"]
    assert set(shown.json()["displayed_risk_order_ids"]) == {first_id, second_id}
    conversation_id = shown.json()["conversation_id"]
    vague = _chat(client, headers, "isko reject karo", conversation_id=conversation_id)
    assert vague.status_code == 200 and vague.json()["needs_clarification"]
    mixed = _chat(client, headers,
                  f"Approve order {first_id} and reject order {second_id}",
                  conversation_id=conversation_id)
    assert mixed.status_code == 200 and mixed.json()["needs_clarification"]
    assert client.get(f"/api/orders/{first_id}", headers=headers).json()["status"] == "RISK_HOLD"
    assert client.get(f"/api/orders/{second_id}", headers=headers).json()["status"] == "RISK_HOLD"

    order_key = uuid4().hex
    denied = _chat(client, demo_headers, f"Reject order {first_id}")
    assert denied.status_code == 403
    assert client.get(f"/api/orders/{first_id}", headers=headers).json()["status"] == "RISK_HOLD"
    rejected = _chat(client, headers, f"Reject order {first_id}",
                     conversation_id=conversation_id, request_id=order_key)
    assert rejected.status_code == 200 and "rejected" in rejected.json()["reply"]
    assert client.get(f"/api/orders/{first_id}", headers=headers).json()["status"] == "REJECTED"
    duplicate = _chat(client, headers, f"Reject order {first_id}",
                      conversation_id=conversation_id, request_id=order_key)
    assert duplicate.status_code == 200 and duplicate.json() == rejected.json()
    misuse = _chat(client, headers, f"Approve order {second_id}",
                   conversation_id=conversation_id, request_id=order_key)
    assert misuse.status_code == 409
    changed_review = _chat(client, headers, f"Reject order {first_id}",
                           conversation_id=conversation_id, request_id=order_key, review=True)
    assert changed_review.status_code == 409
    assert client.get(f"/api/orders/{second_id}", headers=headers).json()["status"] == "RISK_HOLD"
    # A direct owner risk decision remains available with specialist reads off.
    switched_off = client.patch("/api/account/settings", headers=headers, json={
        "agent_settings": {"customer_commerce": False, "inventory_logistics": False},
    })
    assert switched_off.status_code == 200, switched_off.text
    direct = _chat(client, headers, f"Approve order {second_id}",
                   conversation_id=conversation_id)
    assert direct.status_code == 200 and "confirmed" in direct.json()["reply"]
    conflict = _chat(client, headers, f"Approve order {first_id}",
                     conversation_id=conversation_id)
    assert conflict.status_code == 200 and conflict.json()["needs_clarification"]
    assert client.get(f"/api/orders/{first_id}", headers=headers).json()["status"] == "REJECTED"


def test_browser_risk_chat_approval_updates_only_original_customer_thread(demo, monkeypatch):
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, headers, product_id, visitor = browser_shop(demo)
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"high_risk_score": 59},
    }).status_code == 200
    created = client.post("/api/storefront/checkout/drafts", headers=visitor,
                          json=browser_body(product_id))
    assert created.status_code == 201, created.text
    order_id = created.json()["order"]["id"]
    held = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert held.status_code == 200 and held.json()["order"]["status"] == "RISK_HOLD"
    other = client.post("/api/storefront/sessions").json()
    stranger = {"Authorization": "Bearer " + other["access_token"]}
    assert client.get("/api/storefront/orders", headers=stranger).json() == {"orders": []}

    command_id = uuid4().hex
    command = _chat(client, headers, f"Approve order {order_id}", request_id=command_id)
    assert command.status_code == 200 and "customer's private order status" in command.json()["reply"]
    # The client lost the first response and still has no conversation ID.
    # Retrying the same owner-wide key returns the first chat, not a new sale.
    again = _chat(client, headers, f"Approve order {order_id}", request_id=command_id)
    assert again.status_code == 200 and again.json() == command.json()
    assert _chat(client, headers, f"Reject order {order_id}",
                 request_id=command_id).status_code == 409
    result = client.get(f"/api/storefront/orders/{order_id}", headers=visitor)
    assert result.status_code == 200 and result.json()["order"]["status"] == "CONFIRMED"
    private = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]
    assert any("approved by the owner and confirmed" in row["text"]
               for row in private["messages"])
    assert client.get("/api/storefront/conversation", headers=stranger).json()["conversation"] is None
    assert db.whatsapp_outbox.count_documents({}) == 0
