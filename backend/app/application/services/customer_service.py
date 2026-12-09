"""UC-3 customer conversations, scoped to one signed-in brand owner.

The owner-only simulator shares UC-4's order ledger for product and order
answers. Verified WhatsApp inbound messages use a separate conversation and
persist queued outbound text in MongoDB before delivery. Per-conversation locks
serialize local requests in one process; Mongo conditional writes and stable
message IDs protect duplicate webhook submissions across processes. Verified
numeric WhatsApp senders may submit explicit UC-4 commands with a separate
SQLite replay key; ambiguous purchase requests ask for missing details.
"""

from __future__ import annotations

import hashlib
import json
import re
from threading import RLock
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from . import complaint_service, customer_budget, order_service
from .customer_intent import classify_intent_language


MAX_MESSAGES = 500
WINDOW = timedelta(hours=24)
# Keep a bounded number of locks regardless of conversation count. Unrelated
# conversations in the same stripe can briefly queue behind an order command.
_STRIPES = tuple(RLock() for _ in range(64))


def _lock_for(cid: str) -> RLock:
    # The owner inbox also accepts arbitrary URL identifiers; invalid IDs must
    # still produce a scoped 404, not fail here before the Mongo lookup.
    digest = hashlib.sha256(cid.encode()).digest()
    return _STRIPES[int.from_bytes(digest[:4], "big") % len(_STRIPES)]


ORDER_COMMAND = re.compile(r"^(?:ORDER|EDIT|CONFIRM|STATUS|CANCEL|RETURN|REFUND)\b", re.I)
# An explicit return/refund request is an order action even when its reason
# contains complaint language (for example, "wrong size"). It must first
# create the owner's PENDING review item in the order ledger.
RETURN_COMMAND = re.compile(r"^(?:RETURN|REFUND)\s+[A-Fa-f0-9]{16}\s+\S(?:[\s\S]*\S)?$", re.I)
ORDER_INTENT = re.compile(r"\b(?:order|buy|purchase|refund|return|cancel|kharid|kharidna|khareed|khareedna|wapas|wapis|mangwa|mera order)\b|آرڈر|خرید|واپس|منسوخ", re.I)
# Safe shopping discovery can be answered from the public catalogue; an
# explicit Whapi order change still needs owner review.
WHAPI_ORDER_ACTION = re.compile(
    r"\b(?:cancel|refund|return|exchange|reimburse|wapas|wapis|mansookh)\b|واپس|منسوخ", re.I,
)
SHOP_DISCOVERY = re.compile(
    r"\b(?:what do you sell|what can i buy|what(?:'s| is) for sale|"
    r"(?:aap |ap )?kya bechte (?:ho|hain))\b|کیا (?:بیچتے|فروخت کرتے) ہیں", re.I,
)


HUMAN_INTENT = re.compile(r"\b(?:human|owner|manager|insaan|insan|malik|agent se)\b|انسان|مالک|نمائند", re.I)
COMPLAINT_INTENT = re.compile(
    r"\b(?:complaint|broken|damaged|wrong item|shikayat|kharab|naraz)\b|شکایت|خراب|تاخیر"
    r"|\b(?:wrong size|wrong product|faulty item|faulty product|galat\s+(?:item|product|size|saman|cheez))\b"
    r"|\b(?:late|delayed|lost|missing)\s+(?:delivery|shipment|parcel|package|order)\b"
    r"|\b(?:delivery|shipment|parcel|package|order)\s+(?:is\s+)?(?:late|delayed|lost|missing|nahi aaya|nahi aya)\b"
    r"|\b(?:delivery|shipment|parcel|package|order|courier)\s+(?:bohat\s+)?(?:der|late|takhir)\b"
    r"|\b(?:package|parcel|shipment|order|delivery)\b.{0,30}\b(?:has\s+not|did\s+not|never)\s+(?:arrive|arrived|come)\b"
    r"|\b(?:mera|meri|mere)\s+(?:delivery|parcel|order)\s+(?:abhi\s+)?(?:nahi aaya|nahi aya|nahi mila)\b"
    r"|\b(?:parcel|delivery|order|courier)\b.{0,30}\b(?:nahi|nahin)\s+(?:pohncha|pohcha|pahucha|aaya|aya|mila)\b"
    r"|غلط\s+(?:چیز|سامان|آئٹم|پراڈکٹ)"
    r"|(?:ڈیلیوری|ڈلیوری|پارسل|آرڈر).{0,30}(?:دیر|نہیں آیا|نہیں پہنچا|نہیں ملا|گم)", re.I,
)
PRODUCT_INTENT = re.compile(r"\b(?:product|products|catalogue|catalog|option|options|recommend|suggest|dikhao|price|cost|stock|available|availability|qeemat|keemat|kimat|daam|rate)\b|مصنوعات|تجویز|دکھائیں|قیمت|دستیاب|اسٹاک", re.I)
DELIVERY_INTENT = re.compile(r"\b(?:delivery|shipping|courier|dispatch|deliver|ship|kitne din|kitni dair)\b|ڈیلیوری|ترسیل|پہنچنے|کتنے دن", re.I)
TRACKING_INTENT = re.compile(r"\b(?:my|mera|meri|mere|track|tracking|status|where)\b|میرا|میری|کہاں", re.I)
SHIPMENT_ETA = re.compile(
    r"\b(?:my|mera|meri|mere)\b.{0,35}\b(?:parcel|shipment|package|delivery|courier|arriv\w*)\b"
    r"|\b(?:track|tracking|where)\b.{0,35}\b(?:parcel|shipment|package|delivery|arriv\w*)\b"
    r"|\bwhen\b.{0,35}\b(?:parcel|shipment|package|arriv\w*)\b"
    r"|(?:میرا|میری).{0,25}(?:پارسل|ڈیلیوری|آرڈر)|(?:پارسل|ڈیلیوری).{0,25}(?:کب|کہاں)", re.I,
)
RECOMMEND_INTENT = re.compile(r"\b(?:recommend|recommendation|suggest|similar|aur koi|kuch aur|dikhao)\b|تجویز|مشورہ|ملتی جلتی|اور کوئی", re.I)

TEXT = {
    "greeting": {
        "en": "Hello! Ask about our products, prices and availability, or ask to speak to the owner.",
        "roman_ur": "Assalam o alaikum! Products, qeemat aur stock ke bare mein pooch sakte hain, ya owner se baat kar sakte hain.",
        "ur": "السلام علیکم! مصنوعات، قیمت اور دستیابی کے بارے میں پوچھیں، یا مالک سے بات کریں۔",
    },
    "missing": {
        "en": "Please share the product name or code. Available products: ",
        "roman_ur": "Product ka naam ya code bata dein. Filhal dastiyab products: ",
        "ur": "براہ کرم پراڈکٹ کا نام یا کوڈ بتائیں۔ دستیاب مصنوعات: ",
    },
    "human": {
        "en": "I have flagged this conversation for the owner. Automatic replies are paused.",
        "roman_ur": "Conversation owner ko bhej di hai. Automatic replies band hain.",
        "ur": "یہ گفتگو مالک کو بھیج دی گئی ہے۔ خودکار جوابات روک دیے گئے ہیں۔",
    },
    "uncertain": {
        "en": "I cannot answer this accurately. I have flagged your message for the owner.",
        "roman_ur": "Is sawal ka yaqini jawab nahi mil raha. Message owner ko bhej diya hai.",
        "ur": "اس سوال کا یقینی جواب نہیں مل رہا۔ پیغام مالک کو بھیج دیا گیا ہے۔",
    },
    "model_unavailable": {
        "en": "The assistant is temporarily unavailable. I have sent your question to the owner.",
        "roman_ur": "Assistant filhal available nahi. Ap ka sawal owner ko bhej diya hai.",
        "ur": "معاون فی الحال دستیاب نہیں۔ آپ کا سوال مالک کو بھیج دیا گیا ہے۔",
    },
    "no_stock": {
        "en": "No products are currently in stock.",
        "roman_ur": "Filhal koi product stock mein nahi hai.",
        "ur": "فی الحال کوئی مصنوعات اسٹاک میں دستیاب نہیں ہیں۔",
    },
    "no_alternative": {
        "en": "No other in-stock product is available to suggest right now.",
        "roman_ur": "Is waqt koi doosra in-stock product suggest karne ke liye nahi hai.",
        "ur": "فی الحال تجویز کے لیے کوئی دوسری دستیاب مصنوعات نہیں ہیں۔",
    },
}


class ConversationError(Exception):
    """A customer conversation could not be processed as requested."""


class ConversationNotFound(ConversationError):
    """The conversation does not exist under this owner."""


class ConversationConflict(ConversationError):
    """The external message ID was reused or the operation is not allowed."""


