"""Focused real-replica-set checks; never uses the owner's application DB."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from pymongo import MongoClient

from backend.app.core.config import get_settings
from backend.app.infrastructure.db.mongo import get_database
from backend.app.application.services.order_engine import db, service


@pytest.fixture
def ledger(monkeypatch):
    name = "shopsync_verification_" + uuid4().hex
    monkeypatch.setenv("MONGODB_URI", "mongodb://127.0.0.1:27017/?directConnection=true")
    monkeypatch.setenv("MONGODB_DB", name)
    monkeypatch.delenv("SHOPSYNC_DB", raising=False)
    get_settings.cache_clear()
    get_database.cache_clear()
    client = MongoClient("mongodb://127.0.0.1:27017/?directConnection=true", serverSelectionTimeoutMS=2000)
    try:
        assert client.admin.command("hello").get("setName"), "Start the local replica set first"
        db.initialize()
        yield client[name]
    finally:
        assert name.startswith("shopsync_verification_") and len(name) == 54
        client.drop_database(name)
        client.close()
        get_database.cache_clear()
        get_settings.cache_clear()


def draft(product, key=None, quantity=1):
    return service.create_draft("923001234567", "Synthetic Customer",
                                [{"product_id": product["id"], "quantity": quantity}],
                                "Test Street, Lahore", "COD", key or uuid4().hex)


def test_mongodb_atomic_lifecycle_and_replay(ledger):
    product = service.add_product("TEST", "Test bag", 100000, 2)
    key = uuid4().hex
    order = draft(product, key)
    assert draft(product, key)["id"] == order["id"]
    service.confirm(order["id"])
    service.confirm(order["id"])
    assert service.product_list()[0]["stock_qty"] == 1
    assert ledger.commerce_financial_entries.count_documents({"kind": "SALE"}) == 1
    assert ledger.commerce_stock_movements.count_documents({"kind": "CONFIRM"}) == 1
    assert ledger.commerce_orders.find_one({"id": order["id"]})["status"] == "CONFIRMED"
    service.cancel(order["id"])
    service.cancel(order["id"])
    assert service.product_list()[0]["stock_qty"] == 2
    assert service.financial_summary()["booked_net_cents"] == 0


def test_concurrent_confirmation_cannot_oversell_or_leave_partial_sale(ledger):
    product = service.add_product("LAST", "Last item", 100000, 1)
    orders = [draft(product), draft(product)]
    def confirm(order):
        try:
            return service.confirm(order["id"])["status"]
        except service.OrderError as error:
            assert error.status == 409
            return "NO_STOCK"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(confirm, orders)) == ["CONFIRMED", "NO_STOCK"]
    assert service.product_list()[0]["stock_qty"] == 0
    assert ledger.commerce_financial_entries.count_documents({}) == 1
    assert ledger.commerce_orders.count_documents({"status": "DRAFT"}) == 1


def test_configured_review_rule_holds_low_risk_order_without_booking(ledger):
    product = service.add_product("REVIEW", "Review item", 100000, 2)
    order = draft(product)
    policy = {"approval_rules": {"review_all_orders": True}}
    held = service.confirm(order["id"], policy=policy)
    assert held["status"] == "RISK_HOLD"
    assert held["approval"]["action"] == "OWNER_ORDER_REVIEW"
    assert service.product_list()[0]["stock_qty"] == 2
    assert ledger.commerce_financial_entries.count_documents({}) == 0
    service.decide_risk(order["id"], True, "Reviewed details", policy=policy)
    assert service.product_list()[0]["stock_qty"] == 1


def test_privacy_redacts_only_selected_closed_order_and_preserves_finance(ledger):
    from backend.app.application.services.customer_records import redact_ledger
    product = service.add_product("PRIVATE", "Test item", 100000, 3)
    selected, other = draft(product), draft(product)
    service.confirm(selected["id"])
    service.mark_shipped(selected["id"])
    redact_ledger([selected["id"]])
    assert service.get_order(selected["id"])["customer_name"] == "Removed customer"
    assert service.get_order(selected["id"])["delivery_address"] == "Removed"
    assert service.get_order(other["id"])["customer_phone"] == "923001234567"
    assert service.financial_summary()["booked_net_cents"] == 100000
    redact_ledger([selected["id"]])  # Recovery/retry must preserve the same accounting.
    assert ledger.commerce_financial_entries.count_documents({"kind": "SALE"}) == 1


def test_privacy_requires_owner_to_resolve_active_orders(ledger):
    from backend.app.application.services.customer_records import redact_ledger
    from backend.app.application.services.customer_privacy import CustomerDataBusy
    product = service.add_product("ACTIVE", "Test item", 100000, 2)
    selected = draft(product)
    with pytest.raises(CustomerDataBusy):
        redact_ledger([selected["id"]])
    assert service.get_order(selected["id"])["customer_name"] == "Synthetic Customer"


def test_legacy_migration_preserves_order_stock_sale_and_source(ledger, monkeypatch, tmp_path):
    from backend.scripts.migrate_order_ledger import migrate
    source = tmp_path / "legacy.sqlite3"
    monkeypatch.setenv("SHOPSYNC_DB", str(source))
    db.initialize()
    product = service.add_product("LEGACY", "Existing item", 100000, 3)
    order = draft(product)
    service.confirm(order["id"])
    monkeypatch.delenv("SHOPSYNC_DB")
    assert migrate(source) > 0
    assert migrate(source) == 0
    assert service.get_order(order["id"])["status"] == "CONFIRMED"
    assert service.product_list()[0]["stock_qty"] == 2
    assert service.financial_summary()["booked_net_cents"] == 100000
    assert source.is_file()
    assert ledger.commerce_financial_entries.count_documents({"kind": "SALE"}) == 1
