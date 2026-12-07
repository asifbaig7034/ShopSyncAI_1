"""The opt-in local payment sandbox never charges a card or changes real funds."""

from __future__ import annotations

from uuid import uuid4

import pytest

from backend.app.core.config import get_settings


@pytest.fixture
def owner(demo, monkeypatch, tmp_path):
    # Never touch the developer's actual UC-4 SQLite ledger or outside APIs.
    monkeypatch.setenv("SHOPSYNC_DB", str(tmp_path / "sandbox-payments.sqlite3"))
    client, _db, _sample, demo_headers = demo
    response = client.post("/api/account/signup", json={
        "name": "Payment Owner", "business_name": "Fictional Shop",
        "email": "sandbox-owner@example.com", "password": "private-test-password-123",
    })
    assert response.status_code == 201, response.text
    return client, {"Authorization": f"Bearer {response.json()['access_token']}"}, demo_headers


def _product(client, headers, *, price_cents=1200):
    response = client.post("/api/products", headers=headers, json={
        "sku": f"DEMO-{uuid4().hex[:8]}", "name": "Fictional shirt",
        "price_cents": price_cents, "stock_qty": 8,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _draft(client, headers, product_id, method="SANDBOX_CARD"):
    result = client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Fictional customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Fictional Street, Lahore",
        "payment_method": method, "source_key": uuid4().hex,
    })
    assert result.status_code == 201, result.text
    return result.json()


def _confirm(client, headers, order_id):
    result = client.post(f"/api/orders/{order_id}/confirm", headers=headers)
    assert result.status_code == 200 and result.json()["status"] == "CONFIRMED", result.text
    return result.json()


def _attempt(client, headers, order_id, outcome, key):
    return client.post(f"/api/orders/{order_id}/sandbox-payment", headers=headers,
                       json={"outcome": outcome, "attempt_key": key})


def test_payment_requires_real_owner_confirmed_owner_order_and_demo_mode(owner, monkeypatch):
    client, headers, demo_headers = owner
    item = _product(client, headers)
    draft = _draft(client, headers, item["id"])
    route = f"/api/orders/{draft['id']}/sandbox-payment"
    request = {"outcome": "success", "attempt_key": uuid4().hex}
    assert client.post(route, json=request).status_code == 401
    assert client.post(route, headers=demo_headers, json=request).status_code == 403
    assert client.post(route, headers=headers, json=request).status_code == 409

    invitation = client.post("/api/staff/invitations", headers=headers, json={
        "email": "payment-staff@example.com", "permissions": ["orders"],
    })
    assert invitation.status_code == 201, invitation.text
    staff = client.post("/api/staff/signup", json={
        "email": "payment-staff@example.com", "name": "Shipment Staff",
        "password": "private-staff-password-123", "invite_code": invitation.json()["invite_code"],
    })
    assert staff.status_code == 201, staff.text
    staff_headers = {"Authorization": f"Bearer {staff.json()['access_token']}"}
    assert client.post(route, headers=staff_headers, json=request).status_code == 401

    _confirm(client, headers, draft["id"])
    old_unpaid = _draft(client, headers, item["id"])
    regular = _draft(client, headers, item["id"], method="COD")
    _confirm(client, headers, regular["id"])
    assert _attempt(client, headers, regular["id"], "success", uuid4().hex).status_code == 409
    bank = _draft(client, headers, item["id"], method="BANK_TRANSFER")
    assert _confirm(client, headers, bank["id"])["payment_status"] == "UNPAID"
    assert _attempt(client, headers, bank["id"], "success", uuid4().hex).status_code == 409
    assert client.post(route, headers=headers, json={**request, "card_number": "4111111111111111"}).status_code == 422
    assert client.post(route, headers=headers, json={"outcome": "success", "attempt_key": "short"}).status_code == 422

    # A caller cannot enter a synthetic payment path when local demo mode is off.
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    blocked = client.post(route, headers=headers, json=request)
    assert blocked.status_code == 404
    assert client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Fictional customer",
        "items": [{"product_id": item["id"], "quantity": 1}],
        "delivery_address": "Fictional Street", "payment_method": "SANDBOX_CARD",
        "source_key": uuid4().hex,
    }).status_code == 404
    assert client.patch(f"/api/orders/{old_unpaid['id']}/draft", headers=headers, json={
        "items": [{"product_id": item["id"], "quantity": 1}],
        "delivery_address": "Fictional Street",
    }).status_code == 404
    assert client.post(f"/api/orders/{old_unpaid['id']}/confirm", headers=headers).status_code == 404
    assert client.post(f"/api/orders/{draft['id']}/ship", headers=headers).status_code == 404
    assert client.get(f"/api/orders/{draft['id']}", headers=headers).json()["payment_status"] == "UNPAID"


