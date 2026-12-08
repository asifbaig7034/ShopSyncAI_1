"""Resumable owner-assisted removal of a customer's local account and PII.

Financial and stock effects remain auditable; closed order records have their
contact data removed. Active orders and pending deliveries must be resolved
first. No request is sent to an external messaging or payment provider.
"""
from datetime import datetime, timezone
import re
from uuid import uuid4

from bson import ObjectId
from .customer_privacy import CustomerDataBusy, CustomerDataNotFound, erase_customer_data, _DONE
from .order_engine.db import transaction
from . import order_service
from .customer_service import _lock_for


def redact_ledger(order_ids):
    """Redact closed orders atomically without changing their financial effects."""
    if not order_ids:
        return
    order_service.ensure_order_engine()
    with transaction() as ledger:
        customers = {}
        for order_id in order_ids:
            order = order_service.service.order_view(ledger, order_id)
            if order["status"] in {"DRAFT", "RISK_HOLD", "CONFIRMED"} or (
                order.get("return_request", {}).get("status") in {"PENDING", "APPROVED_AWAITING_RECEIPT"}
                if order.get("return_request") else False
            ):
                raise CustomerDataBusy("Finish or cancel active orders and return requests before removing all customer records.")
            customers.setdefault(order["customer_id"], {"phone": order["customer_phone"], "orders": []})["orders"].append(order_id)
        for customer_id, customer in customers.items():
            if customer["phone"].startswith("ERASED-"):
                continue  # Resume an interrupted erasure without re-identifying it.
            anonymous_id = uuid4().hex[:16].upper()
            ledger.execute("INSERT INTO customers VALUES(?,?,?,NULL)", (anonymous_id, "ERASED-" + anonymous_id, "Removed customer"))
            for order_id in customer["orders"]:
                # A contact number can occur on another account's orders. Move
                # only the selected customer's orders to an anonymous contact.
                ledger.execute("UPDATE orders SET customer_id=? WHERE id=?", (anonymous_id, order_id))
                ledger.execute("UPDATE orders SET delivery_address='Removed',source_payload=NULL,risk_reasons='[]',cancelled_reason=NULL WHERE id=?", (order_id,))
                ledger.execute("UPDATE approvals SET owner_reason=NULL WHERE order_id=?", (order_id,))
                ledger.execute("UPDATE return_requests SET reason='Removed',owner_reason=NULL WHERE order_id=?", (order_id,))
                ledger.execute("UPDATE audit_events SET details='{}' WHERE order_id=?", (order_id,))
                ledger.execute("DELETE FROM verified_whatsapp_orders WHERE order_id=?", (order_id,))
                ledger.execute("DELETE FROM outbox WHERE order_id=?", (order_id,))
            if not ledger.execute("SELECT 1 FROM orders WHERE customer_id=? LIMIT 1", (customer_id,)).fetchone():
                ledger.execute("DELETE FROM inbound_messages WHERE phone=?", (customer["phone"],))
                ledger.execute("DELETE FROM outbox WHERE phone=?", (customer["phone"],))
                ledger.execute("DELETE FROM customers WHERE id=?", (customer_id,))


def erase_all_customer_records(db, owner, conversation_id, *, acknowledge_uncertain_delivery=False):
    # The browser checkout and inbound handlers use the same striped lock.
    # Do not allow a new order to race the account/PII removal in this worker.
    with _lock_for(conversation_id):
        return _erase_all(db, owner, conversation_id, acknowledge_uncertain_delivery=acknowledge_uncertain_delivery)


