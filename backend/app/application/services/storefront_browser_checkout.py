"""Explicit, private browser checkout when a customer does not use WhatsApp.

A guest or signed-in customer may review a server-quoted draft and confirm it
with the same bearer session. An entered phone is only contact information;
it cannot authorize order reads or confirmation on its own. No Meta message
is sent or asserted by this workflow.
"""

from __future__ import annotations

import hashlib

from . import customer_service, order_service, storefront_order_actions as actions
from . import storefront_order_confirmation as whatsapp_confirmation
from . import storefront_service as shop


class BrowserCheckoutError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


def _request_key(session: dict, external_id: str) -> str:
    # Namespace this key away from signed WhatsApp prompts and owner orders.
    material = f"{session['owner_id']}\x00{session['customer_id']}\x00{external_id}"
    return "browser_checkout:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def create_draft(db, session: dict, items: list[dict], phone: str, address: str,
                 payment_preference: str, external_id: str, note: str = "") -> dict:
    """Save an immutable UC-4 draft and customer-visible quote, never a sale."""
    try:
        owner = actions._owner(db, session)
    except actions.OrderActionError as exc:
        raise BrowserCheckoutError(str(exc), exc.status) from exc
    if not items or len(items) > 5 or len({row["product_id"] for row in items}) != len(items):
        raise BrowserCheckoutError("Choose 1 to 5 distinct products")
    if payment_preference not in ("cash_on_delivery", "bank_transfer"):
        raise BrowserCheckoutError("Choose cash on delivery or bank transfer")
    method = "COD" if payment_preference == "cash_on_delivery" else "BANK_TRANSFER"
    key = _request_key(session, external_id)
    canonical = {"items": sorted(items, key=lambda row: row["product_id"]),
                 "phone": phone, "delivery_address": address,
                 "payment_method": method, "note": note.strip()}
    digest = shop._fingerprint("browser_checkout", canonical)
    cid = shop._conversation_id(session)
    inbound_id = customer_service._message_id(cid, external_id, "customer")

    def save_quote(owner: dict) -> str:
        try:
            order = order_service.create_storefront_draft(
                owner, phone, session.get("customer_name") or "Web customer",
                items, address, method, key,
            )
        except order_service.OrderError as exc:
            raise BrowserCheckoutError(exc.message, exc.status) from exc
        now = whatsapp_confirmation._now()
        record = {
            "_id": order["id"], "owner_id": session["owner_id"],
            "customer_id": session["customer_id"], "recipient": order["customer_phone"],
            "request_key": key, "request_message_id": inbound_id, "request_hash": digest,
            "confirmation_channel": "browser", "opt_in": False,
            "quoted_total_cents": order["total_cents"],
            "status": "browser_draft", "created_at": now, "updated_at": now,
        }
        db.storefront_order_prompts.update_one(
            {"_id": order["id"]}, {"$setOnInsert": record}, upsert=True,
        )
        saved = db.storefront_order_prompts.find_one({"_id": order["id"]})
        if any(saved.get(field) != record[field] for field in
               ("owner_id", "customer_id", "recipient", "request_key",
                "request_message_id", "request_hash", "confirmation_channel", "quoted_total_cents")):
            raise BrowserCheckoutError("This checkout reference belongs to another request")
        lines = [f"Browser order draft {order['id']} — check these details before confirming:"]
        for item in order["items"]:
            lines.append(f"- {item['quantity']} x {item['name']} ({item['sku']}): "
                         f"{order_service.service.format_pkr(item['quantity'] * item['unit_price_cents'])}")
        lines.extend([f"Address: {order['delivery_address']}", f"Payment: {order['payment_method']}",
                      f"Total: {order_service.service.format_pkr(order['total_cents'])}",
                      "Confirm this exact quote in your private browser session. No WhatsApp message or payment was sent."])
        if note.strip():
            lines.append("Customer note: " + note.strip())
        return "\n".join(lines)

    try:
        thread = shop._send(db, session, external_id, digest, save_quote, owner_review=False)
        recorded = db.storefront_order_prompts.find_one({
            "owner_id": session["owner_id"],
            "customer_id": session["customer_id"], "request_key": key,
        })
        if recorded is None:
            raise BrowserCheckoutError("Checkout quote unavailable; start a new checkout")
        prompt, order = actions._owned_order(db, owner, session, recorded["_id"])
    except (shop.StorefrontError, customer_service.ConversationError,
            order_service.OrderError, actions.OrderActionError) as exc:
        raise BrowserCheckoutError(str(exc), getattr(exc, "status", 409)) from exc
    if prompt.get("confirmation_channel") != "browser":
        raise BrowserCheckoutError("Browser order not found", 404)
    return {"order": actions._view(order, prompt, owner), "conversation": thread}


def confirm(db, session: dict, order_id: str) -> dict:
    """Book once after explicit browser YES, or hold for high fraud score."""
    # Serialize the private thread with owner decision notes in this worker.
    # Cross-worker races are resolved by the Mongo marker's compare-and-set.
    with customer_service._lock_for(shop._conversation_id(session)):
        return _confirm_locked(db, session, order_id)


