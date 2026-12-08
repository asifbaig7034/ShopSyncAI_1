"""UC-1 policies must change real UC-4 behavior and leave a private audit trail."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from bson import ObjectId

from backend.app.application.services.order_engine import db as ledger


def _owner(demo, monkeypatch, tmp_path):
    monkeypatch.setenv("SHOPSYNC_DB", str(tmp_path / "policy-orders.sqlite3"))
    # A score of 60 will be created by an order above this amount.
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, _sample, demo_headers = demo
    result = client.post("/api/account/signup", json={
        "name": "Policy Owner", "business_name": "Policy Brand",
        "email": "policy@example.com", "password": "a-private-password-123",
    })
    assert result.status_code == 201, result.text
    return client, db, ObjectId(result.json()["owner"]["id"]), {
        "Authorization": f"Bearer {result.json()['access_token']}"
    }, demo_headers


def _product(client, headers, stock=5):
    response = client.post("/api/products", headers=headers, json={
        "sku": "TEE-POLICY", "name": "Policy Test Shirt", "price_cents": 1200,
        "stock_qty": stock,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _draft(client, headers, product_id):
    response = client.post("/api/orders/drafts", headers=headers, json={
        "phone": "923001234567", "name": "Test Customer",
        "items": [{"product_id": product_id, "quantity": 1}],
        "delivery_address": "Fictional Street", "payment_method": "COD",
        "source_key": uuid4().hex,
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_owner_policy_validation_legacy_defaults_and_atomic_private_audit(demo, monkeypatch, tmp_path):
    client, db, owner_id, headers, demo_headers = _owner(demo, monkeypatch, tmp_path)
    db.owners.update_one({"_id": owner_id}, {"$unset": {"thresholds": "", "approval_rules": "", "return_policy": ""}})
    initial = client.get("/api/account/settings", headers=headers).json()
    assert initial["thresholds"] == {"low_stock": 5, "high_risk_score": 50}
    assert initial["approval_rules"] == {"review_all_orders": False}
    assert initial["return_policy"] == {"return_days": 14}
    assert client.get("/api/account/settings/audit", headers=headers).json() == {"items": []}
    assert client.get("/api/account/settings/audit", headers=demo_headers).status_code == 403

    changed = client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"low_stock": 3, "high_risk_score": 80},
        "approval_rules": {"review_all_orders": True},
        "return_policy": {"return_days": 21},
        "business_profile": {"contact": "Private contact 92300-0000000"},
    })
    assert changed.status_code == 200, changed.text
    assert changed.json()["thresholds"] == {"low_stock": 3, "high_risk_score": 80}
    assert changed.json()["approval_rules"] == {"review_all_orders": True}
    assert changed.json()["return_policy"] == {"return_days": 21}
    assert client.get("/api/account/settings", headers=headers).json() == changed.json()
    history = client.get("/api/account/settings/audit", headers=headers).json()["items"]
    assert len(history) == 1
    assert set(history[0]["changes"]) == {
        "thresholds.low_stock", "thresholds.high_risk_score",
        "approval_rules.review_all_orders", "business_profile.contact",
        "return_policy.return_days",
    }
    assert history[0]["created_at"].endswith("+00:00")
    assert "92300-0000000" not in str(history)
    assert "92300-0000000" not in str(db.owners.find_one({"_id": owner_id})["settings_audit"])

    repeat = client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"low_stock": 3}, "approval_rules": {"review_all_orders": True},
    })
    assert repeat.status_code == 200
    assert len(client.get("/api/account/settings/audit", headers=headers).json()["items"]) == 1
    stored = db.owners.find_one({"_id": owner_id})
    for payload in (
        {"thresholds": {"low_stock": True}},
        {"thresholds": {"low_stock": 0}},
        {"thresholds": {"high_risk_score": 101}},
        {"approval_rules": {"review_all_orders": "true"}},
        {"approval_rules": {}},
        {"thresholds": {"low_stock": None}},
        {"thresholds": {"unknown": 5}},
        {"return_policy": {"return_days": 0}},
        {"return_policy": {"return_days": 91}},
        {"return_policy": {"return_days": True}},
        {"return_policy": {"return_days": None}},
        {"return_policy": {"unknown": 10}},
        {"return_policy": {}},
    ):
        result = client.patch("/api/account/settings", headers=headers, json=payload)
        assert result.status_code == 422, (payload, result.text)
        assert db.owners.find_one({"_id": owner_id}) == stored


def test_risk_threshold_only_holds_above_limit_even_with_legacy_review_all(demo, monkeypatch, tmp_path):
    client, _db, _owner_id, headers, _demo_headers = _owner(demo, monkeypatch, tmp_path)
    item = _product(client, headers)
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"high_risk_score": 80},
    }).status_code == 200
    first = _draft(client, headers, item["id"])
    confirmed = client.post(f"/api/orders/{first['id']}/confirm", headers=headers)
    assert confirmed.status_code == 200 and confirmed.json()["risk_score"] == 60
    assert confirmed.json()["status"] == "CONFIRMED"  # 60 < owner threshold 80

    assert client.patch("/api/account/settings", headers=headers, json={
        "approval_rules": {"review_all_orders": True},
    }).status_code == 200
    # An explicit owner review rule holds even below-threshold requests.
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "99999999")
    second = _draft(client, headers, item["id"])
    automatic = client.post(f"/api/orders/{second['id']}/confirm", headers=headers)
    assert automatic.status_code == 200 and automatic.json()["status"] == "RISK_HOLD"
    assert automatic.json()["risk_score"] == 0
    assert automatic.json()["approval"]["action"] == "OWNER_ORDER_REVIEW"
    with closing(ledger.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM agent_event_outbox WHERE event_type='risk.held'").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM financial_entries WHERE kind='SALE'").fetchone()[0] == 1
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 4
    assert client.post(f"/api/orders/{second['id']}/risk-decision", headers=headers, json={"approve": True, "reason": "Owner reviewed"}).json()["status"] == "CONFIRMED"
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 3

    # Score 60 is exactly at the threshold; equality is still automatic.
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"high_risk_score": 60},
        "approval_rules": {"review_all_orders": False},
    }).status_code == 200
    equal_order = _draft(client, headers, item["id"])
    equal = client.post(f"/api/orders/{equal_order['id']}/confirm", headers=headers)
    assert equal.status_code == 200 and equal.json()["risk_score"] == 60
    assert equal.json()["status"] == "CONFIRMED" and equal.json()["approval"] is None
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 2

    # Lowering the threshold below the same score creates a *real* risk hold.
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"high_risk_score": 59},
    }).status_code == 200
    high_order = _draft(client, headers, item["id"])
    held = client.post(f"/api/orders/{high_order['id']}/confirm", headers=headers)
    assert held.status_code == 200 and held.json()["status"] == "RISK_HOLD"
    assert held.json()["risk_score"] == 60
    assert held.json()["approval"]["action"] == "HIGH_RISK_ORDER"
    with closing(ledger.connect()) as connection:
        hold_event = connection.execute(
            "SELECT payload_json FROM agent_event_outbox WHERE event_type='risk.held' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    assert json.loads(hold_event[0])["review_type"] == "high_risk"
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 2
    approved = client.post(f"/api/orders/{high_order['id']}/risk-decision", headers=headers,
                           json={"approve": True, "reason": "Reviewed locally"})
    assert approved.status_code == 200 and approved.json()["status"] == "CONFIRMED"
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 1

    # Customer simulator passes the same owner's policy to the SQLite engine.
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "99999999")
    message = client.post("/api/chat/simulate", headers=headers, json={
        "message_id": uuid4().hex, "phone": "923002222222",
        "text": "ORDER TEE-POLICY 1 | Fictional Street | COD",
    })
    assert message.status_code == 200 and "Reply CONFIRM" in message.json()["reply"]
    simulated_id = client.get("/api/orders", headers=headers).json()[0]["id"]
    customer_confirm = client.post("/api/chat/simulate", headers=headers, json={
        "message_id": uuid4().hex, "phone": "923002222222",
        "text": f"CONFIRM {simulated_id}",
    })
    assert customer_confirm.status_code == 200 and "CONFIRMED" in customer_confirm.json()["reply"]
    assert client.get("/api/products", headers=headers).json()[0]["stock_qty"] == 0


def test_owner_return_window_controls_eligibility_for_existing_orders(demo, monkeypatch, tmp_path):
    client, _db, _owner_id, headers, _demo_headers = _owner(demo, monkeypatch, tmp_path)
    product = _product(client, headers)
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"high_risk_score": 80},
        "return_policy": {"return_days": 1},
    }).status_code == 200
    draft = _draft(client, headers, product["id"])
    confirm = client.post(f"/api/orders/{draft['id']}/confirm", headers=headers)
    assert confirm.status_code == 200 and confirm.json()["status"] == "CONFIRMED"
    two_days_ago = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with closing(ledger.connect()) as connection:
        connection.execute("UPDATE orders SET created_at=? WHERE id=?", (two_days_ago, draft["id"]))
        connection.commit()
    request = lambda: client.post(f"/api/orders/{draft['id']}/returns", headers=headers,
                                  json={"kind": "RETURN", "reason": "Wrong size"})
    rejected = request()
    assert rejected.status_code == 409 and "outside the return window" in rejected.text
    changed = client.patch("/api/account/settings", headers=headers,
                           json={"return_policy": {"return_days": 3}})
    assert changed.status_code == 200 and changed.json()["return_policy"] == {"return_days": 3}
    accepted = request()
    assert accepted.status_code == 201 and accepted.json()["return_request"]["status"] == "PENDING"


def test_low_stock_event_uses_owner_threshold_and_change_is_not_retroactive(demo, monkeypatch, tmp_path):
    client, _db, _owner_id, headers, _demo_headers = _owner(demo, monkeypatch, tmp_path)
    # Avoid risk holds so each confirmation can consume stock.
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "99999999")
    item = _product(client, headers, stock=4)
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"low_stock": 3},
    }).status_code == 200
    for _ in range(2):
        draft = _draft(client, headers, item["id"])
        assert client.post(f"/api/orders/{draft['id']}/confirm", headers=headers).json()["status"] == "CONFIRMED"
    with closing(ledger.connect()) as connection:
        events = [json.loads(row[0]) for row in connection.execute(
            "SELECT payload_json FROM agent_event_outbox WHERE event_type='stock.low'"
        )]
    assert len(events) == 1 and events[0]["stock_quantity"] == 2 and events[0]["threshold"] == 3
    assert client.patch("/api/account/settings", headers=headers, json={
        "thresholds": {"low_stock": 1},
    }).status_code == 200
    for _ in range(2):
        draft = _draft(client, headers, item["id"])
        assert client.post(f"/api/orders/{draft['id']}/confirm", headers=headers).json()["status"] == "CONFIRMED"
    with closing(ledger.connect()) as connection:
        events = [json.loads(row[0]) for row in connection.execute(
            "SELECT payload_json FROM agent_event_outbox WHERE event_type='stock.low' ORDER BY rowid"
        )]
    assert len(events) == 2 and events[-1]["threshold"] == 1 and events[-1]["stock_quantity"] == 0
