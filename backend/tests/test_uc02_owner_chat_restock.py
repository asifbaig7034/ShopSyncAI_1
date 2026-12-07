"""A real owner can increase one saved product's stock through an exact chat action."""

from __future__ import annotations

from uuid import uuid4

import pytest

from backend.app.api.routes import owner_chat as owner_chat_route
from backend.app.application.services.order_engine import db as ledger


def _shop(demo):
    client, _db, _sample, demo_headers = demo
    signed = client.post("/api/account/signup", json={
        "name": "Stock Owner", "business_name": "Stock Shop",
        "email": "owner-stock-chat@example.com", "password": "private-password-123456",
    })
    assert signed.status_code == 201, signed.text
    headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
    product = client.post("/api/products", headers=headers, json={
        "sku": "RESTOCK-CHAT", "name": "Reusable bag",
        "price_cents": 100_000, "stock_qty": 3,
    })
    assert product.status_code == 201, product.text
    return client, headers, demo_headers, product.json()["id"]


def _chat(client, headers, message, *, request_id=None, conversation_id=None):
    body = {"message": message, "client_request_id": request_id or uuid4().hex}
    if conversation_id is not None:
        body["conversation_id"] = conversation_id
    return client.post("/api/owner/chat", headers=headers, json=body)


def _stock(client, headers, product_id):
    result = client.get("/api/products", headers=headers)
    assert result.status_code == 200, result.text
    products = [p for p in result.json() if p["id"] == product_id]
    assert len(products) == 1
    return products[0]["stock_qty"]


def _restock_audits():
    with ledger.connect() as sqlite:
        return [dict(row) for row in sqlite.execute(
            "SELECT id, details FROM audit_events WHERE event='owner_chat_restock'",
        )]


def test_owner_chat_restock_keeps_product_id_and_one_action_per_request(demo):
    client, headers, _, product_id = _shop(demo)
    assert len(product_id) == 32 and _stock(client, headers, product_id) == 3
    command = f"Add 5 units to product {product_id}"
    first = _chat(client, headers, command, request_id="restock-chat-first-01")
    assert first.status_code == 200, first.text
    assert product_id in first.json()["reply"] and "8" in first.json()["reply"]
    assert _stock(client, headers, product_id) == 8

    repeated = _chat(client, headers, command, request_id="restock-chat-first-01")
    assert repeated.status_code == 200 and repeated.json() == first.json()
    assert _stock(client, headers, product_id) == 8
    assert len(_restock_audits()) == 1
    changed_request = _chat(client, headers, f"Add 4 units to product {product_id}",
                            request_id="restock-chat-first-01")
    assert changed_request.status_code == 409
    assert _stock(client, headers, product_id) == 8

    # A second explicit command intentionally adds to the same product ID.
    second = _chat(client, headers, f"Product {product_id} mein 2 stock add karo",
                   request_id="restock-chat-second-01",
                   conversation_id=first.json()["conversation_id"])
    assert second.status_code == 200, second.text
    assert _stock(client, headers, product_id) == 10
    products = client.get("/api/products", headers=headers).json()
    assert [row["id"] for row in products] == [product_id]
    assert len(_restock_audits()) == 2

    history = client.get("/api/owner/chat/history", headers=headers,
                         params={"conversation_id": first.json()["conversation_id"]})
    assert history.status_code == 200, history.text
    assert len(history.json()["messages"]) == 2


def test_retry_after_chat_history_failure_cannot_restock_again(demo, monkeypatch):
    client, headers, _, product_id = _shop(demo)
    original = owner_chat_route.record_direct
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated Mongo history outage after SQLite commit")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner_chat_route, "record_direct", fail_once)
    request_id = "restock-chat-post-commit-01"
    message = f"Add 5 units to product {product_id}"
    with pytest.raises(RuntimeError, match="simulated Mongo history outage"):
        _chat(client, headers, message, request_id=request_id)
    assert _stock(client, headers, product_id) == 8
    assert len(_restock_audits()) == 1

    retried = _chat(client, headers, message, request_id=request_id)
    assert retried.status_code == 200, retried.text
    assert _stock(client, headers, product_id) == 8
    replayed = _chat(client, headers, message, request_id=request_id)
    assert replayed.status_code == 200 and replayed.json() == retried.json()
    assert _stock(client, headers, product_id) == 8
    assert len(_restock_audits()) == 1


