"""UC-4 single-brand order service boundary.

Order and product writes use the shared MongoDB transaction ledger when
MongoDB is configured. An explicit SHOPSYNC_DB supports legacy offline
ledgers. Conversation handlers pass a validated UC-1 owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from types import ModuleType

from ...core.config import get_settings
from .account_service import public_owner_settings
from .order_engine import db, service


OrderError = service.OrderError
_initialization_lock = Lock()
_initialized_paths: set[Path] = set()


@dataclass(frozen=True)
class LiveOrderReply:
    text: str
    created_order_id: str | None = None
    owner_review: bool = False
    invalid_request: bool = False


def _live_summary(order: dict, language: str) -> str:
    """Echo the actual saved quote, including its payment method, before booking."""
    if language == "ur":
        lines = [f"آرڈر کا مسودہ {order['id']}", "منتخب اشیا:"]
        lines.extend(f"{item['quantity']} × {item['name']} ({item['sku']}): "
                     f"{service.format_pkr(item['quantity'] * item['unit_price_cents'])}"
                     for item in order["items"])
        lines.extend([f"پتہ: {order['delivery_address']}",
                      f"ادائیگی: {order['payment_method']}",
                      f"کل رقم: {service.format_pkr(order['total_cents'])}",
                      f"تفصیلات درست ہوں تو CONFIRM {order['id']} بھیجیں؛ تبدیلی کے لیے EDIT بھیجیں۔"])
    elif language == "roman_ur":
        lines = [f"Order draft {order['id']}", "Products:"]
        lines.extend(f"{item['quantity']} x {item['name']} ({item['sku']}): "
                     f"{service.format_pkr(item['quantity'] * item['unit_price_cents'])}"
                     for item in order["items"])
        lines.extend([f"Delivery address: {order['delivery_address']}",
                      f"Payment: {order['payment_method']}",
                      f"Kul raqam: {service.format_pkr(order['total_cents'])}",
                      f"Details theek hon to CONFIRM {order['id']} bhejein; tabdeeli ke liye EDIT bhejein."])
    else:
        return service.draft_summary(order)
    return "\n".join(lines)


def _live_error(raw: str, language: str) -> str:
    """Return a safe correction, without exposing another customer's order."""
    lower = raw.lower()
    if "not found" in lower or "different customer" in lower:
        key = "missing"
    elif "stock" in lower or "removed" in lower or "inactive" in lower:
        key = "stock"
    elif "price changed" in lower:
        key = "price"
    elif "return window" in lower:
        key = "window"
    elif "matching website order prompt" in lower:
        key = "web"
    elif "confirmed or shipped" in lower or "unshipped" in lower or "only a draft" in lower:
        key = "state"
    else:
        key = "details"
    phrases = {
        "en": {"missing": "Order or product not found for this number.",
               "stock": "That product is unavailable or there is not enough stock. Please choose another available product.",
               "price": "The product price changed. Please request a fresh order quote.",
               "window": "The return request is outside the configured return window.",
               "web": "Please confirm the website order using its matching WhatsApp prompt.",
               "state": "This action is not available for the order in its current state.",
               "details": "Please check the order ID, quantity, delivery address and payment method."},
        "roman_ur": {"missing": "Is number ke liye order ya product nahi mila.",
                     "stock": "Yeh product available nahi ya stock kam hai. Koi aur available product chunein.",
                     "price": "Qeemat badal gayi hai. Naya order quote mangwayein.",
                     "window": "Return request ki muddat guzar chuki hai.",
                     "web": "Website order ko usi WhatsApp prompt se confirm karein.",
                     "state": "Order ki abhi ki halat mein yeh action mumkin nahi.",
                     "details": "Order ID, quantity, address aur payment method check karein."},
        "ur": {"missing": "اس نمبر کا آرڈر یا پراڈکٹ نہیں ملا۔",
               "stock": "یہ پراڈکٹ دستیاب نہیں یا اسٹاک کافی نہیں۔ دوسری دستیاب چیز منتخب کریں۔",
               "price": "قیمت بدل گئی ہے۔ نیا آرڈر خلاصہ حاصل کریں۔",
               "window": "واپسی کی مقررہ مدت گزر چکی ہے۔",
               "web": "ویب سائٹ کے آرڈر کی تصدیق اس کے متعلقہ واٹس ایپ پیغام سے کریں۔",
               "state": "آرڈر کی موجودہ حالت میں یہ کارروائی ممکن نہیں۔",
               "details": "آرڈر نمبر، مقدار، پتہ اور ادائیگی کا طریقہ چیک کریں۔"},
    }
    return phrases.get(language, phrases["en"])[key]


