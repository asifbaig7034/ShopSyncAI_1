"""Owner-scoped LangGraph runs, per-agent review and checkpoint inspection.

Every owner request uses a new checkpoint thread. A conversation can contain
many such runs, but only one pending review at a time. The checkpointer lives
in MongoDB when MongoDB is configured; the explicitly disposable demo database
keeps checkpoints only in memory, matching its existing chat-history lifetime.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from langgraph.types import Command
from pymongo import ReturnDocument

from ...infrastructure.integrations.observability import owner_graph_tracing
from .conversation_list import record_conversation_activity
from .clarification import get_or_create_session
from .graph_runtime import graph_for_db


class OwnerReviewConflict(Exception):
    """A prior run must be reviewed before this conversation accepts more work."""


def _now():
    return datetime.now(timezone.utc)


def _timestamp(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def _config(record: dict) -> dict:
    return {"configurable": {"thread_id": record["thread_id"]}}


def _pending_record(db, owner_id: str, conversation_id: str) -> dict | None:
    return db.owner_graph_runs.find_one({
        "owner_id": owner_id, "conversation_id": conversation_id,
        "status": {"$in": ["pending", "resuming", "running"]},
    }, sort=[("created_at", -1)])


def _owned_conversation(db, owner_id: str, conversation_id: str) -> None:
    if not db.owner_chat_sessions.find_one({"_id": conversation_id, "owner_id": owner_id}):
        raise ValueError("Owner conversation does not exist or is not accessible")


def _pending_payload(result: dict) -> dict | None:
    interrupts = result.get("__interrupt__") or ()
    if not interrupts:
        return None
    payload = interrupts[0].value
    if not isinstance(payload, dict) or payload.get("agent_code") not in {
        "inventory_logistics", "customer_commerce",
    }:
        raise RuntimeError("Unexpected owner review interrupt")
    return {key: str(payload.get(key, "")) for key in (
        "agent_code", "agent_label", "draft", "request",
    )}


def _checkpoint_review(snapshot) -> dict | None:
    """The checkpoint, rather than an API record, owns the actual pause."""
    for task in getattr(snapshot, "tasks", ()):
        pending = _pending_payload({"__interrupt__": getattr(task, "interrupts", ())})
        if pending:
            return pending
    return None


def _reconcile_after_error(db, record: dict, graph) -> None:
    """Recover a new interrupt after an API/DB failure during a resume."""
    try:
        snapshot = graph.get_state(_config(record))
        actual = _checkpoint_review(snapshot)
        if actual:
            db.owner_graph_runs.update_one(
                {"_id": record["_id"], "status": {"$in": ["resuming", "running"]}},
                {"$set": {"status": "pending", "pending_review": actual,
                          "updated_at": _now()}},
            )
        elif "response" in (snapshot.values or {}) and not snapshot.next:
            db.owner_graph_runs.update_one(
                {"_id": record["_id"], "status": {"$in": ["resuming", "running"]}},
                {"$set": {"status": "completed", "pending_review": None,
                          "updated_at": _now()}},
            )
    except Exception:
        # Keep the lock when the checkpoint store is unavailable. The next
        # request can recover it after the bounded stale-lock period.
        pass


def _recover_stale_run(db, record: dict) -> dict:
    updated = record.get("updated_at") or _now()
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    limit = 30 if record["status"] == "resuming" else 120
    if record["status"] in {"running", "resuming"} and _now() - updated > timedelta(seconds=limit):
        _reconcile_after_error(db, record, graph_for_db(db))
        return db.owner_graph_runs.find_one({"_id": record["_id"]}) or record
    return record


def _public_pending(record: dict, state: dict, pending_review: dict) -> dict:
    return {
        "conversation_id": record["conversation_id"],
        "reply": f"Review the {pending_review['agent_label']} draft to continue.",
        "routed_agents": [], "needs_clarification": False,
        "mode": state.get("mode") or "rule-based-demo",
        "routing_seconds": max(0.0, float(state.get("routing_seconds") or 0)),
        "warnings": state.get("warnings") or [],
        "approval_request_id": None,
        "pending_review": pending_review,
    }


def _finish_or_pause(db, record: dict, graph, result: dict) -> dict:
    pending = _pending_payload(result)
    if pending is not None:
        checkpoint_state = graph.get_state(_config(record)).values or {}
        db.owner_graph_runs.update_one(
            {"_id": record["_id"]},
            {"$set": {"status": "pending", "pending_review": pending, "updated_at": _now()}},
        )
        record_conversation_activity(
            db, record["owner_id"], record["conversation_id"], pending["request"],
        )
        return _public_pending(record, checkpoint_state, pending)
    if "response" not in result:
        # The graph must never silently mark a failed or incomplete run done.
        raise RuntimeError("Owner graph did not produce a reply or a review checkpoint")
    db.owner_graph_runs.update_one(
        {"_id": record["_id"]},
        {"$set": {"status": "completed", "pending_review": None, "updated_at": _now()}},
    )
    return {**result["response"], "pending_review": None}


def _recover_saved_persist(db, record: dict, graph) -> dict | None:
    """Finish a partially saved chat without running an agent or approval twice.

    A failure after ``record_run`` can leave the audit or approval link absent.
    Retry only when the graph checkpoint is at ``persist`` (or already done)
    and this exact owner/thread already has a saved chat row. Other failures
    still propagate; their earlier nodes may have side effects or be pending
    human review and must never be automatically replayed here.
    """
    existing = db.agent_runs.find_one({
        "graph_run_id": record["_id"], "owner_id": record["owner_id"],
        "conversation_id": record["conversation_id"],
    }, {"_id": 1})
    if existing is None:
        return None
    config = _config(record)
    snapshot = graph.get_state(config)
    next_nodes = tuple(snapshot.next or ())
    if next_nodes == ("persist",):
        result = graph.invoke(
            None, config=config,
            context={"db": db, "owner_id": record["owner_id"]},
            durability="sync",
        )
        return _finish_or_pause(db, record, graph, result)
    if not next_nodes and isinstance((snapshot.values or {}).get("response"), dict):
        # Persist finished, but marking owner_graph_runs completed may have
        # failed. The saved reply is sufficient to restore the run metadata.
        return _finish_or_pause(db, record, graph, {"response": snapshot.values["response"]})
    return None


def run_owner_graph_request(db, owner_id: str, message: str,
                            conversation_id: str | None = None,
                            *, review_agents: bool = False) -> dict:
    """Start an isolated checkpointed run and optionally review each agent."""
    from .coordinator import _owner_record

    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
        raise ValueError("Owner message must have between 1 and 2000 characters")
    owner = _owner_record(db, owner_id)
    if owner is None:
        raise ValueError("Business Owner account is unavailable")
    session = get_or_create_session(db, owner_id, conversation_id)
    conversation_id = session["_id"]
    outstanding = _pending_record(db, owner_id, conversation_id)
    if outstanding and _recover_stale_run(db, outstanding)["status"] in {"pending", "running", "resuming"}:
        raise OwnerReviewConflict("Review the pending agent result before sending another request")

    run_id = uuid4().hex
    record = {
        "_id": run_id, "thread_id": f"owner:{owner_id}:run:{run_id}",
        "owner_id": owner_id, "conversation_id": conversation_id,
        "status": "running", "pending_review": None,
        "created_at": _now(), "updated_at": _now(),
    }
    db.owner_graph_runs.insert_one(record)
    graph = graph_for_db(db)
    try:
        with owner_graph_tracing(demo_owner=bool(owner.get("demo")), message=message):
            result = graph.invoke(
                {"message": message, "conversation_id": conversation_id,
                 "review_agents": bool(review_agents), "graph_run_id": run_id},
                config=_config(record), context={"db": db, "owner_id": owner_id},
                durability="sync",
            )
        return _finish_or_pause(db, record, graph, result)
    except Exception:
        try:
            recovered = _recover_saved_persist(db, record, graph)
            if recovered is not None:
                return recovered
        except Exception:
            # Preserve the original error if the bounded repair also fails.
            pass
        db.owner_graph_runs.update_one(
            {"_id": run_id, "status": "running"},
            {"$set": {"status": "failed", "updated_at": _now()}},
        )
        raise


def get_pending_review(db, owner_id: str, conversation_id: str) -> dict:
    _owned_conversation(db, owner_id, conversation_id)
    record = _pending_record(db, owner_id, conversation_id)
    if record:
        record = _recover_stale_run(db, record)
    return {"pending_review": record.get("pending_review") if record and record["status"] == "pending" else None}


def resume_owner_graph_request(db, owner_id: str, conversation_id: str,
                               decision: str, edited_text: str | None = None,
                               agent_code: str | None = None) -> dict:
    """Resume only the graph interrupted for this authenticated Owner."""
    from .coordinator import _owner_record

    _owned_conversation(db, owner_id, conversation_id)
    record = _pending_record(db, owner_id, conversation_id)
    if record:
        record = _recover_stale_run(db, record)
    if not record or record["status"] != "pending":
        raise OwnerReviewConflict("No pending agent review is available")
    graph = graph_for_db(db)
    actual = _checkpoint_review(graph.get_state(_config(record)))
    if actual is None:
        raise OwnerReviewConflict("The review checkpoint is unavailable; reload the conversation")
    pending = record.get("pending_review") or {}
    if actual != pending:
        db.owner_graph_runs.update_one(
            {"_id": record["_id"], "status": "pending"},
            {"$set": {"pending_review": actual, "updated_at": _now()}},
        )
        raise OwnerReviewConflict("Another agent draft is pending; reload the conversation")
    if agent_code and agent_code != pending.get("agent_code"):
        raise ValueError("This agent is not awaiting a review decision")
    if decision not in {"approve", "edit", "reject"}:
        raise ValueError("Choose approve, edit, or reject")
    if decision == "edit" and (not isinstance(edited_text, str)
                                or not edited_text.strip() or len(edited_text) > 5000):
        raise ValueError("The edited draft must contain between 1 and 5000 characters")
    # Claim the pending review atomically: racing clicks must not both resume.
    record = db.owner_graph_runs.find_one_and_update(
        {"_id": record["_id"], "owner_id": owner_id, "status": "pending"},
        {"$set": {"status": "resuming", "updated_at": _now()}},
        return_document=ReturnDocument.AFTER,
    )
    if record is None:
        raise OwnerReviewConflict("This agent review is already being processed")
    try:
        config = _config(record)
        state = graph.get_state(config)
        original = (state.values or {}).get("original_message", "")
        owner = _owner_record(db, owner_id)
        if owner is None:
            raise ValueError("Business Owner account is unavailable")
        with owner_graph_tracing(demo_owner=bool(owner.get("demo")), message=original):
            result = graph.invoke(
                Command(resume={"decision": decision, "edited_text": edited_text}),
                config=config, context={"db": db, "owner_id": owner_id},
                durability="sync",
            )
        return _finish_or_pause(db, record, graph, result)
    except Exception:
        try:
            recovered = _recover_saved_persist(db, record, graph)
            if recovered is not None:
                return recovered
        except Exception:
            pass
        _reconcile_after_error(db, record, graph)
        raise


def _runs_for_owner(db, owner_id: str, conversation_id: str, *, limit: int = 5):
    _owned_conversation(db, owner_id, conversation_id)
    return list(db.owner_graph_runs.find(
        {"owner_id": owner_id, "conversation_id": conversation_id},
    ).sort("created_at", -1).limit(limit))


def _snapshots(graph, record: dict):
    return list(graph.get_state_history(_config(record)))


_GRAPH_NODES = frozenset({
    "load_context", "classify", "route", "clarify", "inventory_agent",
    "review_inventory", "commerce_agent", "review_commerce", "approval",
    "compose", "persist",
})


def _checkpoint_rows(graph, record: dict):
    """Pair checkpoints with their completed node across LangGraph versions.

    Some checkpoint savers leave metadata.writes empty or key it by state
    field instead of node. The preceding snapshot's ``next`` is the node that
    produced this snapshot; our owner graph executes one node per step.
    """
    chronological = list(reversed(_snapshots(graph, record)))
    rows = []
    for index, snapshot in enumerate(chronological):
        writes = (snapshot.metadata or {}).get("writes") or {}
        nodes = [node for node in writes if node in _GRAPH_NODES] if isinstance(writes, dict) else []
        if not nodes and index:
            # A pause can write a checkpoint while leaving its review node
            # pending; the same node in current.next has not completed yet.
            nodes = [node for node in chronological[index - 1].next
                     if node in _GRAPH_NODES and node not in snapshot.next]
        rows.append((snapshot, nodes))
    return rows


def owner_agent_traces(db, owner_id: str, conversation_id: str) -> dict:
    """Show only node names, timing and review decisions, never checkpoint data."""
    graph = graph_for_db(db)
    events = []
    for record in _runs_for_owner(db, owner_id, conversation_id):
        for snapshot, nodes in _checkpoint_rows(graph, record):
            for node in nodes:
                code = ("inventory_logistics" if "inventory" in node else
                        "customer_commerce" if "commerce" in node else None)
                values = snapshot.values or {}
                decision = (values.get("review_decisions") or {}).get(code) if node.startswith("review_") else None
                duration = (values.get("agent_timings") or {}).get(code) if node.endswith("_agent") else None
                events.append({
                    "node": node, "agent_code": code, "status": "completed",
                    "decision": decision, "duration_ms": duration,
                    "at": _timestamp(snapshot.created_at),
                })
        if record.get("status") in {"pending", "resuming"} and record.get("pending_review"):
            events.append({
                "node": "review_" + ("inventory" if record["pending_review"]["agent_code"] == "inventory_logistics" else "commerce"),
                "agent_code": record["pending_review"]["agent_code"],
                "status": "pending", "decision": None,
                "duration_ms": None, "at": _timestamp(record["updated_at"]),
            })
    events.sort(key=lambda item: item["at"] or "")
    return {"events": events[-30:]}


def owner_checkpoint_history(db, owner_id: str, conversation_id: str) -> dict:
    """Read-only time-travel inspection; replay would repeat business effects."""
    graph = graph_for_db(db)
    runs = _runs_for_owner(db, owner_id, conversation_id, limit=10)
    result = []
    for record in runs:
        points = []
        for snapshot, nodes in reversed(_checkpoint_rows(graph, record)):
            points.append({
                "checkpoint_id": snapshot.config.get("configurable", {}).get("checkpoint_id"),
                "created_at": snapshot.created_at,
                "step": (snapshot.metadata or {}).get("step"),
                "nodes": nodes,
                "next": list(snapshot.next),
            })
        result.append({"run_id": record["_id"], "status": record["status"], "checkpoints": points})
    return {"runs": result}


def owner_checkpoint_detail(db, owner_id: str, conversation_id: str,
                            run_id: str, checkpoint_id: str) -> dict:
    """Inspect a historical graph state without replaying business actions."""
    _owned_conversation(db, owner_id, conversation_id)
    record = db.owner_graph_runs.find_one({
        "_id": run_id, "owner_id": owner_id, "conversation_id": conversation_id,
    })
    if record is None:
        raise ValueError("Owner graph run does not exist or is not accessible")
    checkpoint = next(((point, nodes) for point, nodes in _checkpoint_rows(graph_for_db(db), record)
                       if (point.config or {}).get("configurable", {}).get("checkpoint_id") == checkpoint_id), None)
    if checkpoint is None:
        raise ValueError("Owner graph checkpoint does not exist")
    snapshot, nodes = checkpoint
    values = snapshot.values or {}
    return {
        "run_id": run_id, "checkpoint_id": checkpoint_id,
        "created_at": snapshot.created_at,
        "nodes": nodes,
        "next": list(snapshot.next),
        "agent_drafts": {
            key: str(value)[:5000] for key, value in
            (values.get("agent_results") or {}).items() if key in {"products", "stock", "orders"}
        },
        "review_decisions": values.get("review_decisions") or {},
        "reply": str((values.get("response") or {}).get("reply") or "")[:5000],
    }
