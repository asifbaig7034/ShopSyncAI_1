"""Durable UC-3 complaint triage with read-only agent acknowledgements.

The owner handles escalated complaints. A complaint record points
back to that owner-scoped thread; it never copies a customer phone number,
address, message body or provider identifier into the event feed.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from bson import ObjectId

from ..agents import customer_commerce, inventory_logistics
from ..events.dispatcher import publish_event
from ..events.event_types import CUSTOMER_COMPLAINT


_DELIVERY = re.compile(
    r"\b(?:shipment|shipping|courier|delivery|delivered|deliver|parcel|package|tracking|late|delay|delayed|"
    r"takhir|der|pohncha|pohnchi|pohcha|pohchi)\b|ڈیلیوری|ڈلیوری|ترسیل|تاخیر|پارسل",
    re.I,
)
_COMMERCE_PRIORITY = re.compile(
    r"\b(?:refund|return|wrong item|wrong size|wrong product|payment|charge|wapis|"
    r"galat\s+(?:item|product|size|saman|cheez))\b|ریفنڈ|واپس|ادائیگی|"
    r"غلط\s+(?:چیز|سامان|آئٹم|پراڈکٹ)", re.I,
)
_STOCK = re.compile(r"\b(?:stock|out.of.stock|unavailable|inventory|available)\b|اسٹاک|دستیاب", re.I)
_ORDER = re.compile(
    r"\b(?:order|refund|return|wrong item|payment|charge|damaged|broken|defective|"
    r"khareed|kharab|wapis)\b|آرڈر|ریفنڈ|واپس|منسوخ|خراب", re.I,
)
_HANDLERS = {
    customer_commerce.CODE: customer_commerce.on_customer_complaint,
    inventory_logistics.CODE: inventory_logistics.on_customer_complaint,
}


def _category_and_agent(text: str) -> tuple[str, str]:
    # Delivery/shipment problems belong to supply chain; ordinary product,
    # order, return and general support cases belong to customer commerce.
    # A mention of courier/delivery must not hide an explicit refund or wrong
    # item request, whose owner follow-up belongs with customer commerce.
    if _COMMERCE_PRIORITY.search(text):
        return "order_or_product", customer_commerce.CODE
    if _DELIVERY.search(text):
        return "delivery", inventory_logistics.CODE
    if _STOCK.search(text):
        return "stock", inventory_logistics.CODE
    if _ORDER.search(text):
        return "order_or_product", customer_commerce.CODE
    return "general", customer_commerce.CODE


def _owner_key(owner_id: str):
    return ObjectId(owner_id) if ObjectId.is_valid(owner_id) else owner_id


def _dispatch_case(db, case: dict) -> None:
    """Retryable, idempotent delivery to exactly one currently enabled agent."""
    if case.get("status") != "pending_dispatch":
        return
    agent = case.get("assigned_agent")
    if agent not in _HANDLERS:
        db.customer_complaints.update_one({"_id": case["_id"], "status": "pending_dispatch"},
                                          {"$set": {"status": "owner_review"}})
        return
    owner = db.owners.find_one({"_id": _owner_key(case["owner_id"]), "role": "owner", "demo": False})
    if not owner or not (owner.get("agent_settings") or {}).get(agent, False):
        db.customer_complaints.update_one({"_id": case["_id"], "status": "pending_dispatch"},
                                          {"$set": {"status": "owner_review"}})
        return
    try:
        publish_event(
            db, owner_id=case["owner_id"], event_id=case["_id"],
            event_type=CUSTOMER_COMPLAINT, source="customer_inbox",
            details={
                "conversation_id": case["conversation_id"], "category": case["category"],
                "complaint_id": case["_id"],
            },
            handlers={agent: _HANDLERS[agent]},
        )
        event = db.system_events.find_one({"event_id": case["_id"], "owner_id": case["owner_id"]})
    except Exception:
        # The case and handover remain durable; the owner inbox can retry the
        # read-only event without making the customer repeat their message.
        return
    if event is None:
        return
    new_status = (
        "routed" if event.get("status") == "coordinated" and
        any(row.get("agent") == agent for row in event.get("agent_responses", []))
        else "owner_review" if event.get("status") in ("skipped_disabled", "unhandled")
        else "pending_dispatch"
    )
    if new_status != "pending_dispatch":
        db.customer_complaints.update_one({"_id": case["_id"], "status": "pending_dispatch"},
                                          {"$set": {"status": new_status}})


def flag_complaint(db, owner: dict, cid: str, inbound_id: str, text: str, *, channel: str) -> dict:
    """Record and route one already-saved complaint; safe on webhook retries."""
    owner_id = str(owner.get("_id", ""))
    if (owner.get("role") != "owner" or owner.get("demo") is not False
            or not isinstance(cid, str) or not re.fullmatch(r"[a-f0-9]{32}", cid)
            or not isinstance(inbound_id, str) or not re.fullmatch(r"customer-[a-f0-9]{64}", inbound_id)
            or not isinstance(text, str) or channel not in ("demo", "whatsapp", "storefront")):
        raise ValueError("Invalid complaint routing context")
    conversation = db.conversations.find_one({"_id": cid, "owner_id": owner_id, "channel": channel})
    if conversation is None or not any(message.get("id") == inbound_id and message.get("role") == "customer"
                                       for message in conversation.get("messages", [])):
        raise ValueError("Customer complaint must belong to this owner conversation")
    category, target = _category_and_agent(text)
    enabled = (db.owners.find_one({"_id": _owner_key(owner_id), "role": "owner", "demo": False},
                                   {"agent_settings": 1}) or {}).get("agent_settings") or {}
    assigned = target if enabled.get(target, False) else None
    complaint_id = f"uc3:complaint:{inbound_id}"
    db.customer_complaints.update_one(
        {"_id": complaint_id},
        {"$setOnInsert": {
            "owner_id": owner_id, "conversation_id": cid, "inbound_id": inbound_id,
            "category": category, "assigned_agent": assigned,
            "status": "pending_dispatch" if assigned else "owner_review",
            "channel": channel, "created_at": datetime.now(timezone.utc),
        }}, upsert=True,
    )
    case = db.customer_complaints.find_one({"_id": complaint_id, "owner_id": owner_id})
    if case is None or case.get("conversation_id") != cid:
        raise ValueError("Complaint ID belongs to another conversation")
    _dispatch_case(db, case)
    return db.customer_complaints.find_one({"_id": complaint_id, "owner_id": owner_id})


def mark_owner_replied(db, owner: dict, cid: str, reply_id: str) -> None:
    """Close only earlier complaints in this owner's thread after a saved reply.

    A delayed retry of an earlier owner reply must not silently close a newer
    complaint. The conversation's message order, rather than timestamps from
    separate databases or customer-submitted text, supplies that boundary.
    """
    owner_id = str(owner["_id"])
    conversation = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
    if conversation is None:
        return
    messages = conversation.get("messages", [])
    reply_index = next((index for index, message in enumerate(messages)
                        if message.get("id") == reply_id and message.get("role") == "owner"), None)
    if reply_index is None:
        return
    before = {message.get("id") for message in messages[:reply_index]
              if message.get("role") == "customer"}
    if not before:
        return
    db.customer_complaints.update_many({
        "owner_id": owner_id, "conversation_id": cid,
        "inbound_id": {"$in": list(before)},
        "status": {"$in": ["pending_dispatch", "owner_review", "routed"]},
    }, {"$set": {"status": "owner_replied", "owner_reply_id": reply_id,
                  "owner_replied_at": datetime.now(timezone.utc)}})


def list_complaints(db, owner: dict, *, limit: int = 50) -> list[dict]:
    owner_id = str(owner["_id"])
    # The inbox may retry a pending event while the owner erases a customer's
    # conversation. Share that conversation's lock with the erasure path so a
    # stale retry cannot recreate the event after its linked chat was removed.
    from .customer_service import _lock_for

    for case in list(db.customer_complaints.find({"owner_id": owner_id, "status": "pending_dispatch"})
                     .sort("created_at", 1).limit(min(limit, 50))):
        with _lock_for(case["conversation_id"]):
            current = db.customer_complaints.find_one({
                "_id": case["_id"], "owner_id": owner_id, "status": "pending_dispatch",
            })
            if current is not None:
                _dispatch_case(db, current)
    rows = db.customer_complaints.find({"owner_id": owner_id}).sort("created_at", -1).limit(min(limit, 50))
    return [{
        "id": case["_id"], "conversation_id": case["conversation_id"],
        "channel": case.get("channel"),
        "category": case["category"], "assigned_agent": case.get("assigned_agent"),
        "status": case["status"],
        "created_at": (case["created_at"] if case["created_at"].tzinfo
                       else case["created_at"].replace(tzinfo=timezone.utc)).isoformat(),
    } for case in rows]
