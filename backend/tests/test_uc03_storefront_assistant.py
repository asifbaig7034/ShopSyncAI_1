"""Private signed-in customer questions: factual auto-replies and selective handoff."""


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Shop Owner", "business_name": "Private Shop",
        "email": "assistant-store-owner@example.com", "password": "strong-owner-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _account(client, name, email):
    response = client.post("/api/storefront/accounts/signup", json={
        "name": name, "email": email, "password": "customer-passphrase-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_account_only_question_is_answered_from_catalogue_and_private(demo):
    client, db, _sample, _demo_headers = demo
    owner = _owner(client)
    assert client.post("/api/products", headers=owner, json={
        "sku": "BAG-A", "name": "Canvas Bag", "price_cents": 80000,
        "stock_qty": 2,
    }).status_code == 201
    assert client.post("/api/products", headers=owner, json={
        "sku": "BAG-Z", "name": "Premium Bag", "price_cents": 220000,
        "stock_qty": 1,
    }).status_code == 201
    alice = _account(client, "Alice", "alice-assistant@example.com")
    bob = _account(client, "Bob", "bob-assistant@example.com")
    guest = client.post("/api/storefront/sessions")
    assert guest.status_code == 201
    body = {"kind": "query", "text": "Show me available bags under PKR 1000",
            "external_id": "alice-budget-question-01"}
    url = "/api/storefront/assistant/messages"
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers={"Authorization": "Bearer " + guest.json()["access_token"]},
                       json=body).status_code == 401
    sent = client.post(url, headers=alice, json=body)
    assert sent.status_code == 200, sent.text
    answer = sent.json()
    assert answer["needs_owner_review"] is False
    assert answer["conversation"]["mode"] == "bot"
    assert [item["role"] for item in answer["conversation"]["messages"]] == [
        "customer", "assistant",
    ]
    assert "Canvas Bag" in answer["conversation"]["messages"][-1]["text"]
    assert "Premium Bag" not in answer["conversation"]["messages"][-1]["text"]
    owner_list = client.get("/api/conversations", headers=owner)
    assert owner_list.status_code == 200
    assert owner_list.json()["items"][0]["last_customer_query"]["text"] == body["text"]
    assert owner_list.json()["items"][0]["pending_customer_queries"] == 0
    activity = db.customer_assistant_events.find_one({"owner_id": owner_list.json()["items"][0]["business_id"]})
    assert activity["conversation_id"] == answer["conversation"]["id"]
    assert activity["outcome"] == "answered"
    assert body["text"] not in str(activity)
    owner_activity = client.get("/api/owner/events", headers=owner)
    assert owner_activity.status_code == 200, owner_activity.text
    assert any(row["event_type"] == "customer.message.answered"
               for row in owner_activity.json()["events"])
    assert body["text"] not in owner_activity.text
    assert client.get("/api/owner/events", headers=alice).status_code == 401
    assert client.get("/api/owner/events", headers={
        "Authorization": "Bearer " + guest.json()["access_token"],
    }).status_code == 401
    assert client.post(url, headers=alice, json=body).json() == answer
    assert db.customer_assistant_events.count_documents({}) == 1
    assert client.post(url, headers=alice, json={**body, "kind": "complaint"}).status_code == 409
    assert client.post(url, headers=alice, json={**body, "text": "Different question"}).status_code == 409
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"] == answer["conversation"]


def test_complaint_requires_owner_and_owner_reply_reaches_only_that_account(demo):
    client, db, _sample, _demo_headers = demo
    owner = _owner(client)
    alice = _account(client, "Alice", "alice-complaints@example.com")
    bob = _account(client, "Bob", "bob-complaints@example.com")
    body = {"kind": "complaint", "text": "The bag I received is damaged",
            "external_id": "alice-damaged-bag-01"}
    sent = client.post("/api/storefront/assistant/messages", headers=alice, json=body)
    assert sent.status_code == 200, sent.text
    result = sent.json()
    assert result["needs_owner_review"] is True
    assert result["conversation"]["mode"] == "human"
    assert [item["role"] for item in result["conversation"]["messages"]] == ["customer", "system"]
    assert "damaged" not in result["conversation"]["messages"][-1]["text"]
    cid = result["conversation"]["id"]
    inbox = client.get("/api/conversations", headers=owner).json()["items"][0]
    assert inbox["last_customer_query"]["text"] == body["text"]
    assert inbox["pending_customer_queries"] == 1
    assert db.customer_complaints.count_documents({"conversation_id": cid}) == 1
    activity = db.customer_assistant_events.find_one({"conversation_id": cid})
    assert activity["outcome"] == "owner_review" and body["text"] not in str(activity)
    owner_activity = client.get("/api/owner/events", headers=owner)
    assert owner_activity.status_code == 200, owner_activity.text
    assert any(row["event_type"] == "customer.message.owner_review"
               for row in owner_activity.json()["events"])
    assert body["text"] not in owner_activity.text
    assert client.post("/api/storefront/assistant/messages", headers=alice, json=body).json() == result
    assert db.customer_complaints.count_documents({"conversation_id": cid}) == 1
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    answered = client.post(f"/api/conversations/{cid}/messages", headers=owner, json={
        "text": "I'm checking your complaint now.", "external_id": "owner-reply-damaged-01",
    })
    assert answered.status_code == 200, answered.text
    alice_thread = client.get("/api/storefront/conversation", headers=alice).json()["conversation"]
    assert alice_thread["messages"][-1]["text"] == "I'm checking your complaint now."
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["pending_customer_queries"] == 0

    # A *new* ordinary question after an owner reply can again use the agent.
    # The old complaint's exact-ID retry cannot reopen the handoff.
    next_question = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "query", "text": "What products are available?",
        "external_id": "alice-next-product-question-01",
    })
    assert next_question.status_code == 200, next_question.text
    assert next_question.json()["needs_owner_review"] is False
    assert next_question.json()["conversation"]["messages"][-1]["role"] == "assistant"
    assert client.post("/api/storefront/assistant/messages", headers=alice,
                       json=body).status_code == 200
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["mode"] == "bot"
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["pending_customer_queries"] == 0
    assert db.customer_assistant_events.count_documents({"conversation_id": cid}) == 2
