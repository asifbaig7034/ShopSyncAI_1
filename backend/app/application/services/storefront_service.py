"""Local customer storefront, isolated from owner credentials.

Customer accounts retain their own conversations across sign-ins. Older guest
tokens remain bound to their original, short-lived visitor identities and
cannot claim an account. Enquiries go to the owner's UC-3 Inbox; a separate
session-bound checkout creates a UC-4 draft only after explicit customer action.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId

from ...core.config import get_settings
from . import complaint_service, customer_service, order_service, whapi_integration_service


SESSION_LIFETIME = timedelta(hours=12)
MAX_GUEST_MESSAGES = 20
MAX_ACCOUNT_MESSAGES = 200


class StorefrontError(Exception):
    pass


class StorefrontUnavailable(StorefrontError):
    pass


class GuestSessionInvalid(StorefrontError):
    pass


class StorefrontConflict(StorefrontError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _owner(db) -> dict | None:
    return db.owners.find_one({"singleton_key": "primary_owner", "role": "owner", "demo": False})


def _whatsapp_chat(db, owner: dict) -> dict:
    """Publish only the business number from a verified, usable connection."""
    from . import integration_service
    settings = get_settings()
    status = whapi_integration_service.whapi_status(db, str(owner['_id']), settings)
    number = status.get('phone_number_id')
    if (status.get('status') == 'whapi_connected' and isinstance(number, str)
            and re.fullmatch(r'[1-9][0-9]{7,14}', number)):
        return {'available': True, 'phone_number': number}
    meta = integration_service.whatsapp_status(db, str(owner['_id']), settings)
    display = meta.get('display_phone_number')
    if (meta.get('status') == 'meta_read_verified' and isinstance(display, str)
            and re.fullmatch(r'\+?[0-9 ()-]+', display)):
        number = re.sub(r'[^0-9]', '', display)
        if re.fullmatch(r'[1-9][0-9]{7,14}', number):
            return {'available': True, 'phone_number': number}
    return {'available': False, 'phone_number': None}



def public_catalog(db) -> dict:
    owner = _owner(db)
    if owner is None:
        return {"brand_name": "ShopSync AI", "products": [],
                "whatsapp_confirmation_available": False,
                "whatsapp_chat": {"available": False, "phone_number": None}}
    try:
        products = order_service.list_products(owner)
    except Exception as exc:
        raise StorefrontUnavailable("Product catalogue is temporarily unavailable") from exc
    # Import here because the reviews module also validates products through
    # this storefront's owner-scoped catalogue.
    from .storefront_reviews import catalog_ratings
    from . import storefront_order_confirmation as confirmation

    visible = [row for row in products if row.get("active") == 1][:100]
    ratings = catalog_ratings(db, str(owner["_id"]), [row["id"] for row in visible])
    return {"brand_name": (owner.get("business_profile") or {}).get("name") or "ShopSync AI",
            "whatsapp_confirmation_available": bool(confirmation.configured_connection(db, owner)),
            "whatsapp_chat": _whatsapp_chat(db, owner),
            "products": [{**{field: row[field] for field in ("id", "sku", "name", "price_cents", "stock_qty")},
                          **{field: row[field] for field in ("image_url", "video_url") if row.get(field)},
                          **ratings.get(row["id"], {"review_count": 0, "average_rating": 0.0})}
                         for row in visible]}


def create_guest_session(db) -> dict:
    owner = _owner(db)
    if owner is None:
        raise StorefrontUnavailable("Owner has not set up this shop yet")
    now = _now()
    # A public visitor can create a fresh identity, but cannot make unlimited
    # new sessions from the local browser while old sessions remain valid.
    if db.storefront_sessions.count_documents({"created_at": {"$gte": now - timedelta(minutes=5)}}) >= 100:
        raise StorefrontConflict("Too many new local visitor sessions; try again later")
    token = secrets.token_urlsafe(32)
    visitor_id = "visitor-" + secrets.token_hex(12)
    expiry = now + SESSION_LIFETIME
    db.storefront_sessions.insert_one({
        "token_hash": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "owner_id": str(owner["_id"]), "customer_id": visitor_id,
        "created_at": now, "expires_at": expiry,
    })
    return {"access_token": token, "customer_id": visitor_id, "expires_at": expiry.isoformat()}


def guest_for_token(db, token: str) -> dict | None:
    if not isinstance(token, str) or not 32 <= len(token) <= 256:
        return None
    session = db.storefront_sessions.find_one({
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
    })
    if session is None:
        return None
    expiry = session["expires_at"]
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry <= _now():
        return None
    owner_id = session.get("owner_id", "")
    if not ObjectId.is_valid(owner_id) or not db.owners.find_one({
            "_id": ObjectId(owner_id), "role": "owner", "demo": False}):
        return None
    return session


def revoke_guest_session(db, token: str) -> bool:
    """End only this visitor's session, never a signed-in customer account."""
    guest = guest_for_token(db, token)
    if guest is None:
        return False
    result = db.storefront_sessions.delete_one({
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "owner_id": guest["owner_id"], "customer_id": guest["customer_id"],
    })
    return result.deleted_count == 1