class ErasedMessageReplay(ConversationConflict):
    """An old inbound event must be acknowledged without restoring erased data."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id(owner_id: str, customer_id: str, channel: str = "demo") -> str:
    return hashlib.sha256(f"{owner_id}:{channel}:{customer_id}".encode()).hexdigest()[:32]


def _live_id(owner_id: str, customer_id: str, phone_number_id: str,
             provider: str = "meta") -> str:
    # Preserve Meta's existing identity while keeping Whapi conversations and
    # customer profiles separate if both providers use the same number.
    namespace = ("whatsapp:whapi:" if provider == "whapi" else "whatsapp:")
    return _id(owner_id, customer_id, namespace + phone_number_id)


def _profile_id(owner_id: str, customer_id: str, channel: str,
                phone_number_id: str | None) -> str:
    """Stable owner/channel-scoped reference without a second copy of the phone."""
    identity = ("uc3-profile-v1", owner_id, channel, phone_number_id, customer_id)
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def _message_id(conversation_id: str, external_id: str, role: str) -> str:
    return role + "-" + hashlib.sha256(f"{conversation_id}:{role}:{external_id}".encode()).hexdigest()


def _check_erased_inbound(db, owner_id: str, cid: str, inbound_id: str) -> None:
    # A finite tombstone protects erasure against provider retries without
    # preventing a customer from starting a fresh conversation later.
    marker = db.customer_erasure_tombstones.find_one({"_id": cid, "owner_id": owner_id})
    if marker is None:
        return
    if marker.get("status") == "erasing":
        raise ConversationConflict("Conversation erasure is in progress")
    if (marker.get("status") == "complete"
            and inbound_id in (marker.get("erased_inbound_ids") or ())):
        raise ErasedMessageReplay("Previously erased customer message")


def _message(message_id: str, role: str, text: str, *,
             delivery_status: str = "simulated", created_at: datetime | None = None) -> dict:
    return {
        "id": message_id, "role": role, "text": text, "created_at": created_at or _now(),
        "delivery_status": delivery_status,
    }


def _stamp(value: datetime) -> str:
    # PyMongo's default datetime decoding returns naive UTC; label it as UTC
    # rather than accidentally displaying it in the browser's local timezone.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def language_of(text: str) -> str:
    if re.search(r"[\u0600-\u06ff]", text):
        return "ur"
    if re.search(r"\b(?:hai|hain|kya|kia|mujhe|chahiye|batao|kitne|kitni|kitna|ka|ki|ke|aap|mera|meri|se|yeh|ye|nahi|nahin|galat|bheja|pohncha|pohcha|karna|karo|salam|assalam|qeemat|keemat|kimat|daam)\b", text, re.I):
        return "roman_ur"
    return "en"


def _public(doc: dict, *, full: bool = True) -> dict:
    last = doc.get("last_message", "")
    result = {
        "id": doc["id"], "business_id": doc["owner_id"],
        "channel": doc.get("channel", "demo"),
        "customer_id": doc["customer_id"], "customer_name": doc.get("customer_name") or "Customer",
        "customer_profile_id": doc.get("customer_profile_id"),
        "mode": doc.get("mode", "bot"), "language": doc.get("language", "en"),
        "ai_mode": doc.get("ai_mode", "local_rules"),
        "updated_at": _stamp(doc["updated_at"]), "last_message": {"text": last},
        "handover_reason": doc.get("handover_reason"),
    }
    if doc.get("provider") == "whapi" and doc.get("channel") == "whatsapp":
        result["provider"] = "whapi"
    if doc.get("channel") == "storefront" and not full:
        # Keep the customer's exact latest question visible to the owner even
        # after an agent or the owner answers it. Only unanswered messages
        # count towards the owner-attention badge.
        messages = doc.get("messages", [])
        last_answer = next((idx for idx in range(len(messages) - 1, -1, -1)
                            if messages[idx].get("role") in ("assistant", "owner")), -1)
        waiting = [message for message in messages[last_answer + 1:]
                   if message.get("role") == "customer"]
        result["pending_customer_queries"] = len(waiting) if doc.get("mode") == "human" else 0
        latest = next((message for message in reversed(messages)
                       if message.get("role") == "customer"), None)
        if latest:
            result["last_customer_query"] = {"text": latest["text"]}
    llm_attention = doc.get("llm_attention")
    if isinstance(llm_attention, dict) and llm_attention.get("reason") == "customer_model_unavailable":
        result["llm_attention"] = {
            "reason": "customer_model_unavailable",
            "at": _stamp(llm_attention["at"]) if isinstance(llm_attention.get("at"), datetime)
                  else llm_attention.get("at"),
        }
    attention = doc.get("delivery_attention")
    if isinstance(attention, dict) and attention.get("status") in ("failed", "expired", "uncertain"):
        result["delivery_attention"] = {
            "message_id": attention.get("message_id"),
            "status": attention["status"], "reason": attention.get("reason"),
            "at": _stamp(attention["at"]) if isinstance(attention.get("at"), datetime)
                  else attention.get("at"),
        }
    if full:
        result["messages"] = [
            {**{key: (_stamp(value) if key == "delivered_at" and isinstance(value, datetime)
                      else value) for key, value in message.items()
                if key not in ("window_expires_at", "connection_fingerprint")},
             "created_at": _stamp(message["created_at"])}
            for message in doc.get("messages", [])
        ]
    return result


def list_conversations(db, owner: dict) -> list[dict]:
    owner_id = str(owner["_id"])
    return [_public(doc, full=False) for doc in db.conversations.find({"owner_id": owner_id})
            .sort("updated_at", -1).limit(200)]


def get_conversation(db, owner: dict, conversation_id: str) -> dict:
    doc = db.conversations.find_one({"_id": conversation_id, "owner_id": str(owner["_id"])})
    if doc is None:
        raise ConversationNotFound("Conversation not found")
    return _public(doc)


def _append(db, owner_id: str, cid: str, message: dict, *, expected_mode: str | None = None) -> bool:
    query = {"_id": cid, "owner_id": owner_id,
             "messages.id": {"$ne": message["id"]}, "messages.499": {"$exists": False}}
    if expected_mode is not None:
        query["mode"] = expected_mode
    result = db.conversations.update_one(query, {"$push": {"messages": message},
                                                 "$set": {"last_message": message["text"], "updated_at": _now()}})
    if result.modified_count:
        return True
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc is None:
        raise ConversationNotFound("Conversation not found")
    existing = next((item for item in doc["messages"] if item["id"] == message["id"]), None)
    if existing is not None:
        if existing["text"] != message["text"] or existing["role"] != message["role"]:
            raise ConversationConflict("external_id was already used for different message text")
        return False
    if len(doc["messages"]) >= MAX_MESSAGES:
        raise ConversationConflict("Conversation message limit reached; owner review required")
    if expected_mode is not None and doc["mode"] != expected_mode:
        return False
    raise ConversationConflict("Conversation could not be updated")


def _ensure_conversation(db, owner: dict, customer_id: str, *, channel: str = "demo",
                         phone_number_id: str | None = None,
                         provider: str = "meta") -> str:
    owner_id = str(owner["_id"])
    cid = _id(owner_id, customer_id,
              ("whatsapp:whapi:" if provider == "whapi" else "whatsapp:") + str(phone_number_id)
              if channel == "whatsapp" else channel)
    if channel == "storefront" and customer_id.startswith("shop-") and not db.storefront_customers.find_one({"owner_id": owner_id, "customer_id": customer_id}):
        raise ConversationConflict("Customer account is unavailable")
    doc = {
        "id": cid, "owner_id": owner_id, "channel": channel,
        "customer_id": customer_id, "customer_name": "Customer", "mode": "bot",
        "language": "en", "updated_at": _now(), "last_message": "",
        "handover_reason": None, "messages": [],
    }
    if channel == "whatsapp":
        doc["phone_number_id"] = phone_number_id
        if provider == "whapi":
            doc["provider"] = "whapi"
    try:
        db.conversations.update_one({"_id": cid}, {"$setOnInsert": doc}, upsert=True)
    except DuplicateKeyError:
        pass  # Another copy of this same customer request initialized the row.
    saved = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if (saved is None or saved.get("channel", "demo") != channel
            or saved.get("customer_id") != customer_id
            or (channel == "whatsapp" and (
                saved.get("phone_number_id") != phone_number_id
                or saved.get("provider", "meta") != provider))):
        raise ConversationConflict("Customer conversation identity changed; owner review required")

    profile_id = _profile_id(owner_id, customer_id,
                             "whatsapp:whapi" if channel == "whatsapp" and provider == "whapi"
                             else channel, phone_number_id)
    if saved.get("customer_profile_id") not in (None, profile_id):
        raise ConversationConflict("Customer profile identity changed; owner review required")
    # An earlier conversation may predate profiles. On the next inbound message,
    # safely create one opaque profile and link it without changing chat history.
    # The deterministic _id makes replay/concurrent webhook delivery idempotent.
    db.customer_profiles.update_one({"_id": profile_id}, {"$setOnInsert": {
        "owner_id": owner_id,
        "channel": "whatsapp:whapi" if channel == "whatsapp" and provider == "whapi"
                   else channel, "conversation_id": cid,
        "created_at": _now(),
    }}, upsert=True)
    profile = db.customer_profiles.find_one({
        "_id": profile_id, "owner_id": owner_id,
        "channel": "whatsapp:whapi" if channel == "whatsapp" and provider == "whapi"
                   else channel, "conversation_id": cid,
    })
    if profile is None:
        raise ConversationConflict("Customer profile identity changed; owner review required")
    db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                {"$set": {"customer_profile_id": profile_id}})
    return cid


def _products(owner: dict) -> list[dict]:
    # The UC-4 owner-scoped facade shares its one SQLite catalogue with orders.
    # Never quote prices or stock from UC-2's separate, synthetic Mongo fixture.
    return order_service.list_products(owner)


def _matching_products(text: str, products: list[dict]) -> list[dict]:
    t = text.casefold()
    return [p for p in products if any(
        re.search(r"(?<!\w)" + re.escape(str(value).casefold()) + r"(?!\w)", t)
        for value in (p.get("name"), p.get("sku"), p.get("id")) if value
    )]


def _product_reply(text: str, language: str, products: list[dict], history: list[dict]) -> str:
    selected = _matching_products(text, products)
    t = text.casefold()
    if not selected and re.fullmatch(r"\s*(?:what is (?:its |the )?|iski |is ki |اس کی )?(?:price|stock|available|availability|qeemat|keemat|kimat|daam|قیمت|دستیاب)(?: hai| kya hai| hai kya)?\s*[?.!]*\s*", t):
        for message in reversed(history[-6:]):
            selected = _matching_products(message["text"], products)
            if selected:
                break
    if not selected and re.search(r"\b(?:recommend|suggest|products|catalogue|catalog|options|dikhao)\b|تجویز|مصنوعات|دکھائیں", text, re.I):
        selected = [p for p in products if p.get("stock_qty", 0) > 0][:5]
    if not selected:
        names = ", ".join([p["name"] for p in products if p.get("stock_qty", 0) > 0][:5])
        return TEXT["missing"][language] + (names or TEXT["no_stock"][language])
    return _format_products(selected, language)


def _format_products(products: list[dict], language: str) -> str:
    lines = []
    for p in products[:5]:
        price = f"PKR {p['price_cents'] / 100:,.2f}"
        stock = p.get("stock_qty", 0)
        if language == "ur":
            line = f"{p['name']} — قیمت: {price}۔ دستیاب اسٹاک: {stock}۔"
        elif language == "roman_ur":
            line = f"{p['name']} — Qeemat: {price}. Stock mein: {stock}."
        else:
            line = f"{p['name']} — Price: {price}. Available stock: {stock}."
        if not stock:
            line += {"ur": " فی الحال اسٹاک ختم ہے۔", "roman_ur": " Filhal stock khatam hai.", "en": " Currently out of stock."}[language]
        lines.append(line)
    return "\n".join(lines)


def _delivery_reply(owner: dict, language: str) -> str | None:
    """Quote the owner's saved delivery terms, never invent shipping facts."""
    details = (owner.get("business_profile") or {}).get("delivery_options")
    if not isinstance(details, str) or not details.strip():
        return None
    prefix = {
        "en": "Our saved delivery options: ",
        "roman_ur": "Hamari saved delivery options: ",
        "ur": "ہمارے محفوظ کردہ ڈیلیوری کے اختیارات: ",
    }[language]
    return prefix + details.strip()[:500]


