"""Explicitly opted-in storefront drafts confirmed by a signed WhatsApp reply.

Only an approved Meta utility template can initiate the conversation from a
web form. The submitted phone is not identity: order mutations require a
signed callback from that same WhatsApp sender, the exact business number,
the matching template message context and order reference. No card payment is
started by this workflow.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from cryptography.fernet import InvalidToken

from . import customer_service, integration_service, order_service
from .order_engine.whatsapp_outbox import queue_live_order_notice
from ...core.config import get_settings
from ...infrastructure.integrations import whatsapp


PROMPT_LIFETIME = timedelta(hours=48)
STALE_SEND = timedelta(seconds=90)
MAX_ATTEMPTS = 3
_DECISION = re.compile(r"\s*(YES|NO|HAAN|JI|NAHI|NAHIN|ہاں|جی|نہیں)\s+([A-Fa-f0-9]{16})\s*\Z", re.I)
_CONTEXT_DECISION = re.compile(r"\s*(YES|NO|HAAN|JI|NAHI|NAHIN|ہاں|جی|نہیں)\s*\Z", re.I)
_BUTTON = re.compile(r"ORDER:([A-Fa-f0-9]{16}):(YES|NO)\Z", re.I)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _recipient(phone: str) -> str | None:
    return phone[1:] if isinstance(phone, str) and re.fullmatch(r"\+[1-9][0-9]{7,14}", phone) else None


def eligible_connection(db, owner: dict, phone: str):
    """Only configured, verified sender + explicit web opt-in can queue a template."""
    if _recipient(phone) is None:
        return None
    return configured_connection(db, owner)


def configured_connection(db, owner: dict):
    """Expose readiness without assuming any entered customer phone is verified."""
    settings = get_settings()
    if (not settings.whatsapp_live_enabled
            or not settings.whatsapp_order_template_name
            or not owner.get("agent_settings", {}).get("customer_commerce", False)):
        return None
    connection = db.integration_connections.find_one({
        "owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified",
    })
    if not connection or not connection.get("phone_number_id") or not connection.get("waba_id"):
        return None
    return connection


def source_key(owner_id: str, customer_id: str, external_id: str) -> str:
    return "storefront:" + hashlib.sha256(
        f"{owner_id}\x00{customer_id}\x00{external_id}".encode("utf-8")
    ).hexdigest()


def _quote(order: dict) -> dict:
    """Freeze the exact customer-facing quote before requesting consent."""
    rows = sorted(({"product_id": item["product_id"], "name": item["name"],
                    "quantity": item["quantity"], "unit_price_cents": item["unit_price_cents"]}
                   for item in order["items"]), key=lambda row: row["product_id"])
    items = "; ".join(f"{row['name']} x {row['quantity']}" for row in rows)
    address = " ".join(order["delivery_address"].split())
    # Keep the existing four-field approved template. Its address field also
    # shows the selected payment method so the customer can review all order
    # details before approving the quote. Bound the *rendered* field as Meta
    # will receive it, not just the raw customer-entered address.
    payment = {"COD": "Cash on delivery", "BANK_TRANSFER": "Bank transfer"}.get(
        order["payment_method"]
    )
    displayed_address = f"{address} | Payment: {payment}" if payment else ""
    if not items or len(items) > 512 or not address or len(displayed_address) > 240:
        raise customer_service.ConversationConflict("Order details are too long for WhatsApp confirmation")
    material = {"items": rows, "total_cents": order["total_cents"],
                "delivery_address": address, "payment_method": order["payment_method"]}
    digest = hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    return {"items_summary": items, "total_text": f"PKR {order['total_cents'] / 100:,.2f}",
            "delivery_address": address, "displayed_address": displayed_address,
            "quote_fingerprint": digest}


def _quote_matches(owner: dict, prompt: dict) -> bool:
    try:
        order = order_service.service_for_owner(owner).get_order(
            prompt["_id"], requester_phone=prompt["recipient"])
        if (order["status"] != "DRAFT"
                or _quote(order)["quote_fingerprint"] != prompt.get("quote_fingerprint")):
            return False
        # A website draft may sit in the queue while catalogue prices or
        # stock change. Do not invite a recipient to approve a stale quote.
        products = {item["id"]: item for item in order_service.list_products(owner)}
        return all((product := products.get(item["product_id"])) is not None
                   and product.get("active") == 1
                   and product["price_cents"] == item["unit_price_cents"]
                   and product["stock_qty"] >= item["quantity"]
                   for item in order["items"])
    except (order_service.OrderError, customer_service.ConversationError, KeyError):
        return False


def prepare_prompt(db, owner: dict, guest: dict, items: list[dict],
                   contact_phone: str, delivery_address: str,
                   payment_preference: str, external_id: str,
                   connection: dict) -> dict:
    """Write idempotent UC-4 draft + Mongo prompt before any Meta send."""
    order = order_service.create_storefront_draft(
        owner, contact_phone, guest.get("customer_name") or "Web customer",
        items, delivery_address,
        "COD" if payment_preference == "cash_on_delivery" else "BANK_TRANSFER",
        source_key(str(owner["_id"]), guest["customer_id"], external_id),
    )
    quote = _quote(order)
    now = _now()
    record = {
        "_id": order["id"], "owner_id": str(owner["_id"]),
        "customer_id": guest["customer_id"], "recipient": _recipient(contact_phone),
        "quoted_total_cents": order["total_cents"],
        **quote,
        "phone_number_id": connection["phone_number_id"], "waba_id": connection["waba_id"],
        "connection_fingerprint": customer_service._connection_fingerprint(connection),
        # A draft alone is not authorization to contact Meta. The immutable
        # web inbound must be saved before activation; an interrupted write
        # leaves this record inert and safe to retry with the same key.
        "status": "prepared", "attempts": 0, "created_at": now, "updated_at": now,
        "next_attempt_at": now, "expires_at": now + PROMPT_LIFETIME,
        "request_key": source_key(str(owner["_id"]), guest["customer_id"], external_id),
        "template_name": get_settings().whatsapp_order_template_name,
        "template_language": get_settings().whatsapp_order_template_language,
        "opt_in": True, "opt_in_source": "local_storefront_checkbox", "opt_in_at": now,
    }
    db.storefront_order_prompts.update_one({"_id": order["id"]},
                                          {"$setOnInsert": record}, upsert=True)
    existing = db.storefront_order_prompts.find_one({"_id": order["id"]})
    for key in ("owner_id", "customer_id", "recipient", "phone_number_id", "waba_id"):
        if existing.get(key) != record[key]:
            raise customer_service.ConversationConflict("Order confirmation request changed; owner review required")
    return existing


def _request_saved(db, prompt: dict) -> bool:
    cid = customer_service._id(prompt["owner_id"], prompt["customer_id"], "storefront")
    doc = db.conversations.find_one({"_id": cid, "owner_id": prompt["owner_id"],
                                     "customer_id": prompt["customer_id"], "channel": "storefront"})
    if doc is None or db.customer_erasure_tombstones.find_one({
            "_id": cid, "owner_id": prompt["owner_id"], "status": "erasing"}):
        return False
    return any(message.get("id") == prompt.get("request_message_id")
               and message.get("storefront_request_hash") == prompt.get("request_hash")
               for message in doc.get("messages", []))


def activate_prompt(db, owner: dict, guest: dict, external_id: str, digest: str) -> None:
    key = source_key(str(owner["_id"]), guest["customer_id"], external_id)
    prompt = db.storefront_order_prompts.find_one({"owner_id": str(owner["_id"]),
             "customer_id": guest["customer_id"], "request_key": key})
    if not prompt:
        raise customer_service.ConversationConflict("Order draft was not saved for confirmation")
    cid = customer_service._id(str(owner["_id"]), guest["customer_id"], "storefront")
    request_message_id = customer_service._message_id(cid, external_id, "customer")
    target = {**prompt, "request_message_id": request_message_id, "request_hash": digest}
    if not _request_saved(db, target):
        raise customer_service.ConversationConflict("Storefront request was not saved for confirmation")
    db.storefront_order_prompts.update_one({"_id": prompt["_id"], "status": "prepared"},
        {"$set": {"status": "queued", "updated_at": _now(),
                  "request_message_id": request_message_id, "request_hash": digest}})


def _web_note(db, prompt: dict, state: str, text: str, *, owner_review=False,
              reply_role: str = "system") -> None:
    cid = customer_service._id(prompt["owner_id"], prompt["customer_id"], "storefront")
    msg_id = customer_service._message_id(cid, f"order-{prompt['_id']}-{state}", "system")
    with customer_service._lock_for(cid):
        if db.conversations.find_one({"_id": cid, "owner_id": prompt["owner_id"],
                                      "customer_id": prompt["customer_id"], "channel": "storefront"}):
            customer_service._append(db, prompt["owner_id"], cid,
                                     customer_service._message(msg_id, reply_role, text))
            if owner_review:
                # Keep an earlier complaint or explicit owner takeover intact.
                db.conversations.update_one({"_id": cid, "owner_id": prompt["owner_id"],
                                             "mode": {"$ne": "human"}},
                    {"$set": {"mode": "human", "handover_reason": "Order confirmation needs owner review"}})


def _fail(db, prompt: dict, state: str, message: str) -> None:
    db.storefront_order_prompts.update_one({"_id": prompt["_id"]}, {"$set": {"delivery_outcome": state}})
    result = db.storefront_order_prompts.update_one(
        {"_id": prompt["_id"], "status": "sending"},
        {"$set": {"status": state, "updated_at": _now(), "safe_error": message}},
    )
    if result.modified_count:
        _web_note(db, prompt, state,
                  f"Order {prompt['_id']}: WhatsApp confirmation could not be delivered safely. "
                  "No order was confirmed. Owner follow-up is needed.", owner_review=True)


def _send(db, settings, prompt: dict) -> None:
    cid = customer_service._id(prompt["owner_id"], prompt["customer_id"], "storefront")
    with customer_service._lock_for(cid):
        if not db.storefront_order_prompts.find_one({"_id": prompt["_id"]}):
            return
        db.storefront_order_prompts.update_one({"_id": prompt["_id"]}, {"$set": {"delivery_inflight": True}})
        try:
            _send_locked(db, settings, prompt)
        except Exception:
            db.storefront_order_prompts.update_one({"_id": prompt["_id"]}, {"$set": {"delivery_outcome": "uncertain"}})
            raise
        finally:
            db.storefront_order_prompts.update_one({"_id": prompt["_id"]}, {"$set": {"delivery_inflight": False}})


def _send_locked(db, settings, prompt: dict) -> None:
    now = _now()
    if not db.storefront_order_prompts.update_one(
        {"_id": prompt["_id"], "status": "queued", "next_attempt_at": {"$lte": now}},
        {"$set": {"status": "sending", "claimed_at": now, "updated_at": now}},
    ).modified_count:
        return
    if now >= _utc(prompt["expires_at"]):
        _fail(db, prompt, "expired", "confirmation_expired")
        return
    owner_id = prompt["owner_id"]
    if not _request_saved(db, prompt):
        _fail(db, prompt, "failed", "request_missing_or_erased")
        return
    owner = db.owners.find_one({"_id": ObjectId(owner_id)}) if ObjectId.is_valid(owner_id) else None
    if not owner or owner.get("role") != "owner" or owner.get("demo") is not False:
        _fail(db, prompt, "failed", "owner_unavailable")
        return
    if not owner.get("agent_settings", {}).get("customer_commerce", False):
        _fail(db, prompt, "failed", "customer_commerce_disabled")
        return
    connection = db.integration_connections.find_one({
        "owner_id": owner_id, "channel": "whatsapp", "phone_number_id": prompt["phone_number_id"],
        "waba_id": prompt["waba_id"], "status": "meta_read_verified",
    })
    if not connection or customer_service._connection_fingerprint(connection) != prompt["connection_fingerprint"]:
        _fail(db, prompt, "failed", "verified_connection_unavailable")
        return
    if not prompt.get("opt_in") or not settings.whatsapp_live_enabled or not settings.whatsapp_order_template_name:
        _fail(db, prompt, "failed", "template_or_consent_unavailable")
        return
    if not _quote_matches(owner, prompt):
        _fail(db, prompt, "failed", "quoted_order_changed")
        return
    # Existing queued prompts predate the displayed_address field. Rebuild
    # their visible payment terms only from the same frozen, verified quote.
    displayed_address = prompt.get("displayed_address")
    if not displayed_address:
        try:
            order = order_service.service_for_owner(owner).get_order(
                prompt["_id"], requester_phone=prompt["recipient"]
            )
            quote = _quote(order)
        except (order_service.OrderError, customer_service.ConversationError, KeyError):
            _fail(db, prompt, "failed", "quoted_order_changed")
            return
        if quote["quote_fingerprint"] != prompt.get("quote_fingerprint"):
            _fail(db, prompt, "failed", "quoted_order_changed")
            return
        displayed_address = quote["displayed_address"]
    try:
        token = integration_service._fernet(settings).decrypt(
            connection["token_ciphertext"].encode("ascii")
        ).decode("utf-8")
    except (integration_service.EncryptionUnavailable, InvalidToken, KeyError, UnicodeError, ValueError):
        _fail(db, prompt, "failed", "encrypted_token_unavailable")
        return
    try:
        if not _request_saved(db, prompt):
            _fail(db, prompt, "failed", "request_missing_or_erased")
            return
        latest_owner = db.owners.find_one({"_id": owner["_id"]})
        if not latest_owner or not latest_owner.get("agent_settings", {}).get("customer_commerce", False):
            _fail(db, prompt, "failed", "customer_commerce_disabled")
            return
        if not _quote_matches(owner, prompt):
            _fail(db, prompt, "failed", "quoted_order_changed")
            return
        provider_id = whatsapp.send_order_confirmation_template(
            version=settings.meta_graph_version, phone_number_id=prompt["phone_number_id"],
            access_token=token, recipient=prompt["recipient"],
            template_name=prompt["template_name"], language=prompt["template_language"],
            order_id=prompt["_id"], items_summary=prompt["items_summary"],
            total_text=prompt["total_text"],
            delivery_address=displayed_address,
        )
    except (whatsapp.MetaRateLimited, whatsapp.MetaUnavailable) as exc:
        attempts = prompt.get("attempts", 0) + 1
        if attempts < MAX_ATTEMPTS:
            db.storefront_order_prompts.update_one({"_id": prompt["_id"], "status": "sending"},
                {"$set": {"status": "queued", "attempts": attempts,
                          "next_attempt_at": _now() + timedelta(seconds=2 ** attempts),
                          "updated_at": _now()}})
        else:
            _fail(db, prompt, "failed", "meta_rate_limited" if isinstance(exc, whatsapp.MetaRateLimited)
                  else "connect_failed_before_send")
        return
    except whatsapp.MetaOutcomeUncertain:
        _fail(db, prompt, "uncertain", "meta_outcome_unknown")
        return
    except (whatsapp.MetaAccessDenied, whatsapp.MetaRejected):
        _fail(db, prompt, "failed", "meta_rejected_template")
        return
    db.storefront_order_prompts.update_one({"_id": prompt["_id"]}, {"$set": {"delivery_outcome": "accepted", "provider_message_id": provider_id}})
    if db.storefront_order_prompts.update_one({"_id": prompt["_id"], "status": "sending"},
        {"$set": {"status": "accepted", "provider_message_id": provider_id,
                  "accepted_at": _now(), "updated_at": _now()}}).modified_count:
        _web_note(db, prompt, "accepted", f"Order {prompt['_id']}: Meta accepted the WhatsApp confirmation "
                  "template. Delivery is not guaranteed. Use its Yes/No buttons or reply to that message "
                  f"with YES {prompt['_id']} or NO {prompt['_id']}. No order is confirmed yet.",
                  reply_role="assistant")


def process_pending_prompts(db, settings, *, limit: int = 25) -> int:
    if not settings.whatsapp_live_enabled:
        return 0
    now = _now()
    for prompt in db.storefront_order_prompts.find({
        "status": "sending", "claimed_at": {"$lt": now - STALE_SEND},
    }).limit(25):
        _fail(db, prompt, "uncertain", "interrupted_send")
    for prompt in db.storefront_order_prompts.find({
        "status": "deciding", "updated_at": {"$lt": now - STALE_SEND},
    }).limit(25):
        if db.storefront_order_prompts.update_one({"_id": prompt["_id"], "status": "deciding"},
                {"$set": {"status": "needs_reconciliation", "updated_at": now}}).modified_count:
            # A crash may have committed UC-4 but not this Mongo marker. Never
            # guess or replay a second customer decision; owner checks the
            # exact order status against the signed event before continuing.
            _web_note(db, prompt, "needs-reconciliation",
                      f"Order {prompt['_id']}: confirmation outcome needs owner reconciliation.",
                      owner_review=True)
    tried = 0
    for prompt in db.storefront_order_prompts.find({
        "status": "queued", "next_attempt_at": {"$lte": now},
    }).sort("created_at", 1).limit(max(1, min(50, limit))):
        _send(db, settings, prompt)
        tried += 1
    return tried


def record_template_receipt(db, owner_id: str, phone_number_id: str,
                            provider_message_id: str, status: str) -> None:
    prompt = db.storefront_order_prompts.find_one({
        "owner_id": owner_id, "phone_number_id": phone_number_id,
        "provider_message_id": provider_message_id,
    })
    if not prompt or prompt["status"] not in ("accepted", "confirmed", "risk_hold", "declined"):
        return
    if status in ("delivered", "read"):
        # Signed receipts may arrive out of order across Meta webhook batches.
        # Neither a late delivered receipt nor a failed one can undo read.
        db.storefront_order_prompts.update_one({
            "_id": prompt["_id"], "provider_message_id": provider_message_id,
            "delivery_status": {"$nin": ["read"] if status == "read" else ["read", "delivered"]},
        },
            {"$set": {"delivery_status": status, "updated_at": _now()}})
    elif status == "failed" and prompt["status"] == "accepted":
        if db.storefront_order_prompts.update_one({
            "_id": prompt["_id"], "status": "accepted",
            "provider_message_id": provider_message_id,
            "delivery_status": {"$nin": ["delivered", "read"]},
        },
                {"$set": {"status": "failed", "delivery_status": "failed", "updated_at": _now()}}).modified_count:
            _web_note(db, prompt, "delivery-failed",
                      f"Order {prompt['_id']}: WhatsApp reported the confirmation prompt failed. "
                      "No order was confirmed; owner follow-up is needed.", owner_review=True)


def record_owner_decision(db, owner: dict, order: dict) -> None:
    """Reflect a committed owner decision in the original customer's thread.

    Queue a separate WhatsApp notice only when that order has a signed YES
    link; the worker rechecks the verified connection and 24-hour window.
    """
    order_id = order.get("id")
    final = {"CONFIRMED": "owner_confirmed", "REJECTED": "owner_rejected"}.get(order.get("status"))
    if not isinstance(order_id, str) or not final:
        return
    prompt = db.storefront_order_prompts.find_one({"_id": order_id,
        "owner_id": str(owner["_id"]),
        "$or": [{"status": {"$in": ["risk_hold", final]}},
                {"confirmation_channel": "browser", "status": "browser_draft"}]})
    if not prompt:
        return
    message = (f"Order {order_id}: approved by the owner and confirmed."
               if final == "owner_confirmed" else
               f"Order {order_id}: rejected after owner review. No sale was created.")
    cid = customer_service._id(prompt["owner_id"], prompt["customer_id"], "storefront")
    risk_note_id = customer_service._message_id(cid, f"order-{order_id}-risk_hold", "system")
    final_note_id = customer_service._message_id(cid, f"order-{order_id}-{final}", "system")
    with customer_service._lock_for(cid):
        # SQLite commits a risk decision before this Mongo update. A browser
        # confirmation may still be reconciling its draft marker at that
        # instant. Accept both browser_draft and risk_hold here, then prevent
        # the browser's late risk note from overwriting the final decision.
        # An existing risk hold can keep its marker until the private note is
        # saved: if Mongo fails while writing the note, retrying this same
        # owner decision will still find risk_hold and repair it. For a browser
        # draft the marker must move first, otherwise the browser confirmation
        # could append a stale risk-hold message after our final note.
        note_before_marker = prompt.get("status") == "risk_hold"
        if note_before_marker:
            current = db.storefront_order_prompts.find_one({
                "_id": order_id, "owner_id": str(owner["_id"]),
            }, {"status": 1})
            if current is None or current.get("status") not in ("risk_hold", final):
                return
        else:
            updated = db.storefront_order_prompts.update_one({
                "_id": order_id, "owner_id": str(owner["_id"]),
                "$or": [{"status": "risk_hold"},
                        {"confirmation_channel": "browser", "status": "browser_draft"}],
            }, {"$set": {"status": final, "decision_reply": message, "updated_at": _now()}})
            if not updated.modified_count and not db.storefront_order_prompts.find_one({
                    "_id": order_id, "owner_id": str(owner["_id"]), "status": final}):
                return
        # The first attempt can commit the Mongo marker but fail before the
        # private thread note. A repeated owner decision must repair it.
        doc = db.conversations.find_one({"_id": cid, "owner_id": prompt["owner_id"]})
        messages = doc.get("messages", []) if doc else []
        risk_index = next((index for index, row in enumerate(messages)
                           if row.get("id") == risk_note_id), None)
        newer_customer = (risk_index is None or
                          any(row.get("role") == "customer" for row in messages[risk_index + 1:]))
        previous_note = next((row for row in messages if row.get("id") == final_note_id), None)
        # A later complaint or question must stay in the owner's inbox. An
        # order-specific final notice is therefore a system note while the
        # other customer request remains unanswered.
        _web_note(db, prompt, final, message,
                  reply_role=(previous_note["role"] if previous_note else
                              "system" if newer_customer else "assistant"))
        if note_before_marker:
            updated = db.storefront_order_prompts.update_one({
                "_id": order_id, "owner_id": str(owner["_id"]), "status": "risk_hold",
            }, {"$set": {"status": final, "decision_reply": message, "updated_at": _now()}})
            if not updated.modified_count and not db.storefront_order_prompts.find_one({
                    "_id": order_id, "owner_id": str(owner["_id"]), "status": final}):
                raise customer_service.ConversationConflict(
                    "Order status changed while saving the customer update; retry after review"
                )
        if not newer_customer:
            # Guard the array length too: an app instance on another worker
            # can append a complaint without holding this process's lock.
            latest = db.conversations.find_one({"_id": cid, "owner_id": prompt["owner_id"]})
            db.conversations.update_one({"_id": cid, "owner_id": prompt["owner_id"],
                                         "mode": "human", "messages": {"$size": len(latest["messages"])},
                                         "handover_reason": "Order confirmation needs owner review"},
                                        {"$set": {"mode": "bot", "handover_reason": None}})
    queue_live_order_notice(db, owner, order, event_key=final, text=message)


def record_owner_order_action(db, owner: dict, order: dict, action: str) -> None:
    """Show a committed owner UC-4 action only to the original web customer.

    The opt-in prompt binds an order to an owner, visitor/account and immutable
    request. A supplied phone or a similar order ID cannot select a thread.
    A verified signed YES link can also queue an owner-scoped WhatsApp update
    inside the customer-service window. Replays append exactly one private
    status and queue at most one external notice per order/return transition.
    """
    if order.get("channel") != "storefront" or not isinstance(order.get("id"), str):
        return
    owner_id, order_id = str(owner["_id"]), order["id"]
    prompt = db.storefront_order_prompts.find_one({"_id": order_id, "owner_id": owner_id})
    if not prompt:
        return
    state = text = None
    if action == "cancel" and order.get("status") == "CANCELLED":
        state, text = "owner-cancelled", f"Order {order_id} was cancelled. It will not be shipped."
        # Disable queued/accepted prompts before a delayed YES can attempt to
        # book this cancelled draft; a Meta send in flight may still arrive.
        db.storefront_order_prompts.update_one({"_id": order_id, "owner_id": owner_id},
            {"$set": {"status": "owner_cancelled", "decision_reply": text, "updated_at": _now()}})
    elif action == "ship" and order.get("status") == "SHIPPED":
        state, text = "owner-shipped", f"Order {order_id} was marked shipped by the owner."
    elif action in ("return_request", "return_decision", "return_inspect"):
        request = order.get("return_request")
        if not isinstance(request, dict):
            return
        request_id, kind, status = (request.get(key) for key in ("id", "kind", "status"))
        if (not isinstance(request_id, str) or not re.fullmatch(r"[A-F0-9]{16}", request_id)
                or kind not in ("RETURN", "REFUND")):
            return
        state = f"{action}-{request_id}-{status}"
        label = "return" if kind == "RETURN" else "refund"
        reason = " ".join(str(request.get("owner_reason") or "").split())[:200]
        if action == "return_request" and status == "PENDING":
            text = f"Order {order_id}: the {label} request was recorded by the owner. A decision is pending."
        elif action == "return_decision" and status == "REJECTED":
            text = (f"Order {order_id}: {label} request was rejected after owner review."
                    + (f" Reason: {reason}." if reason else ""))
        elif action == "return_decision" and status == "APPROVED_AWAITING_RECEIPT":
            text = f"Order {order_id}: owner approved the return request; the item awaits inspection."
        elif action == "return_decision" and status == "COMPLETED":
            text = (f"Order {order_id}: owner approved the refund request. "
                    "Any payment reimbursement needs separate provider follow-up.")
        elif action == "return_inspect" and status == "COMPLETED":
            text = (f"Order {order_id}: returned item was accepted after inspection. "
                    "Any payment reimbursement needs separate provider follow-up.")
        elif action == "return_inspect" and status == "REJECTED_AFTER_INSPECTION":
            text = (f"Order {order_id}: returned item was rejected after inspection."
                    + (f" Reason: {reason}." if reason else ""))
    if state is None or text is None or not _request_saved(db, prompt):
        return
    if action == "cancel" and prompt.get("status") == "risk_hold":
        # Cancel also resolves an order-specific review, but not a newer
        # unanswered complaint or a deliberate manual owner takeover.
        cid = customer_service._id(owner_id, prompt["customer_id"], "storefront")
        risk_note_id = customer_service._message_id(cid, f"order-{order_id}-risk_hold", "system")
        final_id = customer_service._message_id(cid, f"order-{order_id}-{state}", "system")
        with customer_service._lock_for(cid):
            doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
            messages = doc.get("messages", []) if doc else []
            risk_index = next((i for i, row in enumerate(messages)
                               if row.get("id") == risk_note_id), None)
            newer_customer = risk_index is None or any(
                row.get("role") == "customer" for row in messages[risk_index + 1:])
            previous = next((row for row in messages if row.get("id") == final_id), None)
            _web_note(db, prompt, state, text, reply_role=(
                previous["role"] if previous else "system" if newer_customer else "assistant"))
            if not newer_customer:
                current = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
                db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "human",
                    "handover_reason": "Order confirmation needs owner review",
                    "messages": {"$size": len(current["messages"])}},
                    {"$set": {"mode": "bot", "handover_reason": None}})
        queue_live_order_notice(db, owner, order, event_key=state.lower(), text=text)
        return
    _web_note(db, prompt, state, text)
    queue_live_order_notice(db, owner, order, event_key=state.lower(), text=text)


def _parse_choice(text: str, payload: str | None) -> tuple[str, str] | None:
    if isinstance(payload, str):
        button = _BUTTON.fullmatch(payload)
        if button:
            return button[1].upper(), button[2].upper()
    match = _DECISION.fullmatch(text or "")
    if not match:
        return None
    word = match[1].upper()
    return match[2].upper(), "NO" if word in ("NO", "NAHI", "NAHIN", "نہیں") else "YES"


def _reply(order_id: str, status: str, text: str) -> str:
    first = (text or "").strip().split(" ", 1)[0].upper()
    language = ("ur" if re.search(r"[\u0600-\u06ff]", text or "")
                else "roman_ur" if first in ("HAAN", "JI", "NAHI", "NAHIN") else "en")
    lines = {
        "confirmed": {
            "en": f"Order {order_id} is confirmed. Thank you!",
            "roman_ur": f"Order {order_id} confirm ho gaya hai. Shukriya!",
            "ur": f"آرڈر {order_id} کی تصدیق ہو گئی ہے۔ شکریہ!",
        },
        "risk_hold": {
            "en": f"Order {order_id} is awaiting owner approval. We will send a final update.",
            "roman_ur": f"Order {order_id} owner ki approval ka muntazir hai. Update bhejenge.",
            "ur": f"آرڈر {order_id} مالک کی منظوری کا منتظر ہے۔ ہم آپ کو اطلاع دیں گے۔",
        },
        "declined": {
            "en": f"Order {order_id} was cancelled as requested.",
            "roman_ur": f"Order {order_id} aapki request par cancel kar diya gaya.",
            "ur": f"آرڈر {order_id} آپ کی درخواست پر منسوخ کر دیا گیا۔",
        },
        "requires_requote": {
            "en": f"Order {order_id} needs a new quote or stock check. No sale was confirmed; the owner will follow up.",
            "roman_ur": f"Order {order_id} ke liye naya quote ya stock check chahiye. Order confirm nahi hua; owner rabta karega.",
            "ur": f"آرڈر {order_id} کے لیے نئی قیمت یا اسٹاک کی جانچ چاہیے۔ آرڈر کی تصدیق نہیں ہوئی؛ مالک رابطہ کرے گا۔",
        },
    }
    return lines[status][language]


def process_signed_decision(db, owner: dict, sender: str, phone_number_id: str,
                            text: str, inbound_id: str, *, context_id: str | None,
                            button_payload: str | None = None,
                            received_at: datetime | None = None) -> tuple[str, bool, str] | None:
    """Return (reply, owner_review, canonical_utterance) or None; never infer a YES."""
    parsed = _parse_choice(text, button_payload)
    plain = _CONTEXT_DECISION.fullmatch(text or "") if not parsed else None
    if (not parsed and not plain) or not re.fullmatch(r"[0-9]{8,15}", sender) or not context_id:
        return None
    query = {
        "owner_id": str(owner["_id"]), "phone_number_id": phone_number_id,
        "recipient": sender, "provider_message_id": context_id, "opt_in": True,
    }
    if parsed:
        query["_id"] = parsed[0]
    # A bare YES/NO is valid only as a direct reply to exactly one accepted
    # template message. An unrelated 24-hour conversation never selects one.
    matches = list(db.storefront_order_prompts.find(query).limit(2))
    if len(matches) != 1:
        return None
    prompt = matches[0]
    order_id = prompt["_id"]
    decision = (parsed[1] if parsed else
                "NO" if plain[1].upper() in ("NO", "NAHI", "NAHIN", "نہیں") else "YES")
    if prompt is None or not received_at or not isinstance(inbound_id, str):
        return None
    cid = customer_service._id(str(owner["_id"]), sender, f"whatsapp:{phone_number_id}")
    customer_service._check_erased_inbound(db, str(owner["_id"]), cid,
        customer_service._message_id(cid, inbound_id, "customer"))
    stamp = _utc(received_at)
    accepted = _utc(prompt.get("accepted_at")) if isinstance(prompt.get("accepted_at"), datetime) else None
    if (accepted is None or stamp < accepted - timedelta(minutes=5)
            or stamp > _now() + timedelta(minutes=1)
            or _now() - stamp > timedelta(hours=24)
            or stamp > _utc(prompt["expires_at"])):
        return None
    utterance = f"{decision} {order_id}"
    if prompt["status"] in ("confirmed", "risk_hold", "declined", "requires_requote",
                            "owner_cancelled",
                            "agent_disabled",
                            "owner_confirmed", "owner_rejected"):
        if prompt["status"] == "agent_disabled":
            # The UC-4 guard is already committed. A failed Mongo note must
            # be recoverable on Meta's duplicate delivery without booking.
            _web_note(db, prompt, "agent-disabled", prompt["decision_reply"], owner_review=True)
        return (prompt.get("decision_reply", "Order decision was already recorded."),
                prompt["status"] in ("risk_hold", "requires_requote", "agent_disabled"), utterance)
    if prompt["status"] != "accepted":
        return None
    # Read the current switch from the database: a webhook may have loaded the
    # owner before the owner disabled this agent. A signed reply is not enough
    # to override their policy, even when Meta already accepted the template.
    current_owner = db.owners.find_one({"_id": owner["_id"]})
    if not current_owner or not current_owner.get("agent_settings", {}).get("customer_commerce", False):
        reply = f"Order {order_id}: automated confirmations are paused. No order was confirmed; the owner will follow up."
        if db.storefront_order_prompts.update_one({"_id": order_id, "status": "accepted"},
                {"$set": {"status": "agent_disabled", "decision_reply": reply,
                          "decision_event": inbound_id, "updated_at": _now()}}).modified_count:
            _web_note(db, prompt, "agent-disabled", reply, owner_review=True)
        return reply, True, utterance
    if not db.storefront_order_prompts.update_one({"_id": order_id, "status": "accepted"},
            {"$set": {"status": "deciding", "decision": decision, "decision_event": inbound_id,
                      "decision_at": stamp, "updated_at": _now()}}).modified_count:
        return None
    try:
        if decision == "YES":
            if not _quote_matches(owner, prompt):
                raise order_service.OrderError("The quoted order changed; request a new confirmation.", 409)
            order = order_service.confirm_storefront_draft(owner, order_id, sender)
            status = "risk_hold" if order["status"] == "RISK_HOLD" else "confirmed"
            reply = _reply(order_id, status, text)
        else:
            order_service.cancel_storefront_draft(owner, order_id, sender)
            status = "declined"
            reply = _reply(order_id, status, text)
    except order_service.OrderError:
        status = "requires_requote"
        reply = _reply(order_id, status, text)
    db.storefront_order_prompts.update_one({"_id": order_id, "status": "deciding",
                                             "decision_event": inbound_id},
        {"$set": {"status": status, "decision_reply": reply, "updated_at": _now()}})
    if status in ("risk_hold", "requires_requote"):
        _web_note(db, prompt, status, reply, owner_review=True)
    elif status in ("confirmed", "declined"):
        _web_note(db, prompt, status, reply)
    return reply, status in ("risk_hold", "requires_requote"), utterance
