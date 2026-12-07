"""A signed WhatsApp customer may read only their own UC-4 order status."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import json

import pytest
from cryptography.fernet import Fernet

from backend.app.application.services import order_service
from backend.app.application.services.order_engine.db import connect
from backend.app.core.config import get_settings


def test_live_status_reads_only_matching_customer_and_never_queues_sqlite_whatsapp(demo, monkeypatch):
    client, db, _sample, _headers = demo
    result = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Shop Brand",
        "email": "uc3-status-owner@example.com", "password": "a-private-password-123",
    })
    assert result.status_code == 201, result.text
    token = {"Authorization": "Bearer " + result.json()["access_token"]}
    owner = db.owners.find_one({"email": "uc3-status-owner@example.com"})
    item = client.post("/api/products", headers=token, json={
        "sku": "TEE-01", "name": "Cotton Tee", "price_cents": 150_000, "stock_qty": 3,
    })
    assert item.status_code == 201, item.text
    created = client.post("/api/orders/drafts", headers=token, json={
        "phone": "923001234567", "name": "Buyer",
        "items": [{"product_id": item.json()["id"], "quantity": 1}],
        "delivery_address": "Private customer address", "payment_method": "COD",
        "source_key": "uc3-live-status-seed",
    })
    assert created.status_code == 201, created.text
    order_id = created.json()["id"]
    confirmed = client.post(f"/api/orders/{order_id}/confirm", headers=token)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "CONFIRMED"

    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    reply = order_service.lookup_live_order_status(owner, "923001234567", f"STATUS {order_id}")
    assert order_id in reply and "confirmed" in reply
    assert "Private customer address" not in reply
    assert "تصدیق شدہ" in order_service.lookup_live_order_status(
        owner, "923001234567", f"STATUS {order_id}", "ur"
    )
    assert "tasdeeq ho chuka" in order_service.lookup_live_order_status(
        owner, "923001234567", f"STATUS {order_id}", "roman_ur"
    )
    with pytest.raises(order_service.OrderError, match="Order not found") as other_customer:
        order_service.lookup_live_order_status(owner, "923009999999", f"STATUS {order_id}")
    assert other_customer.value.status == 404
    with pytest.raises(order_service.OrderError, match="Order not found") as nonexistent:
        order_service.lookup_live_order_status(owner, "923001234567", "STATUS ABCDABCDABCDABCD")
    assert nonexistent.value.status == 404
    with pytest.raises(order_service.OrderError, match="verified customer phone"):
        order_service.lookup_live_order_status(owner, "PK.Bsuid123", f"STATUS {order_id}")
    with pytest.raises(order_service.OrderError, match="Use STATUS ORDER_ID"):
        order_service.lookup_live_order_status(owner, "923001234567", "STATUS something-else")

    # Queries cannot change stock, orders, audit, or enqueue a second sender.
    assert client.get("/api/products", headers=token).json()[0]["stock_qty"] == 2
    with closing(connect()) as ledger:
        assert ledger.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
        assert ledger.execute("SELECT COUNT(*) FROM inbound_messages").fetchone()[0] == 0
        assert ledger.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1

    # The actual HTTP entry point is the signed Meta webhook; a replay must
    # neither create a second reply nor touch UC-4's order/WhatsApp outbox.
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode("ascii"))
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "uc3-status-private-verify-token")
    app_secret = "uc3-status-fake-meta-app-secret"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", app_secret)
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": "33445566", "phone_number_id": "44556677",
        "token_ciphertext": Fernet(key).encrypt(b"synthetic-meta-token").decode("ascii"),
        "verified_at": datetime.now(timezone.utc).isoformat(),
    })
    payload = {"object": "whatsapp_business_account", "entry": [{
        "id": "33445566", "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "44556677"}, "messages": [{
                "id": "wamid.status-order-1", "from": "923001234567",
                "timestamp": str(int(datetime.now(timezone.utc).timestamp())),
                "type": "text", "text": {"body": f"STATUS {order_id}"},
            }],
        }}],
    }]}
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    headers = {"X-Hub-Signature-256": "sha256=" + signature,
               "Content-Type": "application/json"}
    first = client.post("/api/webhooks/whatsapp", content=body, headers=headers)
    assert first.status_code == 200, first.text
    replay = client.post("/api/webhooks/whatsapp", content=body, headers=headers)
    assert replay.status_code == 200, replay.text
    conversation = db.conversations.find_one({"owner_id": str(owner["_id"]),
                                               "channel": "whatsapp",
                                               "customer_id": "923001234567"})
    assert [message["role"] for message in conversation["messages"]] == ["customer", "assistant"]
    assert conversation["messages"][1]["delivery_status"] == "queued"
    assert order_id in conversation["messages"][1]["text"]
    assert "Private customer address" not in conversation["messages"][1]["text"]
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 1
    with closing(connect()) as ledger:
        assert ledger.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
        assert ledger.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1

    # An unsigned request cannot look up an order or create a conversation.
    wrong_customer = json.loads(body)
    wrong_customer["entry"][0]["changes"][0]["value"]["messages"][0].update({
        "id": "wamid.status-order-2", "from": "923009999999",
    })
    wrong_body = json.dumps(wrong_customer, separators=(",", ":")).encode("utf-8")
    invalid_signature = client.post("/api/webhooks/whatsapp", content=wrong_body,
                                    headers=headers)
    assert invalid_signature.status_code == 403
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 1

    # A correctly signed message from another customer receives only a generic
    # not-found response; it must never expose the matching owner's order.
    wrong_headers = {**headers, "X-Hub-Signature-256": "sha256=" + hmac.new(
        app_secret.encode("utf-8"), wrong_body, hashlib.sha256).hexdigest()}
    other = client.post("/api/webhooks/whatsapp", content=wrong_body,
                        headers=wrong_headers)
    assert other.status_code == 200, other.text
    other_conversation = db.conversations.find_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp",
        "customer_id": "923009999999",
    })
    assert [message["role"] for message in other_conversation["messages"]] == [
        "customer", "assistant"]
    assert other_conversation["messages"][1]["text"] == "Order not found."
    assert db.whatsapp_outbox.count_documents({"owner_id": str(owner["_id"])}) == 2
    with closing(connect()) as ledger:
        assert ledger.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
        assert ledger.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


def test_live_status_requires_feature_enabled_and_real_owner(demo, monkeypatch):
    _client, db, _sample, _headers = demo
    demo_owner = db.owners.find_one({"email": "owner@shopsync.local"})
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    with pytest.raises(order_service.OrderError, match="disabled"):
        order_service.lookup_live_order_status(demo_owner, "923001234567", "STATUS ABCDABCDABCDABCD")
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    with pytest.raises(PermissionError, match="real signed-in"):
        order_service.lookup_live_order_status(demo_owner, "923001234567", "STATUS ABCDABCDABCDABCD")