def _name_terms(product: dict) -> set[str]:
    return {word for word in re.findall(r"[^\W_]+", str(product.get("name", "")).casefold())
            if len(word) >= 3}


def _recommendation_reply(text: str, language: str, products: list[dict],
                          history: list[dict]) -> str:
    """Choose in-stock options from this customer's own stated product interest.

    We infer no personal attributes and never read another customer's thread.
    A similarity claim is made only when two saved product names share terms.
    """
    available = [p for p in products[:100] if p.get("stock_qty", 0) > 0]
    if not available:
        return {
            "en": "No products are currently in stock.",
            "roman_ur": "Filhal koi product stock mein nahi hai.",
            "ur": "فی الحال کوئی مصنوعات اسٹاک میں دستیاب نہیں ہیں۔",
        }[language]

    reference = next(iter(_matching_products(text, products)), None)
    if reference is None:
        for message in reversed(history[-30:]):
            if message.get("role") != "customer":
                continue
            matches = _matching_products(message.get("text", ""), products)
            if matches:
                reference = matches[0]
                break

    wants_other = bool(re.search(r"\b(?:another|other|similar|aur koi|kuch aur)\b|اور کوئی|ملتی جلتی", text, re.I))
    if reference is not None and wants_other:
        available = [p for p in available if p.get("id") != reference.get("id")]
        if not available:
            return TEXT["no_alternative"][language]

    if reference is not None:
        terms = _name_terms(reference)
        similar = [p for p in available if p.get("id") != reference.get("id")
                   and terms.intersection(_name_terms(p))]
        similar.sort(key=lambda p: (-len(terms.intersection(_name_terms(p))), p.get("name", "")))
        if similar:
            if not wants_other and reference in available:
                similar.insert(0, reference)
            prefix = {
                "en": "Available products similar to what you asked about: ",
                "roman_ur": "Ap ki pichli pasand jaisay available products: ",
                "ur": "آپ کے پوچھے گئے پراڈکٹ سے ملتی جلتی دستیاب مصنوعات: ",
            }[language]
            return prefix + "\n" + _format_products(similar, language)

    prefix = {
        "en": "Currently available products: ",
        "roman_ur": "Filhal dastiyab products: ",
        "ur": "فی الحال دستیاب مصنوعات: ",
    }[language]
    return prefix + "\n" + _format_products(available, language)


def _informational_reply(owner: dict, text: str, language: str,
                         history: list[dict], *, intent_hint: str = "unknown") -> tuple[str | None, str]:
    """Return only owner-authored delivery terms or owner-scoped UC-4 facts.

    A specific delivery/tracking question needs human review; a generic
    delivery-options question may quote the policy saved in owner settings.
    Optional AI classification chooses a factual answer path, never its text.
    """
    if SHIPMENT_ETA.search(text):
        return None, "Delivery status needs an order ID or owner review"
    if DELIVERY_INTENT.search(text):
        if TRACKING_INTENT.search(text):
            return None, "Delivery status needs an order ID or owner review"
        reply = _delivery_reply(owner, language)
        return reply, "Delivery options are not configured"

    try:
        products = _products(owner)
    except Exception:
        return None, "Product catalogue unavailable"
    if customer_budget.has_budget_request(text):
        limit = customer_budget.budget_cents(text)
        if limit is None:
            return customer_budget.ASK_FOR_AMOUNT[language], ""
        return customer_budget.suggest_in_budget(text, language, products, limit_cents=limit), ""
    if RECOMMEND_INTENT.search(text):
        return _recommendation_reply(text, language, products, history), ""
    if PRODUCT_INTENT.search(text) or _matching_products(text, products):
        return _product_reply(text, language, products, history), ""

    # A privacy-filtered model hint selects only a factual answer path. If
    # unavailable or unsafe to classify, unknown requests go to the owner.
    if intent_hint == "delivery":
        reply = _delivery_reply(owner, language)
        return reply, "Delivery options are not configured"
    if intent_hint == "recommendation":
        return _recommendation_reply(text, language, products, history), ""
    if intent_hint == "product":
        return _product_reply(text, language, products, history), ""
    return None, "Assistant cannot answer accurately"


def _customer_hint(text: str, language: str) -> tuple[str, str, str]:
    """Use only a safe local model hint; never override explicit Urdu text."""
    labels = classify_intent_language(
        text, fallback_intent="unknown", fallback_language=language,
        report_status=True,
    )
    # Older app callers and test doubles still return the original two labels.
    intent, suggested_language = labels[:2]
    status = labels[2] if len(labels) == 3 else "classified"
    if language == "en" and suggested_language == "roman_ur":
        language = "roman_ur"
    return intent, language, status


def _save_customer_model_status(db, owner_id: str, cid: str, language: str,
                                status: str) -> None:
    update = {"$set": {"language": language,
                       "ai_mode": "groq" if status == "classified" else "local_rules"}}
    if status == "unavailable":
        update["$set"]["llm_attention"] = {
            "reason": "customer_model_unavailable", "at": _now(),
        }
    elif status == "classified":
        update["$unset"] = {"llm_attention": ""}
    db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"}, update)