def process_live_customer_command(owner: dict, message_id: str, phone: str,
                                  text: str, *, language: str = "en",
                                  name: str = "") -> LiveOrderReply:
    """Run a signed, phone-matched UC-4 command with one SQLite replay key.

    The verified UC-3 caller persists the inbound Meta message first. Its
    Mongo outbox delivers the reply; the SQLite ledger must not enqueue a
    second copy. Only numeric verified sender identities can own an order.
    """
    if not get_settings().whatsapp_live_enabled:
        raise OrderError("Live WhatsApp messaging is disabled.", 409)
    if (not isinstance(phone, str) or not re.fullmatch(r"[0-9]{8,15}", phone)
            or not isinstance(message_id, str) or not 1 <= len(message_id) <= 100
            or not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000):
        raise OrderError("Verified customer phone and message ID are required.", 400)
    engine = service_for_owner(owner)
    command = text.split(maxsplit=1)[0].upper()
    # The older local command interpreter accepts the second token of
    # CONFIRM/CANCEL and ignores later words. A signed live message must be an
    # exact, affirmative command before it is allowed to mutate stock.
    if command in ("CONFIRM", "CANCEL") and not re.fullmatch(
            rf"{command}\s+[A-Fa-f0-9]{{16}}\s*", text.strip(), re.I):
        return LiveOrderReply(_live_error("Invalid order details", language),
                              invalid_request=True)
    if command in ("RETURN", "REFUND") and not re.fullmatch(
            rf"{command}\s+[A-Fa-f0-9]{{16}}\s+\S(?:[\s\S]*\S)?", text.strip(), re.I):
        return LiveOrderReply(_live_error("Invalid order details", language),
                              invalid_request=True)
    if command == "STATUS":
        try:
            return LiveOrderReply(lookup_live_order_status(owner, phone, text,
                                                           language=language))
        except OrderError as exc:
            return LiveOrderReply(_live_error(str(exc), language), invalid_request=True)
    raw = engine.chat(message_id, phone, text, name, live=True,
                      queue_outbound=False, policy=owner_order_policy(owner))
    draft = re.match(r"Draft ([A-F0-9]{16})(?:\n|$)", raw)
    if command in ("ORDER", "EDIT") and draft:
        order_id = draft.group(1)
        order = engine.get_order(order_id, requester_phone=phone)
        if order["channel"] != "whatsapp":
            raise OrderError("Only a signed WhatsApp draft can be edited here.", 409)
        return LiveOrderReply(_live_summary(order, language),
                              created_order_id=order_id if command == "ORDER" else None)
    status = re.match(r"Order ([A-F0-9]{16}): (CONFIRMED|RISK_HOLD|CANCELLED|DRAFT|SHIPPED|REJECTED)\.", raw)
    if command in ("CONFIRM", "CANCEL") and status:
        order_id, state = status.groups()
        review = state == "RISK_HOLD"
        localized_state = {
            "en": {"CONFIRMED": "confirmed", "CANCELLED": "cancelled",
                   "RISK_HOLD": "awaiting owner approval"},
            "roman_ur": {"CONFIRMED": "tasdeeq ho gaya", "CANCELLED": "cancel ho gaya",
                         "RISK_HOLD": "owner ki manzoori ka muntazir"},
            "ur": {"CONFIRMED": "تصدیق ہو گیا", "CANCELLED": "منسوخ ہو گیا",
                   "RISK_HOLD": "مالک کی منظوری کا منتظر"},
        }
        label = {
            "en": f"Order {order_id}: {localized_state['en'].get(state, state.lower())}." +
                  (" Awaiting owner approval; no stock or sale booked." if review else ""),
            "roman_ur": f"Order {order_id}: {localized_state['roman_ur'].get(state, state.lower())}." +
                        (" Owner ki manzoori ka intezar hai; stock abhi nahi kata." if review else ""),
            "ur": f"آرڈر {order_id}: {localized_state['ur'].get(state, state)}۔" +
                  (" مالک کی منظوری درکار ہے؛ اسٹاک ابھی کم نہیں ہوا۔" if review else ""),
        }
        return LiveOrderReply(label.get(language, label["en"]), owner_review=review)
    requested = re.match(r"(Return|Refund) request for ([A-F0-9]{16}) recorded for owner review\.", raw)
    if command in ("RETURN", "REFUND") and requested:
        kind, order_id = requested.groups()
        reply = {
            "en": f"{kind} request for order {order_id} has been sent for owner approval.",
            "roman_ur": f"Order {order_id} ki {kind.lower()} request owner ki manzoori ke liye bhej di hai.",
            "ur": f"آرڈر {order_id} کی {kind.lower()} درخواست مالک کی منظوری کے لیے بھیج دی گئی ہے۔",
        }
        return LiveOrderReply(reply.get(language, reply["en"]), owner_review=True)
    return LiveOrderReply(_live_error(raw, language), invalid_request=True)


