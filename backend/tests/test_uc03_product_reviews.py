"""Public product comments never expose a registered customer's private data."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import create_app


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Test Shop",
        "email": "product-reviews-owner@example.com", "password": "owner-password-long-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _customer(client, name, email):
    response = client.post("/api/storefront/accounts/signup", json={
        "name": name, "email": email, "password": "customer-password-long-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _product(client, owner, sku):
    response = client.post("/api/products", headers=owner, json={
        "sku": sku, "name": "Canvas bag", "price_cents": 150000, "stock_qty": 2,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_public_reviews_are_owner_scoped_anonymous_editable_and_paginated(demo):
    client, db, _, demo_owner = demo
    owner = _owner(client)
    bag = _product(client, owner, "REV-BAG")
    shirt = _product(client, owner, "REV-TEE")
    alice = _customer(client, "Alice Buyer", "alice-reviews@example.com")
    bob = _customer(client, "Bob Buyer", "bob-reviews@example.com")
    guest_token = client.post("/api/storefront/sessions").json()["access_token"]
    guest = {"Authorization": f"Bearer {guest_token}"}
    url = f"/api/storefront/products/{bag}/reviews"
    payload = {"stars": 5, "comment": "  Comfortable   bag  "}
    empty = client.get(url)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"reviews": [], "my_review": None,
                            "review_count": 0, "average_rating": 0.0,
                            "limit": 20, "offset": 0, "has_more": False}
    for unauthorized in (None, guest, owner, demo_owner):
        response = client.post(url, headers=unauthorized, json=payload)
        assert response.status_code in (401, 403), response.text
    first = client.post(url, headers=alice, json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["review"]["comment"] == "Comfortable bag"
    assert first.json()["review_count"] == 1
    alice_review_id = first.json()["review"]["id"]
    assert client.get(url, headers=alice).json()["my_review"]["id"] == alice_review_id
    assert client.get(url, headers=bob).json()["my_review"] is None
    assert client.get(url, headers=guest).json()["my_review"] is None
    assert client.get(f"/api/storefront/products/{shirt}/reviews").json()["reviews"] == []

    second = client.post(url, headers=bob, json={"stars": 3, "comment": "Arrived quickly"})
    assert second.status_code == 200, second.text
    public = client.get(url).json()
    assert public["review_count"] == 2 and public["average_rating"] == 4.0
    assert {row["comment"] for row in public["reviews"]} == {"Comfortable bag", "Arrived quickly"}
    assert all(set(row) == {"id", "stars", "comment", "created_at", "updated_at"}
               for row in public["reviews"])
    assert not any(private in str(public).lower()
                   for private in ("alice", "bob", "example.com", "customer_id", "owner_id", guest_token.lower()))
    catalogue = client.get("/api/storefront").json()["products"]
    ratings = {row["id"]: row for row in catalogue}
    assert ratings[bag]["review_count"] == 2 and ratings[bag]["average_rating"] == 4.0
    assert ratings[shirt]["review_count"] == 0 and ratings[shirt]["average_rating"] == 0.0
    first_page = client.get(url, params={"limit": 1, "offset": 0}).json()
    second_page = client.get(url, params={"limit": 1, "offset": 1}).json()
    assert first_page["has_more"] is True and second_page["has_more"] is False
    assert {first_page["reviews"][0]["id"], second_page["reviews"][0]["id"]} == {
        row["id"] for row in public["reviews"]}
    assert client.get(url, params={"limit": 0}).status_code == 422

    changed = client.post(url, headers=alice, json={"stars": 4, "comment": "Better after a week"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["review"]["id"] == alice_review_id
    assert changed.json()["review_count"] == 2 and changed.json()["average_rating"] == 3.5
    assert db.storefront_product_reviews.count_documents({"product_id": bag}) == 2
    with TestClient(create_app(db)) as restarted:
        again = restarted.get(url, headers=alice).json()
        assert again["my_review"]["comment"] == "Better after a week"
        assert again["review_count"] == 2

    removed = client.delete(f"{url}/me", headers=alice)
    assert removed.status_code == 200 and removed.json()["deleted"] is True
    assert client.get(url).json()["review_count"] == 1
    assert client.get(url, headers=alice).json()["my_review"] is None
    assert client.delete(f"{url}/me", headers=alice).json()["deleted"] is False


def test_reviews_reject_invalid_or_private_content_and_follow_product_lifecycle(demo):
    client, db, _, _headers = demo
    owner = _owner(client)
    bag = _product(client, owner, "REV-PRIVATE")
    alice = _customer(client, "Alice", "alice-public@example.com")
    url = f"/api/storefront/products/{bag}/reviews"
    for payload in ({"stars": 0, "comment": "Bad rating"},
                    {"stars": 6, "comment": "Bad rating"},
                    {"stars": 5, "comment": "   "},
                    {"stars": 5, "comment": "Email me alice@example.com"},
                    {"stars": 5, "comment": "Call +923001234567"},
                    {"stars": 5, "comment": "My order ABCDEF0123456789 was lost"}):
        response = client.post(url, headers=alice, json=payload)
        assert response.status_code == 422, (payload, response.text)
    assert client.get(url).json()["reviews"] == []
    saved = client.post(url, headers=alice, json={"stars": 5, "comment": "Good stitching"})
    assert saved.status_code == 200, saved.text
    erased_product = client.delete(f"/api/products/{bag}", headers=owner)
    assert erased_product.status_code == 200, erased_product.text
    assert client.get(url).status_code == 404
    assert client.post(url, headers=alice,
                       json={"stars": 1, "comment": "Hidden"}).status_code == 404
    assert client.get("/api/storefront").json()["products"] == []
    assert db.storefront_product_reviews.count_documents({"product_id": bag}) == 1


def test_customer_conversation_erasure_withdraws_their_public_reviews(demo):
    client, _db, _, _headers = demo
    owner = _owner(client)
    bag = _product(client, owner, "REV-ERASE")
    alice = _customer(client, "Alice", "alice-erase-reviews@example.com")
    url = f"/api/storefront/products/{bag}/reviews"
    assert client.post(url, headers=alice,
                       json={"stars": 4, "comment": "Nice bag"}).status_code == 200
    thread = client.post("/api/storefront/messages", headers=alice, json={
        "text": "Question about this bag", "external_id": "erase-review-thread-01",
    })
    assert thread.status_code == 200, thread.text
    cid = thread.json()["conversation"]["id"]
    erased = client.post(f"/api/conversations/{cid}/erase", headers=owner,
                         json={"confirmation": "ERASE"})
    assert erased.status_code == 200, erased.text
    assert client.get(url).json()["review_count"] == 0
    assert client.get(url, headers=alice).json()["my_review"] is None