def _handover(db, owner_id: str, cid: str, reason: str, reply_id: str,
              lang: str, phrase: str, *, live: bool = False) -> None:
    # One document update keeps the human takeover and acknowledgement together.
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc is None or doc["mode"] != "bot":
        return
    if any(m["id"] == reply_id for m in doc["messages"]):
        return
    if len(doc["messages"]) >= MAX_MESSAGES:
        raise ConversationConflict("Conversation message limit reached; owner review required")
    msg = _message(reply_id, "system", phrase,
                   delivery_status="queued" if live else "simulated")
    if live:
        msg["window_expires_at"] = _utc(doc["last_inbound_at"]) + WINDOW
        msg["connection_fingerprint"] = doc["connection_fingerprint"]
    db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot",
                                 "messages.id": {"$ne": reply_id}, "messages.499": {"$exists": False}},
                                {"$set": {"mode": "human", "language": lang, "handover_reason": reason,
                                          "last_message": msg["text"], "updated_at": _now()},
                                 "$push": {"messages": msg}})



def _try_customer_agent(db,owner,doc,text,inbound_id,language,*,session=None,external_id=None):
    # Exact legacy commands preserve their signed/idempotent protocol. Ordinary
    # natural-language requests use the bounded model tool loop instead.
    if re.match(r"^\s*(?:ORDER\s+\S+\s+\d+\s*\||EDIT\s+[A-Fa-f0-9]{16}\s+|(?:CONFIRM|STATUS|CANCEL)\s+[A-Fa-f0-9]{16}\s*$|(?:RETURN|REFUND)\s+[A-Fa-f0-9]{16}\s+)",text,re.I):
        return None
    if re.fullmatch(r"\s*(?:hello|hi|hey|salam|assalam o alaikum)\s*[!.]*\s*",text,re.I):
        return None
    from .customer_agent import respond
    return respond(db,owner,doc.get('_id') or doc['id'],text,inbound_id,language,session=session,external_id=external_id)

def receive_demo_message(db, owner: dict, customer_id: str, text: str, external_id: str | None) -> dict:
    cid = _id(str(owner["_id"]), customer_id)
    with _lock_for(cid):
        return _receive_unlocked(db, owner, customer_id, text, external_id)


def _receive_unlocked(db, owner: dict, customer_id: str, text: str, external_id: str | None) -> dict:
    owner_id = str(owner["_id"])
    cid = _id(owner_id, customer_id)
    inbound_id = _message_id(cid, external_id or uuid4().hex, "customer")
    _check_erased_inbound(db, owner_id, cid, inbound_id)
    _ensure_conversation(db, owner, customer_id)
    reply_id = "out-" + inbound_id.removeprefix("customer-")
    _append(db, owner_id, cid, _message(inbound_id, "customer", text))
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc["mode"] == "human":
        if COMPLAINT_INTENT.search(text):
            # Idempotent complaint storage also repairs an interrupted first
            # attempt that handed over but stopped before saving its case.
            complaint_service.flag_complaint(db, owner, cid, inbound_id, text, channel="demo")
        return _public(doc)
    if any(item["id"] == reply_id for item in doc["messages"]):
        if COMPLAINT_INTENT.search(text):
            complaint_service.flag_complaint(db, owner, cid, inbound_id, text, channel="demo")
        return _public(doc)
    language = language_of(text)
    db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"},
                                {"$set": {"language": language, "ai_mode": "local_rules"}})
    if not owner.get("agent_settings", {}).get("customer_commerce", False):
        db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"},
                                    {"$set": {"mode": "human", "handover_reason": "Customer Agent is disabled in owner settings"}})
    elif HUMAN_INTENT.search(text):
        _handover(db, owner_id, cid, "Customer requested the owner", reply_id, language, TEXT["human"][language])
    elif COMPLAINT_INTENT.search(text):
        _handover(db, owner_id, cid, "Customer complaint requires owner attention", reply_id, language, TEXT["human"][language])
    elif (agent_result := _try_customer_agent(db,owner,doc,text,inbound_id,language)) is not None:
        if agent_result['status']=='handover' or agent_result.get('needs_owner_review'):
            _handover(db,owner_id,cid,'Customer agent needs owner assistance',reply_id,language,agent_result['reply'])
        else:
            _append(db,owner_id,cid,_message(reply_id,'assistant',agent_result['reply']),expected_mode='bot')
    elif ORDER_COMMAND.match(text):
        # The deterministic inbound ID is the idempotency key for UC-4.
        try:
            reply = order_service.process_customer_command(owner, inbound_id, customer_id, text)
        except order_service.OrderError as exc:
            reply = str(exc)
        except Exception:
            # An unknown outcome must not be presented as a confirmed order.
            _handover(db, owner_id, cid, "Order processing unavailable; check the order ledger",
                      reply_id, language, TEXT["human"][language])
            return get_conversation(db, owner, cid)
        _append(db, owner_id, cid, _message(reply_id, "assistant", reply), expected_mode="bot")
    elif ORDER_INTENT.search(text):
        _handover(db, owner_id, cid, "Order request needs an order ID or owner review",
                  reply_id, language, TEXT["human"][language])
    elif re.fullmatch(r"\s*(?:hello|hi|hey|salam|assalam[^.!]*|السلام[^.!]*|سلام)\s*[!.]*\s*", text, re.I):
        _append(db, owner_id, cid, _message(reply_id, "assistant", TEXT["greeting"][language]), expected_mode="bot")
    else:
        intent_hint, language, model_status = _customer_hint(text, language)
        _save_customer_model_status(db, owner_id, cid, language, model_status)
        reply, reason = _informational_reply(
            owner, text, language, doc["messages"][:-1], intent_hint=intent_hint,
        )
        if reply is not None:
            _append(db, owner_id, cid, _message(reply_id, "assistant", reply), expected_mode="bot")
        else:
            _handover(db, owner_id, cid,
                      "Customer intent model unavailable; owner review needed" if model_status == "unavailable" else reason,
                      reply_id, language,
                      TEXT["model_unavailable" if model_status == "unavailable" else "uncertain"][language])
    if COMPLAINT_INTENT.search(text):
        # Even an agent-off handover must leave a durable owner complaint case.
        complaint_service.flag_complaint(db, owner, cid, inbound_id, text, channel="demo")
    return get_conversation(db, owner, cid)


def _valid_recipient(value: str) -> bool:
    # Business-scoped user IDs are sent via Graph's `recipient` field; retain
    # the entire identifier rather than trying to extract a phone number.
    return bool(re.fullmatch(r"(?:[0-9]{8,20}|[A-Z]{2}\.[A-Za-z0-9]{1,128})", value))


def _connection_fingerprint(record: dict) -> str:
    # An owner replacing even the same phone number's credential invalidates
    # old queued messages. A read-only re-verification of the *same* token
    # updates verified_at but must not invalidate a pending message.
    key = (f"{record.get('_id')}:{record.get('token_ciphertext')}:"
           f"{record.get('phone_number_id')}:{record.get('waba_id')}")
    if record.get("channel") == "whapi":
        key += f":{record.get('whapi_channel_id')}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _can_reply(doc: dict, now: datetime | None = None) -> bool:
    inbound = doc.get("last_inbound_at")
    if not isinstance(inbound, datetime):
        return False
    elapsed = _utc(now or _now()) - _utc(inbound)
    return timedelta(0) <= elapsed < WINDOW


def _live_message(reply_id: str, role: str, phrase: str, doc: dict) -> dict:
    msg = _message(reply_id, role, phrase, delivery_status="queued")
    msg["window_expires_at"] = _utc(doc["last_inbound_at"]) + WINDOW
    msg["connection_fingerprint"] = doc["connection_fingerprint"]
    return msg


def _enqueue_live_messages(db, owner_id: str, cid: str) -> None:
    """Recoverable outbox: the embedded queued message is the durable source.

    If a process crashes after appending but before creating the job, the
    background worker recreates it from this same source document. Stable IDs
    make repeated webhook and owner submissions safe.
    """
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id, "channel": "whatsapp"})
    if doc is None:
        raise ConversationNotFound("Conversation not found")
    for msg in doc["messages"]:
        if msg.get("delivery_status") != "queued" or msg["role"] == "customer":
            continue
        job_id = f"wa:{cid}:{msg['id']}"
        db.whatsapp_outbox.update_one(
            {"_id": job_id}, {"$setOnInsert": {
                "owner_id": owner_id, "conversation_id": cid, "message_id": msg["id"],
                "phone_number_id": doc["phone_number_id"],
                "provider": doc.get("provider", "meta"),
                "recipient": doc["customer_id"], "text": msg["text"],
                "connection_fingerprint": msg.get("connection_fingerprint"),
                "status": "queued", "attempts": 0, "next_attempt_at": _now(),
                "expires_at": msg["window_expires_at"], "created_at": msg["created_at"],
            }}, upsert=True,
        )


