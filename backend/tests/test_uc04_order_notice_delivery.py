"""UC-4 notices must never send simulator rows or cross an owner/Meta boundary."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from backend.app.application.services import (
    customer_service, storefront_order_confirmation, whatsapp_delivery,
)
from backend.app.application.services.order_engine import db as ledger, service
from backend.app.application.services.order_engine.whatsapp_outbox import (
    bridge_due_order_notices, queue_live_order_notice, register_verified_order,
    sync_order_notice_status,
)
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import whatsapp


PHONE = "923001234567"
PHONE_ID = "44556677"


def _setup(demo, monkeypatch):
    client, db, _, _headers = demo
    created = client.post("/api/account/signup", json={
        "name": "Test Owner", "business_name": "Test Shop",
        "email": "uc4-notice@example.com", "password": "test-only-password-123456",
    })
    assert created.status_code == 201
    owner = db.owners.find_one({"email": "uc4-notice@example.com"})
    key = Fernet.generate_key()
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    connection = {
        "owner_id": str(owner["_id"]), "channel": "whatsapp",
        "status": "meta_read_verified", "waba_id": "33445566",
        "phone_number_id": PHONE_ID,
        "token_ciphertext": Fernet(key).encrypt(b"fake-meta-token").decode(),
    }
    db.integration_connections.insert_one(connection)
    ledger.initialize()
    product = service.add_product("UC4-NOTICE", "Notice bag", 1000, 10)
    return db, owner, connection, product


def _signed_order(db, owner, product, *, external_id="wamid.order-1", phone=PHONE):
    text = "ORDER UC4-NOTICE 1 | Test Street | COD"
    customer_service.receive_live_message(
        db, owner, phone, text, external_id, phone_number_id=PHONE_ID,
        received_at=datetime.now(timezone.utc),
    )
    cid = customer_service._id(str(owner["_id"]), phone, f"whatsapp:{PHONE_ID}")
    inbound_id = customer_service._message_id(cid, external_id, "customer")
    with closing(ledger.connect()) as sqlite:
        created = sqlite.execute("SELECT id FROM orders WHERE source_key=?",
                                 ("chat:" + inbound_id,)).fetchone()
        assert created is not None, "Signed live ORDER must create a real UC-4 draft"
        assert sqlite.execute("SELECT 1 FROM verified_whatsapp_orders WHERE order_id=?",
                              (created["id"],)).fetchone(), "Live ORDER must bind its signed sender"
    order = service.get_order(created["id"])
    assert order["items"][0]["product_id"] == product["id"]
    register_verified_order(db, owner, order["id"], recipient=phone,
                            phone_number_id=PHONE_ID, external_id=external_id)
    return order


def _notice(order, text="Order confirmed"):
    with ledger.transaction() as sqlite:
        # This mirrors order_engine.queue_message(..., order_id=order['id']).
        sqlite.execute(
            "INSERT INTO outbox (id,phone,body,status,next_attempt_at,created_at,order_id) "
            "VALUES (?,?,?,?,?,?,?)",
            ("A" * 16, PHONE, text, "PENDING", service.now(), service.now(), order["id"]),
        )


def _row():
    with closing(ledger.connect()) as sqlite:
        return dict(sqlite.execute("SELECT * FROM outbox WHERE id=?", ("A" * 16,)).fetchone())


def test_only_signed_order_notice_bridges_and_receipt_updates_ledger(demo, monkeypatch):
    db, owner, _, product = _setup(demo, monkeypatch)
    order = _signed_order(db, owner, product)
    with ledger.transaction() as sqlite:
        sqlite.execute(
            "INSERT INTO outbox(id,phone,body,status,next_attempt_at,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("B" * 16, PHONE, "local simulator only", "PENDING", service.now(), service.now()),
        )
    _notice(order)
    assert bridge_due_order_notices(db) == 1
    assert _row()["status"] == "QUEUED"
    job = db.whatsapp_outbox.find_one({"message_id": "uc4-order-" + "A" * 16})
    assert job["owner_id"] == str(owner["_id"])
    assert job["recipient"] == PHONE and job["phone_number_id"] == PHONE_ID
    with ledger.transaction() as sqlite:
        sqlite.execute("UPDATE outbox SET status='PENDING' WHERE id=?", ("A" * 16,))
    assert bridge_due_order_notices(db) == 1
    assert db.whatsapp_outbox.count_documents({"message_id": job["message_id"]}) == 1
    assert _row()["status"] == "QUEUED"
    # The signed ORDER also queues a separate order-summary reply. Meta issues
    # a distinct provider ID for each POST; using the same stub ID for both
    # would make a receipt ambiguous and reconcile the wrong message.
    monkeypatch.setattr(
        whatsapp, "send_text_message",
        lambda **kwargs: ("wamid.uc4-delivered" if kwargs["text"] == "Order confirmed"
                          else "wamid.order-summary"),
    )
    whatsapp_delivery.process_pending_messages(db, get_settings())
    assert _row()["status"] == "ACCEPTED"
    notice_job = db.whatsapp_outbox.find_one({"_id": job["_id"]})
    assert notice_job["provider_message_id"] == "wamid.uc4-delivered"
    customer_service.record_delivery_status(db, str(owner["_id"]),
                                            "wamid.order-summary", "delivered",
                                            phone_number_id=PHONE_ID)
    sync_order_notice_status(db)
    assert _row()["status"] == "ACCEPTED"  # Another reply cannot deliver this notice.
    customer_service.record_delivery_status(db, str(owner["_id"]),
                                            "wamid.uc4-delivered", "delivered",
                                            phone_number_id=PHONE_ID)
    sync_order_notice_status(db)
    assert _row()["status"] == "DELIVERED"
    with closing(ledger.connect()) as sqlite:
        assert sqlite.execute("SELECT status FROM outbox WHERE id=?", ("B" * 16,)).fetchone()[0] == "PENDING"


def test_signed_link_rejects_wrong_customer_and_original_connection_change(demo, monkeypatch):
    db, owner, connection, product = _setup(demo, monkeypatch)
    order = _signed_order(db, owner, product)
    with pytest.raises(ValueError):
        register_verified_order(db, owner, order["id"], recipient="923009999999",
                                phone_number_id=PHONE_ID, external_id="wamid.order-1")
    _notice(order)
    db.integration_connections.update_one(
        {"_id": connection["_id"]},
        {"$set": {"token_ciphertext": "changed-credential-ciphertext"}},
    )
    assert bridge_due_order_notices(db) == 1
    assert _row()["status"] == "FAILED"
    assert _row()["last_error"] == "verified_connection_unavailable"
    assert db.whatsapp_outbox.count_documents({"message_id": "uc4-order-" + "A" * 16}) == 0


def test_late_owner_notice_stays_local_with_owner_attention(demo, monkeypatch):
    db, owner, _, product = _setup(demo, monkeypatch)
    order = _signed_order(db, owner, product)
    _notice(order)
    cid = customer_service._id(str(owner["_id"]), PHONE, f"whatsapp:{PHONE_ID}")
    db.conversations.update_one({"_id": cid}, {"$set": {
        "last_inbound_at": datetime.now(timezone.utc)-timedelta(hours=26),
    }})
    assert bridge_due_order_notices(db) == 1
    assert _row()["status"] == "EXPIRED"
    assert _row()["last_error"] == "service_window_closed"
    assert db.conversations.find_one({"_id": cid})["delivery_attention"]["reason"] == "service_window_closed"
    assert db.whatsapp_outbox.count_documents({"message_id": "uc4-order-" + "A" * 16}) == 0


def test_web_checkout_cannot_send_owner_notice_until_signed_yes(demo, monkeypatch):
    from backend.tests.test_uc04_whatsapp_confirmation import (
        _shop, _signed_webhook, _web_order,
    )

    client, database, owner, product_id, visitor = _shop(demo, monkeypatch)
    requested = _web_order(client, visitor, product_id,
                           external_id="notice-web-confirm-1", consent=True)
    assert requested.status_code == 200, requested.text
    order = service.list_orders()[0]
    assert not queue_live_order_notice(database, owner, order,
                                       event_key="owner-shipped", text="Order shipped")
    monkeypatch.setattr(whatsapp, "send_order_confirmation_template",
                        lambda **_kwargs: "wamid.template-1")
    assert storefront_order_confirmation.process_pending_prompts(database, get_settings()) == 1
    assert _signed_webhook(client, order["id"], event="wamid.web-notice-yes").status_code == 200
    updated = service.get_order(order["id"])
    assert updated["status"] == "CONFIRMED"
    with closing(ledger.connect()) as sqlite:
        link = sqlite.execute("SELECT * FROM verified_whatsapp_orders WHERE order_id=?",
                              (order["id"],)).fetchone()
    assert link is not None and link["recipient"] == PHONE
    shipped = service.mark_shipped(order["id"])
    storefront_order_confirmation.record_owner_order_action(database, owner, shipped, "ship")
    storefront_order_confirmation.record_owner_order_action(database, owner, shipped, "ship")
    assert bridge_due_order_notices(database) == 1
    with closing(ledger.connect()) as sqlite:
        count = sqlite.execute("SELECT COUNT(*) FROM outbox WHERE order_id=?",
                               (order["id"],)).fetchone()[0]
    assert count == 1


def test_uc3_sender_starts_with_fresh_empty_order_ledger(demo, monkeypatch, tmp_path):
    database, owner, _, _product = _setup(demo, monkeypatch)
    untouched = tmp_path / "not-created-yet.sqlite3"
    monkeypatch.setenv("SHOPSYNC_DB", str(untouched))
    conversation = customer_service.receive_live_message(
        database, owner, PHONE, "Hi", "wamid.fresh-start", phone_number_id=PHONE_ID,
        received_at=datetime.now(timezone.utc),
    )
    assert not untouched.exists()
    monkeypatch.setattr(whatsapp, "send_text_message", lambda **_kwargs: "wamid.fresh-sent")
    assert whatsapp_delivery.process_pending_messages(database, get_settings()) == 1
    assert untouched.exists()
    job = database.whatsapp_outbox.find_one({"conversation_id": conversation["id"]})
    assert job["status"] == "accepted"
