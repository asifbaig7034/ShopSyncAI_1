"""Opted-in website draft -> approved Meta template -> signed exact decision."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
from cryptography.fernet import Fernet

from backend.app.application.services import customer_service, order_service, whatsapp_delivery
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whatsapp

PHONE = "923001234567"
PHONE_ID = "44556677"
WABA_ID = "33445566"
SECRET = "test-only-signing-secret-for-confirmation"


def _shop(demo, monkeypatch, *, price=100_000):
    client, db, _sample, _headers = demo
    owner_response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Canvas Shop",
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    assert owner_response.status_code == 201, owner_response.text
    owner = db.owners.find_one({"singleton_key": "primary_owner", "demo": False})
    product = client.post("/api/products", headers={
        "Authorization": "Bearer " + owner_response.json()["access_token"],
    }, json={"sku": "WA-CANVAS-BAG", "name": "Canvas bag", "price_cents": price,
             "stock_qty": 2})
    assert product.status_code == 201, product.text
    visitor = client.post("/api/storefront/sessions")
    assert visitor.status_code == 201, visitor.text
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "test-verify-token-for-orders")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    monkeypatch.setenv("WHATSAPP_ORDER_TEMPLATE_NAME", "shopsync_order_confirmation")
    get_settings.cache_clear()
    db.integration_connections.insert_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": WABA_ID, "phone_number_id": PHONE_ID,
        "token_ciphertext": Fernet(key).encrypt(b"fake-meta-token").decode(),
        "verified_at": "2026-01-01T00:00:00+00:00",
    })
    return client, db, owner, product.json()["id"], {
        "Authorization": "Bearer " + visitor.json()["access_token"],
    }


def _web_order(client, visitor, product_id, *, external_id, consent,
               payment_preference="cash_on_delivery"):
    return client.post("/api/storefront/order-requests", headers=visitor, json={
        "items": [{"product_id": product_id, "quantity": 1}],
        "external_id": external_id, "contact_phone": "+" + PHONE,
        "delivery_address": "Test Street, Lahore", "payment_preference": payment_preference,
        "whatsapp_confirmation_opt_in": consent,
    })


def _signed_webhook(client, order_id, *, sender=PHONE, context="wamid.template-1",
                    payload=True, word="YES", event="wamid.in-order-1"):
    message = {"id": event, "from": sender, "context": {"id": context},
               "timestamp": str(int(datetime.now(timezone.utc).timestamp()))}
    if payload:
        message.update({"type": "button", "button": {
            "text": word, "payload": f"ORDER:{order_id}:{word}"}})
    else:
        message.update({"type": "text", "text": {"body": word}})
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{
        "id": WABA_ID, "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": PHONE_ID}, "messages": [message],
        }}],
    }]}, separators=(",", ":")).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/api/webhooks/whatsapp", content=body, headers={
        "content-type": "application/json", "x-hub-signature-256": "sha256=" + signature,
    })


def test_opt_in_template_and_signed_context_only_book_one_sale(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    assert _web_order(client, visitor, product_id,
                      external_id="web-no-consent-0001", consent=False).status_code == 200
    assert not order_service.service_for_owner(owner).list_orders()
    assert db.storefront_order_prompts.count_documents({}) == 0
    monkeypatch.setenv("WHATSAPP_ORDER_TEMPLATE_NAME", "")
    get_settings.cache_clear()
    unavailable = _web_order(client, visitor, product_id,
                             external_id="consent-but-no-template", consent=True)
    assert unavailable.status_code == 200
    assert "No message was sent" in unavailable.text
    assert not order_service.service_for_owner(owner).list_orders()
    monkeypatch.setenv("WHATSAPP_ORDER_TEMPLATE_NAME", "shopsync_order_confirmation")
    get_settings.cache_clear()

    submitted = _web_order(client, visitor, product_id,
                           external_id="web-consented-0001", consent=True)
    assert submitted.status_code == 200, submitted.text
    order = order_service.service_for_owner(owner).list_orders()[0]
    order_id = order["id"]
    assert order["status"] == "DRAFT" and order["channel"] == "storefront"
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "queued"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert _web_order(client, visitor, product_id,
                      external_id="web-consented-0001", consent=True).status_code == 200
    assert len(order_service.service_for_owner(owner).list_orders()) == 1

    calls = []
    def send_template(**kwargs):
        calls.append(kwargs)
        return "wamid.template-1"
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", send_template)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert calls[0]["recipient"] == PHONE and calls[0]["order_id"] == order_id
    assert "Canvas bag x 1" in calls[0]["items_summary"]
    assert calls[0]["total_text"] == "PKR 1,000.00"
    assert calls[0]["delivery_address"] == "Test Street, Lahore | Payment: Cash on delivery"
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "accepted"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert _signed_webhook(client, order_id, sender="923009999999",
                           event="wamid.wrong-sender").status_code == 200
    assert _signed_webhook(client, order_id, context="wamid.unrelated",
                           event="wamid.wrong-context").status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"
    # Plain YES has no context and cannot target an arbitrary order.
    plain = {"id": "wamid.uncontextualized", "from": PHONE, "type": "text",
             "text": {"body": "YES"}, "timestamp": str(int(datetime.now(timezone.utc).timestamp()))}
    plain_payload = {"object": "whatsapp_business_account", "entry": [{"id": WABA_ID,
        "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": PHONE_ID}, "messages": [plain],
        }}]}]}
    raw = json.dumps(plain_payload).encode()
    digest = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    assert client.post("/api/webhooks/whatsapp", content=raw, headers={
        "x-hub-signature-256": "sha256=" + digest,
    }).status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"
    # The same plain YES is safe when sent as Reply to this exact template.
    assert _signed_webhook(client, order_id, payload=False, word="YES",
                           event="wamid.order-yes").status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "CONFIRMED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 1
    assert _signed_webhook(client, order_id, payload=False, word="YES",
                           event="wamid.order-yes").status_code == 200
    assert order_service.list_products(owner)[0]["stock_qty"] == 1
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "confirmed"


def test_queued_old_quote_still_shows_selected_bank_transfer_before_yes(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    response = _web_order(client, visitor, product_id,
                          external_id="bank-transfer-template-01", consent=True,
                          payment_preference="bank_transfer")
    assert response.status_code == 200, response.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    # Already queued prompts from an older app version have no displayed
    # address. They must still show the payment choice before customer consent.
    db.storefront_order_prompts.update_one({"_id": order_id},
                                          {"$unset": {"displayed_address": ""}})
    calls = []
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **kwargs: calls.append(kwargs) or "wamid.bank-test")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert calls[0]["delivery_address"] == "Test Street, Lahore | Payment: Bank transfer"
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"


def test_replacing_customer_draft_invalidates_a_late_signed_yes(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    assert _web_order(client, visitor, product_id,
                      external_id="old-accepted-quote-01", consent=True).status_code == 200
    old_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    replaced = client.patch(f"/api/storefront/orders/{old_id}/draft", headers=visitor, json={
        "items": [{"product_id": product_id, "quantity": 2}],
        "delivery_address": "Other Street, Lahore",
        "payment_preference": "bank_transfer",
        "external_id": "new-accepted-quote-01",
        "whatsapp_confirmation_opt_in": True,
    })
    assert replaced.status_code == 200, replaced.text
    new_id = replaced.json()["order"]["id"]
    assert new_id != old_id
    assert _signed_webhook(client, old_id, event="wamid.late-old-yes").status_code == 200
    assert order_service.service_for_owner(owner).get_order(old_id)["status"] == "CANCELLED"
    assert order_service.service_for_owner(owner).get_order(new_id)["status"] == "DRAFT"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2


def test_uncertain_send_stays_unconfirmed_and_is_not_blindly_retried(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    assert _web_order(client, visitor, product_id,
                      external_id="uncertain-template-01", consent=True).status_code == 200
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    def unknown(**_kwargs):
        raise whatsapp.MetaOutcomeUncertain()
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", unknown)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "uncertain"
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert _signed_webhook(client, order_id).status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2


def test_out_of_order_template_receipt_cannot_undo_verified_delivery(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    assert _web_order(client, visitor, product_id,
                      external_id="receipt-ordering-01", consent=True).status_code == 200
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: "wamid.receipt-ordering-01")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    from backend.app.application.services import storefront_order_confirmation as confirmation
    args = (db, str(owner["_id"]), PHONE_ID, "wamid.receipt-ordering-01")
    confirmation.record_template_receipt(*args, "delivered")
    confirmation.record_template_receipt(*args, "failed")
    prompt = db.storefront_order_prompts.find_one({"_id": order_id})
    assert prompt["status"] == "accepted" and prompt["delivery_status"] == "delivered"
    confirmation.record_template_receipt(*args, "read")
    confirmation.record_template_receipt(*args, "delivered")
    prompt = db.storefront_order_prompts.find_one({"_id": order_id})
    assert prompt["status"] == "accepted" and prompt["delivery_status"] == "read"


def test_signed_website_yes_still_reaches_customer_during_owner_takeover(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    assert _web_order(client, visitor, product_id,
                      external_id="human-then-yes-1", consent=True).status_code == 200
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, payload=False, word="human",
                           event="wamid.human-request").status_code == 200
    cid = customer_service._id(str(owner["_id"]), PHONE, f"whatsapp:{PHONE_ID}")
    assert db.conversations.find_one({"_id": cid})["mode"] == "human"
    assert _signed_webhook(client, order_id, event="wamid.human-mode-yes").status_code == 200
    doc = db.conversations.find_one({"_id": cid})
    assert doc["mode"] == "human"
    assert doc["messages"][-1]["role"] == "system"
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "CONFIRMED"
    sent = []
    def send_text(**kwargs):
        sent.append(kwargs)
        return f"wamid.reply-human-mode-{len(sent)}"
    monkeypatch.setattr(whatsapp, "send_text_message", send_text)
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) >= 1
    job = db.whatsapp_outbox.find_one({"_id": f"wa:{cid}:{doc['messages'][-1]['id']}"})
    assert job["status"] in ("accepted", "sent", "delivered", "read")
    assert sent and sent[-1]["recipient"] == PHONE


def test_template_payload_contains_reference_and_quick_reply_buttons(monkeypatch):
    sent = []
    class FakeMeta:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def post(self, url, *, json, headers):
            sent.append((url, json, headers))
            return httpx.Response(200, json={"messages": [{"id": "wamid.fake-meta"}]})
    monkeypatch.setattr(whatsapp, "_meta_client", FakeMeta)
    assert whatsapp.send_order_confirmation_template(
        version="v26.0", phone_number_id=PHONE_ID, access_token="fake-token",
        recipient=PHONE, template_name="shopsync_order_confirmation",
        language="en_US", order_id="A" * 16,
        items_summary="Canvas bag x 1", total_text="PKR 1,000.00",
        delivery_address="Test Street, Lahore",
    ) == "wamid.fake-meta"
    payload = sent[0][1]
    assert payload["type"] == "template" and payload["to"] == PHONE
    assert [part["text"] for part in payload["template"]["components"][0]["parameters"]] == [
        "A" * 16, "Canvas bag x 1", "PKR 1,000.00", "Test Street, Lahore",
    ]
    assert [row["parameters"][0]["payload"] for row in payload["template"]["components"][1:]] == [
        "ORDER:" + "A" * 16 + ":YES", "ORDER:" + "A" * 16 + ":NO",
    ]


def test_signed_high_risk_reply_waits_for_owner_then_updates_private_web_status(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch, price=2_500_000)
    submitted = _web_order(client, visitor, product_id,
                           external_id="high-risk-wa-order", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, payload=True,
                           event="wamid.higher-risk").status_code == 200
    pending = order_service.service_for_owner(owner).get_order(order_id)
    assert pending["status"] == "RISK_HOLD" and pending["risk_score"] >= 50
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "risk_hold"
    owner_session = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    assert owner_session.status_code == 200, owner_session.text
    owner_headers = {"Authorization": "Bearer " + owner_session.json()["access_token"]}
    from backend.app.application.services import storefront_order_confirmation as confirmation
    original_note = confirmation._web_note
    with monkeypatch.context() as broken_note:
        broken_note.setattr(confirmation, "_web_note",
                             lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("fake Mongo pause")))
        interrupted = client.post(f"/api/orders/{order_id}/risk-decision", headers=owner_headers,
                                  json={"approve": True, "reason": "Verified unusual total"})
        assert interrupted.status_code == 503
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "CONFIRMED"
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "risk_hold"
    assert confirmation._web_note is original_note
    decision = client.post(f"/api/orders/{order_id}/risk-decision", headers=owner_headers,
                           json={"approve": True, "reason": "Verified unusual total"})
    assert decision.status_code == 200, decision.text
    assert decision.json()["status"] == "CONFIRMED"
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_confirmed"
    web_id = submitted.json()["conversation"]["id"]
    web_owner = client.get(f"/api/conversations/{web_id}", headers=owner_headers)
    assert web_owner.status_code == 200
    assert web_owner.json()["conversation"]["mode"] == "bot"
    listing = client.get("/api/conversations", headers=owner_headers).json()["items"]
    web_preview = next(row for row in listing if row["id"] == web_id)
    assert web_preview["pending_customer_queries"] == 0
    assert order_service.list_products(owner)[0]["stock_qty"] == 1
    thread = client.get("/api/storefront/conversation", headers=visitor)
    assert thread.status_code == 200
    assert any("approved by the owner" in msg["text"] for msg in thread.json()["conversation"]["messages"])
    assert client.post(f"/api/orders/{order_id}/risk-decision", headers=owner_headers,
                       json={"approve": True, "reason": "Verified unusual total"}).status_code == 200
    assert order_service.list_products(owner)[0]["stock_qty"] == 1


def test_prepared_draft_never_sends_before_immutable_web_inbound(demo, monkeypatch):
    import pytest
    from backend.app.application.services import customer_service, storefront_service
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    guest = storefront_service.guest_for_token(db, visitor["Authorization"].removeprefix("Bearer "))
    body = {"items": [{"product_id": product_id, "quantity": 1}],
            "external_id": "half-written-request-01", "contact_phone": "+" + PHONE,
            "delivery_address": "Test Street, Lahore", "payment_preference": "cash_on_delivery",
            "whatsapp_confirmation_opt_in": True}
    with monkeypatch.context() as altered:
        def fail_append(*_args, **_kwargs):
            raise RuntimeError("simulated Mongo inbound interruption")
        altered.setattr(customer_service, "_append", fail_append)
        with pytest.raises(RuntimeError):
            storefront_service.request_order(db, guest, body["items"], "", body["external_id"],
                contact_phone=body["contact_phone"], delivery_address=body["delivery_address"],
                payment_preference=body["payment_preference"], whatsapp_confirmation_opt_in=True)
    prompt = db.storefront_order_prompts.find_one({})
    assert prompt["status"] == "prepared"
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("never send orphan")))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 0
    assert client.post("/api/storefront/order-requests", headers=visitor, json=body).status_code == 200
    assert db.storefront_order_prompts.find_one({})["status"] == "queued"


def test_owner_rejects_high_risk_without_sale_and_guest_reads_outcome(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch, price=2_500_000)
    response = _web_order(client, visitor, product_id,
                          external_id="high-risk-to-reject", consent=True)
    assert response.status_code == 200, response.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, event="wamid.reject-risk-1").status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "RISK_HOLD"
    auth = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    assert auth.status_code == 200, auth.text
    headers = {"Authorization": "Bearer " + auth.json()["access_token"]}
    decided = client.post(f"/api/orders/{order_id}/risk-decision", headers=headers,
                          json={"approve": False, "reason": "Unable to verify high-value order"})
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "REJECTED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_rejected"
    assert any("rejected after owner review" in row["text"] for row in
               client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]["messages"])


def test_disabled_customer_agent_never_sends_or_books_pending_signed_reply(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    db.owners.update_one({"_id": owner["_id"]},
                         {"$set": {"agent_settings.customer_commerce": False}})
    first = _web_order(client, visitor, product_id,
                       external_id="disabled-before-request", consent=True)
    assert first.status_code == 200, first.text
    assert db.storefront_order_prompts.count_documents({}) == 0
    assert order_service.service_for_owner(owner).list_orders() == []
    db.owners.update_one({"_id": owner["_id"]},
                         {"$set": {"agent_settings.customer_commerce": True}})
    second = _web_order(client, visitor, product_id,
                        external_id="disabled-after-request", consent=True)
    assert second.status_code == 200, second.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    db.owners.update_one({"_id": owner["_id"]},
                         {"$set": {"agent_settings.customer_commerce": False}})
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_: (_ for _ in ()).throw(AssertionError("disabled agent sent template")))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.storefront_order_prompts.find_one({"_id": order_id})["safe_error"] == "customer_commerce_disabled"
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"

    db.owners.update_one({"_id": owner["_id"]},
                         {"$set": {"agent_settings.customer_commerce": True}})
    accepted = _web_order(client, visitor, product_id,
                          external_id="disabled-after-accepted", consent=True)
    assert accepted.status_code == 200, accepted.text
    next_id = next(order["id"] for order in order_service.service_for_owner(owner).list_orders()
                   if order["id"] != order_id)
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert db.storefront_order_prompts.find_one({"_id": next_id})["status"] == "accepted"
    db.owners.update_one({"_id": owner["_id"]},
                         {"$set": {"agent_settings.customer_commerce": False}})
    assert _signed_webhook(client, next_id, event="wamid.disabled-agent").status_code == 200
    assert db.storefront_order_prompts.find_one({"_id": next_id})["status"] == "agent_disabled"
    assert order_service.service_for_owner(owner).get_order(next_id)["status"] == "DRAFT"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert _signed_webhook(client, next_id, event="wamid.disabled-agent").status_code == 200
    assert order_service.list_products(owner)[0]["stock_qty"] == 2


def test_changed_catalogue_quote_prevents_template_send(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    submitted = _web_order(client, visitor, product_id,
                           external_id="price-changed-before-template", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    order_service.service_for_owner(owner).update_product_price(
        product_id, new_price_cents=125_000, expected_price_cents=100_000)
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_: (_ for _ in ()).throw(AssertionError("stale quote sent")))
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    prompt = db.storefront_order_prompts.find_one({"_id": order_id})
    assert prompt["status"] == "failed" and prompt["safe_error"] == "quoted_order_changed"
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"


def test_owner_order_review_does_not_clear_newer_customer_complaint(demo, monkeypatch):
    client, db, owner, product_id, _visitor = _shop(demo, monkeypatch, price=2_500_000)
    account = client.post("/api/storefront/accounts/signup", json={
        "name": "Sara Customer", "email": "sara-wa@example.com",
        "password": "sample-customer-password-123",
    })
    assert account.status_code == 201, account.text
    customer_headers = {"Authorization": "Bearer " + account.json()["access_token"]}
    submitted = _web_order(client, customer_headers, product_id,
                           external_id="account-risk-with-complaint", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, event="wamid.order-hold-complaint").status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "RISK_HOLD"
    complaint = client.post("/api/storefront/assistant/messages", headers=customer_headers, json={
        "kind": "complaint", "text": "The parcel I received is damaged",
        "external_id": "customer-complaint-after-risk-001",
    })
    assert complaint.status_code == 200, complaint.text
    web_id = submitted.json()["conversation"]["id"]
    assert db.conversations.find_one({"_id": web_id})["handover_reason"] == "Order confirmation needs owner review"
    owner_session = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    owner_headers = {"Authorization": "Bearer " + owner_session.json()["access_token"]}
    reviewed = client.post(f"/api/orders/{order_id}/risk-decision", headers=owner_headers,
                           json={"approve": False, "reason": "Unverifiable address"})
    assert reviewed.status_code == 200, reviewed.text
    doc = db.conversations.find_one({"_id": web_id})
    assert doc["mode"] == "human" and doc["handover_reason"] == "Order confirmation needs owner review"
    listing = client.get("/api/conversations", headers=owner_headers).json()["items"]
    preview = next(row for row in listing if row["id"] == web_id)
    assert preview["pending_customer_queries"] >= 1
    assert preview["last_customer_query"]["text"] == "The parcel I received is damaged"


def test_owner_cannot_force_confirm_website_draft_and_cancelled_yes_is_safe(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    submitted = _web_order(client, visitor, product_id,
                           external_id="cannot-force-confirm-wa", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    session = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    headers = {"Authorization": "Bearer " + session.json()["access_token"]}
    assert client.post(f"/api/orders/{order_id}/confirm", headers=headers).status_code == 409
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "DRAFT"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2

    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    cancelled = client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    assert db.storefront_order_prompts.find_one({"_id": order_id})["status"] == "owner_cancelled"
    assert _signed_webhook(client, order_id, event="wamid.yes-after-owner-cancel").status_code == 200
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "CANCELLED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    own_thread = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]
    assert any("was cancelled" in message["text"] for message in own_thread["messages"])
    outsider = client.post("/api/storefront/sessions").json()
    other_thread = client.get("/api/storefront/conversation", headers={
        "Authorization": "Bearer " + outsider["access_token"],
    })
    assert other_thread.status_code == 200
    assert other_thread.json()["conversation"] is None


def test_owner_ship_and_return_updates_are_private_and_replay_safe(demo, monkeypatch):
    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    submitted = _web_order(client, visitor, product_id,
                           external_id="owner-ship-return-wa", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, event="wamid.yes-for-shipping").status_code == 200
    session = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    headers = {"Authorization": "Bearer " + session.json()["access_token"]}
    shipped = client.post(f"/api/orders/{order_id}/ship", headers=headers)
    assert shipped.status_code == 200, shipped.text
    assert client.post(f"/api/orders/{order_id}/ship", headers=headers).status_code == 200
    requested = client.post(f"/api/orders/{order_id}/returns", headers=headers,
                            json={"kind": "RETURN", "reason": "The bag is damaged"})
    assert requested.status_code == 201, requested.text
    request_id = requested.json()["return_request"]["id"]
    approved = client.post(f"/api/returns/{request_id}/decision", headers=headers,
                           json={"approve": True, "reason": "Return approved"})
    assert approved.status_code == 200, approved.text
    inspected = client.post(f"/api/returns/{request_id}/inspect", headers=headers,
                            json={"accept": True, "reason": "Item received"})
    assert inspected.status_code == 200, inspected.text
    rows = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]["messages"]
    for fragment in ("marked shipped", "return request was recorded", "approved the return",
                     "returned item was accepted"):
        assert sum(fragment in message["text"] for message in rows) == 1, fragment
    assert order_service.list_products(owner)[0]["stock_qty"] == 2


def test_approved_owner_chat_shipment_repairs_customer_status_on_retry(demo, monkeypatch):
    from bson import ObjectId
    from backend.app.application.services import storefront_order_confirmation as confirmation

    client, db, owner, product_id, visitor = _shop(demo, monkeypatch)
    submitted = _web_order(client, visitor, product_id,
                           external_id="owner-chat-ship-website", consent=True)
    assert submitted.status_code == 200, submitted.text
    order_id = order_service.service_for_owner(owner).list_orders()[0]["id"]
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template", lambda **_: "wamid.template-1")
    assert whatsapp_delivery.process_pending_messages(db, get_settings()) == 1
    assert _signed_webhook(client, order_id, event="wamid.owner-chat-shipment").status_code == 200
    session = client.post("/api/account/login", json={
        "email": "wa-order@example.com", "password": "only-a-fake-password-123",
    })
    headers = {"Authorization": "Bearer " + session.json()["access_token"]}
    proposal = client.post("/api/owner/chat", headers=headers,
                           json={"message": f"Ship order {order_id}"})
    assert proposal.status_code == 200 and proposal.json()["approval_request_id"], proposal.text
    approval_id = proposal.json()["approval_request_id"]
    endpoint = f"/api/owner/chat/approvals/{approval_id}/decision"
    original = confirmation.record_owner_order_action
    with monkeypatch.context() as interrupted:
        interrupted.setattr(confirmation, "record_owner_order_action",
                            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("fake Mongo interruption")))
        failed = client.post(endpoint, headers=headers, json={"decision": "approve"})
        assert failed.status_code == 503
    assert confirmation.record_owner_order_action is original
    assert order_service.service_for_owner(owner).get_order(order_id)["status"] == "SHIPPED"
    db.approval_requests.update_one({"_id": ObjectId(approval_id)}, {"$set": {
        "processing_started_at": datetime.now(timezone.utc) - timedelta(minutes=3),
    }})
    recovered = client.post(endpoint, headers=headers, json={"decision": "approve"})
    assert recovered.status_code == 200 and recovered.json()["status"] == "completed", recovered.text
    notes = client.get("/api/storefront/conversation", headers=visitor).json()["conversation"]["messages"]
    assert sum("marked shipped" in message["text"] for message in notes) == 1
    assert sum(event["event"] == "order_shipped" for event in
               client.get("/api/audit", headers=headers).json()) == 1