def _order_guidance(owner: dict, text: str, language: str, *, provider: str = "meta") -> str:
    """Ask for details using only the current catalogue, never invent stock."""
    instruction = {
        "en": ("To order, send: ORDER SKU QUANTITY | delivery address | COD or BANK_TRANSFER. "
               "I will send a full summary for your confirmation. For an existing order, send "
               "STATUS ORDER_ID, CANCEL ORDER_ID, RETURN ORDER_ID reason or REFUND ORDER_ID reason."),
        "roman_ur": ("Order ke liye bhejein: ORDER SKU QUANTITY | delivery address | COD ya BANK_TRANSFER. "
                     "Pehle tamam details ka khulasa milega, phir CONFIRM ORDER_ID bhejein. "
                     "Purane order ke liye STATUS ORDER_ID, CANCEL ORDER_ID, RETURN ORDER_ID reason "
                     "ya REFUND ORDER_ID reason bhejein."),
        "ur": ("آرڈر کے لیے بھیجیں: ORDER SKU QUANTITY | delivery address | COD یا BANK_TRANSFER۔ "
               "پہلے مکمل تفصیل ملے گی، پھر CONFIRM ORDER_ID بھیجیں۔ سابقہ آرڈر کے لیے "
               "STATUS ORDER_ID، CANCEL ORDER_ID، RETURN ORDER_ID reason یا REFUND ORDER_ID reason بھیجیں۔"),
    }[language]
    if provider == "whapi":
        # Signed Meta order confirmation commands are not available through
        # Whapi. Offer catalogue help without promising an unimplemented order.
        instruction = {
            "en": ("I can help you choose products and check prices. To place or change "
                   "an order, use the customer shop checkout or ask for the owner. "
                   "To check an existing order, send STATUS ORDER_ID."),
            "roman_ur": ("Main products chunne aur qeemat batane mein madad kar sakta hoon. "
                         "Order dene ya badalne ke liye customer shop checkout ya owner se baat karein. "
                         "Purane order ka status dekhne ke liye STATUS ORDER_ID bhejein."),
            "ur": ("میں دستیاب مصنوعات اور قیمت بتا سکتا ہوں۔ آرڈر دینے یا بدلنے کے لیے "
                   "کسٹمر شاپ کا چیک آؤٹ استعمال کریں یا مالک سے بات کریں۔ "
                   "پرانے آرڈر کا حال جاننے کے لیے STATUS ORDER_ID بھیجیں۔"),
        }[language]
    try:
        products = [item for item in _products(owner) if item.get("active", 1) == 1]
    except Exception:
        return instruction
    if customer_budget.has_budget_request(text):
        limit = customer_budget.budget_cents(text)
        if limit is None:
            return customer_budget.ASK_FOR_AMOUNT[language] + "\n" + instruction
        suggestion = customer_budget.suggest_in_budget(text, language, products,
                                                        limit_cents=limit)
        return suggestion + "\n" + instruction
    matches = [item for item in _matching_products(text, products)
               if item.get("stock_qty", 0) > 0]
    available = matches or [item for item in products if item.get("stock_qty", 0) > 0]
    if not available:
        return instruction + "\n" + TEXT["no_stock"][language]
    label = {"en": "Available", "roman_ur": "Available", "ur": "دستیاب"}[language]
    lines = [f"{item['name']} (SKU: {item['sku']}) — "
             f"{order_service.service.format_pkr(item['price_cents'])}, "
             f"{label}: {item['stock_qty']}" for item in available[:5]]
    return instruction + "\n" + "\n".join(lines)


def _live_order_command(db, owner: dict, customer_id: str, content: str,
                        inbound_id: str, reply_id: str, doc: dict,
                        phone_number_id: str, external_id: str, language: str) -> None:
    """Bridge only verified numeric senders to UC-4, then queue one Mongo reply."""
    owner_id, cid = doc["owner_id"], doc["id"]
    if language == "en" and doc.get("language") in ("ur", "roman_ur"):
        # An ASCII command with an order ID should use this customer's last
        # established language rather than resetting it to English.
        language = doc["language"]
    current_owner = db.owners.find_one({"_id": owner["_id"], "role": "owner", "demo": False})
    current_connection = db.integration_connections.find_one({
        "owner_id": owner_id, "channel": "whatsapp", "phone_number_id": phone_number_id,
        "status": "meta_read_verified",
    })
    if (current_owner is None or current_connection is None
            or not current_owner.get("agent_settings", {}).get("customer_commerce", False)
            or _connection_fingerprint(current_connection) != doc.get("connection_fingerprint")):
        if doc["mode"] == "bot":
            _handover(db, owner_id, cid, "WhatsApp order connection or customer agent changed; owner review needed",
                      reply_id, language, TEXT["human"][language], live=True)
        return
    if not re.fullmatch(r"[0-9]{8,15}", customer_id):
        if doc["mode"] == "bot":
            _handover(db, owner_id, cid, "Order actions need a verified phone number",
                      reply_id, language, TEXT["human"][language], live=True)
        return
    try:
        result = order_service.process_live_customer_command(
            current_owner, inbound_id, customer_id, content,
            language=language, name=doc.get("customer_name", ""),
        )
    except order_service.OrderError:
        # A failed account/ledger boundary must never claim an order was placed.
        if doc["mode"] == "bot":
            _handover(db, owner_id, cid, "Order ledger unavailable; owner review needed",
                      reply_id, language, TEXT["human"][language], live=True)
        return
    if result.created_order_id:
        # Link a verified sender to this specific SQLite order before acking.
        # If linking fails, let Meta retry this webhook; chat's replay key
        # returns the same draft and never books an extra order or stock.
        from .order_engine.whatsapp_outbox import register_verified_order
        register_verified_order(db, current_owner, result.created_order_id,
                                recipient=customer_id, phone_number_id=phone_number_id,
                                external_id=external_id)
    reply = result.text
    if result.invalid_request:
        reply += "\n" + _order_guidance(owner, content, language)
    if result.owner_review and doc["mode"] == "bot":
        _handover(db, owner_id, cid,
                  "UC-4 order requires owner approval",
                  reply_id, language, reply, live=True)
        # Another worker may have taken over in the short interval after the
        # ledger commit. Still save the factual answer for the customer.
        latest = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
        if latest and not any(item["id"] == reply_id for item in latest["messages"]):
            _append(db, owner_id, cid,
                    _live_message(reply_id,
                                  "system" if latest["mode"] == "human" else "assistant",
                                  reply, latest))
    else:
        latest = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
        _append(db, owner_id, cid,
                _live_message(reply_id,
                              "system" if latest["mode"] == "human" else "assistant",
                              reply, latest))


def receive_live_message(db, owner: dict, customer_id: str, text: str,
                         external_id: str, *, phone_number_id: str,
                         received_at: datetime | None = None,
                         unsupported_type: str | None = None,
                         order_confirmation_reply: str | None = None,
                         order_confirmation_requires_owner: bool = False,
                         provider: str = "meta") -> dict:
    """Save one authenticated webhook event before any external delivery.

    The webhook verifies HMAC and routes to the matching owner; this boundary
    defensively checks live opt-in, the real owner, and the active number again.
    Signed Meta timestamps, not webhook receipt time, govern the 24h window.
    """
    from ...core.config import get_settings

    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise ConversationConflict("A real owner is required for live WhatsApp")
    if provider not in ("meta", "whapi"):
        raise ConversationConflict("Unknown WhatsApp connection provider")
    if provider == "meta" and not getattr(get_settings(), "whatsapp_live_enabled", False):
        raise ConversationConflict("Live WhatsApp is disabled")
    if (not isinstance(customer_id, str) or not _valid_recipient(customer_id)
            or not isinstance(phone_number_id, str)
            or not re.fullmatch(r"[0-9]{1,30}", phone_number_id)
            or not isinstance(external_id, str) or not 1 <= len(external_id) <= 180):
        raise ConversationConflict("Invalid WhatsApp message identifiers")
    if (not isinstance(text, str) or len(text) > 2000
            or not text.strip() and unsupported_type is None):
        raise ConversationConflict("Unsupported WhatsApp message")
    connection = db.integration_connections.find_one({
        "owner_id": str(owner["_id"]),
        "channel": "whapi" if provider == "whapi" else "whatsapp",
        "phone_number_id": phone_number_id,
        "status": "whapi_connected" if provider == "whapi" else "meta_read_verified",
    })
    if connection is None:
        raise ConversationConflict("WhatsApp connection is not verified for this owner")
    if unsupported_type is not None and not re.fullmatch(r"[a-z_]{1,30}", unsupported_type):
        raise ConversationConflict("Invalid WhatsApp message type")
    if provider == "whapi" and (order_confirmation_reply is not None
                                or order_confirmation_requires_owner):
        raise ConversationConflict("Meta order confirmations cannot use Whapi callbacks")
    if order_confirmation_reply is not None:
        if (unsupported_type is not None or not isinstance(order_confirmation_reply, str)
                or not 1 <= len(order_confirmation_reply.strip()) <= 1000
                or not re.fullmatch(
                    r"(?:yes|no|haan|han|ji|nahi|nahin|ہاں|جی|نہیں)\s+[a-f0-9]{16}",
                    text.strip(), re.I)):
            raise ConversationConflict("Invalid order confirmation reply")
    elif order_confirmation_requires_owner:
        raise ConversationConflict("Owner review requires an order reply")
    inbound_at = _utc(received_at) if isinstance(received_at, datetime) else None
    cid = _live_id(str(owner["_id"]), customer_id, phone_number_id, provider)
    fingerprint = _connection_fingerprint(connection)
    with _lock_for(cid):
        return _receive_live_unlocked(db, owner, customer_id, text, external_id,
                                      phone_number_id, inbound_at, unsupported_type,
                                      fingerprint, order_confirmation_reply,
                                      order_confirmation_requires_owner, provider)


