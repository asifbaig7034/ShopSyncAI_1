"""Owner-only customer inbox reads and manual replies from the orchestrator chat.

Customer messages stay out of the LLM classifier. Every read resolves its
original owner-scoped conversation; an entered phone is never an identity.
Reply dispatch reuses the Inbox service, including WhatsApp window/connection
checks and the existing private storefront thread.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError

from ..orchestrator.clarification import clear_pending, get_or_create_session
from . import complaint_service, customer_service


class OwnerCustomerActionError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.message, self.status = message, status
        super().__init__(message)


_CID = r"[a-fA-F0-9]{32}"
_DIRECT = re.compile(
    rf"^\s*(?:reply\s+(?:to\s+)?(?:customer|conversation)|"
    rf"(?:customer|conversation)\s+ko\s+jawab\s+do)\s+(?P<cid>{_CID})"
    rf"\s*:\s*(?P<body>[\s\S]+?)\s*$", re.I,
)
_CONTEXT = re.compile(
    r"^\s*(?:reply\s+(?:to\s+)?customer|customer\s+ko\s+jawab\s+do)"
    r"\s*:\s*(?P<body>[\s\S]+?)\s*$", re.I,
)
_REPLY_PREFIX = re.compile(
    r"^\s*(?:reply\s+(?:to\s+)?(?:customer|conversation)|"
    r"customer\s+ko\s+jawab\s+do)\b", re.I,
)
_COMPLAINT = re.compile(r"\b(?:complain(?:t|ts|s)?|complaims?|shikayat(?:ein|en|ain)?)\b|شکای(?:ت|ات)", re.I)
_QUERY = re.compile(r"\b(?:quer(?:y|ies)|questions?|sawal|sawaal|customer\s+messages?)\b|سوال(?:ات)?", re.I)
_SHOW = re.compile(
    r"\b(?:show|list|display|what|which|tell|mujhe|dikhao|dikha[oy]?|dikhyo|batao|bata[oy]?|"
    r"kitn(?:a|i|e)|kon|kaun|kons[ai]|kauns[ai]|kaunsi|how\s+many|kya|kia|aayi|ayi|received|latest|new)\b|"
    r"دکھا|بتا|کیا|کتن", re.I,
)
_PENDING_QUERY = re.compile(r"\b(?:pending|unanswered|awaiting\s+(?:a\s+)?reply|needs?\s+(?:a\s+)?reply)\b", re.I)
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,100}$")
_MAX_CASES = 8


def _response(conversation_id: str, reply: str, *, cases: list[dict] | None = None,
              target: str | None = None, status: str | None = None,
              routed: list[str] | None = None, clarification: bool = False,
              reply_message_id: str | None = None) -> dict:
    result = {
        "conversation_id": conversation_id, "reply": reply,
        "routed_agents": routed or [], "needs_clarification": clarification,
        "mode": "owner-chat-customer", "routing_seconds": 0.0,
        "warnings": [], "approval_request_id": None, "pending_review": None,
        "customer_cases": cases or [], "customer_reply_target": target,
        "customer_reply_status": status,
    }
    if reply_message_id:
        # Internal proof that a reply still belongs to the current customer
        # thread after that deterministic CID was erased and later reopened.
        result["_customer_reply_message_id"] = reply_message_id
    return result


def _timestamp(value) -> str | None:
    if isinstance(value, datetime):
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()
    return str(value) if value is not None else None


def _find_saved_customer_message(db, owner_id: str, cid: str, message_id: str):
    if db.customer_erasure_tombstones.find_one({
        "_id": cid, "owner_id": owner_id, "status": "erasing",
    }, {"_id": 1}):
        return None
    doc = db.conversations.find_one({
        "_id": cid, "owner_id": owner_id,
        "channel": {"$in": ["storefront", "whatsapp"]},
    }, {"messages": 1, "customer_name": 1, "channel": 1})
    if doc is None:
        return None
    message = next((row for row in doc.get("messages", [])
                    if row.get("id") == message_id and row.get("role") == "customer"), None)
    return (doc, message) if message and isinstance(message.get("text"), str) else None


def _list_complaints(db, owner: dict, owner_chat_id: str) -> dict:
    owner_id = str(owner["_id"])
    cases = []
    for case in complaint_service.list_complaints(db, owner, limit=50):
        private = db.customer_complaints.find_one({
            "_id": case["id"], "owner_id": owner_id,
            "conversation_id": case["conversation_id"],
        }, {"inbound_id": 1})
        if private is None:
            continue
        linked = _find_saved_customer_message(db, owner_id, case["conversation_id"],
                                               private.get("inbound_id"))
        if linked is None:
            continue  # Erased messages must never be restored from case metadata.
        doc, message = linked
        cases.append({
            "conversation_id": case["conversation_id"],
            "customer_message_id": message["id"], "category": case["category"],
            "status": case["status"], "channel": doc["channel"],
            "text": message["text"], "created_at": _timestamp(message.get("created_at")),
            "customer_name": doc.get("customer_name") or "Customer",
        })
        if len(cases) >= _MAX_CASES:
            break
    if not cases:
        return _response(owner_chat_id, "No saved customer complaints were found.",
                         routed=["customer_commerce"])
    lines = [f"Recent customer complaints ({len(cases)} shown):"]
    for row in cases:
        lines.append(f"{row['conversation_id']} · {row['customer_name']} "
                     f"({row['channel']}, {row['status']}): {row['text']}")
    lines.append("Reply with: Reply to customer <conversation ID>: <your message>")
    target = cases[0]["conversation_id"] if len({row["conversation_id"] for row in cases}) == 1 else None
    return _response(owner_chat_id, "\n".join(lines), cases=cases, target=target,
                     routed=["customer_commerce"])


def _list_queries(db, owner: dict, owner_chat_id: str, *, pending_only: bool = False) -> dict:
    owner_id = str(owner["_id"])
    cases = []
    for doc in db.conversations.find({
        "owner_id": owner_id, "channel": {"$in": ["storefront", "whatsapp"]},
    }).sort("updated_at", -1).limit(50):
        if db.customer_erasure_tombstones.find_one({
            "_id": doc["_id"], "owner_id": owner_id, "status": "erasing",
        }, {"_id": 1}):
            continue
        messages = doc.get("messages", [])
        pos = next((idx for idx in range(len(messages) - 1, -1, -1)
                    if messages[idx].get("role") == "customer"), -1)
        if pos < 0 or not isinstance(messages[pos].get("text"), str):
            continue
        message = messages[pos]
        if db.customer_complaints.find_one({
                "owner_id": owner_id, "conversation_id": doc["_id"],
                "inbound_id": message["id"],
        }, {"_id": 1}):
            continue  # Complaint cases have their own owner-chat command.
        answered = any(row.get("role") in ("assistant", "owner")
                       for row in messages[pos + 1:])
        if pending_only and answered:
            continue
        cases.append({
            "conversation_id": doc["_id"], "customer_message_id": message["id"],
            "category": "query", "status": "answered" if answered else "needs_reply",
            "channel": doc["channel"], "text": message["text"],
            "created_at": _timestamp(message.get("created_at")),
            "customer_name": doc.get("customer_name") or "Customer",
        })
        if len(cases) >= _MAX_CASES:
            break
    if not cases:
        return _response(owner_chat_id, "No pending customer queries were found." if pending_only else "No saved customer queries were found.",
                         routed=["customer_commerce"])
    lines = [f"{'Pending' if pending_only else 'Recent'} customer queries ({len(cases)} shown):"]
    for row in cases:
        lines.append(f"{row['conversation_id']} · {row['customer_name']} "
                     f"({row['channel']}, {row['status']}): {row['text']}")
    lines.append("Reply with: Reply to customer <conversation ID>: <your message>")
    target = cases[0]["conversation_id"] if len({row["conversation_id"] for row in cases}) == 1 else None
    return _response(owner_chat_id, "\n".join(lines), cases=cases, target=target,
                     routed=["customer_commerce"])


def _single_previous_case(db, owner_id: str, owner_chat_id: str) -> str | None:
    # Only the immediately preceding owner-chat turn supplies context. Never
    # infer a customer from phone, name, another chat, or an LLM prediction.
    latest = next(iter(db.agent_runs.find({
        "owner_id": owner_id, "conversation_id": owner_chat_id,
    }).sort([("created_at", -1), ("_id", -1)]).limit(1)), None)
    if latest is None:
        return None
    result = latest.get("result") or {}
    cases = result.get("customer_cases") or []
    if len(cases) != 1:
        return None
    target = cases[0].get("conversation_id")
    return (target if isinstance(target, str) and re.fullmatch(_CID, target)
            and result.get("customer_reply_target") == target else None)


def _reserve_reply(db, owner_id: str, target: str, body: str,
                   client_request_id: str | None) -> str:
    if client_request_id is not None and not _REQUEST_ID.fullmatch(client_request_id):
        raise OwnerCustomerActionError("Invalid owner chat request ID", 400)
    content_hash = hashlib.sha256((target + "\x00" + body).encode("utf-8")).hexdigest()
    # Legacy clients without a stable request ID cannot distinguish an exact
    # second identical send from a retry; treating it as a retry is safer.
    key_input = ("request:" + client_request_id if client_request_id else
                 "legacy:" + content_hash)
    digest = hashlib.sha256((owner_id + "\x00" + key_input).encode()).hexdigest()
    key = "owner-chat-customer:" + digest
    external_id = "owner-chat-" + digest
    record = {"_id": key, "owner_id": owner_id,
              "content_hash": content_hash, "target": target,
              "external_id": external_id, "created_at": datetime.now(timezone.utc)}
    try:
        db.owner_chat_customer_reply_keys.update_one(
            {"_id": key}, {"$setOnInsert": record}, upsert=True,
        )
    except DuplicateKeyError:
        pass  # Another worker reserved this exact ID concurrently.
    saved = db.owner_chat_customer_reply_keys.find_one({"_id": key, "owner_id": owner_id})
    if saved is None or saved.get("content_hash") != content_hash or saved.get("target") != target:
        raise OwnerCustomerActionError("This chat request ID belongs to a different customer reply", 409)
    return external_id


def _reply(db, owner: dict, owner_chat_id: str, target: str, body: str,
           client_request_id: str | None) -> dict:
    if not re.fullmatch(_CID, target):
        raise OwnerCustomerActionError("Use the exact conversation ID shown in chat", 400)
    text = body.strip()
    if not text or len(text) > 2000:
        raise OwnerCustomerActionError("Write a customer reply of 1 to 2000 characters", 400)
    try:
        doc = customer_service.get_conversation(db, owner, target)
    except customer_service.ConversationNotFound as exc:
        raise OwnerCustomerActionError("Customer conversation not found", 404) from exc
    if doc.get("channel") not in ("storefront", "whatsapp"):
        raise OwnerCustomerActionError("This conversation does not support customer replies", 409)
    owner_id = str(owner["_id"])
    if db.customer_erasure_tombstones.find_one({
        "_id": target, "owner_id": owner_id, "status": "erasing",
    }, {"_id": 1}):
        raise OwnerCustomerActionError("Customer conversation is being erased", 409)
    if doc["channel"] == "whatsapp" and doc["mode"] != "human":
        # A failed new outbound must not accidentally pause a working bot.
        # The Inbox service checks these facts again at append time in case
        # the 24-hour window or verified connection changes meanwhile.
        from ...core.config import get_settings

        raw = db.conversations.find_one({"_id": target, "owner_id": owner_id,
                                         "channel": "whatsapp"},
                                        {"last_inbound_at": 1, "phone_number_id": 1})
        if not get_settings().whatsapp_live_enabled:
            raise OwnerCustomerActionError("Live WhatsApp sending is disabled", 409)
        if raw is None or not customer_service._can_reply(raw):
            raise OwnerCustomerActionError("The WhatsApp 24-hour customer-service window is closed", 409)
        if db.integration_connections.find_one({
                "owner_id": owner_id, "channel": "whatsapp",
                "phone_number_id": raw.get("phone_number_id"),
                "status": "meta_read_verified",
        }) is None:
            raise OwnerCustomerActionError("The verified WhatsApp connection is unavailable", 409)
    external_id = _reserve_reply(db, owner_id, target, text, client_request_id)
    try:
        if doc["mode"] != "human":
            customer_service.change_mode(db, owner, target, "human")
        saved = customer_service.owner_reply(db, owner, target, text, external_id)
    except customer_service.ConversationNotFound as exc:
        raise OwnerCustomerActionError("Customer conversation not found", 404) from exc
    except customer_service.ConversationError as exc:
        raise OwnerCustomerActionError(str(exc), 409) from exc
    mine = next((row for row in saved.get("messages", [])
                 if row.get("role") == "owner" and row.get("text") == text
                 and row.get("id") == customer_service._message_id(target, external_id, "owner")), None)
    if mine is None:
        raise OwnerCustomerActionError("Customer reply could not be verified; refresh and retry", 503)
    channel = saved["channel"]
    delivery = mine.get("delivery_status") if channel == "whatsapp" else None
    status = "queued" if channel == "whatsapp" and delivery in ("queued", "sending", "accepted") else (
        "delivered" if channel == "whatsapp" and delivery in ("delivered", "read") else
        "needs_follow_up" if channel == "whatsapp" else "saved"
    )
    if channel == "whatsapp":
        message = (f"Owner reply recorded for customer conversation {target}. "
                   f"WhatsApp delivery status: {delivery or 'queued'}; check the customer Inbox for a signed delivery receipt.")
    else:
        message = (f"Owner reply saved for customer conversation {target}. "
                   "It is visible only in that customer's private storefront thread.")
    return _response(owner_chat_id, message, target=target, status=status,
                     reply_message_id=mine["id"])


def try_owner_customer_action(db, owner: dict, conversation_id: str | None,
                              message: str, *, client_request_id: str | None = None) -> dict | None:
    """Handle recognized owner customer commands without routing private text to an LLM."""
    direct = _DIRECT.fullmatch(message)
    contextual = _CONTEXT.fullmatch(message) if direct is None else None
    wants_reply = direct is not None or contextual is not None or bool(_REPLY_PREFIX.match(message))
    wants_complaints = bool(_COMPLAINT.search(message) and _SHOW.search(message))
    wants_queries = bool(_QUERY.search(message) and (_SHOW.search(message) or _PENDING_QUERY.search(message)))
    if not (wants_reply or wants_complaints or wants_queries):
        return None
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise OwnerCustomerActionError("Sign in as a real business owner to read customer messages", 403)
    try:
        session = get_or_create_session(db, str(owner["_id"]), conversation_id)
    except ValueError as exc:
        raise OwnerCustomerActionError(str(exc), 404) from exc
    owner_chat_id = session["_id"]

    def finish(result: dict) -> dict:
        # A direct owner customer command must not contaminate the next
        # LangGraph classification with older unfinished clarification text.
        # The graph's pending human-review checkpoints remain untouched.
        clear_pending(db, session)
        return result

    if wants_reply:
        if direct is not None:
            return finish(_reply(db, owner, owner_chat_id, direct.group("cid").lower(),
                                 direct.group("body"), client_request_id))
        if contextual is not None:
            target = _single_previous_case(db, str(owner["_id"]), owner_chat_id)
            if target is not None:
                return finish(_reply(db, owner, owner_chat_id, target,
                                     contextual.group("body"), client_request_id))
        return finish(_response(owner_chat_id,
                               "Which customer? Show complaints or customer queries first, then reply to the "
                               "single shown case, or use: Reply to customer <conversation ID>: <your message>",
                               clarification=True))
    if not (owner.get("agent_settings") or {}).get("customer_commerce", False):
        return finish(_response(owner_chat_id,
                                "Customer & Commerce agent is disabled in Settings. Enable it to list customer complaints or queries here. "
                                "As owner, you can still reply to an exact customer conversation ID."))
    if wants_complaints:
        return finish(_list_complaints(db, owner, owner_chat_id))
    return finish(_list_queries(db, owner, owner_chat_id, pending_only=bool(_PENDING_QUERY.search(message))))


def _scrub_response_case(response: dict, customer_conversation_id: str) -> dict:
    response = {key: value for key, value in response.items()
                if key != "_customer_reply_message_id"}
    remaining = [dict(case) for case in response.get("customer_cases", [])
                 if isinstance(case, dict)
                 and case.get("conversation_id") != customer_conversation_id]
    if remaining:
        lines = ["A customer conversation in this chat was erased. Remaining cases:"]
        for case in remaining:
            lines.append(f"{case.get('conversation_id', '')} · "
                         f"{case.get('customer_name', 'Customer')}: {case.get('text', '')}")
        reply = "\n".join(lines)
    else:
        reply = "Customer conversation erased from this chat."
    return {**response, "reply": reply, "warnings": [],
            "customer_cases": remaining, "customer_reply_target": None,
            "customer_reply_status": None}


def sanitize_owner_chat_customer_result(db, owner_id: str, response: dict) -> dict:
    """Redact customer text erased between owner-chat read and persistence.

    Return the same object when safe. A caller must replace the persisted
    request with generic text when a new object is returned.
    """
    targets = {case.get("conversation_id") for case in response.get("customer_cases", [])
               if isinstance(case, dict) and isinstance(case.get("conversation_id"), str)}
    if isinstance(response.get("customer_reply_target"), str):
        targets.add(response["customer_reply_target"])
    safe = response
    for cid in targets:
        doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id}, {"messages.id": 1})
        marker = db.customer_erasure_tombstones.find_one(
            {"_id": cid, "owner_id": owner_id}, {"status": 1, "erased_inbound_ids": 1},
        )
        old_ids = set((marker or {}).get("erased_inbound_ids") or [])
        copied_erased_message = any(
            case.get("conversation_id") == cid and case.get("customer_message_id") in old_ids
            for case in response.get("customer_cases", []) if isinstance(case, dict)
        )
        target_only_reply = (response.get("customer_reply_target") == cid
                             and not response.get("customer_cases")
                             and response.get("customer_reply_status") is not None)
        stored_reply_id = response.get("_customer_reply_message_id")
        reply_survived = (isinstance(stored_reply_id, str)
                          and stored_reply_id.startswith("owner-")
                          and doc is not None
                          and any(msg.get("id") == stored_reply_id
                                  for msg in doc.get("messages", [])))
        old_target_only_reply = (marker and marker.get("status") == "complete"
                                 and target_only_reply and not reply_survived)
        if (doc is None or (marker and marker.get("status") == "erasing")
                or copied_erased_message or old_target_only_reply):
            safe = _scrub_response_case(safe, cid)
    return safe


def erase_owner_chat_customer_copies(db, owner_id: str, customer_conversation_id: str) -> None:
    """Remove private customer text duplicated in owner chat and retry receipts.

    Do not delete other customers' original conversations or unrelated owner
    chat runs. A multi-case run retains its other cases, but its previous
    one-case follow-up target is cleared so erasure cannot select a new person.
    Repeating this cleanup is safe after an interrupted deletion.
    """
    escaped = re.escape(customer_conversation_id)
    selector = {"owner_id": owner_id, "$or": [
        {"result.customer_cases.conversation_id": customer_conversation_id},
        {"result.customer_reply_target": customer_conversation_id},
        {"request": {"$regex": escaped}},
        {"reply": {"$regex": escaped}},
    ]}

    for run in list(db.agent_runs.find(selector, {"_id": 1, "result": 1})):
        sanitized = _scrub_response_case(run.get("result") or {}, customer_conversation_id)
        db.agent_runs.update_one({"_id": run["_id"], "owner_id": owner_id},
            {"$set": {"request": "Customer data erased", "reply": sanitized["reply"],
                      "result": sanitized}})
    receipts = db.owner_chat_requests.find({"owner_id": owner_id, "$or": [
        {"response.customer_cases.conversation_id": customer_conversation_id},
        {"response.customer_reply_target": customer_conversation_id},
        {"response.reply": {"$regex": escaped}},
    ]}, {"_id": 1, "response": 1})
    for receipt in list(receipts):
        db.owner_chat_requests.update_one({"_id": receipt["_id"], "owner_id": owner_id},
            {"$set": {"response": _scrub_response_case(
                receipt.get("response") or {}, customer_conversation_id)}})
    db.owner_chat_customer_reply_keys.delete_many({
        "owner_id": owner_id, "target": customer_conversation_id,
    })
    # A new chat's automatic title may contain the CID and original reply.
    # Leave unrelated titles intact, including owner-supplied names.
    db.owner_chat_sessions.update_many({
        "owner_id": owner_id, "title": {"$regex": escaped},
    }, {"$set": {"title": "Customer conversation erased"}})
    db.owner_chat_sessions.update_many({
        "owner_id": owner_id, "pending_request": {"$regex": escaped},
    }, {"$set": {"pending_request": None}})
