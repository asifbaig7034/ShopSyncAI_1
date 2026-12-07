"""Owner-scoped conversation titles and activity for the chat sidebar."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument


TITLE_LIMIT = 72


def _utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _title(request: str) -> str:
    # Owner-only, short first-message preview; never show a response or draft.
    cleaned = " ".join(str(request or "").split())
    if len(cleaned) > TITLE_LIMIT:
        return cleaned[:TITLE_LIMIT - 1].rstrip() + "…"
    return cleaned or "New chat"


def record_conversation_activity(db: Any, owner_id: str, conversation_id: str,
                                 request: str, *, at: datetime | None = None) -> None:
    """Name a conversation once and move it to the top after real activity."""
    selector = {"_id": conversation_id, "owner_id": owner_id}
    db.owner_chat_sessions.update_one(
        {**selector, "title": {"$exists": False}},
        {"$set": {"title": _title(request)}},
    )
    # PyMongo's default datetime codec and mongomock store UTC without tzinfo.
    # Matching that representation also keeps $max safe for legacy sessions.
    timestamp = (_utc(at or datetime.now(timezone.utc)) or datetime.now(timezone.utc)).replace(tzinfo=None)
    db.owner_chat_sessions.update_one(selector, {"$max": {"updated_at": timestamp}})


def _backfill_legacy_titles(db: Any, owner_id: str) -> None:
    """Expose owner chats saved before titles were added, including pauses."""
    for session in db.owner_chat_sessions.find(
        {"owner_id": owner_id, "title": {"$exists": False}},
        {"_id": 1, "created_at": 1, "updated_at": 1},
    ):
        conversation_id = session["_id"]
        selector = {"owner_id": owner_id, "conversation_id": conversation_id}
        first = db.agent_runs.find_one(
            selector, {"request": 1}, sort=[("created_at", 1), ("_id", 1)],
        )
        latest = db.agent_runs.find_one(
            selector, {"created_at": 1}, sort=[("created_at", -1), ("_id", -1)],
        )
        graph = db.owner_graph_runs.find_one(
            selector, {"status": 1, "pending_review": 1, "updated_at": 1},
            sort=[("updated_at", -1), ("_id", -1)],
        )
        pending = graph.get("pending_review") if graph and graph.get("status") == "pending" else None
        request = first.get("request") if first else (
            pending.get("request") if isinstance(pending, dict) else None
        )
        if not request:
            # A session with no completed request and no pending review has no chat yet.
            continue
        timestamps = [_utc(value) for value in (
            session.get("created_at"), session.get("updated_at"),
            latest.get("created_at") if latest else None,
            graph.get("updated_at") if graph else None,
        )]
        updated_at = max((value for value in timestamps if value is not None),
                         default=datetime.now(timezone.utc))
        db.owner_chat_sessions.update_one(
            {"_id": conversation_id, "owner_id": owner_id, "title": {"$exists": False}},
            {"$set": {"title": _title(request), "updated_at": updated_at}},
        )


def list_owner_conversations(db: Any, owner_id: str, *, limit: int = 50,
                             offset: int = 0) -> dict:
    """Newest active conversations first; no cross-owner or draft data."""
    _backfill_legacy_titles(db, owner_id)
    sessions = list(db.owner_chat_sessions.find(
        {"owner_id": owner_id, "title": {"$exists": True}},
        {"_id": 1, "title": 1, "updated_at": 1, "created_at": 1},
    ).sort([("updated_at", -1), ("_id", -1)]).skip(offset).limit(limit + 1))
    selected = sessions[:limit]
    ids = [session["_id"] for session in selected]
    pending_ids = {record["conversation_id"] for record in db.owner_graph_runs.find(
        {"owner_id": owner_id, "conversation_id": {"$in": ids},
         "status": "pending", "pending_review": {"$ne": None}},
        {"conversation_id": 1},
    )} if ids else set()
    return {
        "conversations": [{
            "conversation_id": session["_id"],
            "title": session["title"],
            "updated_at": (_utc(session.get("updated_at") or session.get("created_at"))
                           or datetime.now(timezone.utc)).isoformat(),
            "pending_review": session["_id"] in pending_ids,
        } for session in selected],
        "has_more": len(sessions) > limit,
    }


def rename_owner_conversation(db: Any, owner_id: str, conversation_id: str,
                              title: str) -> dict | None:
    """Rename one owner's saved chat without changing its last-activity date."""
    _backfill_legacy_titles(db, owner_id)
    session = db.owner_chat_sessions.find_one_and_update(
        {"_id": conversation_id, "owner_id": owner_id, "title": {"$exists": True}},
        {"$set": {"title": title}},
        return_document=ReturnDocument.AFTER,
        projection={"_id": 1, "title": 1},
    )
    if session is None:
        return None
    return {"conversation_id": session["_id"], "title": session["title"]}