def _conversation_id(guest: dict) -> str:
    return customer_service._id(guest["owner_id"], guest["customer_id"], "storefront")


def public_thread(db, guest: dict) -> dict | None:
    doc = db.conversations.find_one({
        "_id": _conversation_id(guest), "owner_id": guest["owner_id"],
        "customer_id": guest["customer_id"], "channel": "storefront",
    })
    if doc is None:
        return None
    data = customer_service._public(doc)
    return {"id": data["id"], "channel": "storefront", "mode": data["mode"],
            "updated_at": data["updated_at"],
            "messages": [{key: message[key] for key in
                          ("id", "role", "text", "created_at", "delivery_status")}
                         for message in data["messages"]]}


def _fingerprint(kind: str, value: object) -> str:
    encoded = json.dumps([kind, value], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _maybe_flag_complaint(db, owner: dict, cid: str, inbound_id: str, text: str | None) -> None:
    if text and customer_service.COMPLAINT_INTENT.search(text):
        complaint_service.flag_complaint(db, owner, cid, inbound_id, text, channel="storefront")


def _send(db, guest: dict, external_id: str, digest: str, text_factory,
          *, source_text: str | None = None, owner_review: bool = True) -> dict:
    cid = _conversation_id(guest)
    inbound_id = customer_service._message_id(cid, external_id, "customer")
    owner_id = guest["owner_id"]
    with customer_service._lock_for(cid):
        if guest["customer_id"].startswith("shop-") and not db.storefront_customers.find_one({"owner_id": owner_id, "customer_id": guest["customer_id"]}):
            raise GuestSessionInvalid("Customer account is unavailable")
        if guest["customer_id"].startswith("shop-") and not db.storefront_customers.find_one({"owner_id": owner_id, "customer_id": guest["customer_id"]}):
            raise GuestSessionInvalid("Customer account is unavailable")
        customer_service._check_erased_inbound(db, owner_id, cid, inbound_id)
        doc = db.conversations.find_one({
            "_id": cid, "owner_id": owner_id, "customer_id": guest["customer_id"],
            "channel": "storefront",
        })
        if doc:
            existing = next((msg for msg in doc.get("messages", []) if msg.get("id") == inbound_id), None)
            if existing is not None:
                if existing.get("storefront_request_hash") != digest:
                    raise StorefrontConflict("The message ID was already used for another request")
                if source_text:
                    owner = db.owners.find_one({"_id": ObjectId(owner_id), "role": "owner", "demo": False})
                    if owner is not None:
                        _maybe_flag_complaint(db, owner, cid, inbound_id, source_text)
                return public_thread(db, guest)
            limit = MAX_ACCOUNT_MESSAGES if guest.get("session_type") == "customer_account" else MAX_GUEST_MESSAGES
            if sum(msg.get("role") == "customer" for msg in doc.get("messages", [])) >= limit:
                raise StorefrontConflict("Conversation message limit reached; contact the owner separately")
        owner = db.owners.find_one({"_id": ObjectId(owner_id), "role": "owner", "demo": False})
        if owner is None:
            raise GuestSessionInvalid("Visitor session expired")
        text = text_factory(owner)
        customer_service._ensure_conversation(db, owner, guest["customer_id"], channel="storefront")
        if guest.get("session_type") == "customer_account":
            db.conversations.update_one({
                "_id": cid, "owner_id": owner_id, "customer_id": guest["customer_id"],
                "channel": "storefront",
            }, {"$set": {"customer_name": guest["customer_name"]}})
        message = customer_service._message(inbound_id, "customer", text)
        message["storefront_request_hash"] = digest
        customer_service._append(db, owner_id, cid, message)
        if owner_review:
            db.conversations.update_one({"_id": cid, "owner_id": owner_id, "channel": "storefront"},
                                        {"$set": {"mode": "human", "handover_reason":
                                                  "Storefront customer request needs owner review"}})
        _maybe_flag_complaint(db, owner, cid, inbound_id, source_text)
        return public_thread(db, guest)


def send_message(db, guest: dict, text: str, external_id: str) -> dict:
    clean = text.strip()
    return _send(db, guest, external_id, _fingerprint("message", clean),
                 lambda _owner: clean, source_text=clean)


def request_order(db, guest: dict, items: list[dict], note: str, external_id: str,
                  *, contact_phone: str | None = None,
                  delivery_address: str | None = None,
                  payment_preference: str | None = None,
                  whatsapp_confirmation_opt_in: bool = False) -> dict:
    # Save and display only the owner's current catalogue prices; the guest
    # supplies product IDs and quantities, never prices, totals, or status.
    # Contact and payment preferences are unverified requests, not the customer's
    # account identity or a delivery/payment instruction.
    canonical = {"items": sorted(items, key=lambda row: row["product_id"]),
                 "note": note.strip()}
    # Keep the fingerprint for older requests unchanged when the caller did
    # not supply these optional fields: exact retries remain idempotent.
    if contact_phone is not None:
        canonical["contact_phone"] = contact_phone
    if delivery_address is not None:
        canonical["delivery_address"] = delivery_address
    if payment_preference is not None:
        canonical["payment_preference"] = payment_preference
    if whatsapp_confirmation_opt_in:
        canonical["whatsapp_confirmation_opt_in"] = True
    if len({item["product_id"] for item in items}) != len(items):
        raise StorefrontConflict("Choose each product once")
    if whatsapp_confirmation_opt_in and (not contact_phone or not delivery_address
                                         or payment_preference not in ("cash_on_delivery", "bank_transfer")):
        raise StorefrontConflict("A phone number, delivery address and payment preference are needed for WhatsApp confirmation")
    from . import storefront_order_confirmation as confirmation
    if whatsapp_confirmation_opt_in and confirmation._recipient(contact_phone) is None:
        raise StorefrontConflict("Enter an international phone with country calling code, such as +923001234567")
    owner = _owner(db)
    if owner is None or str(owner["_id"]) != guest["owner_id"]:
        raise StorefrontUnavailable("Owner has not set up this shop yet")
    connection = confirmation.eligible_connection(db, owner, contact_phone) if whatsapp_confirmation_opt_in else None

    def summary(owner: dict) -> str:
        try:
            catalog = {row["id"]: row for row in order_service.list_products(owner)
                       if row.get("active") == 1}
        except Exception as exc:
            raise StorefrontUnavailable("Product catalogue is temporarily unavailable") from exc
        lines = ["Customer order request — owner review required (no order or payment created):"]
        if guest.get("session_type") == "customer_account":
            # The account name comes from the authenticated session, never
            # from an untrusted order form field.
            clean_name = " ".join(str(guest["customer_name"]).split())
            lines.append(f"Customer account: {clean_name}")
        total = 0
        for item in items:
            product = catalog.get(item["product_id"])
            quantity = item["quantity"]
            if product is None or product.get("stock_qty", 0) < quantity:
                raise StorefrontConflict("A selected product is unavailable or has insufficient stock")
            subtotal = product["price_cents"] * quantity
            total += subtotal
            lines.append(f"- {product['name']} ({product['sku']}) × {quantity}: PKR {subtotal / 100:,.2f}")
        if whatsapp_confirmation_opt_in and connection:
            lines[0] = "Customer order draft - awaiting your WhatsApp confirmation (no sale or payment yet):"
            lines.append(f"Estimated total: PKR {total / 100:,.2f}; price and stock will be rechecked when you confirm.")
        else:
            lines.append(f"Estimated total: PKR {total / 100:,.2f}; final price and availability require owner review.")
        if contact_phone:
            lines.append(f"Contact phone (customer-provided, unverified): {contact_phone}")
        if delivery_address:
            lines.append(f"Delivery address (customer-provided, unverified): {delivery_address}")
        if payment_preference == "cash_on_delivery":
            lines.append("Payment preference: Cash on delivery (requested; no payment taken).")
        elif payment_preference == "bank_transfer":
            lines.append("Payment preference: Bank transfer (requested; no payment taken).")
        if note.strip():
            lines.append("Customer note: " + note.strip())
        if whatsapp_confirmation_opt_in and connection:
            try:
                prompt = confirmation.prepare_prompt(
                    db, owner, guest, items, contact_phone, delivery_address,
                    payment_preference, external_id, connection,
                )
            except order_service.OrderError as exc:
                raise StorefrontConflict(str(exc)) from exc
            if prompt.get("quoted_total_cents") != total:
                raise StorefrontConflict("Product price changed while preparing the order; refresh and try again")
            lines.append(f"Draft {prompt['_id']} saved. An approved WhatsApp template is queued; "
                         "Meta acceptance is not proof of delivery. Reply to the template to confirm or decline.")
        elif whatsapp_confirmation_opt_in:
            lines.append("WhatsApp confirmation is not configured on this business number. "
                         "No message was sent; owner review is needed.")
        return "\n".join(lines)

    digest = _fingerprint("order_request", canonical)
    result = _send(db, guest, external_id, digest, summary, owner_review=connection is None)
    if connection is not None:
        # Only the immutable saved inbound activates the template worker. A
        # crash before this point leaves an inert draft; an exact retry resumes.
        confirmation.activate_prompt(db, owner, guest, external_id, digest)
    return result
