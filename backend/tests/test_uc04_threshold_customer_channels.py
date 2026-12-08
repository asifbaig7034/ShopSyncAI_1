"""Only fraud scores above the owner threshold require order approval.

Exercise both customer confirmation channels; the owner policy must propagate
through their signed-message handlers before the UC-4 ledger books a sale.
"""

from __future__ import annotations

import pytest

from backend.app.application.services import (
    order_service, storefront_browser_checkout, storefront_order_confirmation,
    whatsapp_delivery,
)
from backend.app.application.services.order_engine import db as ledger
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whatsapp
from backend.tests.test_uc03_live_sender import _live, _setup
from backend.tests.test_uc04_browser_checkout import _body as browser_body
from backend.tests.test_uc04_browser_checkout import _shop as browser_shop
from backend.tests.test_uc04_whatsapp_confirmation import _shop, _signed_webhook, _web_order


@pytest.mark.parametrize("threshold,expected_status", [
    (60, "CONFIRMED"),
    (59, "RISK_HOLD"),
])
def test_signed_storefront_yes_holds_only_above_threshold(
    demo, monkeypatch, threshold, expected_status,
):
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch, price=2_500_000)
    login = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    assert login.status_code == 200, login.text
    owner_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
    policy = client.patch("/api/account/settings", headers=owner_headers, json={
        "thresholds": {"high_risk_score": threshold},
        "approval_rules": {"review_all_orders": False},
    })
    assert policy.status_code == 200, policy.text

    submitted = _web_order(client, visitor, product_id,
                           external_id=f"threshold-{threshold}-signed-web", consent=True)
    assert submitted.status_code == 200, submitted.text
    engine = order_service.service_for_owner(owner)
    order_id = engine.list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    event = f"wamid.threshold-{threshold}-signed-yes"
    assert _signed_webhook(client, order_id, event=event).status_code == 200
    order = engine.get_order(order_id)
    assert order["risk_score"] == 60
    assert order["status"] == expected_status
    if threshold == 60:
        assert order["approval"] is None
    else:
        assert order["approval"]["action"] == "HIGH_RISK_ORDER"
    assert engine.product_list()[0]["stock_qty"] == (1 if threshold == 60 else 2)
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM financial_entries WHERE order_id=? AND kind='SALE'",
                                  (order_id,)).fetchone()[0] == (1 if threshold == 60 else 0)
        assert connection.execute("SELECT COUNT(*) FROM stock_movements WHERE order_id=?",
                                  (order_id,)).fetchone()[0] == (1 if threshold == 60 else 0)

    # Duplicate Meta notifications cannot book a second sale or change a hold.
    assert _signed_webhook(client, order_id, event=event).status_code == 200
    assert engine.get_order(order_id)["status"] == expected_status
    assert engine.product_list()[0]["stock_qty"] == (1 if threshold == 60 else 2)


@pytest.mark.parametrize("threshold,expected_status", [
    (60, "CONFIRMED"),
    (59, "RISK_HOLD"),
])
def test_live_whatsapp_confirm_holds_only_above_threshold(
    demo, monkeypatch, threshold, expected_status,
):
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, _sample, _demo_headers = demo
    owner, _connection = _setup(client, db, monkeypatch)
    login = client.post("/api/account/login", json={
        "email": "uc3-sender@samplebrand.com", "password": "private-password-123456",
    })
    assert login.status_code == 200, login.text
    policy = client.patch("/api/account/settings", headers={
        "Authorization": "Bearer " + login.json()["access_token"],
    }, json={
        "thresholds": {"high_risk_score": threshold},
        "approval_rules": {"review_all_orders": False},
    })
    assert policy.status_code == 200, policy.text
    owner = db.owners.find_one({"_id": owner["_id"]})
    engine = order_service.service_for_owner(owner)
    engine.add_product(f"TEE-THRESHOLD-{threshold}", "Threshold shirt", 2_500_000, 2)
    created = _live(db, owner,
                    text=f"ORDER TEE-THRESHOLD-{threshold} 1 | Test Street, Lahore | COD",
                    message_id=f"wamid.threshold-{threshold}-create")
    assert created["mode"] == "bot"
    order_id = engine.list_orders()[0]["id"]
    event = f"wamid.threshold-{threshold}-confirm"
    response = _live(db, owner, text=f"CONFIRM {order_id}", message_id=event)
    order = engine.get_order(order_id)
    assert order["risk_score"] == 60
    assert order["status"] == expected_status
    if threshold == 60:
        assert order["approval"] is None
    else:
        assert order["approval"]["action"] == "HIGH_RISK_ORDER"
    assert response["mode"] == ("bot" if threshold == 60 else "human")
    assert engine.product_list()[0]["stock_qty"] == (1 if threshold == 60 else 2)
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM financial_entries WHERE order_id=? AND kind='SALE'",
                                  (order_id,)).fetchone()[0] == (1 if threshold == 60 else 0)
    _live(db, owner, text=f"CONFIRM {order_id}", message_id=event)
    assert engine.get_order(order_id)["status"] == expected_status
    assert engine.product_list()[0]["stock_qty"] == (1 if threshold == 60 else 2)


