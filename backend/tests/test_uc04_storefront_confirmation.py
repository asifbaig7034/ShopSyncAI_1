"""A signed WhatsApp YES/NO can change only the matching storefront draft."""

from __future__ import annotations

from uuid import uuid4

import pytest

from backend.app.application.services import order_service
from backend.app.application.services.order_engine import db as ledger


def _shop(demo, *, stock=3, price=100_000):
    client, db, _sample, _demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Real owner", "business_name": "Fictional Shop",
        "email": "uc4-storefront-owner@example.com", "password": "owner-password-123",
    })
    assert signup.status_code == 201, signup.text
    owner = db.owners.find_one({"singleton_key": "primary_owner", "demo": False})
    assert owner is not None
    product = client.post("/api/products", json={
        "sku": "BAG-CONFIRM", "name": "Canvas Bag", "price_cents": price,
        "stock_qty": stock,
    }, headers={"Authorization": "Bearer " + signup.json()["access_token"]})
    assert product.status_code == 201, product.text
    return owner, product.json()


def _draft(owner, product, phone="+923001234567", key=None):
    return order_service.create_storefront_draft(
        owner, phone, "", [{"product_id": product["id"], "quantity": 1}],
        "Test Street, Lahore", "COD", key or "storefront:" + uuid4().hex,
    )


def test_confirm_storefront_draft_is_phone_bound_idempotent_and_atomic(demo):
    owner, product = _shop(demo)
    source_key = "storefront:" + uuid4().hex
    first = _draft(owner, product, key=source_key)
    assert first["status"] == "DRAFT" and first["channel"] == "storefront"
    assert _draft(owner, product, key=source_key)["id"] == first["id"]
    assert order_service.list_products(owner)[0]["stock_qty"] == 3
    assert order_service.service_for_owner(owner).financial_summary()["booked_net_cents"] == 0

    # The owner must not edit an opted-in quote between sending its WhatsApp
    # prompt and the customer's signed YES; otherwise they could approve
    # another address, payment method or quantity without ever seeing it.
    with pytest.raises(order_service.OrderError) as error:
        order_service.service_for_owner(owner).edit_draft(
            first["id"], [{"product_id": product["id"], "quantity": 2}],
            "Another Street, Lahore", payment_method="BANK_TRANSFER",
        )
    assert error.value.status == 409
    unchanged = order_service.service_for_owner(owner).get_order(first["id"])
    assert unchanged["items"][0]["quantity"] == 1
    assert unchanged["delivery_address"] == "Test Street, Lahore"
    assert unchanged["payment_method"] == "COD"

    with pytest.raises(order_service.OrderError) as error:
        order_service.create_storefront_draft(owner, "+923001234567", "",
                                              [{"product_id": product["id"], "quantity": 2}],
                                              "Test Street, Lahore", "COD", source_key)
    assert error.value.status == 409
    with pytest.raises(order_service.OrderError) as error:
        order_service.confirm_storefront_draft(owner, first["id"], "923009999999")
    assert error.value.status == 404
    with pytest.raises(order_service.OrderError):
        order_service.create_storefront_draft(owner, "+923001234567", "",
                                              [{"product_id": product["id"], "quantity": 1}],
                                              "Test Street, Lahore", "SANDBOX_CARD", "storefront:card-test")

    confirmed = order_service.confirm_storefront_draft(owner, first["id"], "923001234567")
    assert confirmed["status"] == "CONFIRMED"
    assert confirmed["risk_score"] == 0
    assert confirmed["risk_reasons"]
    assert order_service.confirm_storefront_draft(owner, first["id"], "+923001234567")["status"] == "CONFIRMED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert order_service.service_for_owner(owner).financial_summary()["booked_net_cents"] == 100_000
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM stock_movements WHERE order_id=?",
                                  (first["id"],)).fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM financial_entries WHERE order_id=?",
                                  (first["id"],)).fetchone()[0] == 1

    # A delayed NO cannot cancel a sale or restore stock after YES.
    with pytest.raises(order_service.OrderError) as error:
        order_service.cancel_storefront_draft(owner, first["id"], "923001234567")
    assert error.value.status == 409
    assert order_service.list_products(owner)[0]["stock_qty"] == 2


def test_high_risk_waits_for_owner_and_no_cancels_only_unconfirmed_draft(demo):
    owner, product = _shop(demo, stock=3, price=2_500_000)
    held = _draft(owner, product)
    reviewed = order_service.confirm_storefront_draft(owner, held["id"], "923001234567")
    assert reviewed["status"] == "RISK_HOLD"
    assert reviewed["risk_score"] >= 50
    assert reviewed["approval"]["status"] == "PENDING"
    assert order_service.list_products(owner)[0]["stock_qty"] == 3
    assert order_service.service_for_owner(owner).financial_summary()["booked_net_cents"] == 0

    declined = _draft(owner, product, phone="+923009876543")
    assert order_service.cancel_storefront_draft(owner, declined["id"], "923009876543")["status"] == "CANCELLED"
    assert order_service.cancel_storefront_draft(owner, declined["id"], "923009876543")["status"] == "CANCELLED"
    with pytest.raises(order_service.OrderError) as error:
        order_service.cancel_storefront_draft(owner, held["id"], "923009876543")
    assert error.value.status == 404

    approved = order_service.service_for_owner(owner).decide_risk(
        held["id"], True, "Reviewed unusual order amount",
        policy=order_service.owner_order_policy(owner),
    )
    assert approved["status"] == "CONFIRMED"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert order_service.service_for_owner(owner).financial_summary()["booked_net_cents"] == 2_500_000


def test_price_change_invalidates_quoted_storefront_draft_even_on_owner_review(demo):
    owner, product = _shop(demo, stock=2, price=2_500_000)
    original = _draft(owner, product)
    engine = order_service.service_for_owner(owner)
    engine.update_product_price(product["id"], 2_600_000, 2_500_000)
    with pytest.raises(order_service.OrderError) as error:
        order_service.confirm_storefront_draft(owner, original["id"], "923001234567")
    assert error.value.status == 409
    assert engine.get_order(original["id"])["status"] == "DRAFT"

    held = _draft(owner, product, key="storefront:" + uuid4().hex)
    assert order_service.confirm_storefront_draft(owner, held["id"], "923001234567")["status"] == "RISK_HOLD"
    engine.update_product_price(product["id"], 2_700_000, 2_600_000)
    with pytest.raises(order_service.OrderError) as error:
        engine.decide_risk(held["id"], True, "Owner reviewed it",
                           policy=order_service.owner_order_policy(owner))
    assert error.value.status == 409
    assert engine.get_order(held["id"])["status"] == "RISK_HOLD"
    assert engine.get_order(held["id"])["approval"]["status"] == "PENDING"
    assert order_service.list_products(owner)[0]["stock_qty"] == 2
    assert engine.financial_summary()["booked_net_cents"] == 0
