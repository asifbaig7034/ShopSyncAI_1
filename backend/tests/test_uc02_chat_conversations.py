"""A signed-in owner can return to previous chats without seeing other shops."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _send(client, headers, message, **extra):
    response = client.post(
        "/api/owner/chat", headers=headers,
        json={"message": message, "review_agents": True, **extra},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _list(client, headers, **params):
    response = client.get("/api/owner/chat/conversations", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_pending_chats_are_listed_and_completed_chat_reopens_without_renaming(demo):
    client, db, sample, headers = demo
    first = _send(client, headers, "Show stock")
    assert first["pending_review"]
    first_id = first["conversation_id"]
    before = _list(client, headers)
    assert before["conversations"] == [{
        "conversation_id": first_id, "title": "Show stock",
        "updated_at": before["conversations"][0]["updated_at"],
        "pending_review": True,
    }]
    assert "Cotton Shirt" not in str(before)

    db.owner_chat_sessions.update_one({"_id": first_id, "owner_id": sample["owner_id"]},
                                      {"$set": {"updated_at": datetime(2000, 1, 1)}})
    second = _send(client, headers, "Show recent orders")
    second_id = second["conversation_id"]
    assert second_id != first_id
    current = _list(client, headers)["conversations"]
    assert [item["conversation_id"] for item in current] == [second_id, first_id]
    assert [item["title"] for item in current] == ["Show recent orders", "Show stock"]
    assert all(item["pending_review"] for item in current)

    db.owner_chat_sessions.update_one({"_id": second_id, "owner_id": sample["owner_id"]},
                                      {"$set": {"updated_at": datetime(2000, 1, 1)}})
    resumed = client.post("/api/owner/chat/resume", headers=headers, json={
        "conversation_id": first_id, "agent_code": "inventory_logistics", "decision": "approve",
    })
    assert resumed.status_code == 200, resumed.text
    after = _list(client, headers)["conversations"]
    assert [item["conversation_id"] for item in after] == [first_id, second_id]
    assert after[0]["title"] == "Show stock"
    assert after[0]["pending_review"] is False
    assert after[1]["pending_review"] is True
    history = client.get("/api/owner/chat/history", headers=headers,
                         params={"conversation_id": first_id})
    assert history.status_code == 200
    assert history.json()["messages"][0]["request"] == "Show stock"
    follow_up = client.post("/api/owner/chat", headers=headers, json={
        "message": "Show products", "conversation_id": first_id,
    })
    assert follow_up.status_code == 200, follow_up.text
    assert _list(client, headers)["conversations"][0]["title"] == "Show stock"
    assert len(client.get("/api/owner/chat/history", headers=headers,
                          params={"conversation_id": first_id}).json()["messages"]) == 2


def test_conversation_list_is_owner_scoped_and_requires_authentication(demo):
    client, _db, _sample, headers = demo
    pending = _send(client, headers, "Show stock")
    signup = client.post("/api/account/signup", json={
        "name": "Other Owner", "business_name": "Other Shop",
        "email": "uc2-sidebar-other@example.com",
        "password": "other-owner-password-for-tests-123",
    })
    assert signup.status_code == 201, signup.text
    other = {"Authorization": "Bearer " + signup.json()["access_token"]}
    assert client.get("/api/owner/chat/conversations").status_code == 401
    assert _list(client, other)["conversations"] == []
    assert _list(client, headers)["conversations"][0]["conversation_id"] == pending["conversation_id"]


def test_legacy_chats_and_paused_reviews_are_backfilled_and_paginated(demo):
    client, db, sample, headers = demo
    owner_id = sample["owner_id"]
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    db.owner_chat_sessions.insert_many([
        {"_id": f"legacy-{i:02}", "owner_id": owner_id, "pending_request": None,
         "created_at": base, "updated_at": base} for i in range(3)
    ])
    db.agent_runs.insert_many([
        {"owner_id": owner_id, "conversation_id": "legacy-00",
         "request": "  First\nmessage   about stock  ", "result": {"reply": "PRIVATE REPLY"},
         "created_at": base + timedelta(minutes=1)},
        {"owner_id": owner_id, "conversation_id": "legacy-00",
         "request": "Second request", "created_at": base + timedelta(minutes=10)},
        {"owner_id": owner_id, "conversation_id": "legacy-01",
         "request": "An older orders question", "created_at": base + timedelta(minutes=2)},
    ])
    db.owner_graph_runs.insert_one({
        "_id": "legacy-pending", "owner_id": owner_id, "conversation_id": "legacy-02",
        "status": "pending", "updated_at": base + timedelta(minutes=20),
        "pending_review": {"request": "Pending stock question", "draft": "PRIVATE DRAFT",
                           "agent_code": "inventory_logistics"},
    })
    result = _list(client, headers, limit=2)
    assert result["has_more"] is True
    assert [(row["conversation_id"], row["title"]) for row in result["conversations"]] == [
        ("legacy-02", "Pending stock question"), ("legacy-00", "First message about stock"),
    ]
    assert result["conversations"][0]["pending_review"] is True
    assert "PRIVATE" not in str(result)
    older = _list(client, headers, limit=2, offset=2)
    assert older["has_more"] is False
    assert [row["conversation_id"] for row in older["conversations"]] == ["legacy-01"]
    # A second list call uses the stored titles instead of creating duplicates.
    assert len(_list(client, headers)["conversations"]) == 3


def test_owner_can_rename_chat_without_changing_history_or_activity_time(demo):
    client, db, sample, headers = demo
    first = _send(client, headers, "Show stock")
    conversation_id = first["conversation_id"]
    before = db.owner_chat_sessions.find_one({"_id": conversation_id})["updated_at"]

    response = client.patch(
        f"/api/owner/chat/conversations/{conversation_id}", headers=headers,
        json={"title": "  Weekly   stock report  "},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"conversation_id": conversation_id,
                               "title": "Weekly stock report"}
    assert db.owner_chat_sessions.find_one({"_id": conversation_id})["updated_at"] == before
    assert _list(client, headers)["conversations"][0]["title"] == "Weekly stock report"

    resumed = client.post("/api/owner/chat/resume", headers=headers, json={
        "conversation_id": conversation_id,
        "agent_code": "inventory_logistics", "decision": "approve",
    })
    assert resumed.status_code == 200, resumed.text
    follow_up = client.post("/api/owner/chat", headers=headers, json={
        "message": "Show recent orders", "conversation_id": conversation_id,
    })
    assert follow_up.status_code == 200, follow_up.text
    assert _list(client, headers)["conversations"][0]["title"] == "Weekly stock report"
    history = client.get("/api/owner/chat/history", headers=headers,
                         params={"conversation_id": conversation_id})
    assert history.status_code == 200
    assert history.json()["messages"][0]["request"] == "Show stock"
    assert db.owner_chat_sessions.find_one({"_id": conversation_id})["owner_id"] == sample["owner_id"]


def test_rename_requires_valid_title_and_cannot_change_another_owners_chat(demo):
    client, _db, _sample, headers = demo
    pending = _send(client, headers, "Show stock")
    conversation_id = pending["conversation_id"]
    url = f"/api/owner/chat/conversations/{conversation_id}"
    signup = client.post("/api/account/signup", json={
        "name": "Other Owner", "business_name": "Other Shop",
        "email": "uc2-rename-other@example.com",
        "password": "other-owner-password-for-tests-123",
    })
    assert signup.status_code == 201, signup.text
    other = {"Authorization": "Bearer " + signup.json()["access_token"]}
    assert client.patch(url, json={"title": "Hijacked"}).status_code == 401
    assert client.patch(url, headers=other, json={"title": "Hijacked"}).status_code == 404
    assert client.patch("/api/owner/chat/conversations/not-a-chat", headers=headers,
                        json={"title": "Ghost"}).status_code == 404
    for invalid in ("    ", "x" * 73, "New\nLine", "Bad\x00Name"):
        assert client.patch(url, headers=headers, json={"title": invalid}).status_code == 422
    assert _list(client, headers)["conversations"][0]["title"] == "Show stock"