def ensure_order_engine() -> None:
    """Initialize the configured ledger once per path, including in tests.

    Each operation still uses a fresh SQLite connection; this guard only
    creates the schema and recovers an interrupted outbox lease.
    """
    if db.uses_mongodb():
        db.initialize()
        return
    path = db.database_path().expanduser().resolve()
    with _initialization_lock:
        if path not in _initialized_paths or not path.is_file():
            db.initialize()
            _initialized_paths.add(path)


def service_for_owner(owner: dict) -> ModuleType:
    """Expose UC-4 operations to a verified real owner of this single brand."""
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise PermissionError("A real signed-in brand owner is required for UC-4.")
    ensure_order_engine()
    return service


def owner_order_policy(owner: dict) -> dict:
    """Take a per-request snapshot of this verified owner's UC-1 policy."""
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise PermissionError("A real signed-in brand owner is required for UC-4.")
    settings = public_owner_settings(owner)
    return {"thresholds": settings["thresholds"], "approval_rules": settings["approval_rules"],
            "return_policy": settings["return_policy"]}


def list_products(owner: dict) -> list[dict]:
    return service_for_owner(owner).product_list()


def _storefront_phone(phone: str) -> str:
    """Normalize E.164-like contact numbers; never grant access by phone alone."""
    if not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9]{8,15}", phone):
        raise OrderError("Enter a full international contact number.", 400)
    return phone.removeprefix("+")


