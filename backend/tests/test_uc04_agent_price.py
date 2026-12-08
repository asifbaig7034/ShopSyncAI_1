"""Price proposals require an exact current price and commit at most once."""

import json

import pytest

from backend.app.application.services.order_engine import db as ledger
from backend.app.application.services.order_engine import service


@pytest.fixture(autouse=True)
def initialized_ledger(demo):
    # The direct service tests bypass service_for_owner(), which normally
    # initializes the disposable SQLite ledger before the first write.
    ledger.initialize()


def _product():
    return service.add_product(name="Canvas bag", price_cents=100_000, stock_qty=2)


def test_price_change_preserves_order_snapshot_and_is_idempotent(demo):
    product = _product()
    draft = service.create_draft("923001234567", "Customer", [{"product_id": product["id"], "quantity": 1}],
                                 "Lahore, Pakistan", "COD", "agent-price-1")
    changed = service.update_product_price(product["id"], 120_000, 100_000,
                                           actor="owner-chat", action_key="approved-proposal-1")
    assert changed["price_cents"] == 120_000
    assert changed["previous_price_cents"] == 100_000
    assert changed["already_applied"] is False
    assert service.get_order(draft["id"])["items"][0]["unit_price_cents"] == 100_000
    replay = service.update_product_price(product["id"], 120_000, 100_000,
                                          actor="owner-chat", action_key="approved-proposal-1")
    assert replay["already_applied"] is True
    assert replay["price_cents"] == 120_000
    with ledger.connect() as conn:
        events = conn.execute("SELECT details FROM audit_events WHERE event='product_price_changed'").fetchall()
        assert len(events) == 1
        assert json.loads(events[0]["details"])["product_id"] == product["id"]


def test_price_action_key_cannot_execute_again_after_another_change(demo):
    product = _product()
    service.update_product_price(product["id"], 120_000, 100_000, action_key="first")
    service.update_product_price(product["id"], 125_000, 120_000, action_key="second")
    assert service.update_product_price(product["id"], 120_000, 100_000,
                                        action_key="first")["already_applied"] is True
    assert service.product_list()[0]["price_cents"] == 125_000
    for wrong in [(130_000, 100_000), (120_000, 125_000)]:
        with pytest.raises(service.OrderError) as error:
            service.update_product_price(product["id"], *wrong, action_key="first")
        assert error.value.status == 409
    assert service.product_list()[0]["price_cents"] == 125_000


def test_stale_archived_and_invalid_price_changes_leave_catalog_untouched(demo):
    product = _product()
    for candidate in [True, -1, 100_000_001, 1.5]:
        with pytest.raises(service.OrderError):
            service.update_product_price(product["id"], candidate, 100_000)
    with pytest.raises(service.OrderError) as error:
        service.update_product_price(product["id"], 130_000, 99_000)
    assert error.value.status == 409
    assert service.product_list()[0]["price_cents"] == 100_000
    service.remove_product(product["id"])
    with pytest.raises(service.OrderError) as error:
        service.update_product_price(product["id"], 120_000, 100_000)
    assert error.value.status == 404
    with pytest.raises(service.OrderError) as error:
        service.update_product_price("../../wrong", 120_000, 100_000)
    assert error.value.status == 404


def _confirmed_order(source_key: str):
    product = _product()
    draft = service.create_draft("923001234567", "Customer", [{"product_id": product["id"], "quantity": 1}],
                                 "Lahore, Pakistan", "COD", source_key)
    return service.confirm(draft["id"])


def _ship_snapshot(order):
    request = order.get("return_request") or {}
    return {
        "expected_status": order["status"],
        "expected_payment_status": order["payment_status"],
        "expected_payment_method": order["payment_method"],
        "expected_total_cents": order["total_cents"],
        "expected_return_request_id": request.get("id"),
        "expected_return_request_status": request.get("status"),
    }


def test_keyed_shipment_recovers_retry_and_rejects_other_actions(demo):
    first = _confirmed_order("agent-ship-first")
    snapshot = _ship_snapshot(first)
    shipped = service.mark_shipped(first["id"], actor="owner-chat",
                                   action_key="ship-approval-1", expected_snapshot=snapshot)
    assert shipped["status"] == "SHIPPED"
    assert service.mark_shipped(first["id"], actor="owner-chat", action_key="ship-approval-1",
                                expected_snapshot=snapshot)["shipped_at"] == shipped["shipped_at"]
    assert service.mark_shipped(first["id"])["status"] == "SHIPPED"
    with ledger.connect() as conn:
        events = conn.execute("SELECT COUNT(*) FROM audit_events WHERE order_id=? AND event='order_shipped'",
                              (first["id"],)).fetchone()[0]
        assert events == 1
    second = _confirmed_order("agent-ship-second")
    with pytest.raises(service.OrderError) as error:
        service.mark_shipped(second["id"], actor="owner-chat", action_key="ship-approval-1",
                             expected_snapshot=_ship_snapshot(second))
    assert error.value.status == 409
    assert service.get_order(second["id"])["status"] == "CONFIRMED"
    service.mark_shipped(second["id"])
    with pytest.raises(service.OrderError) as error:
        service.mark_shipped(second["id"], actor="owner-chat", action_key="different-approval",
                             expected_snapshot=_ship_snapshot(second))
    assert error.value.status == 409


def test_shipment_snapshot_is_checked_inside_write_transaction(demo):
    order = _confirmed_order("agent-ship-stale")
    snapshot = _ship_snapshot(order)
    with ledger.transaction() as conn:
        conn.execute("UPDATE orders SET payment_status='CHANGED' WHERE id=?", (order["id"],))
    with pytest.raises(service.OrderError) as error:
        service.mark_shipped(order["id"], actor="owner-chat", action_key="ship-stale",
                             expected_snapshot=snapshot)
    assert error.value.status == 409
    assert service.get_order(order["id"])["status"] == "CONFIRMED"
