"""Exact owner chat restocks of an existing product, outside graph replay.

The owner gives a saved product ID and a positive quantity explicitly. LLM
output and contextual phrases never select a product or write inventory.
"""

from __future__ import annotations

import re

from ..services import order_service
from .clarification import clear_pending, get_or_create_session


_PRODUCT_ID = r"(?:[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32})"
_EXACT = (
    re.compile(
        rf"add\s+(?P<qty>\d{{1,5}})\s+units?\s+to\s+product\s+(?P<id>{_PRODUCT_ID})",
        re.I,
    ),
    re.compile(
        rf"product\s+(?P<id>{_PRODUCT_ID})\s+mein\s+(?P<qty>\d{{1,5}})"
        r"\s+stock\s+add\s+karo", re.I,
    ),
    re.compile(
        rf"restock\s+product\s+(?P<id>{_PRODUCT_ID})\s+by\s+(?P<qty>\d{{1,5}})",
        re.I,
    ),
)
_POSSIBLE_WRITE = re.compile(
    r"^(?:(?:please\s+)?(?:add|increase|increment|restock)\b.{0,180}"
    r"\b(?:stock|product|units?|pieces?|quantity)\b|"
    r"product\b.{0,180}\b(?:add|increase|increment|restock|barhao)\b)", re.I,
)


class ChatInventoryError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


def _parse(message: str) -> tuple[int, str] | bool | None:
    """Return a single (quantity, exact product ID), False, or unrelated None."""
    text = " ".join(message.strip().split())
    for pattern in _EXACT:
        matched = pattern.fullmatch(text)
        if matched:
            quantity = int(matched.group("qty"))
            return ((quantity, matched.group("id").upper())
                    if 1 <= quantity <= 1000 else False)
    return False if _POSSIBLE_WRITE.search(text) else None


def _reply(conversation_id: str, text: str, *, clarify: bool = False) -> dict:
    return {
        "conversation_id": conversation_id, "reply": text,
        "routed_agents": [] if clarify else ["inventory_logistics"],
        "needs_clarification": clarify, "mode": "owner-command",
        "routing_seconds": 0.0, "warnings": [],
        "approval_request_id": None, "pending_review": None,
    }


def try_owner_inventory_update(db, owner: dict, conversation_id: str | None,
                               message: str, *,
                               client_request_id: str | None) -> dict | None:
    parsed = _parse(message)
    if parsed is None:
        return None
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise ChatInventoryError("Sign in as the real business owner to restock products.", 403)
    try:
        session = get_or_create_session(db, str(owner["_id"]), conversation_id)
    except ValueError as exc:
        raise ChatInventoryError(str(exc), 404) from exc
    if parsed is False:
        return _reply(
            session["_id"],
            "Specify one existing product ID and a quantity from 1 to 1000. "
            "Use: Add 5 units to product <product ID>. Nothing changed.",
            clarify=True,
        )
    if client_request_id is None:
        raise ChatInventoryError("A request reference is required to restock safely. Try again.", 400)
    quantity, product_id = parsed
    engine = order_service.service_for_owner(owner)
    try:
        saved = engine.restock_product_from_owner_chat(
            product_id, quantity, str(owner["_id"]), client_request_id,
        )
    except order_service.OrderError as exc:
        raise ChatInventoryError(exc.message, exc.status) from exc
    clear_pending(db, session)
    return _reply(
        session["_id"],
        f"This request added {quantity} units to existing product "
        f"{saved['name']} (ID {product_id}). Stock changed from "
        f"{saved['stock_before']} to {saved['stock_after']} when saved. "
        "The product ID did not change.",
    )
