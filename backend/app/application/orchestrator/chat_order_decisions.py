"""Explicit, owner-authenticated risk decisions requested from the chat.

The replayable LangGraph nodes never perform an order write. An exact owner
command is resolved here, at the API boundary, against the current UC-4 ledger.
An unqualified "this order" may refer only to the sole pending high-risk order
displayed in the immediately preceding response of this owner's chat.
"""

from __future__ import annotations

import re

from ..services import order_service, storefront_order_confirmation
from ...core.config import get_settings
from ...infrastructure.integrations import safepay as safepay_provider
from .clarification import clear_pending, get_or_create_session


_ORDER_ID = re.compile(r"(?<![A-Za-z0-9])[A-Fa-f0-9]{16}(?![A-Za-z0-9])")
_DIRECT = (
    re.compile(r"(?:please\s+|plz\s+)?(approve|reject)\s+order\s+([A-Fa-f0-9]{16})", re.I),
    re.compile(r"(?:is\s+|iss\s+|this\s+)?order\s+([A-Fa-f0-9]{16})\s+"
               r"(?:ko\s+)?(approve|reject)(?:\s+(?:karo|krdo|kar\s+do|karden))?", re.I),
    re.compile(r"(?:approve|reject)\s+(?:karo\s+)?order\s+[A-Fa-f0-9]{16}", re.I),
)
_CONTEXT = re.compile(r"(?:please\s+|plz\s+)?(?:isko|is\s+ko|iss\s+order\s+ko|"
                      r"this\s+order(?:\s+ko)?)\s+(approve|reject)"
                      r"(?:\s+(?:karo|krdo|kar\s+do|karden))?", re.I)
_ACTION_WORD = re.compile(r"\b(?:approve|reject)\b", re.I)


class ChatOrderError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


def _parse(message: str) -> tuple[str | None, str | None] | None:
    """Recognize one complete command; never let an LLM guess an action."""
    text = " ".join(message.strip().rstrip(".!? ").split())
    match = _DIRECT[0].fullmatch(text)
    if match:
        return match.group(1).lower(), match.group(2).upper()
    match = _DIRECT[1].fullmatch(text)
    if match:
        return match.group(2).lower(), match.group(1).upper()
    match = _DIRECT[2].fullmatch(text)
    if match:
        identifier = _ORDER_ID.findall(text)
        return text.split(" ", 1)[0].lower(), identifier[0].upper()
    match = _CONTEXT.fullmatch(text)
    if match:
        return match.group(1).lower(), None
    if _ACTION_WORD.search(text) and (re.search(r"\borders?\b", text, re.I)
                                      or re.search(r"\b(?:isko|is\s+ko)\b", text, re.I)):
        # Mixed approvals, broad actions and guesses must get a safe answer,
        # not another agent's action proposal or any automatic write.
        return None, None
    return None


def _last_displayed_order(db, owner_id: str, conversation_id: str) -> str | None:
    latest = db.agent_runs.find_one({"owner_id": owner_id, "conversation_id": conversation_id},
                                    sort=[("created_at", -1), ("_id", -1)])
    if not latest or latest.get("mode") == "owner-chat-customer" or (
            "customer_commerce" not in latest.get("routed_agents", [])):
        return None
    result = latest.get("result")
    if not isinstance(result, dict):
        return None
    # The graph persists only IDs sourced from the owner-scoped ledger and
    # actually displayed to this owner. Never parse LLM/customer reply text.
    candidates = result.get("displayed_risk_order_ids")
    if not isinstance(candidates, list) or len(candidates) != 1:
        return None
    identifier = candidates[0]
    return identifier.upper() if isinstance(identifier, str) and re.fullmatch(
        r"[A-Fa-f0-9]{16}", identifier) else None


def _reply(conversation_id: str, message: str, *, clarify: bool = False) -> dict:
    return {"conversation_id": conversation_id, "reply": message,
            "routed_agents": [] if clarify else ["customer_commerce"],
            "needs_clarification": clarify, "mode": "owner-command",
            "routing_seconds": 0.0, "warnings": [], "approval_request_id": None,
            "pending_review": None}


