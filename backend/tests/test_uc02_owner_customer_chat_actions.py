"""Owner orchestrator reads actual customer messages and sends private replies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

from backend.app.application.services import customer_service, owner_chat_customer_actions as actions
from backend.tests.test_uc03_live_sender import _live, _setup


def _owner_and_customer(demo):
    client, db, _sample, demo_headers = demo
    signed_up = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Local Shop",
        "email": "owner-customer-chat@example.com", "password": "private-password-123456",
    })
    assert signed_up.status_code == 201, signed_up.text
    owner = db.owners.find_one({"_id": ObjectId(signed_up.json()["owner"]["id"])})
    customer = client.post("/api/storefront/accounts/signup", json={
        "name": "Test Customer", "email": "customer-chat@example.com",
        "password": "customer-password-123456",
    })
    assert customer.status_code == 201, customer.text
    headers = {"Authorization": "Bearer " + customer.json()["access_token"]}
    return client, db, owner, headers, demo_headers


def test_owner_complaints_reveal_exact_saved_message_and_private_idempotent_reply(demo):
    client, db, owner, customer, demo_headers = _owner_and_customer(demo)
    text = "My parcel has not arrived, please help"
    sent = client.post("/api/storefront/assistant/messages", headers=customer,
                       json={"kind": "complaint", "text": text, "external_id": "customer-case-001"})
    assert sent.status_code == 200, sent.text
    private_id = sent.json()["conversation"]["id"]
    assert client.post("/api/owner/chat", headers=demo_headers,
                       json={"message": "Show complaints"}).status_code == 403

    overview = actions.try_owner_customer_action(db, owner, None, "Show complaints")
    assert overview["customer_cases"][0]["text"] == text
    assert overview["customer_cases"][0]["conversation_id"] == private_id
    assert overview["customer_reply_target"] == private_id
    assert overview["routed_agents"] == ["customer_commerce"]
    # Mimic the owner route's common history persistence before a contextual
    # follow-up. The target comes only from this same owner's previous turn.
    db.agent_runs.insert_one({"owner_id": str(owner["_id"]),
                              "conversation_id": overview["conversation_id"],
                              "result": {"customer_cases": overview["customer_cases"],
                                         "customer_reply_target": private_id},
                              "created_at": datetime.now(timezone.utc)})
    reply = actions.try_owner_customer_action(
        db, owner, overview["conversation_id"],
        "Reply to customer: I will check your delivery now.",
        client_request_id="owner-reply-unique-001",
    )
    assert reply["customer_reply_status"] == "saved"
    assert reply["customer_reply_target"] == private_id
    mine = client.get("/api/storefront/conversation", headers=customer).json()["conversation"]
    assert [msg["text"] for msg in mine["messages"] if msg["role"] == "owner"] == [
        "I will check your delivery now."]
    another = client.post("/api/storefront/accounts/signup", json={
        "name": "Other Customer", "email": "other-customer-chat@example.com",
        "password": "private-customer-password-123",
    })
    assert another.status_code == 201, another.text
    other = {"Authorization": "Bearer " + another.json()["access_token"]}
    assert client.get("/api/storefront/conversation", headers=other).json() == {"conversation": None}
    assert client.get(f"/api/conversations/{private_id}", headers=other).status_code == 401
    assert db.customer_complaints.find_one({"conversation_id": private_id})["status"] == "owner_replied"
    # Repeated HTTP request after lost response cannot append or send twice.
    retry = actions.try_owner_customer_action(
        db, owner, overview["conversation_id"],
        f"Reply to customer {private_id}: I will check your delivery now.",
        client_request_id="owner-reply-unique-001",
    )
    assert retry["customer_reply_status"] == "saved"
    assert sum(msg["role"] == "owner" for msg in
               client.get("/api/storefront/conversation", headers=customer).json()["conversation"]["messages"]) == 1
    with pytest.raises(actions.OwnerCustomerActionError) as changed:
        actions.try_owner_customer_action(db, owner, overview["conversation_id"],
             f"Reply to customer {private_id}: A different reply.",
             client_request_id="owner-reply-unique-001")
    assert changed.value.status == 409
    with pytest.raises(actions.OwnerCustomerActionError) as unknown:
        actions.try_owner_customer_action(db, owner, overview["conversation_id"],
             f"Reply to customer {'f' * 32}: Private text.",
             client_request_id="owner-reply-unique-002")
    assert unknown.value.status == 404
    # A later unrelated owner-chat turn must replace the single-case context.
    db.agent_runs.insert_one({"owner_id": str(owner["_id"]),
                              "conversation_id": overview["conversation_id"],
                              "result": {"customer_cases": []},
                              "created_at": datetime.now(timezone.utc) + timedelta(seconds=1)})
    no_old_context = actions.try_owner_customer_action(
        db, owner, overview["conversation_id"],
        "Reply to customer: An old complaint should not be selected.",
        client_request_id="owner-reply-unique-003",
    )
    assert no_old_context["needs_clarification"] is True


def test_query_listing_takeover_and_context_ambiguity(demo):
    client, db, owner, customer, _ = _owner_and_customer(demo)
    first = client.post("/api/storefront/assistant/messages", headers=customer, json={
        "kind": "query", "text": "hello", "external_id": "customer-greeting-001",
    })
    assert first.status_code == 200, first.text
    thread = first.json()["conversation"]
    assert thread["mode"] == "bot"
    cases = actions.try_owner_customer_action(db, owner, None, "Show customer queries")
    assert cases["customer_cases"][0]["text"] == "hello"
    assert cases["customer_cases"][0]["status"] == "answered"
    assert cases["customer_reply_target"] == thread["id"]
    ambiguous = actions.try_owner_customer_action(db, owner, None,
                                                   "Reply to customer: Need more details")
    assert ambiguous["needs_clarification"]
    assert sum(row["role"] == "owner" for row in
               customer_service.get_conversation(db, owner, thread["id"])["messages"]) == 0
    direct = actions.try_owner_customer_action(
        db, owner, cases["conversation_id"],
        f"Reply to customer {thread['id']}: I can help you find a product.",
        client_request_id="owner-query-reply-001",
    )
    assert direct["customer_reply_status"] == "saved"
    visible = client.get("/api/storefront/conversation", headers=customer).json()["conversation"]
    assert visible["mode"] == "human"
    assert visible["messages"][-1]["text"] == "I can help you find a product."


def test_signed_whatsapp_owner_reply_is_queued_and_expired_window_cannot_send(demo, monkeypatch):
    client, db, _sample, _ = demo
    owner, _connection = _setup(client, db, monkeypatch)
    incoming = _live(db, owner, text="My parcel never arrived", message_id="wamid.owner-chat-1")
    cid = incoming["id"]
    result = actions.try_owner_customer_action(
        db, owner, None,
        f"Reply to customer {cid}: I am looking into your parcel.",
        client_request_id="whatsapp-owner-reply-001",
    )
    assert result["customer_reply_status"] == "queued"
    assert "delivery status: queued" in result["reply"]
    outbound = [row for row in customer_service.get_conversation(db, owner, cid)["messages"]
                if row["role"] == "owner"]
    assert len(outbound) == 1 and outbound[0]["delivery_status"] == "queued"
    assert db.whatsapp_outbox.find_one({"owner_id": str(owner["_id"]),
                                        "message_id": outbound[0]["id"]}) is not None
    db.conversations.update_one({"_id": cid},
        {"$set": {"last_inbound_at": datetime.now(timezone.utc) - timedelta(hours=25)}})
    with pytest.raises(actions.OwnerCustomerActionError) as expired:
        actions.try_owner_customer_action(db, owner, None,
            f"Reply to customer {cid}: Follow up after 25 hours.",
            client_request_id="whatsapp-owner-reply-002")
    assert expired.value.status == 409 and "window" in expired.value.message.lower()
    assert len([row for row in customer_service.get_conversation(db, owner, cid)["messages"]
                if row["role"] == "owner"]) == 1


def test_closed_whatsapp_window_does_not_take_over_working_agent(demo, monkeypatch):
    client, db, _sample, _ = demo
    owner, _connection = _setup(client, db, monkeypatch)
    fresh = _live(db, owner, text="Hi", message_id="wamid.owner-chat-expiring")
    cid = fresh["id"]
    assert fresh["mode"] == "bot"
    db.conversations.update_one({"_id": cid, "owner_id": str(owner["_id"])},
        {"$set": {"last_inbound_at": datetime.now(timezone.utc) - timedelta(hours=25)}})
    with pytest.raises(actions.OwnerCustomerActionError) as blocked:
        actions.try_owner_customer_action(db, owner, None,
            f"Reply to customer {cid}: This cannot go to WhatsApp now.",
            client_request_id="expired-whatsapp-request-001")
    assert blocked.value.status == 409
    assert customer_service.get_conversation(db, owner, cid)["mode"] == "bot"
    assert db.owner_chat_customer_reply_keys.count_documents({"owner_id": str(owner["_id"])}) == 0


def test_owner_chat_endpoint_keeps_customer_case_and_reply_in_same_chat(demo):
    client, db, owner, customer, _ = _owner_and_customer(demo)
    login = client.post("/api/account/login", json={
        "email": "owner-customer-chat@example.com", "password": "private-password-123456",
    })
    assert login.status_code == 200, login.text
    owner_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
    complaint = client.post("/api/storefront/assistant/messages", headers=customer, json={
        "kind": "complaint", "text": "Wrong item arrived in my parcel",
        "external_id": "owner-chat-endpoint-case-1",
    })
    assert complaint.status_code == 200, complaint.text
    cid = complaint.json()["conversation"]["id"]
    shown = client.post("/api/owner/chat", headers=owner_headers, json={
        "message": "Mujhe complaints dikhao", "client_request_id": "show-customer-case-001",
    })
    assert shown.status_code == 200, shown.text
    result = shown.json()
    assert result["customer_cases"][0]["conversation_id"] == cid
    assert result["customer_cases"][0]["text"] == "Wrong item arrived in my parcel"
    history = client.get("/api/owner/chat/history", headers=owner_headers,
                         params={"conversation_id": result["conversation_id"]})
    assert history.status_code == 200, history.text
    assert history.json()["messages"][0]["customer_cases"] == result["customer_cases"]

    command = {"message": "Reply to customer: I am checking your parcel now.",
               "conversation_id": result["conversation_id"],
               "client_request_id": "reply-customer-case-001"}
    delivered = client.post("/api/owner/chat", headers=owner_headers, json=command)
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["customer_reply_status"] == "saved"
    assert delivered.json()["customer_reply_target"] == cid
    again = client.post("/api/owner/chat", headers=owner_headers, json=command)
    assert again.status_code == 200 and again.json() == delivered.json()
    private = client.get("/api/storefront/conversation", headers=customer).json()["conversation"]
    assert [row["text"] for row in private["messages"] if row["role"] == "owner"] == [
        "I am checking your parcel now."]
    assert len(client.get("/api/owner/chat/history", headers=owner_headers,
        params={"conversation_id": result["conversation_id"]}).json()["messages"]) == 2

    # Disabling the specialist must not prevent this owner from sending an
    # explicit manual answer to the exact saved customer conversation.
    disabled = client.patch("/api/account/settings", headers=owner_headers,
        json={"agent_settings": {"customer_commerce": False,
                                "inventory_logistics": False}})
    assert disabled.status_code == 200, disabled.text
    manual = client.post("/api/owner/chat", headers=owner_headers, json={
        "message": f"Reply to customer {cid}: A second private update.",
        "conversation_id": result["conversation_id"],
        "client_request_id": "reply-customer-case-002",
    })
    assert manual.status_code == 200, manual.text
    assert manual.json()["customer_reply_status"] == "saved"


def test_customer_erasure_scrubs_owner_chat_private_copies_but_preserves_other_customer(demo):
    client, db, owner, customer_a, _ = _owner_and_customer(demo)
    login = client.post("/api/account/login", json={
        "email": "owner-customer-chat@example.com", "password": "private-password-123456",
    })
    assert login.status_code == 200, login.text
    owner_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
    customer_b_result = client.post("/api/storefront/accounts/signup", json={
        "name": "Other Customer", "email": "preserve-customer-chat@example.com",
        "password": "different-customer-password-123",
    })
    assert customer_b_result.status_code == 201, customer_b_result.text
    customer_b = {"Authorization": "Bearer " + customer_b_result.json()["access_token"]}
    first = client.post("/api/storefront/assistant/messages", headers=customer_a,
        json={"kind": "complaint", "text": "Private damaged parcel A",
              "external_id": "customer-erasure-case-aaa"})
    second = client.post("/api/storefront/assistant/messages", headers=customer_b,
        json={"kind": "complaint", "text": "Parcel B arrived late",
              "external_id": "customer-erasure-case-bbb"})
    assert first.status_code == second.status_code == 200
    cid_a, cid_b = (result.json()["conversation"]["id"] for result in (first, second))
    listed = client.post("/api/owner/chat", headers=owner_headers, json={
        "message": "Show complaints", "client_request_id": "show-erasure-cases-001",
    })
    assert listed.status_code == 200 and len(listed.json()["customer_cases"]) == 2
    direct_payload = {
        "message": f"Reply to customer {cid_a}: Checking private parcel A now.",
        "client_request_id": "reply-erasure-case-001",
    }
    direct = client.post("/api/owner/chat", headers=owner_headers, json=direct_payload)
    assert direct.status_code == 200, direct.text
    assert db.owner_chat_customer_reply_keys.count_documents({"owner_id": str(owner["_id"]),
                                                               "target": cid_a}) == 1
    removed = client.post(f"/api/conversations/{cid_a}/erase", headers=owner_headers,
                          json={"confirmation": "ERASE"})
    assert removed.status_code == 200, removed.text
    assert db.owner_chat_customer_reply_keys.count_documents({"owner_id": str(owner["_id"]),
                                                               "target": cid_a}) == 0
    assert db.conversations.find_one({"_id": cid_b, "owner_id": str(owner["_id"])})
    runs = list(db.agent_runs.find({"owner_id": str(owner["_id"])}))
    receipts = list(db.owner_chat_requests.find({"owner_id": str(owner["_id"])}))
    titles = list(db.owner_chat_sessions.find({"owner_id": str(owner["_id"])}))
    for collection in (runs, receipts, titles):
        assert "Private damaged parcel A" not in str(collection)
        assert "Checking private parcel A now" not in str(collection)
        assert cid_a not in str(collection)
    assert "Parcel B arrived late" in str(runs)
    assert cid_b in str(runs)
    assert len(client.get("/api/storefront/conversation", headers=customer_b)
               .json()["conversation"]["messages"]) >= 1
    replay = client.post("/api/owner/chat", headers=owner_headers, json=direct_payload)
    assert replay.status_code == 200 and cid_a not in replay.text
    assert "Checking private parcel A now" not in replay.text


def test_roman_urdu_complaint_command_and_erasure_before_chat_persist(demo):
    client, db, owner, customer, _ = _owner_and_customer(demo)
    sent = client.post("/api/storefront/assistant/messages", headers=customer, json={
        "kind": "complaint", "text": "Private package missing",
        "external_id": "inflight-erasure-complaint-001",
    })
    assert sent.status_code == 200, sent.text
    cid = sent.json()["conversation"]["id"]
    read = actions.try_owner_customer_action(db, owner, None, "kia complaims ayi hn dikhyo")
    assert read["customer_cases"][0]["text"] == "Private package missing"
    assert actions.sanitize_owner_chat_customer_result(db, str(owner["_id"]), read) is read

    # Another request can mark this thread as erasing after the chat read but
    # before the owner chat saves it. The API sanitizes under the same lock.
    db.customer_erasure_tombstones.update_one(
        {"_id": cid, "owner_id": str(owner["_id"])},
        {"$set": {"status": "erasing"}}, upsert=True,
    )
    scrubbed = actions.sanitize_owner_chat_customer_result(db, str(owner["_id"]), read)
    assert scrubbed is not read
    assert scrubbed["customer_cases"] == []
    assert scrubbed["customer_reply_target"] is None
    assert cid not in scrubbed["reply"] and "Private package missing" not in scrubbed["reply"]
    hidden = actions.try_owner_customer_action(db, owner, None, "Show complaints")
    assert hidden["customer_cases"] == []
    hidden_queries = actions.try_owner_customer_action(db, owner, None, "Show customer queries")
    assert hidden_queries["customer_cases"] == []


def test_reopened_customer_thread_never_revives_old_reply_receipt(demo):
    client, db, owner, customer, _ = _owner_and_customer(demo)
    first = client.post("/api/storefront/assistant/messages", headers=customer, json={
        "kind": "complaint", "text": "Old private message",
        "external_id": "reopen-customer-message-old",
    })
    assert first.status_code == 200, first.text
    cid = first.json()["conversation"]["id"]
    old = actions.try_owner_customer_action(
        db, owner, None, f"Reply to customer {cid}: Old owner response",
        client_request_id="reopen-owner-reply-old-001",
    )
    assert old["_customer_reply_message_id"].startswith("owner-")
    from backend.app.application.services.customer_privacy import erase_customer_data
    erase_customer_data(db, owner, cid)
    next_message = client.post("/api/storefront/assistant/messages", headers=customer, json={
        "kind": "query", "text": "New private message",
        "external_id": "reopen-customer-message-new",
    })
    assert next_message.status_code == 200, next_message.text
    assert next_message.json()["conversation"]["id"] == cid
    old_replayed = actions.sanitize_owner_chat_customer_result(db, str(owner["_id"]), old)
    assert old_replayed is not old and old_replayed["customer_reply_target"] is None
    assert "_customer_reply_message_id" not in old_replayed
    new = actions.try_owner_customer_action(
        db, owner, None, f"Reply to customer {cid}: New owner response",
        client_request_id="reopen-owner-reply-new-001",
    )
    assert actions.sanitize_owner_chat_customer_result(db, str(owner["_id"]), new) is new


def test_roman_urdu_pending_queries_show_only_unanswered_messages(demo):
    client,db,owner,customer,_ = _owner_and_customer(demo)
    oid=str(owner['_id'])
    for cid,answered in [('a'*32,False),('b'*32,True)]:
        messages=[{'id':'question-'+cid,'role':'customer','text':'When will my parcel arrive?'}]
        if answered:messages.append({'id':'reply-'+cid,'role':'owner','text':'Tomorrow.'})
        db.conversations.insert_one({'_id':cid,'owner_id':oid,'channel':'storefront',
            'customer_name':'Buyer','messages':messages,'updated_at':datetime.now(timezone.utc)})
    for text in ('kon sii query abhi pending hy ?', 'Which customer questions are pending?', 'pending queries'):
        result=actions.try_owner_customer_action(db,owner,None,text)
        assert result is not None
        assert 'Pending customer queries' in result['reply']
        assert [r['conversation_id'] for r in result['customer_cases']]==['a'*32]
        assert result['customer_cases'][0]['status']=='needs_reply'
    db.conversations.update_one({'_id':'a'*32},{'$push':{'messages':{'id':'done','role':'owner','text':'Answered'}}})
    result=actions.try_owner_customer_action(db,owner,None,'kon sii query abhi pending hy ?')
    assert result['customer_cases']==[] and 'No pending' in result['reply']
