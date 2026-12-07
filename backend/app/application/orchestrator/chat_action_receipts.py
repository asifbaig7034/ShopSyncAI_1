"""Short-lived client retry receipts and normal owner chat persistence.

Command effects live outside LangGraph replay. A client-provided request ID is
scoped to the real owner (including a new chat with no conversation ID yet),
so retrying after a lost HTTP response cannot send another customer reply.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from ..services.audit_service import record_uc2_audit
from .history import record_run


_LEASE = timedelta(seconds=90)


class ChatRequestConflict(Exception):
    pass


def _now() -> datetime:
    # PyMongo's default BSON datetime codec stores UTC without tzinfo.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def reserve(db, owner_id: str, conversation_id: str | None,
            message: str, client_request_id: str | None, *,
            review_agents: bool = False) -> tuple[str | None, str | None, dict | None]:
    """Return (receipt key, stable conversation ID, prior response if done)."""
    if client_request_id is None:
        return None, conversation_id, None
    key = owner_id + ":" + client_request_id
    now = _now()
    record = {
        "_id": key, "owner_id": owner_id, "submitted_conversation_id": conversation_id,
        "conversation_id": conversation_id or uuid4().hex,
        "message_hash": hashlib.sha256(message.encode("utf-8")).hexdigest(),
        "review_agents": review_agents,
        "status": "processing", "started_at": now,
        "created_at": now, "updated_at": now,
    }
    if conversation_id is not None and not db.owner_chat_sessions.find_one({
            "_id": conversation_id, "owner_id": owner_id}, {"_id": 1}):
        raise ChatRequestConflict("Owner conversation does not exist or is not accessible.")
    try:
        db.owner_chat_requests.insert_one(record)
        current = record
    except DuplicateKeyError:
        current = db.owner_chat_requests.find_one({"_id": key, "owner_id": owner_id})
    if current is None:
        raise ChatRequestConflict("Chat request state is unavailable; retry shortly.")
    if (current["message_hash"] != hashlib.sha256(message.encode("utf-8")).hexdigest()
            or current.get("review_agents", False) != review_agents or
            current.get("submitted_conversation_id") != conversation_id):
        raise ChatRequestConflict("This request ID was already used for another chat message.")
    stable_id = current["conversation_id"]
    if current is not record:
        if current.get("status") == "completed" and isinstance(current.get("response"), dict):
            return key, stable_id, current["response"]
        when = current.get("started_at")
        expired = not isinstance(when, datetime) or when <= now - _LEASE
        if not expired and current.get("status") == "processing":
            raise ChatRequestConflict("This chat request is still processing; retry shortly.")
        claim = db.owner_chat_requests.find_one_and_update({
            "_id": key, "owner_id": owner_id, "status": current["status"],
            "started_at": current.get("started_at"),
        }, {"$set": {"status": "processing", "started_at": now, "updated_at": now}},
            return_document=ReturnDocument.AFTER)
        if not claim:
            raise ChatRequestConflict("This chat request is still processing; retry shortly.")
    # A partially completed first request might have reserved an ID but
    # crashed before writing the new session. The retry repairs that session.
    if conversation_id is None:
        db.owner_chat_sessions.update_one({"_id": stable_id, "owner_id": owner_id},
            {"$setOnInsert": {"pending_request": None, "created_at": now,
                              "updated_at": now}}, upsert=True)
    return key, stable_id, None


def finish(db, receipt_id: str | None, owner_id: str, response: dict) -> None:
    if receipt_id is not None:
        db.owner_chat_requests.update_one({
            "_id": receipt_id, "owner_id": owner_id, "status": "processing",
        }, {"$set": {"status": "completed", "response": response, "updated_at": _now()}})


def fail(db, receipt_id: str | None, owner_id: str) -> None:
    if receipt_id is not None:
        db.owner_chat_requests.update_one({
            "_id": receipt_id, "owner_id": owner_id, "status": "processing",
        }, {"$set": {"status": "failed", "updated_at": _now()}})


def record_direct(db, owner_id: str, response: dict, message: str,
                  client_request_id: str | None) -> None:
    """One chat entry and one UC-2 audit event per acknowledged command."""
    conversation_id = response["conversation_id"]
    # For legacy callers without a request ID, include the selected result so
    # a repeated contextual phrase can still target a *different* later order.
    digest = hashlib.sha256((owner_id + "\x00" + conversation_id + "\x00"
        + (client_request_id or message + "\x00" + response["reply"])).encode()).hexdigest()
    run_key = "owner-chat-direct:" + digest
    existing = db.agent_runs.find_one({"graph_run_id": run_key,
                                       "owner_id": owner_id,
                                       "conversation_id": conversation_id})
    if existing is None:
        try:
            run_id = record_run(db, owner_id=owner_id,
                conversation_id=conversation_id, request=message, response=response,
                status="clarification_pending" if response["needs_clarification"] else "completed",
                graph_run_id=run_key)
        except DuplicateKeyError:
            existing = db.agent_runs.find_one({"graph_run_id": run_key,
                                               "owner_id": owner_id,
                                               "conversation_id": conversation_id})
            if existing is None:
                raise
            run_id = str(existing["_id"])
    else:
        if existing["request"] != message:
            raise ChatRequestConflict("This request ID was already used for another chat message.")
        run_id = str(existing["_id"])
    record_uc2_audit(db, owner_id=owner_id, conversation_id=conversation_id,
                     run_id=run_id, status="clarification_pending" if response["needs_clarification"]
                     else "completed", routed_agents=response["routed_agents"])