def create_storefront_draft(owner: dict, phone: str, name: str, items: list[dict],
                            delivery_address: str, payment_method: str, source_key: str) -> dict:
    """Bind a pending web draft to this brand's UC-4 ledger once only.

    The caller must have a verified owner and an immutable server-generated
    source key. An entered phone never authenticates the customer; the caller
    must separately bind the draft to an authenticated browser session or a
    signed WhatsApp confirmation. A draft creates no sale.
    """
    engine = service_for_owner(owner)
    contact = _storefront_phone(phone)
    if payment_method not in ("COD", "BANK_TRANSFER"):
        raise OrderError("Storefront requests use COD or BANK_TRANSFER only.", 400)
    if not isinstance(source_key, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{8,150}", source_key):
        raise OrderError("Invalid storefront request reference.", 400)
    return engine.create_storefront_draft(contact, name, items, delivery_address,
                                          payment_method, source_key)


def confirm_storefront_draft(owner: dict, order_id: str, customer_phone: str) -> dict:
    """Confirm a phone-matched storefront draft and apply saved risk policy.

    Only a signed WhatsApp decision handler or a separately authenticated,
    session-bound browser checkout may invoke this boundary. Phone matching
    alone does not authenticate a customer. Scores above the risk threshold
    remain held for owner decision.
    """
    engine = service_for_owner(owner)
    sender = _storefront_phone(customer_phone)
    draft = engine.get_order(order_id, requester_phone=sender)
    if draft["channel"] != "storefront":
        raise OrderError("Storefront order not found.", 404)
    return engine.confirm(order_id, requester_phone=sender,
                          policy=owner_order_policy(owner))


def cancel_storefront_draft(owner: dict, order_id: str, customer_phone: str) -> dict:
    """Decline an unconfirmed storefront draft; a late NO cannot undo YES."""
    engine = service_for_owner(owner)
    sender = _storefront_phone(customer_phone)
    return engine.cancel_storefront_draft(order_id, requester_phone=sender)

def process_customer_command(
    owner: dict, message_id: str, phone: str, text: str, name: str = ""
) -> str:
    """Run the verified UC-4 command interpreter for a simulated customer.

    The caller, usually UC-3, must first validate the owner's UC-1 session
    and supply a stable message ID. No live WhatsApp sender is enabled here.
    """
    if not get_settings().demo_mode:
        raise OrderError("Local customer simulator is disabled.", 404)
    if not message_id or len(message_id) > 100 or len(text) > 2000:
        raise OrderError("Invalid customer command reference or text.", 400)
    return service_for_owner(owner).chat(message_id, phone, text, name, live=False,
                                         policy=owner_order_policy(owner))


def lookup_live_order_status(owner: dict, customer_id: str, text: str,
                             language: str = "en") -> str:
    """Answer a signed WhatsApp customer's order-status question read-only.

    UC-3 authenticates the webhook, selects the one connected business number
    and passes its customer identifier here. UC-4 checks that this *numeric*
    customer phone owns the order before returning any data. The engine's
    order chat command is deliberately not used: it can mutate stock/orders
    and writes to a separate, currently undrained SQLite WhatsApp outbox.
    """
    if not get_settings().whatsapp_live_enabled:
        raise OrderError("Live WhatsApp messaging is disabled.", 409)
    if not isinstance(customer_id, str) or not re.fullmatch(r"[0-9]{8,15}", customer_id):
        raise OrderError("Order status needs a verified customer phone number.", 409)
    if not isinstance(text, str):
        raise OrderError("Use STATUS ORDER_ID to check your order.", 400)
    match = re.fullmatch(r"\s*STATUS\s+([A-Fa-f0-9]{16})\s*", text, flags=re.IGNORECASE)
    if match is None:
        raise OrderError("Use STATUS ORDER_ID to check your order.", 400)
    order_id = match.group(1).upper()
    # Wrong-customer and nonexistent orders have the same error from UC-4.
    order = service_for_owner(owner).get_order(order_id, requester_phone=customer_id)
    state = order["status"].replace("_", " ").lower()
    if order["status"] == "RISK_HOLD":
        state = "awaiting owner approval"
    state_ur = {
        "DRAFT": "مسودہ", "CONFIRMED": "تصدیق شدہ", "RISK_HOLD": "مالک کی منظوری کا منتظر",
        "REJECTED": "مسترد", "SHIPPED": "روانہ ہو چکا", "CANCELLED": "منسوخ",
    }.get(order["status"], state)
    state_roman = {
        "DRAFT": "draft", "CONFIRMED": "tasdeeq ho chuka",
        "RISK_HOLD": "owner ki manzoori ka muntazir", "REJECTED": "reject ho gaya",
        "SHIPPED": "rawana ho chuka", "CANCELLED": "cancel ho gaya",
    }.get(order["status"], state)
    if language == "ur":
        reply = f"آرڈر {order_id} کی صورتحال: {state_ur}۔"
    elif language == "roman_ur":
        reply = f"Order {order_id} ka status: {state_roman}."
    else:
        reply = f"Order {order_id}: {state}."
    request = order.get("return_request")
    if request:
        kind = request["kind"].lower()
        request_state = request["status"].replace("_", " ").lower()
        if language == "ur":
            reply += f" {kind} کی درخواست: {request_state}۔"
        elif language == "roman_ur":
            reply += f" {kind} request ka status: {request_state}."
        else:
            reply += f" {kind.title()} request: {request_state}."
    return reply
