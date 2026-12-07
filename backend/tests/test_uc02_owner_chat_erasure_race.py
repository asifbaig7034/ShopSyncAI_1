"""Erasure between customer read/reply and owner-chat persistence is private."""

from bson import ObjectId
import pytest

from backend.app.api.routes import owner_chat as owner_chat_routes
from backend.app.application.services.customer_privacy import erase_customer_data


@pytest.mark.parametrize("command", ["show", "reply"])
def test_erasure_before_direct_chat_write_redacts_history_receipt_and_sidebar(
    demo, monkeypatch, command,
):
    client, db, _, _ = demo
    signup = client.post("/api/account/signup", json={
        "name": "Private shop", "business_name": "Private shop",
        "email": "privacy-chat-race@example.com", "password": "test-password-long-123456",
    })
    assert signup.status_code == 201, signup.text
    headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    owner_id = signup.json()["owner"]["id"]
    owner = db.owners.find_one({"_id": ObjectId(owner_id)})
    customer = client.post("/api/storefront/accounts/signup", json={
        "name": "Private customer", "email": "private-race-customer@example.com",
        "password": "test-password-long-123456",
    })
    assert customer.status_code == 201, customer.text
    customer_headers = {"Authorization": "Bearer " + customer.json()["access_token"]}
    private_text = "My private parcel with a blue tag was damaged"
    submitted = client.post("/api/storefront/assistant/messages", headers=customer_headers,
        json={"kind": "complaint", "text": private_text,
              "external_id": "erase-between-read-and-write-001"})
    assert submitted.status_code == 200, submitted.text
    cid = submitted.json()["conversation"]["id"]
    owner_reply = "I checked the blue tag parcel for you"
    message = "Show complaints" if command == "show" else (
        f"Reply to customer {cid}: {owner_reply}")

    original = owner_chat_routes.try_owner_customer_action
    erased = False

    def erase_after_customer_action(*args, **kwargs):
        nonlocal erased
        result = original(*args, **kwargs)
        if not erased:
            erased = True
            erase_customer_data(db, owner, cid)
        return result

    monkeypatch.setattr(owner_chat_routes, "try_owner_customer_action",
                        erase_after_customer_action)
    request = {"message": message,
               "client_request_id": "owner-chat-race-request-001"}
    sent = client.post("/api/owner/chat", headers=headers, json=request)
    assert sent.status_code == 200, sent.text
    assert sent.json()["reply"] == "Customer conversation erased from this chat."
    assert sent.json()["customer_cases"] == []
    assert sent.json()["customer_reply_target"] is None

    retry = client.post("/api/owner/chat", headers=headers, json=request)
    assert retry.status_code == 200 and retry.json() == sent.json()
    runs = list(db.agent_runs.find({"owner_id": owner_id}))
    receipts = list(db.owner_chat_requests.find({"owner_id": owner_id}))
    sessions = list(db.owner_chat_sessions.find({"owner_id": owner_id}))
    assert len(runs) == len(receipts) == 1
    assert runs[0]["request"] == "Customer data erased"
    for stored in [runs, receipts, sessions]:
        assert private_text not in str(stored)
        assert owner_reply not in str(stored)
        assert cid not in str(stored)

