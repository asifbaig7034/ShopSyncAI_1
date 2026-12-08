"""An owner-approved refund is an atomic local reversal with an exact replay key."""

import pytest
from uuid import uuid4

from backend.app.application.services.order_engine import db as ledger
from backend.app.application.services.order_engine import service


@pytest.fixture(autouse=True)
def initialized_ledger(demo):
    # demo chooses a fresh test-only SQLite path; direct engine calls need
    # its schema even though no owner HTTP endpoint was called first.
    ledger.initialize()


def _order(payment_method="SANDBOX_CARD"):
    product = service.add_product(name="Test bag", price_cents=120_000, stock_qty=2)
    draft = service.create_draft(
        "923001234567", "Test Customer",
        [{"product_id": product["id"], "quantity": 1}],
        "Lahore", payment_method, uuid4().hex,
    )
    confirmed = service.confirm(draft["id"])
    if payment_method == "SANDBOX_CARD":
        return service.simulate_payment(confirmed["id"], "success", "test-refund-paid-01")["order"]
    return confirmed


def _snapshot(order):
    request = order.get("return_request") or {}
    return {
        "order_id": order["id"], "expected_status": order["status"],
        "expected_payment_status": order["payment_status"],
        "expected_payment_method": order["payment_method"],
        "expected_total_cents": order["total_cents"],
        "expected_return_request_id": request.get("id"),
        "expected_return_request_status": request.get("status"),
    }


def test_approved_refund_commits_once_and_cannot_reuse_action_key(demo):
    order = _order()
    snapshot = _snapshot(order)
    first = service.execute_approved_refund(
        order["id"], "Owner reviewed damaged item", snapshot, "refund-approval-1",
    )
    assert first["already_applied"] is False
    assert first["payment_status"] == "REFUNDED_SANDBOX"
    assert first["return_request"]["status"] == "COMPLETED"
    assert first["return_request"]["owner_reason"] == "Owner reviewed damaged item"
    replay = service.execute_approved_refund(
        order["id"], "Owner reviewed damaged item", snapshot, "refund-approval-1",
    )
    assert replay["already_applied"] is True
    with ledger.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM financial_entries WHERE order_id=? AND kind='REFUND'",
                          (order["id"],)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE order_id=? AND event='owner_chat_refund'",
                          (order["id"],)).fetchone()[0] == 1
    with pytest.raises(service.OrderError) as mismatched:
        service.execute_approved_refund(order["id"], "A different reason", snapshot,
                                        "refund-approval-1")
    assert mismatched.value.status == 409


def test_stale_or_unverified_order_cannot_receive_chat_refund(demo):
    order = _order()
    snapshot = _snapshot(order)
    service.mark_shipped(order["id"])
    with pytest.raises(service.OrderError) as stale:
        service.execute_approved_refund(order["id"], "Reviewed", snapshot,
                                        "refund-after-ship")
    assert stale.value.status == 409
    assert service.get_order(order["id"])["return_request"] is None
    cash = _order("COD")
    with pytest.raises(service.OrderError) as unverified:
        service.execute_approved_refund(cash["id"], "Owner reviewed", _snapshot(cash),
                                        "cash-not-verified")
    assert unverified.value.status == 409
    assert service.get_order(cash["id"])["return_request"] is None


def test_existing_pending_request_uses_owner_reason_and_keeps_customer_reason(demo):
    order = _order()
    pending = service.request_return(order["id"], "REFUND", "Customer requested refund")
    result = service.execute_approved_refund(
        order["id"], "Owner verified payment", _snapshot(pending),
        "refund-existing-request",
    )
    assert result["return_request"]["status"] == "COMPLETED"
    assert result["return_request"]["reason"] == "Customer requested refund"
    assert result["return_request"]["owner_reason"] == "Owner verified payment"