def test_decline_then_success_are_idempotent_and_never_duplicate_a_sale(owner):
    client, headers, _demo_headers = owner
    item = _product(client, headers)
    order = _draft(client, headers, item["id"])
    _confirm(client, headers, order["id"])
    assert client.post(f"/api/orders/{order['id']}/ship", headers=headers).status_code == 409
    before = client.get("/api/finance", headers=headers).json()
    assert before["booked_net_cents"] == order["total_cents"]
    assert [entry["kind"] for entry in before["entries"]] == ["SALE"]

    declined_key = uuid4().hex
    declined = _attempt(client, headers, order["id"], "decline", declined_key)
    assert declined.status_code == 200, declined.text
    assert declined.json()["attempt"]["outcome"] == "decline"
    assert declined.json()["attempt"]["amount_cents"] == order["total_cents"]
    assert declined.json()["attempt"]["mode"] == "local_test"
    assert declined.json()["order"]["payment_status"] == "UNPAID"
    replay = _attempt(client, headers, order["id"], "decline", declined_key)
    assert replay.status_code == 200 and replay.json()["attempt"] == declined.json()["attempt"]
    assert _attempt(client, headers, order["id"], "success", declined_key).status_code == 409

    approved_key = uuid4().hex
    approved = _attempt(client, headers, order["id"], "success", approved_key)
    assert approved.status_code == 200, approved.text
    assert approved.json()["order"]["payment_status"] == "PAID_SANDBOX"
    again = _attempt(client, headers, order["id"], "success", approved_key)
    assert again.status_code == 200 and again.json()["attempt"] == approved.json()["attempt"]
    assert _attempt(client, headers, order["id"], "success", uuid4().hex).status_code == 409
    after = client.get("/api/finance", headers=headers).json()
    assert after == before  # Payment simulation does not book another sale or transfer money.
    assert client.get("/api/orders", headers=headers).json()[0]["payment_status"] == "PAID_SANDBOX"
    shipped = client.post(f"/api/orders/{order['id']}/ship", headers=headers)
    assert shipped.status_code == 200 and shipped.json()["status"] == "SHIPPED"


def test_sandbox_payment_refund_or_cancellation_only_reverses_local_records(owner):
    client, headers, _demo_headers = owner
    item = _product(client, headers)

    refunded = _draft(client, headers, item["id"])
    _confirm(client, headers, refunded["id"])
    paid_key = uuid4().hex
    paid = _attempt(client, headers, refunded["id"], "success", paid_key).json()
    requested = client.post(f"/api/orders/{refunded['id']}/returns", headers=headers,
                            json={"kind": "REFUND", "reason": "Fictional test return"})
    assert requested.status_code == 201, requested.text
    request_id = requested.json()["return_request"]["id"]
    completed = client.post(f"/api/returns/{request_id}/decision", headers=headers,
                            json={"approve": True, "reason": "Test refund approved"})
    assert completed.status_code == 200, completed.text
    assert completed.json()["payment_status"] == "REFUNDED_SANDBOX"
    assert client.get("/api/finance", headers=headers).json()["booked_net_cents"] == 0
    replay = _attempt(client, headers, refunded["id"], "success", paid_key)
    assert replay.status_code == 200 and replay.json()["attempt"] == paid["attempt"]
    assert replay.json()["order"]["payment_status"] == "REFUNDED_SANDBOX"
    cancelled_after_refund = client.post(f"/api/orders/{refunded['id']}/cancel", headers=headers)
    assert cancelled_after_refund.status_code == 200, cancelled_after_refund.text
    assert cancelled_after_refund.json()["status"] == "CANCELLED"
    after_refund_cancel = client.get("/api/finance", headers=headers).json()
    assert after_refund_cancel["booked_net_cents"] == 0
    assert sorted(entry["kind"] for entry in after_refund_cancel["entries"]) == ["REFUND", "SALE"]

    cancelled = _draft(client, headers, item["id"])
    _confirm(client, headers, cancelled["id"])
    assert _attempt(client, headers, cancelled["id"], "success", uuid4().hex).status_code == 200
    result = client.post(f"/api/orders/{cancelled['id']}/cancel", headers=headers)
    assert result.status_code == 200 and result.json()["status"] == "CANCELLED"
    assert result.json()["payment_status"] == "REFUNDED_SANDBOX"
    assert client.get("/api/finance", headers=headers).json()["booked_net_cents"] == 0


