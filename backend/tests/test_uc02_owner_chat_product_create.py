"""Owner chat publishes a pictured product as one replay-safe catalogue action."""

from __future__ import annotations

import base64
from uuid import uuid4

import pytest

from backend.app.api.routes import owner_chat_product
from backend.app.application.services.order_engine import db as ledger
from backend.app.application.services.order_engine import service as engine
from backend.app.core.config import get_settings


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)


def _owner(demo):
    client, db, _sample, demo_headers = demo
    signed = client.post("/api/account/signup", json={
        "name": "Photo Owner", "business_name": "Photo Shop",
        "email": "owner-photo-chat@example.com", "password": "private-password-123456",
    })
    assert signed.status_code == 201, signed.text
    headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
    return client, db, headers, demo_headers


def _payload(*, request_id=None, image=None, **fields):
    data = {
        "name": "Canvas bag", "price_cents": 150_000, "stock_qty": 3,
        "image_mime": "image/png",
        "image_base64": base64.b64encode(PNG if image is None else image).decode("ascii"),
        "client_request_id": request_id or uuid4().hex,
    }
    data.update(fields)
    return data


def _catalog(client):
    response = client.get("/api/storefront")
    assert response.status_code == 200, response.text
    return response.json()["products"]


def test_chat_photo_product_is_published_in_customer_catalogue_with_same_id(demo):
    client, db, headers, _demo = _owner(demo)
    payload = _payload()
    created = client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert created.status_code == 201, created.text
    result = created.json()
    product = result["product"]
    assert len(product["id"]) == 32 and product["name"] == payload["name"]
    assert product["price_cents"] == 150_000 and product["stock_qty"] == 3
    assert product["image_url"] == f"/api/products/{product['id']}/media/image"
    assert product["id"] in result["reply"]
    assert result["mode"] == "owner-command" and result["conversation_id"]
    visible = _catalog(client)
    assert len(visible) == 1 and visible[0]["id"] == product["id"]
    assert visible[0]["image_url"] == product["image_url"]
    fetched = client.get(product["image_url"])
    assert fetched.status_code == 200 and fetched.content == PNG
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM product_ids").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM audit_events WHERE event='owner_chat_product_created'").fetchone()[0] == 1
    chat_history = client.get("/api/owner/chat/history", headers=headers,
                              params={"conversation_id": result["conversation_id"]})
    assert chat_history.status_code == 200 and len(chat_history.json()["messages"]) == 1
    assert payload["image_base64"] not in chat_history.text
    assert payload["image_base64"] not in str(db.agent_runs.find_one({"owner_id": str(
        db.owners.find_one({"email": "owner-photo-chat@example.com"})["_id"])}))


def test_missing_or_invalid_photo_or_price_never_publishes(demo):
    client, _db, headers, _demo = _owner(demo)
    for missing in ("image_base64", "price_cents", "stock_qty", "name"):
        invalid = _payload()
        del invalid[missing]
        assert client.post("/api/owner/chat/products", headers=headers,
                           json=invalid).status_code == 422
    assert client.post("/api/owner/chat/products", headers=headers,
                       json=_payload(image=b"not a picture")).status_code == 415
    assert client.post("/api/owner/chat/products", headers=headers,
                       json=_payload(image_base64="#$#invalid")).status_code == 415
    assert _catalog(client) == []


def test_same_owner_request_cannot_create_twice_after_receipt_loss(demo):
    client, db, headers, _demo = _owner(demo)
    payload = _payload(request_id="owner-product-image-key-01")
    first = client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    again = client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert again.status_code == 201 and again.json() == first.json()
    assert len(_catalog(client)) == 1
    wrong_picture = _payload(request_id=payload["client_request_id"], image=PNG + b"different")
    assert client.post("/api/owner/chat/products", headers=headers,
                       json=wrong_picture).status_code == 409
    owner = db.owners.find_one({"email": "owner-photo-chat@example.com"})
    assert db.owner_chat_requests.delete_one({
        "_id": f"{owner['_id']}:{payload['client_request_id']}"
    }).deleted_count == 1
    late = client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert late.status_code == 201 and late.json()["product"]["id"] == first.json()["product"]["id"]
    assert client.post("/api/owner/chat/products", headers=headers,
                       json=wrong_picture).status_code == 409
    assert len(_catalog(client)) == 1


def test_recording_failure_after_ledger_commit_retries_same_product(demo, monkeypatch):
    client, _db, headers, _demo = _owner(demo)
    original = owner_chat_product.record_direct
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated chat history outage after product commit")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner_chat_product, "record_direct", fail_once)
    payload = _payload(request_id="owner-product-image-retry-01")
    with pytest.raises(RuntimeError, match="simulated chat history outage"):
        client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert len(_catalog(client)) == 1
    recovered = client.post("/api/owner/chat/products", headers=headers, json=payload)
    assert recovered.status_code == 201 and recovered.json()["product"]["id"] == _catalog(client)[0]["id"]
    assert len(_catalog(client)) == 1


def test_image_write_rolled_back_if_product_transaction_fails(demo, monkeypatch):
    client, _db, headers, _demo = _owner(demo)
    with monkeypatch.context() as patched:
        def fail_before_commit(_row):
            raise RuntimeError("simulated ledger interruption after picture write")

        patched.setattr(engine, "_public_product", fail_before_commit)
        with pytest.raises(RuntimeError, match="simulated ledger interruption"):
            client.post("/api/owner/chat/products", headers=headers, json=_payload())
    assert _catalog(client) == []
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM product_ids").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
    assert list(engine._media_dir().glob("*.png")) == []


def test_product_photo_action_requires_real_owner(demo):
    client, _db, headers, demo_headers = _owner(demo)
    assert client.post("/api/owner/chat/products", headers=demo_headers,
                       json=_payload()).status_code == 403
    assert client.post("/api/owner/chat/products", json=_payload()).status_code == 401
    assert _catalog(client) == []


def test_local_photo_action_cannot_publish_when_media_is_disabled(demo, monkeypatch):
    client, _db, headers, _demo = _owner(demo)
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    result = client.post("/api/owner/chat/products", headers=headers, json=_payload())
    assert result.status_code == 404, result.text
    assert client.get("/api/products", headers=headers).json() == []
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
