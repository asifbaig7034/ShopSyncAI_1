"""Owner privacy erasure: remove UC-3 data without touching UC-4 or Meta."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone

from backend.app.application.services import customer_service
from backend.app.core.config import get_settings


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Brand Owner", "business_name": "Test Brand",
        "email": "privacy-owner@example.com", "password": "a-private-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}, response.json()["owner"]["id"]


def _erase(client, headers, conversation_id, *, acknowledge=False):
    return client.post(f"/api/conversations/{conversation_id}/erase", headers=headers,
                       json={"confirmation": "ERASE", "acknowledge_uncertain_delivery": acknowledge})


def test_erase_owner_customer_thread_profile_complaints_without_touching_order_ledger(demo):
    client, db, _, demo_headers = demo
    headers, owner_id = _owner(client)
    phone = "923001234567"  # fictional test identity
    item = client.post("/api/products", headers=headers, json={
        "sku": "TEST-TEE", "name": "Test Tee", "price_cents": 120000, "stock_qty": 2,
    })
    assert item.status_code == 201, item.text
    saved_order = client.post("/api/orders/drafts", headers=headers, json={
        "phone": phone, "name": "Customer", "items": [{"product_id": item.json()["id"], "quantity": 1}],
        "delivery_address": "Fictional test location", "payment_method": "COD",
        "source_key": "privacy-keeps-accounting-test",
    })
    assert saved_order.status_code == 201, saved_order.text

    def send(customer, key, message):
        reply = client.post("/api/demo/messages", headers=headers, json={
            "customer_id": customer, "external_id": key, "text": message,
        })
        assert reply.status_code == 200, reply.text
        return reply.json()["conversation"]

    thread = send(phone, "complaint-old", "My parcel was damaged")
    other = send("923001234568", "another-person", "Hello")
    profile_id = thread["customer_profile_id"]
    case = db.customer_complaints.find_one({"conversation_id": thread["id"], "owner_id": owner_id})
    assert case is not None
    assert db.system_events.find_one({"event_id": case["_id"]}) is not None

    assert _erase(client, {}, thread["id"]).status_code == 401
    assert _erase(client, demo_headers, thread["id"]).status_code == 403
    assert client.post(f"/api/conversations/{thread['id']}/erase", headers=headers,
                       json={"confirmation": "NOT_ERASE"}).status_code == 422
    assert _erase(client, headers, "a" * 32).status_code == 404
    deleted = _erase(client, headers, thread["id"])
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"erased": True, "conversation_id": thread["id"]}
    assert _erase(client, headers, thread["id"]).status_code == 200  # safe retry
    assert client.get(f"/api/conversations/{thread['id']}", headers=headers).status_code == 404
    assert db.customer_profiles.find_one({"_id": profile_id}) is None
    assert db.customer_complaints.count_documents({"conversation_id": thread["id"]}) == 0
    assert db.system_events.count_documents({"event_id": case["_id"]}) == 0
    assert client.get(f"/api/conversations/{other['id']}", headers=headers).status_code == 200
    assert client.get(f"/api/orders/{saved_order.json()['id']}", headers=headers).status_code == 200

    marker = db.customer_erasure_tombstones.find_one({"_id": thread["id"]})
    assert marker["status"] == "complete" and marker["owner_id"] == owner_id
    assert "complaint-old" not in str(marker) and phone not in str(marker)
    replay = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": phone, "external_id": "complaint-old", "text": "My parcel was damaged",
    })
    assert replay.status_code == 409
    assert db.conversations.count_documents({"_id": thread["id"]}) == 0
    fresh = send(phone, "new-after-erasure", "Hello")
    assert fresh["id"] == thread["id"]
    assert len(fresh["messages"]) == 2


def test_live_erasure_blocks_queued_and_requires_explicit_ack_for_unknown_send(demo, monkeypatch):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    owner = db.owners.find_one({"email": "privacy-owner@example.com"})
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "private-test-secret-for-webhook-1234")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "private-test-verify-token-1234")
    get_settings.cache_clear()
    phone_id = "44556677"
    waba = "33445566"
    db.integration_connections.insert_one({
        "owner_id": owner_id, "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": waba, "phone_number_id": phone_id, "token_ciphertext": "test-only-not-a-token",
    })
    received = customer_service.receive_live_message(
        db, owner, "923001234567", "Hello", "wamid.old-inbound", phone_number_id=phone_id,
        received_at=datetime.now(timezone.utc),
    )
    cid = received["id"]
    assert _erase(client, headers, cid).status_code == 409
    assert db.conversations.find_one({"_id": cid}) is not None
    job = db.whatsapp_outbox.find_one({"conversation_id": cid})
    db.whatsapp_outbox.update_one({"_id": job["_id"]}, {"$set": {"status": "sending"}})
    assert _erase(client, headers, cid, acknowledge=True).status_code == 409
    db.whatsapp_outbox.update_one({"_id": job["_id"]}, {"$set": {"status": "uncertain"}})
    db.conversations.update_one({"_id": cid}, {"$set": {"messages.1.delivery_status": "uncertain"}})
    denied = _erase(client, headers, cid)
    assert denied.status_code == 409 and "uncertain delivery" in denied.text
    erased = _erase(client, headers, cid, acknowledge=True)
    assert erased.status_code == 200, erased.text
    assert db.whatsapp_outbox.count_documents({"conversation_id": cid}) == 0
    assert db.conversations.find_one({"_id": cid}) is None

    def signed_post(external_id):
        payload = {"object": "whatsapp_business_account", "entry": [{
            "id": waba, "changes": [{"field": "messages", "value": {
                "messaging_product": "whatsapp", "metadata": {"phone_number_id": phone_id},
                "messages": [{"id": external_id, "from": "923001234567", "type": "text",
                              "text": {"body": "Hello"},
                              "timestamp": str(int(datetime.now(timezone.utc).timestamp()))}],
            }}],
        }]}
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(b"private-test-secret-for-webhook-1234", body, hashlib.sha256).hexdigest()
        return client.post("/api/webhooks/whatsapp", content=body,
                           headers={"content-type": "application/json",
                                    "X-Hub-Signature-256": "sha256=" + signature})

    replay = signed_post("wamid.old-inbound")
    assert replay.status_code == 200, replay.text
    assert db.conversations.find_one({"_id": cid}) is None
    fresh = signed_post("wamid.new-inbound")
    assert fresh.status_code == 200, fresh.text
    assert db.conversations.find_one({"_id": cid}) is not None
