"""Owner-reviewed LangGraph specialist outputs must survive a paused request.

These tests use a disposable Mongo-compatible owner DB. They do not invoke
external models or execute real payment, shipment, or refund actions.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from bson import ObjectId

from backend.app.application.orchestrator import coordinator, review_service
from backend.app.application.orchestrator.graph_runtime import graph_for_db


@pytest.fixture(autouse=True)
def no_external_tracing(monkeypatch):
    # These isolated tests must never forward owner/chat fixtures to a remote
    # tracing account inherited from a developer's shell.
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)


def _chat(client, headers, message, **extra):
    response = client.post(
        "/api/owner/chat", headers=headers,
        json={"message": message, "review_agents": True, **extra},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _resume(client, headers, conversation_id, decision, **extra):
    return client.post(
        "/api/owner/chat/resume", headers=headers,
        json={"conversation_id": conversation_id, "decision": decision, **extra},
    )


def test_two_agents_interrupt_in_sequence_and_edits_require_owner_review(demo, monkeypatch):
    client, db, sample, headers = demo
    monkeypatch.setattr(coordinator, "classify_owner_request", lambda _prompt: (None, "unconfigured"))
    first = _chat(client, headers, "Show stock and recent orders")
    conversation_id = first["conversation_id"]
    inventory = first["pending_review"]
    assert inventory["agent_code"] == "inventory_logistics"
    assert "Cotton Shirt" in inventory["draft"]
    assert first["approval_request_id"] is None
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 0

    first_graph = graph_for_db(db)
    rebuilt_graph = graph_for_db(db, fresh=True)
    assert rebuilt_graph is not first_graph
    assert rebuilt_graph.checkpointer is first_graph.checkpointer

    checkpoints = client.get(
        "/api/owner/chat/checkpoints", headers=headers,
        params={"conversation_id": conversation_id},
    )
    assert checkpoints.status_code == 200, checkpoints.text
    points = checkpoints.json()["runs"][0]["checkpoints"]
    assert points
    assert any("review_inventory" in point["next"] for point in points)
    # Expose checkpoint metadata only. Raw business data stays in the saver.
    assert "Cotton Shirt" not in checkpoints.text
    assert "Show stock and recent orders" not in checkpoints.text

    inventory_point = next(point for point in points if "inventory_agent" in point["nodes"])
    selected = client.get("/api/owner/chat/checkpoint", headers=headers, params={
        "conversation_id": conversation_id,
        "run_id": checkpoints.json()["runs"][0]["run_id"],
        "checkpoint_id": inventory_point["checkpoint_id"],
    })
    assert selected.status_code == 200, selected.text
    assert "Cotton Shirt" in selected.json()["agent_drafts"]["stock"]
    assert selected.json()["review_decisions"] == {}
    missing = client.get("/api/owner/chat/checkpoint", headers=headers, params={
        "conversation_id": conversation_id,
        "run_id": checkpoints.json()["runs"][0]["run_id"],
        "checkpoint_id": "unknown-checkpoint",
    })
    assert missing.status_code == 400

    waiting = client.get(
        "/api/owner/chat/pending", headers=headers,
        params={"conversation_id": conversation_id},
    )
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["pending_review"]["agent_code"] == "inventory_logistics"

    edited = _resume(
        client, headers, conversation_id, "edit",
        agent_code="inventory_logistics", edited_text="Owner verified: Cotton Shirt, 2 in stock.",
    )
    assert edited.status_code == 200, edited.text
    commerce = edited.json()["pending_review"]
    assert commerce["agent_code"] == "customer_commerce"
    assert "DEMO-1001" in commerce["draft"]
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 0

    final = _resume(client, headers, conversation_id, "approve", agent_code="customer_commerce")
    assert final.status_code == 200, final.text
    answer = final.json()
    assert answer["conversation_id"] == conversation_id
    assert answer.get("pending_review") is None
    assert "Owner verified: Cotton Shirt, 2 in stock." in answer["reply"]
    assert "DEMO-1001" in answer["reply"]
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 0

    traces = client.get(
        "/api/owner/chat/traces", headers=headers,
        params={"conversation_id": conversation_id},
    )
    assert traces.status_code == 200, traces.text
    events = traces.json()["events"]
    assert {"inventory_agent", "commerce_agent", "review_inventory", "review_commerce"}.issubset(
        {event["node"] for event in events}
    )
    assert any(event["node"] == "review_inventory" and event["decision"] == "edit"
               for event in events)
    assert any(event["node"] == "review_commerce" and event["decision"] == "approve"
               for event in events)
    assert any(event["node"] == "inventory_agent" and event["duration_ms"] is not None
               for event in events)
    assert "Cotton Shirt" not in json.dumps(traces.json())
    assert "DEMO-1001" not in json.dumps(traces.json())

    completed = client.get("/api/owner/chat/checkpoints", headers=headers,
                           params={"conversation_id": conversation_id}).json()["runs"][0]
    final_point = next(point for point in completed["checkpoints"] if "persist" in point["nodes"])
    final_detail = client.get("/api/owner/chat/checkpoint", headers=headers, params={
        "conversation_id": conversation_id,
        "run_id": completed["run_id"], "checkpoint_id": final_point["checkpoint_id"],
    })
    assert final_detail.status_code == 200, final_detail.text
    assert final_detail.json()["review_decisions"] == {
        "inventory_logistics": "edit", "customer_commerce": "approve",
    }
    assert "Owner verified: Cotton Shirt, 2 in stock." in final_detail.json()["reply"]
    # Inspect is read-only: earlier node output is still available, and final
    # history has one result even after selecting older and newer checkpoints.
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1


def test_rejected_specialist_draft_is_not_published(demo, monkeypatch):
    client, _db, _sample, headers = demo
    monkeypatch.setattr(coordinator, "classify_owner_request", lambda _prompt: (None, "unconfigured"))
    first = _chat(client, headers, "Show stock and recent orders")
    conversation_id = first["conversation_id"]
    rejected = _resume(client, headers, conversation_id, "reject", agent_code="inventory_logistics")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["pending_review"]["agent_code"] == "customer_commerce"
    final = _resume(client, headers, conversation_id, "approve", agent_code="customer_commerce")
    assert final.status_code == 200, final.text
    assert "DEMO-1001" in final.json()["reply"]
    assert "Cotton Shirt" not in final.json()["reply"]


def test_owner_cannot_read_or_resume_another_owners_pending_review(demo):
    client, _db, _sample, demo_headers = demo
    pending = _chat(client, demo_headers, "Show stock")
    conversation_id = pending["conversation_id"]
    checkpoint_run = client.get("/api/owner/chat/checkpoints", headers=demo_headers,
                                params={"conversation_id": conversation_id}).json()["runs"][0]
    detail_params = {
        "conversation_id": conversation_id, "run_id": checkpoint_run["run_id"],
        "checkpoint_id": checkpoint_run["checkpoints"][0]["checkpoint_id"],
    }
    signup = client.post("/api/account/signup", json={
        "name": "Other Owner", "business_name": "Other Shop",
        "email": "uc2-review-other@example.com",
        "password": "other-owner-password-for-tests-123",
    })
    assert signup.status_code == 201, signup.text
    other_headers = {"Authorization": "Bearer " + signup.json()["access_token"]}

    for headers in (None, other_headers):
        for endpoint in ("pending", "traces", "checkpoints"):
            read = client.get(f"/api/owner/chat/{endpoint}", headers=headers,
                              params={"conversation_id": conversation_id})
            assert read.status_code in ({401, 403} if headers is None else {400, 403, 404})
            assert "Cotton Shirt" not in read.text
        detail = client.get("/api/owner/chat/checkpoint", headers=headers,
                            params=detail_params)
        assert detail.status_code in ({401, 403} if headers is None else {400, 403, 404})
        assert "Cotton Shirt" not in detail.text
        resume = _resume(client, headers, conversation_id, "approve",
                         agent_code="inventory_logistics")
        assert resume.status_code in ({401, 403} if headers is None else {400, 403, 404})
        assert "Cotton Shirt" not in resume.text

    owner_pending = client.get("/api/owner/chat/pending", headers=demo_headers,
                               params={"conversation_id": conversation_id})
    assert owner_pending.status_code == 200
    assert owner_pending.json()["pending_review"]["agent_code"] == "inventory_logistics"


def test_edit_validation_mismatched_agent_and_replayed_decision_cannot_resume_twice(demo):
    client, db, sample, headers = demo
    pending = _chat(client, headers, "Show stock")
    conversation_id = pending["conversation_id"]

    overlapping = client.post("/api/owner/chat", headers=headers, json={
        "message": "Show recent orders", "conversation_id": conversation_id,
        "review_agents": True,
    })
    assert overlapping.status_code == 409

    for edited_text in (" ", "X" * 5001):
        invalid = _resume(
            client, headers, conversation_id, "edit",
            agent_code="inventory_logistics", edited_text=edited_text,
        )
        assert invalid.status_code in {400, 422}
    wrong_agent = _resume(client, headers, conversation_id, "approve",
                          agent_code="customer_commerce")
    assert wrong_agent.status_code in {400, 409, 422}
    assert client.get("/api/owner/chat/pending", headers=headers,
                      params={"conversation_id": conversation_id}).json()["pending_review"]

    approved = _resume(client, headers, conversation_id, "approve",
                       agent_code="inventory_logistics")
    assert approved.status_code == 200, approved.text
    assert approved.json().get("pending_review") is None
    repeat = _resume(client, headers, conversation_id, "approve",
                     agent_code="inventory_logistics")
    assert repeat.status_code in {400, 404, 409}
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1


def test_refund_human_review_never_executes_order_change(demo):
    client, db, sample, headers = demo
    before = db.orders.find_one({"owner_id": sample["owner_id"]})
    pending = _chat(client, headers, "Refund order DEMO-1001")
    assert pending["pending_review"]["agent_code"] == "customer_commerce"
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 0

    approved_summary = _resume(client, headers, pending["conversation_id"], "approve",
                               agent_code="customer_commerce")
    assert approved_summary.status_code == 200, approved_summary.text
    assert approved_summary.json().get("pending_review") is None
    assert approved_summary.json()["approval_request_id"] is not None
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 1
    after = db.orders.find_one({"owner_id": sample["owner_id"]})
    assert after["status"] == before["status"] == "confirmed"
    assert after["total"] == before["total"]


def test_rejecting_refund_review_does_not_queue_approval(demo):
    client, db, sample, headers = demo
    pending = _chat(client, headers, "Refund order DEMO-1001")
    rejected = _resume(client, headers, pending["conversation_id"], "reject",
                       agent_code="customer_commerce")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json().get("pending_review") is None
    assert rejected.json()["approval_request_id"] is None
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 0
    assert db.orders.find_one({"owner_id": sample["owner_id"]})["status"] == "confirmed"


def test_disabled_specialist_is_never_offered_for_review(demo):
    client, db, sample, headers = demo
    db.owners.update_one({"_id": ObjectId(sample["owner_id"])},
                         {"$set": {"agent_settings.inventory_logistics": False}})
    pending = _chat(client, headers, "Show stock and recent orders")
    assert pending["pending_review"]["agent_code"] == "customer_commerce"
    done = _resume(client, headers, pending["conversation_id"], "approve",
                   agent_code="customer_commerce")
    assert done.status_code == 200, done.text
    assert done.json().get("pending_review") is None
    assert "DEMO-1001" in done.json()["reply"]


def test_unreviewed_requests_still_checkpoint_and_trace_both_agents(demo):
    client, _db, _sample, headers = demo
    chat = client.post("/api/owner/chat", headers=headers,
                       json={"message": "Show stock and recent orders"})
    assert chat.status_code == 200, chat.text
    conversation_id = chat.json()["conversation_id"]
    assert chat.json()["pending_review"] is None

    params = {"conversation_id": conversation_id}
    history = client.get("/api/owner/chat/checkpoints", headers=headers, params=params)
    traces = client.get("/api/owner/chat/traces", headers=headers, params=params)
    assert history.status_code == 200 and history.json()["runs"][0]["checkpoints"]
    assert traces.status_code == 200
    events = traces.json()["events"]
    assert {"inventory_agent", "commerce_agent"}.issubset(
        {event["node"] for event in events}
    )
    assert "Cotton Shirt" not in json.dumps(history.json())
    assert "DEMO-1001" not in json.dumps(traces.json())


def test_checkpoint_nodes_and_traces_survive_field_keyed_writes_and_pauses(monkeypatch):
    """Infer completed nodes when the saver records only state-field writes."""
    def snapshot(step, next_nodes, *, writes=None, values=None, interrupted=False):
        payload = {"agent_code": "customer_commerce", "agent_label": "Commerce",
                   "draft": "Draft response", "request": "Owner request"}
        tasks = (SimpleNamespace(interrupts=(SimpleNamespace(value=payload),)),) if interrupted else ()
        return SimpleNamespace(
            config={"configurable": {"checkpoint_id": f"step-{step}"}},
            metadata={"step": step, "writes": writes},
            next=next_nodes, tasks=tasks, values=values or {},
            created_at=datetime(2026, 1, 1, 0, 0, step, tzinfo=timezone.utc),
        )

    chronological = [
        snapshot(0, ("inventory_agent",)),
        snapshot(1, ("review_inventory",),
                 writes={"agent_results": {"stock": "Hand_Bag: 10"}},
                 values={"agent_results": {"stock": "Hand_Bag: 10"},
                         "agent_timings": {"inventory_logistics": 12}}),
        snapshot(2, ("commerce_agent",),
                 values={"review_decisions": {"inventory_logistics": "edit"}}),
        snapshot(3, ("review_commerce",), writes={"agent_results": {"orders": "Order"}}),
        snapshot(4, ("review_commerce",), interrupted=True),
    ]
    graph = SimpleNamespace(get_state_history=lambda _config: iter(reversed(chronological)))
    record = {"thread_id": "fake-thread", "status": "pending",
              "pending_review": {"agent_code": "customer_commerce"},
              "updated_at": datetime(2026, 1, 1, 0, 0, 4, tzinfo=timezone.utc)}
    rows = review_service._checkpoint_rows(graph, record)
    assert [nodes for _, nodes in rows] == [
        [], ["inventory_agent"], ["review_inventory"], ["commerce_agent"], [],
    ]

    monkeypatch.setattr(review_service, "graph_for_db", lambda _db: graph)
    monkeypatch.setattr(review_service, "_runs_for_owner", lambda *_args, **_kwargs: [record])
    events = review_service.owner_agent_traces(object(), "owner-id", "conversation-id")["events"]
    assert any(event["node"] == "inventory_agent" and event["duration_ms"] == 12
               for event in events)
    assert any(event["node"] == "review_inventory" and event["decision"] == "edit"
               for event in events)
    assert [event["status"] for event in events if event["node"] == "review_commerce"] == ["pending"]


def test_stale_pending_metadata_cannot_resume_the_wrong_agent(demo):
    client, db, sample, headers = demo
    first = _chat(client, headers, "Show stock and recent orders")
    conversation_id = first["conversation_id"]
    inventory_review = first["pending_review"]
    commerce = _resume(client, headers, conversation_id, "approve",
                       agent_code="inventory_logistics")
    assert commerce.status_code == 200, commerce.text
    assert commerce.json()["pending_review"]["agent_code"] == "customer_commerce"

    # Simulate an old API-state write arriving after the real checkpoint had
    # already advanced to the commerce interrupt. The checkpoint must win.
    db.owner_graph_runs.update_one({
        "owner_id": sample["owner_id"], "conversation_id": conversation_id,
        "status": "pending",
    }, {"$set": {"pending_review": inventory_review}})
    stale = _resume(client, headers, conversation_id, "approve",
                    agent_code="inventory_logistics")
    assert stale.status_code == 409, stale.text
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 0

    actual = client.get("/api/owner/chat/pending", headers=headers,
                        params={"conversation_id": conversation_id})
    assert actual.status_code == 200, actual.text
    assert actual.json()["pending_review"]["agent_code"] == "customer_commerce"
    final = _resume(client, headers, conversation_id, "approve",
                    agent_code="customer_commerce")
    assert final.status_code == 200, final.text
    assert "DEMO-1001" in final.json()["reply"]
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1
