"""A real owner can review web conversations without forcing every AI reply through HITL."""


def _owner(client):
    created = client.post("/api/account/signup", json={
        "name": "Shop Owner", "business_name": "Private Shop",
        "email": "owner-review-control@example.com",
        "password": "strong-owner-password-123",
    })
    assert created.status_code == 201, created.text
    return {"Authorization": "Bearer " + created.json()["access_token"]}


def _customer(client, name, email):
    created = client.post("/api/storefront/accounts/signup", json={
        "name": name, "email": email, "password": "customer-password-123",
    })
    assert created.status_code == 201, created.text
    return {"Authorization": "Bearer " + created.json()["access_token"]}


def test_owner_takeover_reply_resume_are_visible_only_to_own_customer(demo):
    client, db, _sample, _headers = demo
    owner = _owner(client)
    product = client.post("/api/products", headers=owner, json={
        "sku": "C-OWNER-REVIEW", "name": "Canvas Bag", "price_cents": 80000,
        "stock_qty": 5,
    })
    assert product.status_code == 201, product.text
    alice = _customer(client, "Alice", "owner-review-alice@example.com")
    bob = _customer(client, "Bob", "owner-review-bob@example.com")
    answer = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "text": "Canvas Bag ki qeemat kya hai?", "external_id": "owner-review-budget-001",
        "kind": "query",
    })
    assert answer.status_code == 200, answer.text
    cid = answer.json()["conversation"]["id"]
    assert answer.json()["needs_owner_review"] is False
    assert answer.json()["conversation"]["messages"][-1]["role"] == "assistant"
    url = f"/api/conversations/{cid}"
    assert client.post(url + "/handover", headers=alice,
                       json={"mode": "human"}).status_code == 401
    assert client.post(url + "/messages", headers=owner, json={
        "text": "Check your product dimensions", "external_id": "must-takeover-first",
    }).status_code == 409
    taken = client.post(url + "/handover", headers=owner, json={"mode": "human"})
    assert taken.status_code == 200, taken.text
    assert taken.json()["conversation"]["mode"] == "human"
    assert taken.json()["conversation"]["messages"][-1]["role"] == "system"
    assert "owner is reviewing" in taken.json()["conversation"]["messages"][-1]["text"].lower()
    assert client.post(url + "/handover", headers=owner,
                       json={"mode": "human"}).json() == taken.json()
    customer_thread = client.get("/api/storefront/conversation", headers=alice).json()["conversation"]
    assert customer_thread["messages"][-1]["text"] == taken.json()["conversation"]["messages"][-1]["text"]
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    replied = client.post(url + "/messages", headers=owner, json={
        "text": "Canvas Bag is PKR 800 and in stock.", "external_id": "owner-review-reply-001",
    })
    assert replied.status_code == 200, replied.text
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["messages"][-1]["text"] == "Canvas Bag is PKR 800 and in stock."
    resumed = client.post(url + "/handover", headers=owner, json={"mode": "bot"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["conversation"]["mode"] == "bot"
    assert resumed.json()["conversation"]["messages"][-1]["role"] == "system"
    assert "owner review has ended" in client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["messages"][-1]["text"].lower()
    assert client.post(url + "/handover", headers=owner,
                       json={"mode": "bot"}).json() == resumed.json()
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    assert db.whatsapp_outbox.count_documents({}) == 0


def test_owner_cannot_resume_web_agent_while_latest_complaint_is_unanswered(demo):
    client, _db, _sample, _headers = demo
    owner = _owner(client)
    alice = _customer(client, "Alice", "owner-review-complaint@example.com")
    complaint = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "complaint", "text": "My delivery arrived damaged",
        "external_id": "owner-review-damage-001",
    })
    assert complaint.status_code == 200, complaint.text
    cid = complaint.json()["conversation"]["id"]
    url = f"/api/conversations/{cid}"
    premature = client.post(url + "/handover", headers=owner, json={"mode": "bot"})
    assert premature.status_code == 409, premature.text
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["mode"] == "human"
    replied = client.post(url + "/messages", headers=owner, json={
        "text": "I will review the damaged parcel now.",
        "external_id": "owner-review-damage-response-001",
    })
    assert replied.status_code == 200, replied.text
    resumed = client.post(url + "/handover", headers=owner, json={"mode": "bot"})
    assert resumed.status_code == 200, resumed.text
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["mode"] == "bot"
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["pending_customer_queries"] == 0