def _erase_all(db, owner, conversation_id, *, acknowledge_uncertain_delivery=False):
    if not re.fullmatch(r"[a-f0-9]{32}", conversation_id):
        raise CustomerDataNotFound("Customer conversation not found")
    owner_id = str(owner["_id"])
    key = owner_id + ":" + conversation_id
    job = db.customer_erasure_jobs.find_one({"_id": key, "owner_id": owner_id})
    if job is None:
        doc = db.conversations.find_one({"_id": conversation_id, "owner_id": owner_id})
        if doc is None:
            complete = db.customer_erasure_tombstones.find_one({"_id": conversation_id, "owner_id": owner_id, "status": "complete", "scope": "all_local"})
            if complete:
                return {"erased": True, "conversation_id": conversation_id, "scope": "all_local", "redacted_orders": complete.get("redacted_orders", 0)}
            raise CustomerDataNotFound("Customer conversation not found")
        customer_id = doc["customer_id"]
        threads = list(db.conversations.find({"owner_id": owner_id, "customer_id": customer_id}, {"_id": 1}))
        order_ids = {row["_id"] for row in db.storefront_order_prompts.find({"owner_id": owner_id, "customer_id": customer_id}, {"_id": 1})}
        if doc.get("channel") in {"whatsapp", "demo"} and re.fullmatch(r"[0-9]{8,15}", customer_id):
            order_ids.update(row["id"] for row in order_service.service_for_owner(owner).list_orders() if row["customer_phone"] == customer_id and row["channel"] == "whatsapp")
        job = {"_id": key, "owner_id": owner_id, "customer_id": customer_id,
               "thread_ids": [row["_id"] for row in threads], "order_ids": sorted(order_ids), "created_at": datetime.now(timezone.utc)}
        db.customer_erasure_jobs.update_one({"_id": key}, {"$setOnInsert": job}, upsert=True)
    # A blocked attempt may be retried after the customer placed another
    # order. Refresh the scope before doing any deletion on that retry.
    current_orders = {row["_id"] for row in db.storefront_order_prompts.find({"owner_id": owner_id, "customer_id": job["customer_id"]}, {"_id": 1})}
    current_threads = {row["_id"] for row in db.conversations.find({"owner_id": owner_id, "customer_id": job["customer_id"]}, {"_id": 1})}
    if re.fullmatch(r"[0-9]{8,15}", job["customer_id"]):
        current_orders.update(row["id"] for row in order_service.service_for_owner(owner).list_orders() if row["customer_phone"] == job["customer_id"] and row["channel"] == "whatsapp")
    job["order_ids"] = sorted(set(job["order_ids"]) | current_orders)
    job["thread_ids"] = sorted(set(job["thread_ids"]) | current_threads)
    db.customer_erasure_jobs.update_one({"_id": key}, {"$set": {"order_ids": job["order_ids"], "thread_ids": job["thread_ids"]}})
    # Preflight every thread before removing anything. A provider send still
    # in flight must not lose the record needed to reconcile its outcome.
    for cid in job["thread_ids"]:
        doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id}) or {}
        jobs = list(db.whatsapp_outbox.find({"owner_id": owner_id, "conversation_id": cid}))
        if any(row.get("status") not in _DONE for row in jobs) or any(row.get("delivery_status") == "queued" for row in doc.get("messages", [])):
            raise CustomerDataBusy("Wait for queued or sending WhatsApp replies to finish before erasing.")
        if not acknowledge_uncertain_delivery and (any(row.get("status") == "uncertain" for row in jobs) or any(row.get("delivery_status") == "uncertain" for row in doc.get("messages", []))):
            raise CustomerDataBusy("Review uncertain delivery, then explicitly acknowledge uncertain delivery before erasing.")
    # Never discard a provider reconciliation record while a template could
    # still be in flight, even if cancellation overwrote its displayed status.
    for prompt in db.storefront_order_prompts.find({"owner_id": owner_id, "customer_id": job["customer_id"], "confirmation_channel": {"$ne": "browser"}}):
        if prompt.get("delivery_inflight") or prompt.get("status") in {"queued", "sending"}:
            raise CustomerDataBusy("A WhatsApp order notification may have been sent. Resolve its delivery record before erasing.")
        if not acknowledge_uncertain_delivery and (prompt.get("delivery_outcome") == "uncertain" or prompt.get("status") == "uncertain" or (prompt.get("claimed_at") and "delivery_inflight" not in prompt)):
            raise CustomerDataBusy("Review uncertain delivery, then explicitly acknowledge uncertain delivery before erasing.")
    redact_ledger(job["order_ids"])
    customer_id = job["customer_id"]
    if customer_id.startswith("shop-") and ObjectId.is_valid(customer_id[5:]):
        account_id = ObjectId(customer_id[5:])
        db.storefront_customer_sessions.delete_many({"owner_id": owner_id, "account_id": account_id})
        db.storefront_customers.delete_one({"_id": account_id, "owner_id": owner_id})
    for cid in job["thread_ids"]:
        try:
            erase_customer_data(db, owner, cid, acknowledge_uncertain_delivery=acknowledge_uncertain_delivery)
        except CustomerDataNotFound:
            pass  # A previous interrupted attempt already removed this thread.
    scope = {"owner_id": owner_id, "customer_id": customer_id}
    for collection in ("storefront_sessions", "storefront_order_prompts", "storefront_order_replacements", "storefront_product_reviews", "customer_profiles"):
        db[collection].delete_many(scope)
    db.owners.update_one({"_id": owner["_id"]}, {"$push": {"settings_audit": {"$each": [{"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(), "changes": ["privacy.customer.erased"]}], "$slice": -100}}})
    db.customer_erasure_tombstones.update_many({"_id": {"$in": job["thread_ids"]}, "owner_id": owner_id, "status": "complete"}, {"$set": {"scope": "all_local", "redacted_orders": len(job["order_ids"])}})
    db.customer_erasure_jobs.delete_one({"_id": key, "owner_id": owner_id})
    return {"erased": True, "conversation_id": conversation_id, "scope": "all_local", "redacted_orders": len(job["order_ids"])}