def _receive_live_unlocked(db, owner: dict, customer_id: str, text: str,
                           external_id: str, phone_number_id: str,
                           inbound_at: datetime | None, unsupported_type: str | None,
                           connection_fingerprint: str,
                           order_confirmation_reply: str | None,
                           order_confirmation_requires_owner: bool,
                           provider: str = "meta") -> dict:
    owner_id = str(owner["_id"])
    cid = _live_id(owner_id, customer_id, phone_number_id, provider)
    inbound_id = _message_id(cid, external_id, "customer")
    _check_erased_inbound(db, owner_id, cid, inbound_id)
    _ensure_conversation(db, owner, customer_id, channel="whatsapp",
                         phone_number_id=phone_number_id, provider=provider)
    reply_id = "out-" + inbound_id.removeprefix("customer-")
    content = text.strip() if unsupported_type is None else f"[Unsupported WhatsApp message: {unsupported_type}]"
    is_return_command = unsupported_type is None and RETURN_COMMAND.fullmatch(content) is not None
    inserted = _append(db, owner_id, cid, _message(inbound_id, "customer", content,
                                                   delivery_status="received", created_at=inbound_at))
    if not inserted:
        existing = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
        # Replays normally only repair the outbox. If the first processing
        # stopped after persisting the inbound but before recording an answer
        # or complaint, finish it once using the same stable message IDs.
        # Owner takeover still wins for general conversation. A matched signed
        # website order decision or exact UC-4 command may receive a factual
        # acknowledgement in either mode.
        if existing["mode"] == "human" and order_confirmation_reply is None:
            if inbound_at is not None and inbound_at <= _now():
                # Repair a crash after saving inbound but before the window
                # and credential fingerprint were persisted for this sender.
                db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                            {"$max": {"last_inbound_at": inbound_at},
                                             "$set": {"connection_fingerprint": connection_fingerprint}})
                existing = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
            if (provider == "meta" and ORDER_COMMAND.match(content) and unsupported_type is None
                    and re.fullmatch(r"[0-9]{8,15}", customer_id)
                    and inbound_at is not None and inbound_at <= _now()
                    and _now() - inbound_at < WINDOW and _can_reply(existing)
                    and owner.get("agent_settings", {}).get("customer_commerce", False)
                    and not any(item["id"] == reply_id for item in existing["messages"])):
                # Crash recovery uses UC-4's persisted Meta message replay key.
                # Do not let a human-mode duplicate invent a second action.
                _live_order_command(db, owner, customer_id, content, inbound_id,
                                    reply_id, existing, phone_number_id, external_id,
                                    language_of(content))
            if COMPLAINT_INTENT.search(content) and not is_return_command:
                complaint_service.flag_complaint(db, owner, cid, inbound_id, content,
                                                 channel="whatsapp")
            _enqueue_live_messages(db, owner_id, cid)
            return get_conversation(db, owner, cid)
        if any(item["id"] == reply_id for item in existing["messages"]):
            _enqueue_live_messages(db, owner_id, cid)
            return get_conversation(db, owner, cid)
        # An unreplied inbound is safe to reprocess because UC-4 saves each
        # Meta message key in SQLite and Mongo replies use deterministic IDs.
    # `$max` never moves the customer-service window backwards on webhook replay.
    # Future/provider-tampered timestamps must not open a new send window.
    if inbound_at is not None and inbound_at <= _now():
        db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                    {"$max": {"last_inbound_at": inbound_at}})
    db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                {"$set": {"connection_fingerprint": connection_fingerprint}})
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc["mode"] == "human":
        if COMPLAINT_INTENT.search(content) and not is_return_command and inserted:
            complaint_service.flag_complaint(db, owner, cid, inbound_id, content, channel="whatsapp")
        if (order_confirmation_reply is not None and inbound_at is not None
                and inbound_at <= _now() and _now() - inbound_at < WINDOW
                and _can_reply(doc)):
            # A customer may answer a matched order prompt after an unrelated
            # human takeover. Report the UC-4 result without resuming the bot.
            _append(db, owner_id, cid,
                    _live_message(reply_id, "system", order_confirmation_reply, doc),
                    expected_mode="human")
            if order_confirmation_requires_owner:
                db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "human"},
                                            {"$set": {"handover_reason":
                                                      "High-risk order requires owner approval"}})
        elif (provider == "meta" and ORDER_COMMAND.match(content) and unsupported_type is None
              and inbound_at is not None and inbound_at <= _now()
              and _now() - inbound_at < WINDOW and _can_reply(doc)
              and owner.get("agent_settings", {}).get("customer_commerce", False)):
            _live_order_command(db, owner, customer_id, content, inbound_id,
                                reply_id, doc, phone_number_id, external_id,
                                language_of(content))
        _enqueue_live_messages(db, owner_id, cid)
        return get_conversation(db, owner, cid)
    if any(m["id"] == reply_id for m in doc["messages"]):
        _enqueue_live_messages(db, owner_id, cid)
        return get_conversation(db, owner, cid)
    language = language_of(content)
    if (language == "en" and ORDER_COMMAND.match(content)
            and doc.get("language") in ("ur", "roman_ur")):
        # A bare ASCII command should not reset this customer's language.
        language = doc["language"]
    db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"},
                                {"$set": {"language": language, "ai_mode": "local_rules"}})
    if (inbound_at is None or inbound_at > _now() or _now() - inbound_at >= WINDOW
            or not _can_reply(doc)):
        db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"},
                                    {"$set": {"mode": "human", "handover_reason":
                                              "WhatsApp message timestamp missing or customer-service window closed"}})
    elif not owner.get("agent_settings", {}).get("customer_commerce", False):
        db.conversations.update_one({"_id": cid, "owner_id": owner_id, "mode": "bot"},
                                    {"$set": {"mode": "human", "handover_reason":
                                              "Customer Agent is disabled in owner settings"}})
    elif unsupported_type is not None:
        _handover(db, owner_id, cid, "Unsupported media needs owner review",
                  reply_id, language, TEXT["human"][language], live=True)
    elif (provider == "whapi" and ORDER_COMMAND.match(content)
          and not re.fullmatch(r"\s*STATUS\s+[A-Fa-f0-9]{16}\s*", content, re.I)):
        # UC-4's verified order linkage and confirmation notices are scoped
        # to signed Meta callbacks. Whapi must never mutate an order through
        # those Meta-only paths; the exact request stays in the owner inbox.
        _handover(db, owner_id, cid, "Whapi order action needs owner handling",
                  reply_id, language, TEXT["human"][language], live=True)
    elif is_return_command:
        # Complaint keywords in the reason must not intercept the explicit
        # UC-4 command. The ledger validates ownership and eligibility, then
        # hands a recorded request to the owner without issuing a refund.
        _live_order_command(db, owner, customer_id, content, inbound_id,
                            reply_id, doc, phone_number_id, external_id, language)
    elif HUMAN_INTENT.search(content):
        _handover(db, owner_id, cid, "Customer requested the owner",
                  reply_id, language, TEXT["human"][language], live=True)
    elif COMPLAINT_INTENT.search(content):
        _handover(db, owner_id, cid, "Customer complaint requires owner attention",
                  reply_id, language, TEXT["human"][language], live=True)
    elif order_confirmation_reply is not None:
        # The signed webhook verified the recipient, prompt and order ID.
        # A stable inbound ID queues at most one response in the outbox.
        if order_confirmation_requires_owner:
            _handover(db, owner_id, cid, "High-risk order requires owner approval",
                      reply_id, language, order_confirmation_reply, live=True)
        else:
            _append(db, owner_id, cid,
                    _live_message(reply_id, "assistant", order_confirmation_reply, doc),
                    expected_mode="bot")
    elif re.fullmatch(r"\s*STATUS\s+[A-Fa-f0-9]{16}\s*", content, re.I):
        # Signed inbound from the connected number is necessary but not enough:
        # UC-4 also checks the order belongs to this numeric sender.
        if not re.fullmatch(r"[0-9]{8,15}", customer_id):
            _handover(db, owner_id, cid, "Order status requires a verified phone number",
                      reply_id, language, TEXT["human"][language], live=True)
        else:
            status_language = doc.get("language", "en") if language == "en" else language
            try:
                reply = order_service.lookup_live_order_status(owner, customer_id, content,
                                                               language=status_language)
            except order_service.OrderError as exc:
                if exc.status == 404:
                    # Missing and another customer's orders are indistinguishable.
                    reply = {"en": "Order not found.", "roman_ur": "Order nahi mila.",
                             "ur": "آرڈر نہیں ملا۔"}[status_language]
                else:
                    _handover(db, owner_id, cid, "Order lookup unavailable; owner review needed",
                              reply_id, language, TEXT["human"][language], live=True)
                    reply = None
            except Exception:
                _handover(db, owner_id, cid, "Order lookup unavailable; owner review needed",
                          reply_id, language, TEXT["human"][language], live=True)
                reply = None
            if reply is not None:
                _append(db, owner_id, cid, _live_message(reply_id, "assistant", reply, doc),
                        expected_mode="bot")
    elif (agent_result := _try_customer_agent(db,owner,doc,content,inbound_id,language,external_id=external_id)) is not None:
        if agent_result['status']=='handover' or agent_result.get('needs_owner_review'):
            _handover(db,owner_id,cid,'Customer agent needs owner assistance',reply_id,language,agent_result['reply'],live=True)
        else:
            _append(db,owner_id,cid,_live_message(reply_id,'assistant',agent_result['reply'],doc),expected_mode='bot')
    elif ORDER_COMMAND.match(content):
        _live_order_command(db, owner, customer_id, content, inbound_id,
                            reply_id, doc, phone_number_id, external_id, language)
    elif ORDER_INTENT.search(content):
        # Ordinary shopping questions get grounded catalogue guidance. Never
        # route a Whapi order change through Meta-only order commands.
        if provider == "whapi" and WHAPI_ORDER_ACTION.search(content):
            _handover(db, owner_id, cid, "Whapi order action needs owner handling",
                      reply_id, language, TEXT["human"][language], live=True)
        else:
            _append(db, owner_id, cid,
                    _live_message(reply_id, "assistant",
                                  _order_guidance(owner, content, language, provider=provider), doc),
                    expected_mode="bot")
    elif re.fullmatch(r"\s*(?:hello|hi|hey|salam|assalam[^.!]*|السلام[^.!]*|سلام)\s*[!.]*\s*", content, re.I):
        _append(db, owner_id, cid, _live_message(reply_id, "assistant",
                                                  TEXT["greeting"][language], doc),
                expected_mode="bot")
    else:
        # Explicit discovery questions can use the public catalogue without
        # waiting for a model or falling back to owner review.
        if provider == "whapi" and SHOP_DISCOVERY.search(content):
            intent_hint, model_status = "recommendation", "not_configured"
        else:
            intent_hint, language, model_status = _customer_hint(content, language)
        _save_customer_model_status(db, owner_id, cid, language, model_status)
        reply, reason = _informational_reply(
            owner, content, language, doc["messages"][:-1], intent_hint=intent_hint,
        )
        if reply is not None:
            _append(db, owner_id, cid, _live_message(reply_id, "assistant", reply, doc),
                    expected_mode="bot")
        else:
            _handover(db, owner_id, cid,
                      "Customer intent model unavailable; owner review needed" if model_status == "unavailable" else reason,
                      reply_id, language,
                      TEXT["model_unavailable" if model_status == "unavailable" else "uncertain"][language],
                      live=True)
    if COMPLAINT_INTENT.search(content) and not is_return_command:
        # Covers closed customer-service windows and disabled agents too.
        complaint_service.flag_complaint(db, owner, cid, inbound_id, content, channel="whatsapp")
    _enqueue_live_messages(db, owner_id, cid)
    return get_conversation(db, owner, cid)