def test_ledger_marker_survives_pruned_chat_receipt_and_rejects_changed_amount(demo):
    client, db, _, _ = demo
    client, headers, _, product_id = _shop(demo)
    request_id = "restock-chat-expired-receipt-01"
    message = f"Add 5 units to product {product_id}"
    first = _chat(client, headers, message, request_id=request_id)
    assert first.status_code == 200, first.text
    assert _stock(client, headers, product_id) == 8

    # Another explicit owner action changes the product after the first one.
    later = _chat(client, headers, f"Add 2 units to product {product_id}",
                  request_id="restock-chat-later-action-01",
                  conversation_id=first.json()["conversation_id"])
    assert later.status_code == 200, later.text
    assert _stock(client, headers, product_id) == 10

    owner = db.owners.find_one({"email": "owner-stock-chat@example.com"})
    receipt_filter = {"_id": f"{owner['_id']}:{request_id}"}
    assert db.owner_chat_requests.delete_one(receipt_filter).deleted_count == 1
    # Mongo's short-lived HTTP retry receipt can expire; the transactional
    # SQLite action marker must remain the authoritative dedupe record.
    delayed = _chat(client, headers, message, request_id=request_id)
    assert delayed.status_code == 200, delayed.text
    assert "8" in delayed.json()["reply"]  # Original action's immutable result.
    assert _stock(client, headers, product_id) == 10
    assert len(_restock_audits()) == 2

    assert db.owner_chat_requests.delete_one(receipt_filter).deleted_count == 1
    conflicting = _chat(client, headers,
                        f"Add 4 units to product {product_id}", request_id=request_id)
    assert conflicting.status_code == 409, conflicting.text
    assert _stock(client, headers, product_id) == 10
    assert len(_restock_audits()) == 2


def test_restock_requires_real_owner_exact_product_and_bounded_amount(demo):
    client, headers, demo_headers, product_id = _shop(demo)
    valid = f"Add 3 units to product {product_id}"
    assert _chat(client, demo_headers, valid).status_code == 403
    assert client.post("/api/owner/chat", json={
        "message": valid, "client_request_id": "no-owner-restock-01",
    }).status_code == 401

    for invalid in (
        f"Add 0 units to product {product_id}",
        f"Add -5 units to product {product_id}",
        f"Add 1001 units to product {product_id}",
        "Add 3 units to product 1234",
        f"Add 3 units to product {product_id} and another product",
    ):
        result = _chat(client, headers, invalid)
        assert result.status_code in (200, 400, 409), (invalid, result.text)
        if result.status_code == 200:
            assert result.json().get("needs_clarification"), (invalid, result.json())
        assert _stock(client, headers, product_id) == 3

    unknown = _chat(client, headers, f"Add 1 units to product {'F' * 32}")
    assert unknown.status_code == 404, unknown.text
    assert _stock(client, headers, product_id) == 3

    # The UI always generates a client_request_id; direct API writes must also
    # provide one so a failed HTTP response can be retried without a double add.
    missing_key = client.post("/api/owner/chat", headers=headers,
                              json={"message": valid})
    assert missing_key.status_code == 400, missing_key.text
    assert _stock(client, headers, product_id) == 3


def test_deleted_product_cannot_be_restocked_from_chat(demo):
    client, headers, _, product_id = _shop(demo)
    deleted = client.delete(f"/api/products/{product_id}", headers=headers)
    assert deleted.status_code in (200, 204), deleted.text
    response = _chat(client, headers, f"Add 5 units to product {product_id}")
    assert response.status_code == 404, response.text
    assert all(p["id"] != product_id for p in client.get("/api/products", headers=headers).json())
