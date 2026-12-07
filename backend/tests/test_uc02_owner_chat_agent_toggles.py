"""Owner Chat switches only installed agents, with audit and durable replay."""

from __future__ import annotations

from uuid import uuid4

import pytest

from backend.app.api.routes import owner_chat as owner_chat_route


def _shop(demo):
    client, db, _, demo_headers = demo
    result = client.post("/api/account/signup", json={
        "name": "Agent Owner", "business_name": "Agent Shop",
        "email": "agent-switch-chat@example.com", "password": "owner-password-123456",
    })
    assert result.status_code == 201, result.text
    headers = {"Authorization": "Bearer " + result.json()["access_token"]}
    return client, db, headers, demo_headers


def _chat(client, headers, message, *, request_id=None, conversation_id=None):
    data = {"message": message, "client_request_id": request_id or uuid4().hex}
    if conversation_id:
        data["conversation_id"] = conversation_id
    return client.post("/api/owner/chat", headers=headers, json=data)


def _settings(client, headers):
    result = client.get("/api/account/settings", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()["agent_settings"]


def _audit(client, headers):
    result = client.get("/api/account/settings/audit", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()["items"]


def test_agent_toggle_by_chat_changes_only_one_available_handler(demo):
    client, db, headers, _ = _shop(demo)
    assert _settings(client, headers) == {"customer_commerce": True, "inventory_logistics": True}
    first = _chat(client, headers, "Disable Customer & Commerce agent")
    assert first.status_code == 200, first.text
    assert first.json()["mode"] == "owner-command"
    assert _settings(client, headers) == {"customer_commerce": False, "inventory_logistics": True}
    assert len(_audit(client, headers)) == 1

    second = _chat(client, headers, "Supply Chain & Operations agent disable karo",
                   conversation_id=first.json()["conversation_id"])
    assert second.status_code == 200, second.text
    assert _settings(client, headers) == {"customer_commerce": False, "inventory_logistics": False}
    assert len(_audit(client, headers)) == 2
    # The read-only status command still works after all specialist handlers
    # are switched off. A demo owner cannot modify a real owner's settings.
    status = _chat(client, headers, "Show agent status",
                   conversation_id=first.json()["conversation_id"])
    assert status.status_code == 200, status.text
    assert "Customer & Commerce: disabled" in status.json()["reply"]
    assert "Supply Chain & Operations: disabled" in status.json()["reply"]
    assert len(_audit(client, headers)) == 2
    assert db.owners.find_one({"email": "agent-switch-chat@example.com"})["settings_version"] == 2


def test_missing_agent_and_multiple_agent_requests_cannot_claim_switch(demo):
    client, _, headers, demo_headers = _shop(demo)
    assert _chat(client, demo_headers, "Disable Customer & Commerce agent").status_code == 403
    assert client.post("/api/owner/chat", json={
        "message": "Disable Customer & Commerce agent", "client_request_id": uuid4().hex,
    }).status_code == 401
    for text in (
        "Enable Social Media agent", "Disable Risk Trust Sustainability agent",
        "Enable Orchestrator agent", "Enable all agents",
        "Disable Customer & Commerce agent and Supply Chain & Operations agent",
    ):
        result = _chat(client, headers, text)
        assert result.status_code == 200, result.text
        assert result.json()["needs_clarification"]
        assert _settings(client, headers) == {
            "customer_commerce": True, "inventory_logistics": True,
        }
    assert _audit(client, headers) == []


def test_retry_after_mongo_history_failure_changes_agent_only_once(demo, monkeypatch):
    client, _, headers, _ = _shop(demo)
    original = owner_chat_route.record_direct
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated history outage after owner setting commit")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner_chat_route, "record_direct", fail_once)
    command = "Disable Supply Chain & Operations agent"
    key = "chat-agent-failed-response-01"
    with pytest.raises(RuntimeError, match="simulated history outage"):
        _chat(client, headers, command, request_id=key)
    assert _settings(client, headers)["inventory_logistics"] is False
    assert len(_audit(client, headers)) == 1
    retry = _chat(client, headers, command, request_id=key)
    assert retry.status_code == 200, retry.text
    assert _chat(client, headers, command, request_id=key).json() == retry.json()
    assert len(_audit(client, headers)) == 1


def test_old_request_replay_does_not_revert_new_agent_setting(demo):
    client, db, headers, _ = _shop(demo)
    key = "chat-agent-old-replay-01"
    first = _chat(client, headers, "Disable Customer & Commerce agent", request_id=key)
    assert first.status_code == 200, first.text
    later = _chat(client, headers, "Enable Customer & Commerce agent",
                  conversation_id=first.json()["conversation_id"])
    assert later.status_code == 200, later.text
    assert _settings(client, headers)["customer_commerce"] is True
    owner = db.owners.find_one({"email": "agent-switch-chat@example.com"})
    assert db.owner_chat_requests.delete_one({"_id": f"{owner['_id']}:{key}"}).deleted_count == 1
    replay = _chat(client, headers, "Disable Customer & Commerce agent", request_id=key)
    assert replay.status_code == 200, replay.text
    assert "when saved" in replay.json()["reply"]
    assert _settings(client, headers)["customer_commerce"] is True
    assert len(_audit(client, headers)) == 2
    assert _chat(client, headers, "Enable Customer & Commerce agent",
                 request_id=key).status_code == 409
    assert len(_audit(client, headers)) == 2


def test_exact_toggle_needs_stable_request_reference(demo):
    client, _, headers, _ = _shop(demo)
    response = client.post("/api/owner/chat", headers=headers, json={
        "message": "Disable Customer & Commerce agent",
    })
    assert response.status_code == 400, response.text
    assert _settings(client, headers)["customer_commerce"] is True