def test_browser_owner_decision_during_confirmation_never_leaves_stale_review(
    demo, monkeypatch,
):
    """A cross-store lag cannot tell a buyer to wait after the sale was booked."""
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, owner_headers, product_id, visitor = browser_shop(demo)
    policy = client.patch("/api/account/settings", headers=owner_headers, json={
        "thresholds": {"high_risk_score": 59},
    })
    assert policy.status_code == 200, policy.text
    created = client.post("/api/storefront/checkout/drafts", headers=visitor,
                          json=browser_body(product_id))
    assert created.status_code == 201, created.text
    order_id = created.json()["order"]["id"]
    original = storefront_browser_checkout.order_service.confirm_storefront_draft

    def approve_between_sqlite_and_mongo(owner, draft_id, phone):
        held = original(owner, draft_id, phone)
        assert held["status"] == "RISK_HOLD" and held["risk_score"] == 60
        assert db.storefront_order_prompts.find_one({"_id": draft_id})["status"] == "browser_draft"
        approved = order_service.service_for_owner(owner).decide_risk(
            draft_id, True, "Verified while browser confirmation was saving",
            policy=order_service.owner_order_policy(owner),
        )
        storefront_order_confirmation.record_owner_decision(db, owner, approved)
        return held

    monkeypatch.setattr(storefront_browser_checkout.order_service,
                        "confirm_storefront_draft", approve_between_sqlite_and_mongo)
    result = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert result.status_code == 200, result.text
    assert result.json()["order"]["status"] == "CONFIRMED"
    assert client.get(f"/api/storefront/orders/{order_id}", headers=visitor).json()["order"]["status"] == "CONFIRMED"
    thread = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]
    assert thread["mode"] == "bot"
    notes = [message["text"] for message in thread["messages"] if message["role"] != "customer"]
    assert len(notes) == 1
    assert "approved by the owner and confirmed" in notes[0]
    assert "needs owner approval" not in notes[0]
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_confirmed"
    assert client.get("/api/products", headers=owner_headers).json()[0]["stock_qty"] == 4


def test_browser_owner_decision_after_risk_marker_keeps_final_note_last(
    demo, monkeypatch,
):
    """Another worker may approve between the risk marker and its chat note."""
    monkeypatch.setenv("SHOPSYNC_RISK_AMOUNT_CENTS", "100")
    client, db, owner_headers, product_id, visitor = browser_shop(demo)
    policy = client.patch("/api/account/settings", headers=owner_headers, json={
        "thresholds": {"high_risk_score": 59},
    })
    assert policy.status_code == 200, policy.text
    created = client.post("/api/storefront/checkout/drafts", headers=visitor,
                          json=browser_body(product_id))
    assert created.status_code == 201, created.text
    order_id = created.json()["order"]["id"]
    collection_type = type(db.storefront_order_prompts)
    original_update = collection_type.update_one
    owner = db.owners.find_one({"singleton_key": "primary_owner", "demo": False})
    injected = []

    def owner_approves_after_risk_marker(collection, query, update, *args, **kwargs):
        result = original_update(collection, query, update, *args, **kwargs)
        if (collection.name == "storefront_order_prompts"
                and query.get("_id") == order_id
                and query.get("status") == "browser_draft"
                and update.get("$set", {}).get("status") == "risk_hold"
                and result.modified_count):
            injected.append(True)
            approved = order_service.service_for_owner(owner).decide_risk(
                order_id, True, "Verified while browser note was pending",
                policy=order_service.owner_order_policy(owner),
            )
            storefront_order_confirmation.record_owner_decision(db, owner, approved)
        return result

    monkeypatch.setattr(collection_type, "update_one", owner_approves_after_risk_marker)
    result = client.post(f"/api/storefront/checkout/{order_id}/confirm", headers=visitor)
    assert injected == [True]
    assert result.status_code == 200, result.text
    assert result.json()["order"]["status"] == "CONFIRMED"
    assert client.get(f"/api/storefront/orders/{order_id}", headers=visitor).json()["order"]["status"] == "CONFIRMED"
    thread = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]
    notes = [message["text"] for message in thread["messages"] if message["role"] != "customer"]
    assert thread["mode"] == "bot"
    assert len(notes) == 1
    assert "approved by the owner and confirmed" in notes[0]
    assert all("needs owner approval" not in note for note in notes)
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_confirmed"
    assert client.get("/api/products", headers=owner_headers).json()[0]["stock_qty"] == 4
