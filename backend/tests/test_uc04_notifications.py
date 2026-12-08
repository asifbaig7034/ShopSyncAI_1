"""UC-4's order notice ledger is visible only to a real owner and is read-only."""

from backend.app.application.services.order_engine import service
from backend.app.application.services.order_engine.db import transaction


def test_owner_sees_queued_order_notices_without_sending_or_changing_them(demo):
    client, _db, _sample, demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Order Owner", "business_name": "Order Brand",
        "email": "uc4-notices@example.com", "password": "a-private-password-123",
    })
    assert signup.status_code == 201, signup.text
    owner_headers = {"Authorization": f"Bearer {signup.json()['access_token']}"}

    assert client.get("/api/notifications").status_code == 401
    assert client.get("/api/notifications", headers=demo_headers).status_code == 403
    assert client.get("/api/notifications", headers=owner_headers).json() == []

    with transaction() as ledger:
        service.queue_message(ledger, "923001234567", "Order is ready for review")

    first = client.get("/api/notifications", headers=owner_headers)
    second = client.get("/api/notifications", headers=owner_headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(first.json()) == 1
    assert first.json()[0]["status"] == "PENDING"
    assert first.json()[0]["attempts"] == 0
    assert "phone" not in first.json()[0] and "body" not in first.json()[0]
    assert "923001234567" not in first.text and "Order is ready for review" not in first.text
    # The standalone app has a sender; this ledger does not. Never advertise
    # a retry action that would claim delivery without a verified provider.
    assert client.post(f"/api/notifications/{first.json()[0]['id']}/retry",
                       headers=owner_headers).status_code == 404