def test_owner_reply_marks_only_earlier_complaints_handled(demo):
    client, db, _sample, _headers = demo
    owner = _owner(client)
    alice = _customer(client, "Alice", "owner-review-cases@example.com")
    first = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "complaint", "text": "First parcel is damaged",
        "external_id": "owner-review-first-complaint-001",
    })
    assert first.status_code == 200, first.text
    cid = first.json()["conversation"]["id"]
    reply_url = f"/api/conversations/{cid}/messages"
    answer = {"text": "I am handling the first parcel issue.",
              "external_id": "owner-review-first-reply-001"}
    assert client.post(reply_url, headers=owner, json=answer).status_code == 200
    previous_case = db.customer_complaints.find_one({"conversation_id": cid})
    assert previous_case["status"] == "owner_replied"
    later = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "complaint", "text": "Second parcel is damaged",
        "external_id": "owner-review-second-complaint-001",
    })
    assert later.status_code == 200, later.text
    cases = list(db.customer_complaints.find({"conversation_id": cid}))
    assert len(cases) == 2
    second_case = next(case for case in cases if case["_id"] != previous_case["_id"])
    assert second_case["status"] in ("routed", "owner_review", "pending_dispatch")
    # A retry of the original response cannot mark a later complaint handled.
    repeated = client.post(reply_url, headers=owner, json=answer)
    assert repeated.status_code == 200, repeated.text
    assert db.customer_complaints.find_one({"_id": second_case["_id"]})["status"] != "owner_replied"
    second_answer = client.post(reply_url, headers=owner, json={
        "text": "I will check the second parcel too.",
        "external_id": "owner-review-second-reply-001",
    })
    assert second_answer.status_code == 200, second_answer.text
    assert db.customer_complaints.find_one({"_id": second_case["_id"]})["status"] == "owner_replied"
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["messages"][-1]["text"] == "I will check the second parcel too."


def test_held_storefront_order_cannot_be_hidden_by_resuming_agent(demo):
    client, db, _sample, _headers = demo
    owner = _owner(client)
    alice = _customer(client, "Alice", "held-order-review@example.com")
    sent = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "complaint", "text": "Order is damaged",
        "external_id": "hold-review-complaint-001",
    })
    assert sent.status_code == 200, sent.text
    cid = sent.json()["conversation"]["id"]
    assert client.post(f"/api/conversations/{cid}/messages", headers=owner, json={
        "text": "I will review the damage.", "external_id": "hold-review-reply-001",
    }).status_code == 200
    thread = db.conversations.find_one({"_id": cid})
    db.storefront_order_prompts.insert_one({
        "_id": "ORDER-REQUIRES-REVIEW", "owner_id": thread["owner_id"],
        "customer_id": thread["customer_id"], "status": "risk_hold",
    })
    handover_url = f"/api/conversations/{cid}/handover"
    assert client.post(handover_url, headers=owner, json={"mode": "bot"}).status_code == 409
    assert db.conversations.find_one({"_id": cid})["mode"] == "human"
    db.storefront_order_prompts.delete_one({"_id": "ORDER-REQUIRES-REVIEW"})
    assert client.post(handover_url, headers=owner, json={"mode": "bot"}).status_code == 200


def test_explicit_owner_takeover_stays_active_until_owner_resumes(demo):
    client, _db, _sample, _headers = demo
    owner = _owner(client)
    assert client.post("/api/products", headers=owner, json={
        "sku": "BAG-MANUAL-REVIEW", "name": "Canvas Bag", "price_cents": 80000,
        "stock_qty": 5,
    }).status_code == 201
    alice = _customer(client, "Alice", "manual-review-persistence@example.com")
    initial = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "query", "text": "Canvas Bag ki qeemat kya hai?",
        "external_id": "owner-manual-initial-query",
    })
    assert initial.status_code == 200 and initial.json()["conversation"]["mode"] == "bot"
    cid = initial.json()["conversation"]["id"]
    url = f"/api/conversations/{cid}"
    assert client.post(url + "/handover", headers=owner,
                       json={"mode": "human"}).status_code == 200
    assert client.post(url + "/messages", headers=owner, json={
        "text": "I can help personally.", "external_id": "owner-manual-first-reply",
    }).status_code == 200
    followup = client.post("/api/storefront/assistant/messages", headers=alice, json={
        "kind": "query", "text": "Do you have Canvas Bag in stock?",
        "external_id": "owner-manual-followup-query",
    })
    assert followup.status_code == 200, followup.text
    assert followup.json()["needs_owner_review"] is True
    assert followup.json()["conversation"]["mode"] == "human"
    assert followup.json()["conversation"]["messages"][-1]["role"] == "customer"
    assert client.post(url + "/handover", headers=owner,
                       json={"mode": "bot"}).status_code == 409
    assert client.post(url + "/messages", headers=owner, json={
        "text": "Yes, it is in stock.", "external_id": "owner-manual-second-reply",
    }).status_code == 200
    assert client.post(url + "/handover", headers=owner,
                       json={"mode": "bot"}).status_code == 200
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["mode"] == "bot"
