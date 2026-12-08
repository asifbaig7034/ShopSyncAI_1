"""Customer complaints reach only relevant enabled read-only agents and owner."""

from datetime import datetime, timezone

import pytest
from bson import ObjectId

from backend.app.application.services import complaint_service, customer_service
from backend.app.core.config import get_settings


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "ShopSync Brand",
        "email": "uc3-complaints@samplebrand.com", "password": "private-password-123456",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}, response.json()["owner"]["id"]


def _complaint(client, headers, *, customer_id: str, text: str, external_id: str):
    response = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": customer_id, "text": text, "external_id": external_id,
    })
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def test_shipping_complaint_routes_one_event_without_customer_personal_data(demo):
    client, db, _, demo_headers = demo
    headers, owner_id = _owner(client)
    phone = "923001234567"
    complaint = "My courier shipment was damaged near my home"
    first = _complaint(client, headers, customer_id=phone, text=complaint, external_id="courier-damage")
    assert first["mode"] == "human"
    assert "owner" in first["messages"][-1]["text"].lower()
    case = db.customer_complaints.find_one({"owner_id": owner_id})
    assert case is not None and case["conversation_id"] == first["id"]
    assert case["category"] == "delivery"
    assert case["assigned_agent"] == "inventory_logistics"
    assert case["status"] == "routed"
    event = db.system_events.find_one({"event_id": case["_id"]})
    assert event["event_type"] == "customer.complaint"
    assert event["target_agents"] == ["inventory_logistics"]
    assert event["agent_responses"][0]["status"] == "owner_review_required"
    assert phone not in str(case) + str(event)
    assert complaint not in str(case) + str(event)
    assert db.orders.count_documents({"owner_id": owner_id}) == 0

    repeated = _complaint(client, headers, customer_id=phone, text=complaint, external_id="courier-damage")
    assert repeated["id"] == first["id"]
    assert db.customer_complaints.count_documents({"owner_id": owner_id}) == 1
    assert db.system_events.count_documents({"event_id": case["_id"]}) == 1
    # A later, distinct complaint in an already human-owned thread still
    # reaches the relevant agent; it never starts auto replies again.
    later = _complaint(client, headers, customer_id=phone,
                       text="This product is damaged", external_id="second-complaint")
    assert later["mode"] == "human"
    assert db.customer_complaints.count_documents({"owner_id": owner_id}) == 2
    second_case = db.customer_complaints.find_one({"owner_id": owner_id, "category": "order_or_product"})
    assert second_case["assigned_agent"] == "customer_commerce"
    assert client.get("/api/customer-complaints").status_code == 401
    assert client.get("/api/customer-complaints", headers=demo_headers).status_code == 403
    listed = client.get("/api/customer-complaints", headers=headers)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["items"]) == 2
    assert all(item["status"] == "routed" for item in listed.json()["items"])
    assert phone not in listed.text and complaint not in listed.text
    assert complaint_service.list_complaints(db, {"_id": ObjectId()}) == []


def test_order_complaint_routes_commerce_and_disabled_agent_means_owner_only(demo):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    order = _complaint(client, headers, customer_id="923009999998",
                       text="Wrong item and damaged order", external_id="order-complaint")
    case = db.customer_complaints.find_one({"conversation_id": order["id"]})
    assert case["assigned_agent"] == "customer_commerce"
    assert case["category"] == "order_or_product"
    assert case["status"] == "routed"

    # The courier mention must not steal a wrong-item/refund case from commerce.
    wrong_item = _complaint(client, headers, customer_id="923009999995",
                            text="Courier delivered the wrong item; I need a refund",
                            external_id="wrong-item-delivery")
    commerce_case = db.customer_complaints.find_one({"conversation_id": wrong_item["id"]})
    assert commerce_case["assigned_agent"] == "customer_commerce"
    assert commerce_case["category"] == "order_or_product"
    assert db.system_events.find_one({"event_id": commerce_case["_id"]})["target_agents"] == ["customer_commerce"]

    switched = client.patch("/api/account/settings", headers=headers, json={
        "agent_settings": {"inventory_logistics": False},
    })
    assert switched.status_code == 200, switched.text
    delayed = _complaint(client, headers, customer_id="923009999997",
                         text="Courier delivery delayed, parcel damaged", external_id="late-complaint")
    disabled_case = db.customer_complaints.find_one({"conversation_id": delayed["id"]})
    assert disabled_case["owner_id"] == owner_id
    assert disabled_case["category"] == "delivery"
    assert disabled_case["assigned_agent"] is None
    assert disabled_case["status"] == "owner_review"
    assert db.system_events.count_documents({"event_id": disabled_case["_id"]}) == 0
    assert delayed["mode"] == "human"


