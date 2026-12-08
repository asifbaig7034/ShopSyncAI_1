"""Missing specialist replies and checkpoint replay retain a complete UC-2 record."""

from backend.app.application.orchestrator import coordinator


def test_empty_specialist_reply_is_reported_as_missing_result(demo, monkeypatch):
    client, db, sample, headers = demo
    monkeypatch.setattr(coordinator.inventory_logistics, "handle", lambda *_: "   ")
    result = client.post("/api/owner/chat", headers=headers,
                         json={"message": "Show stock and recent orders"})
    assert result.status_code == 200, result.text
    body = result.json()
    assert "DEMO-1001" in body["reply"]
    assert "no result" in body["reply"].lower()
    assert "Cotton Shirt" not in body["reply"]
    assert body["routed_agents"] == ["customer_commerce"]
    saved = db.agent_runs.find_one({"owner_id": sample["owner_id"]})
    assert saved["status"] == "partial"


def test_replayed_graph_run_repairs_missing_approval_link_and_audit(demo):
    from bson import ObjectId

    client, db, sample, headers = demo
    message = "Refund order DEMO-1001"
    first = client.post("/api/owner/chat", headers=headers, json={"message": message})
    assert first.status_code == 200, first.text
    response = first.json()
    assert response["approval_request_id"]
    run = db.agent_runs.find_one({"owner_id": sample["owner_id"]})
    assert run and run.get("graph_run_id")
    audit_key = {"event_type": "audit.uc2.request", "details.run_id": str(run["_id"])}
    assert db.system_events.delete_one(audit_key).deleted_count == 1
    approval_id = ObjectId(response["approval_request_id"])
    db.approval_requests.update_one({"_id": approval_id}, {"$unset": {"run_id": ""}})
    db.owner_chat_sessions.update_one(
        {"_id": response["conversation_id"]}, {"$unset": {"title": ""}},
    )

    for _ in range(2):
        coordinator._save_interaction(
            db, owner_id=sample["owner_id"], conversation_id=response["conversation_id"],
            request=message, response=response, status=run["status"],
            graph_run_id=run["graph_run_id"],
        )
    assert db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert db.system_events.count_documents(audit_key) == 1
    assert db.approval_requests.find_one({"_id": approval_id})["run_id"] == run["_id"]
    assert db.owner_chat_sessions.find_one({"_id": response["conversation_id"]})["title"] == message



def test_unrelated_out_of_scope_request_reports_a_neutral_limitation(demo):
    client, _, _, headers = demo
    unrelated = client.post("/api/owner/chat", headers=headers,
                            json={"message": "Tell me a joke"})
    assert unrelated.status_code == 200, unrelated.text
    body = unrelated.json()
    assert body["needs_clarification"] is False
    assert body["routed_agents"] == []
    assert "outside" in body["reply"].lower()
    assert "risk/market/social/finance" not in body["reply"].lower()

    mixed = client.post("/api/owner/chat", headers=headers,
                        json={"message": "Show stock and tell me a joke"})
    assert mixed.status_code == 200, mixed.text
    assert "Cotton Shirt" in mixed.json()["reply"]
    assert "outside" in mixed.json()["reply"].lower()


def test_transient_audit_failure_replays_only_saved_persist_step(demo, monkeypatch):
    from bson import ObjectId

    client, db, sample, headers = demo
    original = coordinator.record_uc2_audit
    attempts = []

    def flaky_audit(*args, **kwargs):
        attempts.append(kwargs["run_id"])
        if len(attempts) == 1:
            raise RuntimeError("Audit backend temporarily unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(coordinator, "record_uc2_audit", flaky_audit)
    response = client.post("/api/owner/chat", headers=headers,
                           json={"message": "Refund order DEMO-1001"})
    assert response.status_code == 200, response.text
    approval_id = ObjectId(response.json()["approval_request_id"])
    assert db.orders.find_one({"owner_id": sample["owner_id"]})["status"] == "confirmed"
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    run = db.agent_runs.find_one({"owner_id": sample["owner_id"]})
    assert run and db.agent_runs.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert db.system_events.count_documents({
        "owner_id": sample["owner_id"], "event_type": "audit.uc2.request",
    }) == 1
    approval = db.approval_requests.find_one({"_id": approval_id})
    assert approval["status"] == "pending" and approval["run_id"] == run["_id"]
    assert db.approval_requests.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert db.owner_graph_runs.count_documents({"owner_id": sample["owner_id"],
                                                 "status": "completed"}) == 1