def change_mode(db, owner: dict, cid: str, mode: str) -> dict:
    with _lock_for(cid):
        return _change_mode_unlocked(db, owner, cid, mode)


def _change_mode_unlocked(db, owner: dict, cid: str, mode: str) -> dict:
    owner_id = str(owner["_id"])
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc is None:
        raise ConversationNotFound("Conversation not found")
    if doc.get("channel") == "storefront":
        # A real owner may review an ordinary agent answer or take over an
        # unanswered case. No visitor-supplied ID can select another thread:
        # the owner ID is included in every read and write filter.
        if doc.get("mode") == mode:
            return _public(doc)
        messages = doc.get("messages", [])
        if mode == "bot":
            if db.storefront_order_prompts.find_one({
                "owner_id": owner_id, "customer_id": doc["customer_id"],
                "status": "risk_hold",
            }, {"_id": 1}):
                raise ConversationConflict("Decide the held order risk before resuming the agent")
            last_customer = max((i for i, row in enumerate(messages)
                                 if row.get("role") == "customer"), default=-1)
            if last_customer >= 0 and not any(
                row.get("role") in ("assistant", "owner")
                for row in messages[last_customer + 1:]
            ):
                raise ConversationConflict("Reply to the customer's latest question before resuming the agent")
        if len(messages) >= MAX_MESSAGES:
            raise ConversationConflict("Conversation message limit reached; owner review required")
        status = ("The owner is reviewing this conversation and may reply here."
                  if mode == "human" else
                  "Owner review has ended. ShopSync AI can answer new questions when enabled.")
        message = _message(_message_id(cid, uuid4().hex, "system"), "system", status)
        values = {"mode": mode,
                  "handover_reason": "Owner is reviewing this conversation" if mode == "human" else None,
                  "last_message": status, "updated_at": message["created_at"]}
        # Matching the observed array size prevents a concurrent customer
        # message from being hidden by a stale resume request.
        changed = db.conversations.update_one({
            "_id": cid, "owner_id": owner_id, "channel": "storefront",
            "mode": doc.get("mode"), "messages": {"$size": len(messages)},
        }, {"$set": values, "$push": {"messages": message}})
        if not changed.modified_count:
            raise ConversationConflict("Conversation changed; refresh and retry")
        return get_conversation(db, owner, cid)
    update = {"$set": {
        "mode": mode, "handover_reason": "Owner took over this conversation" if mode == "human" else None,
        "updated_at": _now(),
    }}
    if mode == "bot":
        update["$unset"] = {"delivery_attention": "", "llm_attention": ""}
    result = db.conversations.update_one({"_id": cid, "owner_id": owner_id}, update)
    if not result.matched_count:
        raise ConversationNotFound("Conversation not found")
    return get_conversation(db, owner, cid)


def owner_reply(db, owner: dict, cid: str, text: str, external_id: str | None) -> dict:
    with _lock_for(cid):
        return _owner_reply_unlocked(db, owner, cid, text, external_id)


def _owner_reply_unlocked(db, owner: dict, cid: str, text: str, external_id: str | None) -> dict:
    owner_id = str(owner["_id"])
    inbound_id = _message_id(cid, external_id or uuid4().hex, "owner")
    doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if doc is None:
        raise ConversationNotFound("Conversation not found")
    existing = next((item for item in doc.get("messages", [])
                     if item.get("id") == inbound_id), None)
    if existing is not None:
        if existing.get("role") != "owner" or existing.get("text") != text:
            raise ConversationConflict("external_id was already used for different message text")
        # A WhatsApp reply is only queued at this point; provider acceptance
        # or delivery can still fail. Do not close its complaint prematurely.
        if doc.get("channel") != "whatsapp":
            complaint_service.mark_owner_replied(db, owner, cid, inbound_id)
        if doc.get("channel") == "whatsapp":
            _enqueue_live_messages(db, owner_id, cid)
        return get_conversation(db, owner, cid)
    if doc["mode"] != "human":
        raise ConversationConflict("Take over the conversation before replying")
    if doc.get("channel") == "whatsapp":
        from ...core.config import get_settings

        provider = doc.get("provider", "meta")
        if provider not in ("meta", "whapi"):
            raise ConversationConflict("Unknown WhatsApp connection provider")
        if provider == "meta" and not getattr(get_settings(), "whatsapp_live_enabled", False):
            raise ConversationConflict("Live WhatsApp sending is disabled")
        if not _can_reply(doc):
            raise ConversationConflict("The WhatsApp 24-hour customer-service window is closed")
        connection = db.integration_connections.find_one({
            "owner_id": owner_id,
            "channel": "whapi" if provider == "whapi" else "whatsapp",
            "phone_number_id": doc.get("phone_number_id"),
            "status": "whapi_connected" if provider == "whapi" else "meta_read_verified",
        })
        if connection is None:
            raise ConversationConflict("The verified WhatsApp connection is unavailable")
        message = _live_message(inbound_id, "owner", text,
                                {**doc, "connection_fingerprint": _connection_fingerprint(connection)})
    else:
        message = _message(inbound_id, "owner", text)
    if not _append(db, owner_id, cid, message, expected_mode="human"):
        raise ConversationConflict("Conversation changed; refresh and retry")
    if doc.get("channel") != "whatsapp":
        complaint_service.mark_owner_replied(db, owner, cid, inbound_id)
    if doc.get("channel") == "whatsapp":
        _enqueue_live_messages(db, owner_id, cid)
    return get_conversation(db, owner, cid)