@pytest.mark.parametrize("message,language,category,agent", [
    ("galat item bheja hai", "roman_ur", "order_or_product", "customer_commerce"),
    ("mera parcel abhi tak nahi pohncha", "roman_ur", "delivery", "inventory_logistics"),
    ("غلط چیز ملی ہے", "ur", "order_or_product", "customer_commerce"),
    ("میرا پارسل ابھی تک نہیں پہنچا", "ur", "delivery", "inventory_logistics"),
    ("Wrong size delivered", "en", "order_or_product", "customer_commerce"),
    ("My package has not arrived", "en", "delivery", "inventory_logistics"),
])
def test_common_complaint_phrasings_create_one_correctly_routed_case(
        demo, message, language, category, agent):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    phone = "923001234567"
    first = _complaint(client, headers, customer_id=phone,
                       text=message, external_id="localized-complaint")
    assert first["mode"] == "human"
    assert first["language"] == language
    case = db.customer_complaints.find_one({"owner_id": owner_id})
    assert case["conversation_id"] == first["id"]
    assert (case["category"], case["assigned_agent"], case["status"]) == (
        category, agent, "routed")
    event = db.system_events.find_one({"event_id": case["_id"]})
    assert event["target_agents"] == [agent]
    assert phone not in str(case) + str(event)
    assert message not in str(case) + str(event)
    replay = _complaint(client, headers, customer_id=phone,
                        text=message, external_id="localized-complaint")
    assert replay["messages"] == first["messages"]
    assert db.customer_complaints.count_documents({"owner_id": owner_id}) == 1


def test_failed_agent_acknowledgement_is_retried_once_on_owner_inbox_read(demo, monkeypatch):
    client, db, _, _ = demo
    headers, owner_id = _owner(client)
    original_handler = complaint_service._HANDLERS["inventory_logistics"]
    called = []

    def flaky(event):
        called.append(event["event_id"])
        if len(called) == 1:
            raise RuntimeError("private-data-never-persisted")
        return original_handler(event)

    monkeypatch.setitem(complaint_service._HANDLERS, "inventory_logistics", flaky)
    message = _complaint(client, headers, customer_id="923009999996",
                         text="Courier damaged my parcel", external_id="fail-first")
    case = db.customer_complaints.find_one({"conversation_id": message["id"]})
    assert case["status"] == "pending_dispatch"
    assert db.system_events.find_one({"event_id": case["_id"]})["status"] == "subscriber_failed"
    view = client.get("/api/customer-complaints", headers=headers)
    assert view.status_code == 200, view.text
    assert view.json()["items"][0]["status"] == "routed"
    assert len(called) == 2
    assert db.system_events.find_one({"event_id": case["_id"]})["status"] == "coordinated"
    assert "private-data-never-persisted" not in str(db.system_events.find_one({"event_id": case["_id"]}))
    client.get("/api/customer-complaints", headers=headers)
    assert len(called) == 2


def test_live_complaint_is_saved_and_queued_once_for_owner_handover(demo, monkeypatch):
    client, db, _, _ = demo
    _headers, owner_id = _owner(client)
    owner = db.owners.find_one({"_id": ObjectId(owner_id)})
    db.integration_connections.insert_one({
        "owner_id": owner_id, "channel": "whatsapp", "status": "meta_read_verified",
        "waba_id": "33445566", "phone_number_id": "44556677", "token_ciphertext": "fake-only",
    })
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    get_settings.cache_clear()
    try:
        received = customer_service.receive_live_message(
            db, owner, "923001234567", "Shikayat: courier ne damaged parcel bheja",
            "wamid.CUSTOMER==", phone_number_id="44556677", received_at=datetime.now(timezone.utc),
        )
        assert received["channel"] == "whatsapp" and received["mode"] == "human"
        assert received["messages"][-1]["delivery_status"] == "queued"
        case = db.customer_complaints.find_one({"conversation_id": received["id"]})
        assert case["assigned_agent"] == "inventory_logistics"
        assert case["status"] == "routed"
        repeated = customer_service.receive_live_message(
            db, owner, "923001234567", "Shikayat: courier ne damaged parcel bheja",
            "wamid.CUSTOMER==", phone_number_id="44556677", received_at=datetime.now(timezone.utc),
        )
        assert len(repeated["messages"]) == len(received["messages"])
        assert db.customer_complaints.count_documents({"owner_id": owner_id}) == 1
        assert db.whatsapp_outbox.count_documents({"owner_id": owner_id}) == 1
        queued = customer_service.owner_reply(
            db, owner, received["id"], "I am checking your parcel.",
            "owner-complaint-reply-queued",
        )
        assert queued["messages"][-1]["role"] == "owner"
        assert queued["messages"][-1]["delivery_status"] == "queued"
        # A saved reply has not reached the customer's WhatsApp yet.
        assert db.customer_complaints.find_one({"_id": case["_id"]})["status"] == "routed"
        assert customer_service.owner_reply(
            db, owner, received["id"], "I am checking your parcel.",
            "owner-complaint-reply-queued",
        )["messages"] == queued["messages"]
        assert db.customer_complaints.find_one({"_id": case["_id"]})["status"] == "routed"
    finally:
        get_settings.cache_clear()
