"""Auditable UC-2 events in the SRS's system_events collection."""

from __future__ import annotations

from datetime import datetime, timezone


def record_uc2_audit(db, *, owner_id: str, conversation_id: str, run_id: str, status: str, routed_agents: list[str]) -> None:
    """Save once per chat run, including after a checkpoint replay.

    Previous versions wrote no event_id; preserve an existing legacy audit
    instead of duplicating it when replay recovers an interrupted persist.
    """
    if db.system_events.find_one({
        "owner_id": owner_id, "event_type": "audit.uc2.request",
        "details.run_id": run_id,
    }, {"_id": 1}):
        return
    event_id = f"audit.uc2.request:{run_id}"
    db.system_events.update_one({"event_id": event_id}, {"$setOnInsert": {
        "event_id": event_id,
        "event_type": "audit.uc2.request",
        "actor": "Business Owner",
        "owner_id": owner_id,
        "target": conversation_id,
        "details": {"run_id": run_id, "status": status, "routed_agents": routed_agents},
        "created_at": datetime.now(timezone.utc),
    }}, upsert=True)