def try_owner_order_decision(db, owner: dict, conversation_id: str | None,
                             message: str) -> dict | None:
    parsed = _parse(message)
    if parsed is None:
        return None
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise ChatOrderError("Log in as the real business owner to decide orders.", 403)
    owner_id = str(owner["_id"])
    try:
        session = get_or_create_session(db, owner_id, conversation_id)
    except ValueError as exc:
        raise ChatOrderError(str(exc), 404) from exc
    decision, order_id = parsed
    if decision is None:
        return _reply(session["_id"],
            "Send one exact command: Approve order <16-character order ID> or "
            "Reject order <16-character order ID>. Nothing was changed.", clarify=True)
    if order_id is None:
        order_id = _last_displayed_order(db, owner_id, session["_id"])
        if order_id is None:
            return _reply(session["_id"],
                "I cannot tell which pending order you mean. Use: "
                "Approve order <16-character order ID> or Reject order <16-character order ID>. "
                "Nothing was changed.", clarify=True)
    engine = order_service.service_for_owner(owner)
    try:
        order = engine.get_order(order_id)
    except order_service.OrderError as exc:
        if exc.status == 404:
            return _reply(session["_id"], "That pending order was not found. "
                "Please check the exact order ID; nothing was changed.", clarify=True)
        raise ChatOrderError(exc.message, exc.status) from exc
    approval = order.get("approval") or {}
    current = order["status"]
    expected = "CONFIRMED" if decision == "approve" else "REJECTED"
    completed = (current == expected and approval.get("action") in {"HIGH_RISK_ORDER", "OWNER_ORDER_REVIEW"}
                 and approval.get("status") == ("APPROVED" if decision == "approve" else "REJECTED"))
    if current != "RISK_HOLD" and not completed:
        return _reply(session["_id"],
            f"Order {order_id} is {current}, not awaiting fraud-risk approval. "
            "No order was changed.", clarify=True)
    if current == "RISK_HOLD" and (approval.get("action") not in {"HIGH_RISK_ORDER", "OWNER_ORDER_REVIEW"}
                                    or approval.get("status") != "PENDING"):
        return _reply(session["_id"],
            f"Order {order_id} has no pending fraud-risk approval. Nothing was changed.",
            clarify=True)
    if order["payment_method"] == "SANDBOX_CARD" and not get_settings().demo_mode:
        raise ChatOrderError("Local test card orders are disabled.", 409)
    if (order["payment_method"] == "SAFEPAY_SANDBOX"
            and not safepay_provider.ready(get_settings())):
        raise ChatOrderError("Safepay test checkout is disabled.", 409)
    try:
        decided = engine.decide_risk(
            order_id, decision == "approve",
            f"Owner {'approved' if decision == 'approve' else 'rejected'} this risk hold in chat",
            policy=order_service.owner_order_policy(owner),
        )
    except order_service.OrderError as exc:
        raise ChatOrderError(exc.message, exc.status) from exc
    if decided["status"] != expected:
        raise ChatOrderError("Order changed while this decision was processing; refresh Orders.", 409)
    if decided.get("channel") == "storefront":
        try:
            storefront_order_confirmation.record_owner_decision(db, owner, decided)
        except Exception as exc:
            # SQLite has committed. A repeated *identical* chat command can
            # repair the customer-facing status without another sale.
            raise ChatOrderError(
                "Order decision saved, but the customer update needs a retry. "
                "Retry this same chat message.", 503,
            ) from exc
    clear_pending(db, session)
    status = "confirmed" if decision == "approve" else "rejected"
    return _reply(session["_id"],
        f"Order {order_id} {status}. The decision is saved. "
        + ("The customer's private order status has been updated."
           if decided["channel"] == "storefront" else
           "Any eligible WhatsApp status update follows the verified delivery queue."
           if decided["channel"] == "whatsapp" else
           "No WhatsApp message was sent."))
