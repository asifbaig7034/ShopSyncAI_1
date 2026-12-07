"""Conversations link to minimal, scoped customer profiles without duplicating phone data."""

from __future__ import annotations

from bson import ObjectId

from backend.app.application.services import customer_service


def _real_owner(client, db):
    response = client.post("/api/account/signup", json={
        "name": "Test Owner", "business_name": "Test Brand",
        "email": "profiles-owner@example.com", "password": "a-private-password-123",
    })
    assert response.status_code == 201, response.text
    owner_id = response.json()["owner"]["id"]
    return ({"Authorization": "Bearer " + response.json()["access_token"]},
            db.owners.find_one({"_id": ObjectId(owner_id)}))


def _send(client, headers, customer_id, external_id, text):
    response = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": customer_id, "external_id": external_id, "text": text,
    })
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def test_customer_profile_link_is_stable_across_messages_and_backfills_existing_chat(demo):
    client, db, _sample, _demo_headers = demo
    headers, owner = _real_owner(client, db)
    customer = "923001234567"  # Fictional test identity, never copied into the profile.
    first = _send(client, headers, customer, "first", "Hello")
    stored = db.conversations.find_one({"_id": first["id"], "owner_id": str(owner["_id"])})
    profile_id = stored["customer_profile_id"]
    assert first["customer_profile_id"] == profile_id
    profile = db.customer_profiles.find_one({"_id": profile_id})
    assert profile["owner_id"] == str(owner["_id"])
    assert profile["channel"] == "demo"
    assert profile["conversation_id"] == first["id"]
    assert customer not in str(profile)

    repeated = _send(client, headers, customer, "first", "Hello")
    second = _send(client, headers, customer, "second", "What products are available?")
    assert repeated["id"] == second["id"] == first["id"]
    assert second["customer_profile_id"] == profile_id
    assert db.conversations.find_one({"_id": first["id"]})["customer_profile_id"] == profile_id
    assert db.customer_profiles.count_documents({"owner_id": str(owner["_id"])}) == 1

    # A pre-existing conversation from before profiles is linked on its next
    # inbound message, retaining its messages and its original identity.
    db.conversations.update_one({"_id": first["id"]}, {"$unset": {"customer_profile_id": ""}})
    db.customer_profiles.delete_one({"_id": profile_id})
    recovered = _send(client, headers, customer, "third", "Show products")
    assert recovered["id"] == first["id"]
    assert recovered["customer_profile_id"] == profile_id
    assert len(recovered["messages"]) > len(first["messages"])
    assert db.conversations.find_one({"_id": first["id"]})["customer_profile_id"] == profile_id
    assert db.customer_profiles.count_documents({"_id": profile_id}) == 1


def test_profiles_are_isolated_by_customer_owner_channel_and_business_number(demo):
    client, db, sample, _demo_headers = demo
    headers, owner = _real_owner(client, db)
    phone = "923001234567"
    own_demo = _send(client, headers, phone, "first-owner", "Hello")
    own_profile = db.conversations.find_one({"_id": own_demo["id"]})["customer_profile_id"]
    other_customer = _send(client, headers, "923001234568", "second-customer", "Hello")
    assert db.conversations.find_one({"_id": other_customer["id"]})["customer_profile_id"] != own_profile

    # Test the same identity through a second owner and two independent
    # WhatsApp business numbers; no conversation/profile can be reused.
    demo_owner = db.owners.find_one({"_id": ObjectId(sample["owner_id"])})
    other_owner_cid = customer_service._ensure_conversation(db, demo_owner, phone)
    live_cid_a = customer_service._ensure_conversation(
        db, owner, phone, channel="whatsapp", phone_number_id="111122223333")
    live_cid_b = customer_service._ensure_conversation(
        db, owner, phone, channel="whatsapp", phone_number_id="444455556666")
    profiles = [db.conversations.find_one({"_id": cid})["customer_profile_id"]
                for cid in (own_demo["id"], other_owner_cid, live_cid_a, live_cid_b)]
    assert len(set(profiles)) == 4
    assert len(set((own_demo["id"], other_owner_cid, live_cid_a, live_cid_b))) == 4
    assert db.customer_profiles.count_documents({"owner_id": str(owner["_id"])}) == 4
    assert db.customer_profiles.count_documents({"owner_id": sample["owner_id"]}) == 1
    assert all(db.customer_profiles.find_one({"_id": profile_id}) is not None for profile_id in profiles)