def _confirm_locked(db, session: dict, order_id: str) -> dict:
    owner = actions._owner(db, session)
    prompt, order = actions._owned_order(db, owner, session, order_id)
    if prompt.get("confirmation_channel") != "browser":
        raise BrowserCheckoutError("Confirm a WhatsApp order from its signed template", 409)
    if order["status"] in ("CONFIRMED", "RISK_HOLD", "REJECTED") and prompt["status"] != "browser_draft":
        # An owner decision or a prior browser confirmation has already
        # recorded the outcome. Replays must not generate another reply.
        return {"order": actions._view(order, prompt, owner),
                "conversation": shop.public_thread(db, session)}
    if order["status"] == "DRAFT":
        if prompt["status"] != "browser_draft":
            raise BrowserCheckoutError("This browser draft can no longer be confirmed")
        try:
            order = order_service.confirm_storefront_draft(owner, prompt["_id"], prompt["recipient"])
        except order_service.OrderError as exc:
            raise BrowserCheckoutError(exc.message, exc.status) from exc
    elif order["status"] not in ("CONFIRMED", "RISK_HOLD", "REJECTED"):
        raise BrowserCheckoutError("Only an unconfirmed browser draft can be confirmed")
    if order["status"] == "RISK_HOLD":
        status = "risk_hold"
        note = f"Order {order['id']} needs owner approval because its risk score is above the configured threshold. No sale has been created."
    elif order["status"] == "CONFIRMED":
        status = "browser_confirmed"
        note = f"Order {order['id']} is confirmed. No WhatsApp confirmation was sent."
    else:
        status = "owner_rejected"
        note = f"Order {order['id']} was rejected after owner review. No sale was created."
    changed = db.storefront_order_prompts.update_one({
        "_id": prompt["_id"], "owner_id": session["owner_id"],
        "customer_id": session["customer_id"], "confirmation_channel": "browser",
        "status": "browser_draft",
    }, {"$set": {"status": status, "updated_at": whatsapp_confirmation._now()}})
    latest = db.storefront_order_prompts.find_one({"_id": prompt["_id"],
        "owner_id": session["owner_id"], "customer_id": session["customer_id"]})
    if changed.modified_count and latest["status"] == status:
        whatsapp_confirmation._web_note(db, prompt, status, note,
            owner_review=status == "risk_hold", reply_role="assistant")
    else:
        # Owner approval may have committed and published its final note
        # before this worker finished saving the initial risk marker.
        order = order_service.service_for_owner(owner).get_order(
            prompt["_id"], requester_phone=prompt["recipient"])
    # Mongo and SQLite are separate stores: an owner can complete a held risk
    # decision on a second worker while this one publishes the initial hold.
    # Reconcile the committed outcome before returning, and remove only an
    # order-specific hold note that arrived *after* the owner's final note.
    latest = db.storefront_order_prompts.find_one({"_id": prompt["_id"],
        "owner_id": session["owner_id"], "customer_id": session["customer_id"]})
    if status == "risk_hold" and latest["status"] in ("owner_confirmed", "owner_rejected"):
        order = order_service.service_for_owner(owner).get_order(
            prompt["_id"], requester_phone=prompt["recipient"])
        whatsapp_confirmation.record_owner_decision(db, owner, order)
        _remove_late_hold_note(db, session, prompt["_id"], latest["status"])
    return {"order": actions._view(order, latest, owner), "conversation": shop.public_thread(db, session)}


def _remove_late_hold_note(db, session: dict, order_id: str, final: str) -> None:
    """Hide a stale risk note appended after an already finalized decision."""
    cid = shop._conversation_id(session)
    risk_id = customer_service._message_id(cid, f"order-{order_id}-risk_hold", "system")
    final_id = customer_service._message_id(cid, f"order-{order_id}-{final}", "system")
    with customer_service._lock_for(cid):
        doc = db.conversations.find_one({"_id": cid, "owner_id": session["owner_id"],
                                         "customer_id": session["customer_id"]})
        if not doc:
            return
        messages = doc.get("messages", [])
        risk_at = next((i for i, msg in enumerate(messages) if msg.get("id") == risk_id), -1)
        final_at = next((i for i, msg in enumerate(messages) if msg.get("id") == final_id), -1)
        if risk_at < 0 or (final_at >= 0 and risk_at < final_at):
            return  # Legitimate risk note before the final owner decision.
        # Do not remove an unrelated customer enquiry or its human handover.
        db.conversations.update_one({"_id": cid, "owner_id": session["owner_id"],
                                     "customer_id": session["customer_id"]},
                                    {"$pull": {"messages": {"id": risk_id}}})
        if final_at >= 0 and not any(msg.get("role") == "customer" for msg in messages[final_at + 1:]):
            db.conversations.update_one({"_id": cid, "owner_id": session["owner_id"],
                                         "customer_id": session["customer_id"],
                                         "mode": "human",
                                         "handover_reason": "Order confirmation needs owner review"},
                                        {"$set": {"mode": "bot", "handover_reason": None}})