@pytest.mark.parametrize("method", ["SANDBOX_CARD", "COD"])
def test_cancel_stops_pending_refund_without_second_ledger_reversal(owner, method):
    client, headers, _demo_headers = owner
    item = _product(client, headers)
    order = _draft(client, headers, item["id"], method=method)
    _confirm(client, headers, order["id"])
    if method == "SANDBOX_CARD":
        assert _attempt(client, headers, order["id"], "success", uuid4().hex).status_code == 200
    pending = client.post(f"/api/orders/{order['id']}/returns", headers=headers,
                          json={"kind": "REFUND", "reason": "Test refund before cancellation"})
    assert pending.status_code == 201, pending.text
    request_id = pending.json()["return_request"]["id"]
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["return_request"]["status"] == "CANCELLED"
    assert client.post(f"/api/returns/{request_id}/decision", headers=headers,
                       json={"approve": True}).status_code == 409
    assert client.get("/api/finance", headers=headers).json()["booked_net_cents"] == 0


def test_cancel_stops_approved_return_before_inspection_and_restores_stock_once(owner):
    client, headers, _demo_headers = owner
    item = _product(client, headers)
    order = _draft(client, headers, item["id"])
    _confirm(client, headers, order["id"])
    assert _attempt(client, headers, order["id"], "success", uuid4().hex).status_code == 200
    requested = client.post(f"/api/orders/{order['id']}/returns", headers=headers,
                            json={"kind": "RETURN", "reason": "Fictional return"})
    request_id = requested.json()["return_request"]["id"]
    approved = client.post(f"/api/returns/{request_id}/decision", headers=headers,
                           json={"approve": True})
    assert approved.status_code == 200, approved.text
    assert approved.json()["return_request"]["status"] == "APPROVED_AWAITING_RECEIPT"
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["return_request"]["status"] == "CANCELLED"
    assert client.post(f"/api/returns/{request_id}/inspect", headers=headers,
                       json={"accept": True}).status_code == 409
    stock = client.get("/api/products", headers=headers).json()
    assert next(p["stock_qty"] for p in stock if p["id"] == item["id"]) == item["stock_qty"]
    assert client.get("/api/finance", headers=headers).json()["booked_net_cents"] == 0


def test_cancel_after_completed_return_does_not_restore_stock_twice(owner):
    client, headers, _demo_headers = owner
    item = _product(client, headers)
    order = _draft(client, headers, item["id"], method="COD")
    _confirm(client, headers, order["id"])
    requested = client.post(f"/api/orders/{order['id']}/returns", headers=headers,
                            json={"kind": "RETURN", "reason": "Fictional return"})
    request_id = requested.json()["return_request"]["id"]
    assert client.post(f"/api/returns/{request_id}/decision", headers=headers,
                       json={"approve": True}).status_code == 200
    inspected = client.post(f"/api/returns/{request_id}/inspect", headers=headers,
                            json={"accept": True})
    assert inspected.status_code == 200 and inspected.json()["return_request"]["status"] == "COMPLETED"
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    stock = client.get("/api/products", headers=headers).json()
    assert next(p["stock_qty"] for p in stock if p["id"] == item["id"]) == item["stock_qty"]
    entries = client.get("/api/finance", headers=headers).json()
    assert entries["booked_net_cents"] == 0
    assert sorted(entry["kind"] for entry in entries["entries"]) == ["REFUND", "SALE"]


def test_customer_simulator_cannot_create_a_card_payment_or_modify_owner_method(owner):
    client, headers, _demo_headers = owner
    item = _product(client, headers)
    message = client.post("/api/chat/simulate", headers=headers, json={
        "message_id": uuid4().hex, "phone": "923001234567",
        "text": f"ORDER {item['sku']} 1 | Fictional Street | SANDBOX_CARD",
    })
    assert message.status_code == 200, message.text
    assert "owner" in message.json()["reply"].lower()
    assert client.get("/api/orders", headers=headers).json() == []

    owner_order = _draft(client, headers, item["id"])
    altered = client.post("/api/chat/simulate", headers=headers, json={
        "message_id": uuid4().hex, "phone": "923001234567",
        "text": f"EDIT {owner_order['id']} {item['sku']} 1 | Changed Street | COD",
    })
    assert altered.status_code == 200, altered.text
    assert "owner" in altered.json()["reply"].lower()
    unchanged = client.get(f"/api/orders/{owner_order['id']}", headers=headers).json()
    assert unchanged["channel"] == "owner"
    assert unchanged["payment_method"] == "SANDBOX_CARD"
    assert unchanged["delivery_address"] == "Fictional Street, Lahore"
    for action in ("CONFIRM", "CANCEL"):
        blocked = client.post("/api/chat/simulate", headers=headers, json={
            "message_id": uuid4().hex, "phone": "923001234567",
            "text": f"{action} {owner_order['id']}",
        })
        assert blocked.status_code == 200, blocked.text
        assert "owner" in blocked.json()["reply"].lower()
        current = client.get(f"/api/orders/{owner_order['id']}", headers=headers).json()
        assert current["status"] == "DRAFT"