_DELIVERY_ORDER = ("read", "delivered", "failed", "sent")


def _record_signed_delivery(db, job: dict, doc: dict, idx: int, msg: dict,
                            delivered_at: datetime | None) -> None:
    """Keep the earliest signed delivery time; measure from this sender's inbound.

    A provider ``accepted`` response is insufficient. Only a HMAC-verified
    delivered/read event with a plausible provider timestamp records latency.
    Out-of-order read-before-delivered callbacks can only refine to an earlier
    valid signed timestamp; repeated callbacks never reset the measurement.
    """
    if isinstance(delivered_at, datetime):
        delivered_at = _utc(delivered_at)
        if delivered_at > _now() + timedelta(seconds=60):
            delivered_at = None
    source_id = ("customer-" + msg["id"].removeprefix("out-")) if (
        msg.get("role") in ("assistant", "system") and msg.get("id", "").startswith("out-")) else None
    source = next((item for item in doc.get("messages", [])
                   if item.get("id") == source_id), None) if source_id else None
    if source is None and msg.get("role") == "owner":
        source = next((item for item in reversed(doc.get("messages", []))
                       if item.get("role") == "customer"
                       and _utc(item["created_at"]) <= _utc(msg["created_at"])), None)
    inbound_at = source.get("created_at") if isinstance(source, dict) else None
    prior_at = msg.get("delivered_at")
    if (isinstance(delivered_at, datetime) and isinstance(inbound_at, datetime)
            and delivered_at >= _utc(inbound_at)
            and (not isinstance(prior_at, datetime) or delivered_at < _utc(prior_at))):
        fields = {
            f"messages.{idx}.delivered_at": delivered_at,
            f"messages.{idx}.delivery_latency_seconds": round(
                (delivered_at - _utc(inbound_at)).total_seconds(), 3),
        }
        db.conversations.update_one({
            "_id": job["conversation_id"], "owner_id": job["owner_id"],
            f"messages.{idx}.id": job["message_id"],
            f"messages.{idx}.delivery_status": {"$in": ["delivered", "read"]},
            f"messages.{idx}.delivered_at": prior_at if isinstance(prior_at, datetime)
                                              else {"$exists": False},
        }, {"$set": fields})
    # A newer, signed delivered reply resolves an old failed-send banner.
    # It does not silently put a conversation back in automatic mode.
    alert = doc.get("delivery_attention")
    if isinstance(alert, dict):
        alert_id = alert.get("message_id")
        failed_msg = next((item for item in doc.get("messages", [])
                           if alert_id and item.get("id") == alert_id), None)
        if (alert_id == msg["id"]
                or failed_msg is not None and _utc(msg["created_at"]) > _utc(failed_msg["created_at"])):
            db.conversations.update_one({
                "_id": job["conversation_id"], "owner_id": job["owner_id"],
                "delivery_attention.message_id": alert_id,
            }, {"$unset": {"delivery_attention": ""}})
    db.conversations.update_one({
        "_id": job["conversation_id"], "owner_id": job["owner_id"],
        f"messages.{idx}.id": job["message_id"],
        f"messages.{idx}.delivery_status": {"$in": ["delivered", "read"]},
        f"messages.{idx}.failure_reason": {"$exists": True},
    }, {"$unset": {f"messages.{idx}.failure_reason": ""}})


def _receipt_id(owner_id: str, provider: str, phone_number_id: str,
                message_id: str) -> str:
    # Keep the existing Meta key compatible with receipts saved before this
    # integration, while Whapi receipts cannot match Meta provider IDs.
    middle = "whapi:" if provider == "whapi" else ""
    return f"{owner_id}:{middle}{phone_number_id}:{message_id}"


def _apply_pending_receipt(db, owner_id: str, wamid: str, phone_number_id: str,
                           *, provider: str = "meta") -> None:
    receipt = db.whatsapp_receipts.find_one({
        "_id": _receipt_id(owner_id, provider, phone_number_id, wamid),
    })
    if receipt is None:
        return
    job = db.whatsapp_outbox.find_one({
        "owner_id": owner_id, "phone_number_id": phone_number_id,
        "provider_message_id": wamid,
        "provider": "whapi" if provider == "whapi" else {"$ne": "whapi"},
    })
    if job is None:
        return  # Receipt can precede Graph POST completion; worker reconciles it.
    seen = set(receipt.get("states", []))
    new_status = next((value for value in _DELIVERY_ORDER if value in seen), None)
    if new_status is None:
        return
    current = job["status"]
    target = (current if current in _DELIVERY_ORDER
              and _DELIVERY_ORDER.index(current) <= _DELIVERY_ORDER.index(new_status)
              else new_status)
    if current != target:
        db.whatsapp_outbox.update_one(
            {"_id": job["_id"], "status": current, "provider_message_id": wamid},
            {"$set": {"status": target, "updated_at": _now()}},
        )
    from .whatsapp_delivery import _message_for_job, _set_source_status

    latest = db.whatsapp_outbox.find_one({
        "_id": job["_id"], "provider_message_id": wamid,
        "provider": "whapi" if provider == "whapi" else {"$ne": "whapi"},
    })
    if latest is None:
        return
    target = latest["status"]
    doc, idx, msg = _message_for_job(db, latest)
    if msg is None or idx is None:
        return
    old = msg["delivery_status"]
    if old != target:
        if target == "failed":
            # Older delayed failures do not reopen an issue already superseded
            # by a newer, signed delivered/read response in this conversation.
            newer_success = any(
                item.get("role") in ("assistant", "owner", "system")
                and item.get("delivery_status") in ("delivered", "read")
                and isinstance(item.get("created_at"), datetime)
                and _utc(item["created_at"]) > _utc(msg["created_at"])
                for item in doc.get("messages", [])
            )
        else:
            newer_success = False
    # The Graph response and a signed delivery callback can race: reconcile
    # the embedded inbox state even if the outbox was already updated earlier.
    if old != target and old in ("queued", "accepted", "sent", "delivered", "failed", "uncertain") and (
            target == "read" or
            target == "delivered" and old != "read" or
            target == "failed" and old in ("queued", "accepted", "sent") or
            target == "sent" and old in ("queued", "accepted")):
        _set_source_status(db, latest, old, target, provider_id=wamid,
                           error_code=f"{provider}_delivery_failed" if target == "failed" else None,
                           suppress_alert=newer_success)
    if target in ("delivered", "read"):
        updated = db.conversations.find_one({"_id": job["conversation_id"],
                                             "owner_id": owner_id})
        if updated is not None and idx < len(updated.get("messages", [])):
            actual_msg = updated["messages"][idx]
            if actual_msg.get("delivery_status") in ("delivered", "read"):
                _record_signed_delivery(db, latest, updated, idx, actual_msg,
                                        receipt.get("delivered_at"))


def record_delivery_status(db, owner_id: str, wamid: str, status: str, *,
                           phone_number_id: str | None = None,
                           received_at: datetime | None = None,
                           provider: str = "meta") -> None:
    """Record authenticated provider receipts racing before POST commit.

    This function is only called after the webhook validates Meta's HMAC and
    routes the source phone number to the right verified owner connection.
    Unknown message IDs remain receipt-only and cannot alter a conversation.
    """
    if (provider not in ("meta", "whapi") or status not in _DELIVERY_ORDER
            or not isinstance(wamid, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:/+=-]{1,180}", wamid)
            or not isinstance(phone_number_id, str)
            or not re.fullmatch(r"[0-9]{1,30}", phone_number_id)):
        raise ConversationConflict("Invalid WhatsApp delivery receipt")
    db.whatsapp_receipts.update_one(
        {"_id": _receipt_id(owner_id, provider, phone_number_id, wamid)},
        {"$setOnInsert": {"owner_id": owner_id, "phone_number_id": phone_number_id,
                          "provider_message_id": wamid, "provider": provider,
                          "created_at": _now()},
         "$addToSet": {"states": status}}, upsert=True,
    )
    # A signed provider timestamp is the only basis for end-to-end delivery
    # latency. If it is absent or implausibly ahead of this server's clock,
    # keep the status but do not claim a measured ten-second reply.
    if (status in ("delivered", "read") and isinstance(received_at, datetime)
            and _utc(received_at) <= _now() + timedelta(seconds=60)):
        db.whatsapp_receipts.update_one(
            {"_id": _receipt_id(owner_id, provider, phone_number_id, wamid)},
            {"$min": {"delivered_at": _utc(received_at)}},
        )
    _apply_pending_receipt(db, owner_id, wamid, phone_number_id,
                           provider=provider)
