"""Customer-scoped UC-4 actions for WhatsApp and browser storefront orders.

A submitted phone number is contact information, not authentication. Every
read and mutation requires the visitor/account token's immutable Mongo prompt,
the original saved request, and the corresponding phone/source in the ledger.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from pymongo.errors import DuplicateKeyError

from . import customer_service, order_service, storefront_order_confirmation as confirmation
from . import storefront_service as shop
from .order_engine import db as ledger


class OrderActionError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


def _owner(db, session: dict) -> dict:
    if session.get("customer_id", "").startswith("shop-") and not db.storefront_customers.find_one({"owner_id": session.get("owner_id"), "customer_id": session["customer_id"]}):
        raise OrderActionError("Customer account is unavailable", 401)
    if session.get("customer_id", "").startswith("shop-") and not db.storefront_customers.find_one({"owner_id": session.get("owner_id"), "customer_id": session["customer_id"]}):
        raise OrderActionError("Customer account is unavailable", 401)
    owner = shop._owner(db)
    if owner is None or str(owner["_id"]) != session.get("owner_id"):
        raise OrderActionError("Shop is temporarily unavailable", 503)
    return owner


def _prompt(db, session: dict, order_id: str) -> dict:
    if not isinstance(order_id, str) or not re.fullmatch(r"[A-Fa-f0-9]{16}", order_id):
        raise OrderActionError("Order not found", 404)
    prompt = db.storefront_order_prompts.find_one({
        "_id": order_id.upper(), "owner_id": session["owner_id"],
        "customer_id": session["customer_id"],
        "$or": [{"opt_in": True}, {"confirmation_channel": "browser"}],
    })
    if (prompt is None or not re.fullmatch(r"[0-9]{8,15}", str(prompt.get("recipient", "")))
            or not confirmation._request_saved(db, prompt)):
        raise OrderActionError("Order not found", 404)
    return prompt


def _owned_order(db, owner: dict, session: dict, order_id: str) -> tuple[dict, dict]:
    prompt = _prompt(db, session, order_id)
    try:
        order = order_service.service_for_owner(owner).get_order(
            prompt["_id"], requester_phone=prompt["recipient"],
        )
    except order_service.OrderError as exc:
        if exc.status == 404:
            raise OrderActionError("Order not found", 404) from exc
        raise OrderActionError("Order is temporarily unavailable", 503) from exc
    if (order["channel"] != "storefront"
            or order.get("source_key") != prompt.get("request_key")):
        raise OrderActionError("Order not found", 404)
    return prompt, order


def _view(order: dict, prompt: dict, owner: dict) -> dict:
    return_request = order.get("return_request")
    return_policy = order_service.owner_order_policy(owner)["return_policy"]
    start = order.get("shipped_at") or order["created_at"]
    try:
        when = datetime.fromisoformat(start)
        when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
        within_window = datetime.now(timezone.utc) <= when + timedelta(days=return_policy["return_days"])
    except (ValueError, TypeError, KeyError):
        within_window = False
    pending = order["status"] == "DRAFT"
    can_cancel = order["status"] in ("DRAFT", "RISK_HOLD", "CONFIRMED") and not order.get("shipped_at")
    return {
        "id": order["id"], "status": order["status"], "channel": "storefront",
        "items": [{key: row[key] for key in ("product_id", "sku", "name", "unit_price_cents", "quantity")}
                  for row in order["items"]],
        "total_cents": order["total_cents"],
        "delivery_address": order["delivery_address"],
        "payment_method": order["payment_method"], "payment_status": order["payment_status"],
        "created_at": order["created_at"], "updated_at": order["updated_at"],
        "whatsapp_confirmation_status": (prompt["status"] if prompt.get("opt_in") else None),
        "confirmation_channel": "browser" if prompt.get("confirmation_channel") == "browser" else "whatsapp",
        "can_confirm_browser": bool(pending and prompt.get("confirmation_channel") == "browser"
                                    and prompt["status"] == "browser_draft"),
        "confirmation_delivery_status": prompt.get("delivery_status"),
        "confirmation_expires_at": (
            prompt["expires_at"].isoformat() if isinstance(prompt.get("expires_at"), datetime) else None
        ),
        "return_request": ({key: return_request.get(key) for key in
                            ("id", "kind", "reason", "status", "owner_reason", "created_at", "decided_at")}
                           if return_request else None),
        "can_cancel": bool(can_cancel),
        "can_edit_draft": (pending and prompt.get("confirmation_channel") != "browser"
                           and prompt["status"] not in ("deciding", "needs_reconciliation")),
        "can_discard_draft": pending and prompt["status"] not in ("deciding", "needs_reconciliation"),
        "replacement_in_progress": bool(prompt.get("replacement_request_key")),
        "can_start_new_edit": (pending and prompt.get("confirmation_channel") != "browser"
                               and prompt["status"] not in ("deciding", "needs_reconciliation")
                               and not prompt.get("replacement_request_key")),
        "can_request_return": (order["status"] in ("CONFIRMED", "SHIPPED")
                               and return_request is None and within_window),
    }


def list_orders(db, session: dict) -> list[dict]:
    owner = _owner(db, session)
    rows = []
    for prompt in db.storefront_order_prompts.find({
            "owner_id": session["owner_id"], "customer_id": session["customer_id"],
            "$or": [{"opt_in": True}, {"confirmation_channel": "browser"}],
        }).sort("created_at", -1).limit(50):
        try:
            _, order = _owned_order(db, owner, session, prompt["_id"])
        except OrderActionError as exc:
            if exc.status == 404:  # Erased, orphaned, or previously invalid prompt.
                continue
            raise
        rows.append(_view(order, prompt, owner))
    return rows


def get_order(db, session: dict, order_id: str) -> dict:
    owner = _owner(db, session)
    prompt, order = _owned_order(db, owner, session, order_id)
    return _view(order, prompt, owner)


def _cancel(db, owner: dict, prompt: dict, *, draft_only: bool, discarded: bool = False) -> dict:
    engine = order_service.service_for_owner(owner)
    try:
        order = (engine.cancel_storefront_draft(prompt["_id"], prompt["recipient"])
                 if draft_only else engine.cancel(prompt["_id"], requester_phone=prompt["recipient"]))
    except order_service.OrderError as exc:
        raise OrderActionError(exc.message, exc.status) from exc
    # SQLite committed first. A retry of the same action repairs a missing
    # private status note and disables any queued/accepted template prompt.
    confirmation.record_owner_order_action(db, owner, order, "cancel")
    if discarded:
        db.storefront_order_prompts.update_one(
            {"_id": prompt["_id"], "owner_id": prompt["owner_id"],
             "customer_id": prompt["customer_id"]},
            {"$set": {"discarded": True}},
        )
    return order


def cancel_order(db, session: dict, order_id: str) -> dict:
    owner = _owner(db, session)
    prompt, _ = _owned_order(db, owner, session, order_id)
    order = _cancel(db, owner, prompt, draft_only=False)
    return _view(order, db.storefront_order_prompts.find_one({"_id": prompt["_id"]}), owner)


def discard_draft(db, session: dict, order_id: str) -> dict:
    owner = _owner(db, session)
    prompt, order = _owned_order(db, owner, session, order_id)
    if order["status"] == "CANCELLED" and prompt.get("discarded"):
        return _view(order, prompt, owner)
    if order["status"] != "DRAFT":
        raise OrderActionError("Only an unconfirmed draft can be discarded")
    result = _cancel(db, owner, prompt, draft_only=True, discarded=True)
    return _view(result, db.storefront_order_prompts.find_one({"_id": prompt["_id"]}), owner)


def request_return(db, session: dict, order_id: str, kind: str, reason: str) -> dict:
    owner = _owner(db, session)
    prompt, _ = _owned_order(db, owner, session, order_id)
    try:
        order = order_service.service_for_owner(owner).request_return(
            prompt["_id"], kind, reason, requester_phone=prompt["recipient"],
            policy=order_service.owner_order_policy(owner),
        )
    except order_service.OrderError as exc:
        raise OrderActionError(exc.message, exc.status) from exc
    request = order.get("return_request") or {}
    if request.get("status") == "PENDING":
        label = "return" if request["kind"] == "RETURN" else "refund"
        confirmation._web_note(db, prompt, f"customer-{label}-request-{request['id']}",
            f"Order {order['id']}: your {label} request was sent for owner review. No refund was issued.")
        cid = customer_service._id(prompt["owner_id"], prompt["customer_id"], "storefront")
        db.conversations.update_one({"_id": cid, "owner_id": prompt["owner_id"], "mode": {"$ne": "human"}},
            {"$set": {"mode": "human", "handover_reason": "Customer return/refund request needs owner review"}})
    return _view(order, prompt, owner)


def replace_draft(db, session: dict, order_id: str, *, items: list[dict],
                  delivery_address: str, payment_preference: str,
                  external_id: str, note: str, whatsapp_confirmation_opt_in: bool) -> dict:
    """Replace, never mutate, a customer-approved WhatsApp quote.

    A new affirmative checkbox, immutable request ID and new template are
    required. The previous signed YES cannot confirm a cancelled old draft.
    The stable external ID permits retry after interruption at any stage.
    """
    if whatsapp_confirmation_opt_in is not True:
        raise OrderActionError("Agree to a new WhatsApp order confirmation for this changed request")
    owner = _owner(db, session)
    prompt, order = _owned_order(db, owner, session, order_id)
    if prompt.get("confirmation_channel") == "browser":
        raise OrderActionError("Use a new browser checkout for changed order details")
    key = confirmation.source_key(session["owner_id"], session["customer_id"], external_id)
    if key == prompt["request_key"]:
        raise OrderActionError("Choose a new request reference for changed order details")
    claimed = prompt.get("replacement_request_key")
    if (prompt.get("discarded") or (claimed is not None and claimed != key)
            or (order["status"] != "DRAFT" and not (order["status"] == "CANCELLED" and claimed == key))
            or prompt["status"] in ("deciding", "needs_reconciliation")):
        raise OrderActionError("This draft can no longer be changed; review its current status")
    phone = "+" + prompt["recipient"]
    if not confirmation.eligible_connection(db, owner, phone):
        raise OrderActionError("New WhatsApp confirmation is unavailable; original draft was not changed", 503)
    if not items or len(items) > 5 or len({item["product_id"] for item in items}) != len(items):
        raise OrderActionError("Choose 1 to 5 different products")
    catalog = {item["id"]: item for item in order_service.list_products(owner) if item.get("active") == 1}
    if any(catalog.get(item["product_id"], {}).get("stock_qty", 0) < item["quantity"] for item in items):
        raise OrderActionError("Selected products are unavailable or out of stock")
    # A reused request key may point to an unrelated, previously created
    # order. Reject it *before* cancelling the current draft. Retries of a
    # previously claimed replacement are the sole exception.
    with ledger.connect() as connection:
        prior = connection.execute("SELECT id FROM orders WHERE source_key=?", (key,)).fetchone()
    if prior and claimed != key:
        raise OrderActionError("Use a fresh request reference for these changed details")
    cid = customer_service._id(session["owner_id"], session["customer_id"], "storefront")
    inbound_id = customer_service._message_id(cid, external_id, "customer")
    if claimed != key and db.conversations.find_one({
            "_id": cid, "owner_id": session["owner_id"],
            "messages.id": inbound_id,
        }, {"_id": 1}):
        raise OrderActionError("This request reference was already used; choose a new one")
    # Mongo _id has a unique index even across processes. Two different old
    # drafts cannot claim the same replacement key and both be cancelled.
    reservation = {"_id": key, "owner_id": session["owner_id"],
                   "old_order_id": prompt["_id"]}
    try:
        db.storefront_order_replacements.insert_one(reservation)
    except DuplicateKeyError:
        existing = db.storefront_order_replacements.find_one({"_id": key})
        if existing is None or any(existing.get(field) != reservation[field]
                                   for field in ("owner_id", "old_order_id")):
            raise OrderActionError("This request reference belongs to another order") from None
    # Claim this replacement reference before cancelling. A retry with the
    # same key can finish; a different key cannot create a second replacement.
    result = db.storefront_order_prompts.update_one({
        "_id": prompt["_id"], "owner_id": session["owner_id"],
        "customer_id": session["customer_id"],
        "$or": [{"replacement_request_key": {"$exists": False}},
                {"replacement_request_key": key}],
    }, {"$set": {"replacement_request_key": key}})
    if not result.matched_count:
        raise OrderActionError("This order has already been replaced with a different request")
    if order["status"] == "DRAFT":
        _cancel(db, owner, prompt, draft_only=True)
    try:
        conversation = shop.request_order(
            db, session, items, note, external_id, contact_phone=phone,
            delivery_address=delivery_address, payment_preference=payment_preference,
            whatsapp_confirmation_opt_in=True,
        )
    except (shop.StorefrontError, customer_service.ConversationError) as exc:
        raise OrderActionError(
            f"Previous draft was cancelled; retry this replacement with the same request reference. {exc}",
            409,
        ) from exc
    next_prompt = db.storefront_order_prompts.find_one({
        "owner_id": session["owner_id"], "customer_id": session["customer_id"], "request_key": key,
    })
    if not next_prompt or next_prompt["_id"] == prompt["_id"]:
        raise OrderActionError("Previous draft was cancelled; retry replacement with the same request reference", 503)
    _, replacement = _owned_order(db, owner, session, next_prompt["_id"])
    if (next_prompt["recipient"] != prompt["recipient"]
            or (claimed is None and replacement["status"] != "DRAFT")):
        raise OrderActionError("Replacement changed unexpectedly; check its current order status", 409)
    return {"order": _view(replacement, next_prompt, owner),
            "replaced_order_id": prompt["_id"], "conversation": conversation}
