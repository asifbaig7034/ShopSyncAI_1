"""The owner-chat runtime must execute a compiled LangGraph, not a label-only facade."""

from __future__ import annotations

from backend.app.application.orchestrator import coordinator
from backend.app.application.orchestrator.graph_runtime import graph_for_db


def test_owner_orchestrator_exposes_a_compiled_graph_with_real_branches():
    graph = coordinator.OWNER_REQUEST_GRAPH
    assert graph.__class__.__module__.startswith("langgraph.")
    assert callable(graph.invoke)
    drawing = graph.get_graph()
    assert {
        "load_context", "classify", "route", "clarify", "inventory_agent",
        "commerce_agent", "approval", "compose", "persist",
    }.issubset(drawing.nodes)
    edges = {(edge.source, edge.target) for edge in drawing.edges}
    assert {("__start__", "load_context"), ("load_context", "classify"),
            ("classify", "route"), ("compose", "persist"),
            ("persist", "__end__")}.issubset(edges)
    assert {"clarify", "inventory_agent", "commerce_agent", "approval"}.issubset(
        {target for source, target in edges if source == "route"}
    )


def test_graph_stream_traces_specialist_and_clarification_nodes(demo, monkeypatch):
    _client, db, sample, _headers = demo
    monkeypatch.setattr(coordinator, "classify_owner_request", lambda _message: (None, "unconfigured"))
    context = {"db": db, "owner_id": sample["owner_id"]}

    combined = list(coordinator.OWNER_REQUEST_GRAPH.stream(
        {"message": "Show stock and recent orders"}, context=context, stream_mode="updates",
    ))
    assert [next(iter(update)) for update in combined] == [
        "load_context", "classify", "route", "inventory_agent", "commerce_agent",
        "approval", "compose", "persist",
    ]
    assert combined[-1]["persist"]["response"]["routed_agents"] == [
        "inventory_logistics", "customer_commerce",
    ]

    clarification = list(coordinator.OWNER_REQUEST_GRAPH.stream(
        {"message": "Show me"}, context=context, stream_mode="updates",
    ))
    assert [next(iter(update)) for update in clarification] == [
        "load_context", "classify", "route", "clarify", "persist",
    ]
    assert clarification[-1]["persist"]["response"]["needs_clarification"] is True


def test_http_owner_chat_invokes_graph_and_takes_agent_and_clarification_paths(demo, monkeypatch):
    client, db, sample, headers = demo
    graph = graph_for_db(db)
    original_invoke = graph.invoke
    original_inventory = coordinator.inventory_logistics.handle
    original_commerce = coordinator.customer_commerce.handle
    graph_calls = []
    visited_agents = []

    def tracked_invoke(*args, **kwargs):
        graph_calls.append(True)
        return original_invoke(*args, **kwargs)

    def inventory(*args):
        visited_agents.append("inventory_logistics")
        return original_inventory(*args)

    def commerce(*args):
        visited_agents.append("customer_commerce")
        return original_commerce(*args)

    monkeypatch.setattr(graph, "invoke", tracked_invoke)
    monkeypatch.setattr(coordinator.inventory_logistics, "handle", inventory)
    monkeypatch.setattr(coordinator.customer_commerce, "handle", commerce)
    monkeypatch.setattr(coordinator, "classify_owner_request", lambda _message: (None, "unconfigured"))

    response = client.post("/api/owner/chat", headers=headers,
                           json={"message": "Show stock and recent orders"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert graph_calls == [True]
    assert visited_agents == ["inventory_logistics", "customer_commerce"]
    assert body["routed_agents"] == visited_agents
    assert "Cotton Shirt" in body["reply"] and "DEMO-1001" in body["reply"]
    assert body["mode"] == "rule-based-demo"

    clarification = client.post("/api/owner/chat", headers=headers,
                                json={"message": "Show me"})
    assert clarification.status_code == 200, clarification.text
    question = clarification.json()
    assert len(graph_calls) == 2
    assert visited_agents == ["inventory_logistics", "customer_commerce"]
    assert question["needs_clarification"] and not question["routed_agents"]

    continued = client.post("/api/owner/chat", headers=headers, json={
        "message": "stock", "conversation_id": question["conversation_id"],
    })
    assert continued.status_code == 200, continued.text
    assert len(graph_calls) == 3
    assert visited_agents == ["inventory_logistics", "customer_commerce", "inventory_logistics"]
    assert continued.json()["conversation_id"] == question["conversation_id"]
    assert "Cotton Shirt" in continued.json()["reply"]
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 3


def test_graph_refund_path_only_queues_pending_approval(demo, monkeypatch):
    client, db, sample, headers = demo
    original_queue = coordinator.queue_owner_approval
    queued_targets = []

    def queue(*args, **kwargs):
        queued_targets.append(kwargs.get("target"))
        return original_queue(*args, **kwargs)

    monkeypatch.setattr(coordinator, "queue_owner_approval", queue)
    request = client.post("/api/owner/chat", headers=headers,
                          json={"message": "Refund order DEMO-1001"})
    assert request.status_code == 200, request.text
    assert queued_targets == ["DEMO-1001"]
    assert request.json()["approval_request_id"] is not None
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert db.orders.find_one({"owner_id": sample["owner_id"]})["status"] == "confirmed"
