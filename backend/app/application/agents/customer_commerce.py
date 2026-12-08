"""Read-only UC-2 adapter for the future Customer & Commerce Agent."""

from __future__ import annotations

from contextlib import closing

from bson import ObjectId

from ..services import order_service
from ..services.order_engine.db import connect as connect_ledger


CODE = "customer_commerce"
LABEL = "Customer & Commerce"


class OrderAnswer(str):
    """A rendered owner answer with server-derived IDs kept out of its text."""

    def __new__(cls, reply: str, displayed_risk_order_ids=()):
        answer = str.__new__(cls, reply)
        answer.displayed_risk_order_ids = tuple(displayed_risk_order_ids)
        return answer


def handle(db, owner_id: str, intent: str, message: str) -> str:
    if intent != "orders":
        raise ValueError(f"Unsupported Customer & Commerce request: {intent}")
    # A real signed-in owner sees the same UC-4 ledger used by the order API.
    # Existing synthetic Mongo fixtures remain available to the demo owner
    # and isolated UC-1/UC-2 contract tests.
    owner_key = ObjectId(owner_id) if ObjectId.is_valid(owner_id) else owner_id
    owner = db.owners.find_one({"_id": owner_key})
    if owner and owner.get("demo") is False:
        # The live SQLite ledger is the real owner's sole order source of
        # truth; stray synthetic Mongo records cannot inflate the count.
        order_service.service_for_owner(owner)
        with closing(connect_ledger()) as ledger:
            counts = {row["status"]: row["quantity"] for row in ledger.execute(
                "SELECT status, COUNT(*) AS quantity FROM orders GROUP BY status"
            )}
            recent = list(ledger.execute(
                "SELECT id, status, total_cents FROM orders "
                "ORDER BY created_at DESC, rowid DESC LIMIT 5"
            ))
            held = list(ledger.execute(
                "SELECT o.id FROM orders AS o "
                "JOIN approvals AS a ON a.order_id=o.id AND a.action IN ('HIGH_RISK_ORDER','OWNER_ORDER_REVIEW') "
                "AND a.status='PENDING' WHERE o.status='RISK_HOLD' "
                "ORDER BY o.created_at DESC, o.rowid DESC LIMIT 5"
            ))
        total = sum(counts.values())
        if recent:
            lines = [f"{row['id']}: {row['status']}, total PKR {row['total_cents'] / 100:,.2f}"
                     for row in recent]
            result = [f"Orders received: {total}.",
                      "Status breakdown: " + ", ".join(
                          f"{status}: {counts[status]}" for status in sorted(counts)) + ".",
                      "Recent orders:\n" + "\n".join(lines)]
            if held:
                result.append("Orders awaiting risk approval: " + ", ".join(
                    row["id"] for row in held) + ".")
            return OrderAnswer("\n\n".join(result),
                               (row["id"] for row in held))
        return "Orders received: 0.\n\nRecent orders: No orders saved yet."
    orders = list(db.orders.find({"owner_id": owner_id}).sort("created_at", -1).limit(5))
    if not orders:
        return "Recent orders: No orders saved yet."
    lines = []
    for order in orders:
        identifier = str(order.get("order_number") or order.get("demo_order_ref") or order["_id"])
        status = str(order.get("status") or "status unavailable")
        total = order.get("total")
        amount = f", total PKR {total:,.2f}" if isinstance(total, (int, float)) and not isinstance(total, bool) else ""
        lines.append(f"{identifier}: {status}{amount}")
    return "Recent orders (saved demo records):\n" + "\n".join(lines)


def on_low_stock(event: dict) -> dict:
    """Acknowledge inventory change without messaging a customer."""
    if event.get("event_id", "").startswith("uc4:"):
        return {
            "agent": CODE,
            "status": "observed",
            "note": "Low stock recorded; customer replies must consult current inventory. No customer message was sent.",
        }
    return {
        "agent": CODE,
        "status": "observed_demo_only",
        "note": "Low-stock event received. Customer recommendations are not implemented yet.",
    }


def on_stock_replenished(event: dict) -> dict:
    """Acknowledge restored inventory; customer-facing replies still use live stock."""
    return {
        "agent": CODE,
        "status": "observed",
        "note": "Stock replenishment recorded; current inventory is available to customer replies. No customer message was sent.",
    }


def on_customer_complaint(event: dict) -> dict:
    """Acknowledge a commerce or general support case for owner follow-up."""
    if event.get("event_type") != "customer.complaint":
        raise ValueError("Unsupported complaint event")
    return {
        "agent": CODE,
        "status": "owner_review_required",
        "note": "Customer support case flagged in the owner inbox. No order, refund, or customer message was executed.",
    }
