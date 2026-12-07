"""Customer-first local storefront never inherits owner authority."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.app.application.services import order_service
from backend.app.core.config import get_settings


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Fictional Shop",
        "email": "storefront-owner@example.com", "password": "a-private-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _visitor(client):
    response = client.post("/api/storefront/sessions")
    assert response.status_code == 201, response.text
    session = response.json()
    return {"Authorization": "Bearer " + session["access_token"]}, session


def _account(client, email):
    response = client.post("/api/storefront/accounts/signup", json={
        "name": "Private Buyer", "email": email, "password": "private-buyer-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}, response.json()


def test_customer_dashboard_only_publishes_safe_catalog_and_scoped_inbox(demo):
    client, db, _, _demo_headers = demo
    assert client.get("/api/storefront").json() == {
        "brand_name": "ShopSync AI", "products": [], "whatsapp_confirmation_available": False,
        "whatsapp_chat": {"available": False, "phone_number": None},
    }
    assert client.post("/api/storefront/sessions").status_code == 503
    owner_headers = _owner(client)
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "TEE-01", "name": "Test Shirt", "price_cents": 120000, "stock_qty": 3,
    }).json()
    catalog = client.get("/api/storefront")
    assert catalog.status_code == 200
    assert catalog.json() == {"brand_name": "Fictional Shop", "whatsapp_confirmation_available": False,
                              "whatsapp_chat": {"available": False, "phone_number": None},
                              "products": [{
        "id": product["id"], "sku": "TEE-01", "name": "Test Shirt",
        "price_cents": 120000, "stock_qty": 3,
        "review_count": 0, "average_rating": 0.0,
    }]}
    visitor_a, info_a = _visitor(client)
    visitor_b, info_b = _visitor(client)
    assert info_a["customer_id"] != info_b["customer_id"]
    assert info_a["access_token"] != info_b["access_token"]
    stored = db.storefront_sessions.find_one({"customer_id": info_a["customer_id"]})
    assert stored is not None and "access_token" not in stored
    assert info_a["access_token"] not in str(stored)
    assert client.get("/api/storefront/conversation", headers=visitor_a).json() == {"conversation": None}
    assert client.get("/api/conversations", headers=visitor_a).status_code == 401
    assert client.get("/api/orders", headers=visitor_a).status_code == 401
    assert client.get("/api/storefront/conversation", headers=owner_headers).status_code == 401

    account_a, _ = _account(client, "private-a@example.com")
    account_b, _ = _account(client, "private-b@example.com")
    assert client.post("/api/storefront/messages", headers=visitor_a, json={
        "text": "Anonymous message", "external_id": "guest-query-blocked-01",
    }).status_code == 401
    sent = client.post("/api/storefront/messages", headers=account_a, json={
        "text": "  I would like to ask about Test Shirt  ", "external_id": "customer-msg-one",
    })
    assert sent.status_code == 200, sent.text
    conversation = sent.json()["conversation"]
    assert conversation["channel"] == "storefront" and conversation["mode"] == "human"
    assert [message["role"] for message in conversation["messages"]] == ["customer"]
    assert conversation["messages"][0]["text"] == "I would like to ask about Test Shirt"
    assert "business_id" not in str(conversation)
    assert client.get("/api/storefront/conversation", headers=account_b).json() == {"conversation": None}
    owner_thread = client.get("/api/conversations", headers=owner_headers).json()["items"]
    assert len(owner_thread) == 1 and owner_thread[0]["id"] == conversation["id"]
    assert owner_thread[0]["channel"] == "storefront"
    assert client.post(f"/api/conversations/{conversation['id']}/handover",
                       headers=owner_headers, json={"mode": "bot"}).status_code == 409
    answered = client.post(f"/api/conversations/{conversation['id']}/messages",
                           headers=owner_headers, json={
                               "external_id": "owner-reply-one", "text": "I can help with the product.",
                           })
    assert answered.status_code == 200, answered.text
    latest = client.get("/api/storefront/conversation", headers=account_a).json()["conversation"]
    assert [row["role"] for row in latest["messages"]] == ["customer", "owner"]
    assert client.get("/api/storefront/conversation", headers=account_b).json() == {"conversation": None}
    assert db.whatsapp_outbox.count_documents({}) == 0
    assert client.get("/api/orders", headers=owner_headers).json() == []


def test_order_request_is_owner_review_only_idempotent_and_preserves_uc4_ledger(demo, monkeypatch):
    client, db, _, _demo_headers = demo
    owner_headers = _owner(client)
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "BAG-01", "name": "Canvas Bag", "price_cents": 55000, "stock_qty": 2,
    }).json()
    visitor, _session = _visitor(client)
    order = {"items": [{"product_id": product["id"], "quantity": 2}],
             "note": "Please contact me in this chat", "external_id": "product-request-one"}
    first = client.post("/api/storefront/order-requests", headers=visitor, json=order)
    assert first.status_code == 200, first.text
    summary = first.json()["conversation"]["messages"][0]["text"]
    assert "owner review required" in summary and "Canvas Bag" in summary
    assert "PKR 1,100.00" in summary
    assert "no order or payment created" in summary
    assert client.get("/api/orders", headers=owner_headers).json() == []
    assert client.get("/api/products", headers=owner_headers).json()[0]["stock_qty"] == 2
    assert db.whatsapp_outbox.count_documents({}) == 0
    replay = client.post("/api/storefront/order-requests", headers=visitor, json=order)
    assert replay.status_code == 200 and replay.json() == first.json()
    changed = {**order, "items": [{"product_id": product["id"], "quantity": 1}]}
    assert client.post("/api/storefront/order-requests", headers=visitor, json=changed).status_code == 409
    assert client.post("/api/storefront/order-requests", headers=visitor, json={
        **order, "external_id": "not-in-stock-now", "items": [{"product_id": product["id"], "quantity": 3}],
    }).status_code == 409
    assert client.post("/api/storefront/order-requests", headers=visitor, json={
        **order, "external_id": "duplicate-product", "items": [
            {"product_id": product["id"], "quantity": 1},
            {"product_id": product["id"], "quantity": 1},
        ],
    }).status_code == 409
    assert client.post("/api/storefront/order-requests", headers=visitor, json={
        **order, "external_id": "unknown-product", "items": [{"product_id": "fake", "quantity": 1}],
    }).status_code == 409
    assert client.get("/api/conversations", headers=owner_headers).json()["items"][0]["channel"] == "storefront"
    assert len(client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]["messages"]) == 1
    # A retry uses the saved request, even if the catalogue becomes temporarily
    # unavailable or prices change after the initial owner-review submission.
    monkeypatch.setattr(order_service, "list_products", lambda _owner: (_ for _ in ())
                        .throw(RuntimeError("catalogue unavailable after first request")))
    assert client.post("/api/storefront/order-requests", headers=visitor, json=order).json() == first.json()


def test_guest_order_expiry_and_owner_erasure_never_restore_old_request(demo):
    client, db, _, _demo_headers = demo
    owner_headers = _owner(client)
    product = client.post("/api/products", headers=owner_headers, json={
        "sku": "GUEST-ERASE", "name": "Guest Tote", "price_cents": 15000,
        "stock_qty": 3,
    }).json()
    visitor, session = _visitor(client)
    payload = {"items": [{"product_id": product["id"], "quantity": 1}],
               "external_id": "guest-old-request"}
    first = client.post("/api/storefront/order-requests", headers=visitor, json=payload)
    assert first.status_code == 200, first.text
    cid = first.json()["conversation"]["id"]
    erased = client.post(f"/api/conversations/{cid}/erase", headers=owner_headers,
                         json={"confirmation": "ERASE"})
    assert erased.status_code == 200, erased.text
    assert client.post("/api/storefront/order-requests", headers=visitor, json=payload).status_code == 409
    assert client.get("/api/storefront/conversation", headers=visitor).json() == {"conversation": None}
    new = client.post("/api/storefront/order-requests", headers=visitor, json={
        **payload, "external_id": "guest-new-request",
    })
    assert new.status_code == 200 and new.json()["conversation"]["id"] == cid
    db.storefront_sessions.update_one({"customer_id": session["customer_id"]}, {
        "$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=5)},
    })
    assert client.get("/api/storefront/conversation", headers=visitor).status_code == 401
    assert client.post("/api/storefront/order-requests", headers=visitor, json={
        **payload, "external_id": "new-after-expiry",
    }).status_code == 401
    assert client.post("/api/storefront/messages", headers=visitor, json={
        "text": "Anonymous request", "external_id": "expired-guest-question",
    }).status_code == 401
    assert client.get("/api/conversations", headers=visitor).status_code == 401


def test_signed_in_storefront_complaint_flags_owner_without_exposing_customer_token(demo):
    client, db, _, _headers = demo
    owner_headers = _owner(client)
    visitor, session = _visitor(client)
    account, customer_session = _account(client, "complaint-customer@example.com")
    payload = {"text": "galat item bheja hai", "external_id": "complaint-from-account"}
    assert client.post("/api/storefront/messages", headers=visitor, json=payload).status_code == 401
    sent = client.post("/api/storefront/messages", headers=account, json=payload)
    assert sent.status_code == 200, sent.text
    conversation = sent.json()["conversation"]
    complaints = client.get("/api/customer-complaints", headers=owner_headers).json()["items"]
    assert len(complaints) == 1 and complaints[0]["conversation_id"] == conversation["id"]
    assert complaints[0]["channel"] == "storefront"
    assert db.customer_complaints.count_documents({"conversation_id": conversation["id"]}) == 1
    assert client.post("/api/storefront/messages", headers=account, json=payload).status_code == 200
    assert db.customer_complaints.count_documents({"conversation_id": conversation["id"]}) == 1
    assert customer_session["access_token"] not in str(complaints)
    assert session["access_token"] not in str(complaints)


def test_storefront_disabled_when_local_demo_off(demo, monkeypatch):
    client, _db, _, _headers = demo
    _owner(client)
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    assert client.get("/api/storefront").status_code == 404
    assert client.post("/api/storefront/sessions").status_code == 404
    assert client.post("/api/storefront/messages", json={
        "text": "Hello", "external_id": "not-in-live-mode",
    }).status_code == 404


def test_guest_message_rejected_but_signed_in_retry_remains_idempotent(demo):
    client, _, _, _headers = demo
    _owner(client)
    visitor, _session = _visitor(client)
    account, _customer = _account(client, "private-retry@example.com")
    first = {"text": "Question one", "external_id": "limit-test-00"}
    assert client.post("/api/storefront/messages", headers=visitor, json=first).status_code == 401
    sent = client.post("/api/storefront/messages", headers=account, json=first)
    assert sent.status_code == 200, sent.text
    assert [row["role"] for row in sent.json()["conversation"]["messages"]] == ["customer"]
    replay = client.post("/api/storefront/messages", headers=account, json=first)
    assert replay.status_code == 200 and replay.json() == sent.json()
    assert client.post("/api/storefront/messages", headers=account, json={
        **first, "text": "Changed question",
    }).status_code == 409
