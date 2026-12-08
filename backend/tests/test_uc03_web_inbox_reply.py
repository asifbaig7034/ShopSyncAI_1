"""Owner inbox keeps fresh web queries visible and replies to legacy web threads."""


def test_signed_in_query_preview_and_owner_reply_are_visible_on_both_sides(demo):
    client, db, _sample, _demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Shop Owner", "business_name": "Shop",
        "email": "guest-inbox-owner@example.com", "password": "strong-owner-password-123",
    })
    assert signup.status_code == 201, signup.text
    owner = {"Authorization": "Bearer " + signup.json()["access_token"]}
    visitor = client.post("/api/storefront/sessions")
    assert visitor.status_code == 201, visitor.text
    guest = {"Authorization": "Bearer " + visitor.json()["access_token"]}
    customer_signup = client.post("/api/storefront/accounts/signup", json={
        "name": "Question Buyer", "email": "question-buyer@example.com",
        "password": "customer-password-123",
    })
    assert customer_signup.status_code == 201, customer_signup.text
    customer = {"Authorization": "Bearer " + customer_signup.json()["access_token"]}
    assert client.post("/api/storefront/messages", headers=guest, json={
        "text": "Anonymous query", "external_id": "guest-must-sign-in-01",
    }).status_code == 401

    posted = client.post("/api/storefront/messages", headers=customer, json={
        "text": "Does the brown bag come in a smaller size?",
        "external_id": "guest-question-0001",
    })
    assert posted.status_code == 200, posted.text
    conversation_id = posted.json()["conversation"]["id"]

    listed = client.get("/api/conversations", headers=owner)
    assert listed.status_code == 200, listed.text
    preview = listed.json()["items"][0]
    assert preview["id"] == conversation_id
    assert preview["pending_customer_queries"] == 1
    assert preview["last_customer_query"]["text"] == "Does the brown bag come in a smaller size?"
    assert "access_token" not in listed.text

    replied = client.post(f"/api/conversations/{conversation_id}/messages",
                          headers=owner, json={
                              "text": "Yes, I can check the smaller size for you.",
                              "external_id": "owner-web-reply-0001",
                          })
    assert replied.status_code == 200, replied.text
    assert [message["role"] for message in replied.json()["conversation"]["messages"]] == ["customer", "owner"]
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["pending_customer_queries"] == 0
    guest_thread = client.get("/api/storefront/conversation", headers=customer).json()["conversation"]
    assert guest_thread["messages"][-1]["text"] == "Yes, I can check the smaller size for you."

    followup = client.post("/api/storefront/messages", headers=customer, json={
        "text": "What about a matching wallet?", "external_id": "guest-question-0002",
    })
    assert followup.status_code == 200, followup.text
    latest = client.get("/api/conversations", headers=owner).json()["items"][0]
    assert latest["pending_customer_queries"] == 1
    assert latest["last_customer_query"]["text"] == "What about a matching wallet?"

    # An old web thread may still carry mode='bot'. The owner must explicitly
    # take over before writing; the customer sees that review status privately.
    db.conversations.update_one({"_id": conversation_id}, {"$set": {"mode": "bot"}})
    assert client.post(f"/api/conversations/{conversation_id}/messages", headers=owner,
                       json={"text": "Not until takeover", "external_id": "owner-too-early"}).status_code == 409
    takeover = client.post(f"/api/conversations/{conversation_id}/handover", headers=owner,
                           json={"mode": "human"})
    assert takeover.status_code == 200 and takeover.json()["conversation"]["messages"][-1]["role"] == "system"
    again = client.post(f"/api/conversations/{conversation_id}/messages",
                        headers=owner, json={
                            "text": "You may also request another colour.",
                            "external_id": "owner-web-reply-0002",
                        })
    assert again.status_code == 200, again.text
    assert again.json()["conversation"]["mode"] == "human"
    assert len(client.get("/api/storefront/conversation", headers=customer).json()["conversation"]["messages"]) == 5
    assert client.get("/api/conversations", headers=owner).json()["items"][0]["pending_customer_queries"] == 0
