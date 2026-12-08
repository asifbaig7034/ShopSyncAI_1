"""Explicit owner decisions for typed UC-2 business actions.

LangGraph draft reviews only approve answer text. This separate endpoint claims
an immutable action proposal before changing the UC-4 ledger. Mongo and SQLite
cannot share a transaction, so claimed actions can be resumed after a short
lease; each underlying operation is independently safe to retry.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pymongo import ReturnDocument

from ...core.config import get_settings
from ...infrastructure.integrations import safepay as safepay_provider
from . import order_service, storefront_order_confirmation


_ORDER_ID = re.compile(r"[A-F0-9]{16}\Z")
_PRODUCT_ID = re.compile(r"(?:[A-F0-9]{16}|[A-F0-9]{32})\Z")
_ACTIONS = frozenset({"ship", "refund", "price_change"})
_LEASE = timedelta(seconds=90)


class OwnerActionError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.message, self.status = message, status
        super().__init__(message)


def _valid_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100_000_000


def _valid_proposal(record: dict) -> bool:
    """Legacy free-text approvals and invented/partial payloads are never executable."""
    action, changes, target = (record.get(key) for key in ("action_type", "proposed_changes", "target"))
    if action not in _ACTIONS or not isinstance(changes, dict) or not isinstance(target, str):
        return False
    if action == "price_change":
        return (bool(_PRODUCT_ID.fullmatch(target)) and changes.get("product_id") == target
                and _valid_int(changes.get("expected_price_cents"))
                and _valid_int(changes.get("new_price_cents"))
                and changes["expected_price_cents"] != changes["new_price_cents"])
    return (bool(_ORDER_ID.fullmatch(target)) and changes.get("order_id") == target
            and changes.get("expected_status") in {"CONFIRMED", "SHIPPED"}
            and changes.get("expected_payment_status") in {
                "UNPAID", "PAID_SANDBOX", "PAID_SAFEPAY_TEST", "REFUND_REQUIRES_MANUAL_ACTION",
            }
            and changes.get("expected_payment_method") in {
                "COD", "BANK_TRANSFER", "SANDBOX_CARD", "SAFEPAY_SANDBOX",
            }
            and _valid_int(changes.get("expected_total_cents"))
            and "expected_return_request_id" in changes
            and "expected_return_request_status" in changes
            and (changes["expected_return_request_id"] is None or
                 bool(_ORDER_ID.fullmatch(str(changes["expected_return_request_id"]))))
            and (changes["expected_return_request_status"] is None or
                 changes["expected_return_request_status"] == "PENDING"))


def _eligible_proposal(record: dict) -> bool:
    if not _valid_proposal(record):
        return False
    action, changes = record["action_type"], record["proposed_changes"]
    if action == "price_change":
        return True
    payment = (changes["expected_payment_method"], changes["expected_payment_status"])
    if action == "refund":
        return payment in {
            ("SANDBOX_CARD", "PAID_SANDBOX"), ("SAFEPAY_SANDBOX", "PAID_SAFEPAY_TEST"),
        }
    return (changes["expected_status"] == "CONFIRMED"
            and changes["expected_return_request_id"] is None
            and (payment[0] in {"COD", "BANK_TRANSFER"} or payment in {
                ("SANDBOX_CARD", "PAID_SANDBOX"), ("SAFEPAY_SANDBOX", "PAID_SAFEPAY_TEST"),
            }))


def _public(record: dict, *, owner: dict) -> dict:
    action = record.get("action_type")
    changes = record.get("proposed_changes") if isinstance(record.get("proposed_changes"), dict) else {}
    # Do not echo owner chat text or any arbitrary legacy document contents.
    permitted = ({"product_id", "expected_price_cents", "new_price_cents"}
                 if action == "price_change" else {
                     "order_id", "expected_status", "expected_payment_status",
                     "expected_payment_method", "expected_total_cents",
                 })
    created = record.get("created_at")
    started = record.get("processing_started_at")
    if isinstance(started, datetime) and started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return {
        "id": str(record["_id"]), "action_type": action, "target": record.get("target"),
        "proposed_changes": {key: changes[key] for key in permitted if key in changes},
        "status": record.get("status", "pending"),
        "rejectable": (owner.get("demo") is False and owner.get("role") == "owner"
                       and record.get("status") == "pending" and _valid_proposal(record)),
        "executable": (owner.get("demo") is False and owner.get("role") == "owner"
                       and record.get("status") == "pending" and _eligible_proposal(record)),
        "retryable": (record.get("status") == "processing" and isinstance(started, datetime)
                      and started <= datetime.now(timezone.utc) - _LEASE
                      and owner.get("demo") is False),
        "decision_reason": (record.get("decision_reason") if record.get("status") == "processing"
                            and action == "refund" else None),
        "created_at": created.isoformat() if isinstance(created, datetime) else None,
        "message": record.get("message") if record.get("status") != "pending" else (
            "Refund needs verified payment. Handle cash or bank transfers manually in Orders."
            if action == "refund" and changes.get("expected_payment_method") in {"COD", "BANK_TRANSFER"}
            else "This older approval cannot be executed. Create a new action request."
            if not _valid_proposal(record) else
            "Action was not eligible when proposed; review the current state in Orders."
            if not _eligible_proposal(record) else "Waiting for your explicit decision."
        ),
        "result": record.get("result"),
    }


def list_owner_action_approvals(db, owner: dict, conversation_id: str) -> dict:
    """Only reveal proposals from this authenticated owner's selected chat."""
    owner_id = str(owner["_id"])
    rows = db.approval_requests.find(
        {"owner_id": owner_id, "conversation_id": conversation_id},
    ).sort([("created_at", -1), ("_id", -1)]).limit(100)
    return {"approvals": [_public(row, owner=owner) for row in rows]}


def _same_snapshot(changes: dict, order: dict) -> bool:
    request = order.get("return_request")
    return (order["status"] == changes["expected_status"]
            and order["payment_status"] == changes["expected_payment_status"]
            and order["payment_method"] == changes["expected_payment_method"]
            and order["total_cents"] == changes["expected_total_cents"]
            and (request["id"] if request else None) == changes["expected_return_request_id"]
            and (request["status"] if request else None) == changes["expected_return_request_status"])


def _payment_available(order: dict) -> None:
    settings = get_settings()
    if order["payment_method"] == "SANDBOX_CARD" and not settings.demo_mode:
        raise OwnerActionError("Local test card orders are disabled.", 409)
    if (order["payment_method"] == "SAFEPAY_SANDBOX"
            and not safepay_provider.ready(settings)):
        raise OwnerActionError("Safepay sandbox checkout is disabled.", 409)


def _result_order(order: dict, action: str) -> tuple[str, dict]:
    result = {
        "order_id": order["id"], "order_status": order["status"],
        "payment_status": order["payment_status"],
        "manual_provider_action_required": action == "refund" and
            order["payment_status"] == "REFUND_REQUIRES_MANUAL_ACTION",
    }
    if action == "ship":
        return "Order marked shipped in ShopSync. Book the courier separately.", result
    message = ("Local refund bookkeeping completed. Refund the payment manually in Safepay; "
               "the payment provider has not sent money back."
               if result["manual_provider_action_required"] else
               "Local test card refund recorded; no real payment was transferred.")
    return message, result


def _execute(record: dict, owner: dict, *, recovery: bool) -> tuple[str, dict]:
    engine = order_service.service_for_owner(owner)
    changes = record["proposed_changes"]
    target, action = record["target"], record["action_type"]
    if action == "price_change":
        product = engine.update_product_price(
            target, changes["new_price_cents"], changes["expected_price_cents"],
            actor="owner-chat", action_key=str(record["_id"]),
        )
        return ("Product price updated. Existing order item prices were not changed.", {
            "product_id": target, "price_cents": product["price_cents"],
        })

    order = engine.get_order(target)
    if not recovery and not _same_snapshot(changes, order):
        raise OwnerActionError("Order or return state changed since this proposal. Request a new approval.")
    if not recovery:
        # A committed SQLite action must remain recoverable by its durable
        # approval marker even if sandbox provider settings change later.
        _payment_available(order)
    if action == "ship":
        if not recovery and order["status"] != "CONFIRMED":
            raise OwnerActionError("Only a confirmed order can be marked shipped.")
        return _result_order(engine.mark_shipped(
            target, actor="owner-chat", action_key=str(record["_id"]), expected_snapshot=changes,
        ), action)

    if action != "refund":
        raise OwnerActionError("Unsupported action request.")
    if not recovery and order["status"] not in {"CONFIRMED", "SHIPPED"}:
        raise OwnerActionError("Only confirmed or shipped orders can request a refund.")
    # Cash/bank orders lack verified provider payment evidence. Leave those for
    # an owner-managed manual refund in Orders; never claim money was returned.
    if not recovery and ((order["payment_method"], order["payment_status"]) not in {
        ("SANDBOX_CARD", "PAID_SANDBOX"), ("SAFEPAY_SANDBOX", "PAID_SAFEPAY_TEST"),
    }):
        raise OwnerActionError("No verified paid card payment. Handle cash/bank refunds manually in Orders.")
    return _result_order(engine.execute_approved_refund(
        target, record["decision_reason"], expected_snapshot=changes,
        action_key=str(record["_id"]), policy=order_service.owner_order_policy(owner),
    ), action)


def _reference(approval_id: str) -> ObjectId:
    if not ObjectId.is_valid(approval_id):
        raise OwnerActionError("Approval request not found.", 404)
    return ObjectId(approval_id)


def decide_owner_action(db, owner: dict, approval_id: str,
                        decision: str, reason: str = "") -> dict:
    """Claim once, execute after owner approval, and persist a resumable outcome."""
    if owner.get("demo") is not False or owner.get("role") != "owner":
        raise OwnerActionError("Log in with the business owner account to decide actions.", 403)
    selector = {"_id": _reference(approval_id), "owner_id": str(owner["_id"])}
    record = db.approval_requests.find_one(selector)
    if not record:
        raise OwnerActionError("Approval request not found.", 404)
    if not _valid_proposal(record):
        raise OwnerActionError("This proposal cannot be executed. Create a new action request.")
    if decision not in {"approve", "reject"}:
        raise OwnerActionError("Choose Approve or Reject.", 400)
    if decision == "approve" and not _eligible_proposal(record):
        raise OwnerActionError("No verified eligible state for this action. Review the order in Orders.")
    if decision == "approve" and record["action_type"] == "refund" and not reason.strip():
        raise OwnerActionError("Give a reason before approving a refund.", 400)
    if (decision == "approve" and record["action_type"] == "refund"
            and record.get("decision_reason") is not None
            and record["decision_reason"] != reason.strip()):
        raise OwnerActionError("This refund was approved with a different reason.")

    status = record.get("status")
    if status in {"completed", "rejected", "failed"}:
        if ((status == "completed" and decision == "approve") or
                (status == "rejected" and decision == "reject")):
            return _public(record, owner=owner)
        raise OwnerActionError(f"This proposal has already been {status}.")

    now = datetime.now(timezone.utc)
    clean_reason = reason.strip()
    update = {"status": "processing", "processing_started_at": now,
              "decision_reason": clean_reason, "decision_at": now}
    if decision == "reject":
        updated = db.approval_requests.find_one_and_update(
            {**selector, "status": "pending"},
            {"$set": {"status": "rejected", "message": "Owner rejected the action.",
                      "decision_at": now}}, return_document=ReturnDocument.AFTER,
        )
        if updated:
            return _public(updated, owner=owner)
    else:
        updated = db.approval_requests.find_one_and_update(
            {**selector, "status": "pending"}, {"$set": update},
            return_document=ReturnDocument.AFTER,
        )
        if updated:
            return _finish_claim(db, owner, updated, recovery=False)

    # Another concurrent request may have claimed the proposal. Resume only
    # after its lease expires; never steal a live operation.
    current = db.approval_requests.find_one(selector)
    if current is None:
        raise OwnerActionError("Approval request not found.", 404)
    if current.get("status") != "processing":
        if ((current.get("status") == "completed" and decision == "approve") or
                (current.get("status") == "rejected" and decision == "reject")):
            return _public(current, owner=owner)
        raise OwnerActionError("This action has already received a different decision.")
    if decision != "approve" or current.get("decision_reason", "") != clean_reason:
        raise OwnerActionError("This approval is already being processed.")
    started = current.get("processing_started_at")
    if not isinstance(started, datetime):
        raise OwnerActionError("Action is processing. Refresh before retrying.")
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if started > now - _LEASE:
        raise OwnerActionError("Action is processing. Refresh before retrying.")
    renewed = db.approval_requests.find_one_and_update(
        {**selector, "status": "processing", "processing_started_at": current["processing_started_at"]},
        {"$set": {"processing_started_at": now}}, return_document=ReturnDocument.AFTER,
    )
    if not renewed:
        raise OwnerActionError("Action is processing. Refresh before retrying.")
    return _finish_claim(db, owner, renewed, recovery=True)


def _finish_claim(db, owner: dict, record: dict, *, recovery: bool) -> dict:
    selector = {"_id": record["_id"], "owner_id": str(owner["_id"]), "status": "processing"}
    try:
        message, result = _execute(record, owner, recovery=recovery)
    except (OwnerActionError, order_service.OrderError) as exc:
        error = str(exc)
        db.approval_requests.update_one(selector, {"$set": {"status": "failed", "message": error,
                                                            "finished_at": datetime.now(timezone.utc)}})
        raise OwnerActionError(error, getattr(exc, "status", 409)) from exc
    if record["action_type"] in {"ship", "refund"}:
        try:
            # UC-4 has committed the owner-approved action. Save a private
            # customer web status before declaring the approval completed.
            # If Mongo fails, retain this claim as processing: a leased retry
            # replays the keyed SQLite operation without shipping/refunding
            # twice and repairs the customer note.
            order = order_service.service_for_owner(owner).get_order(record["target"])
            storefront_order_confirmation.record_owner_order_action(
                db, owner, order, "ship" if record["action_type"] == "ship"
                else "return_decision",
            )
        except Exception as exc:
            raise OwnerActionError(
                "Action saved; customer status update needs a retry after the processing lease.", 503,
            ) from exc
    updated = db.approval_requests.find_one_and_update(
        selector, {"$set": {"status": "completed", "message": message, "result": result,
                            "finished_at": datetime.now(timezone.utc)}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise OwnerActionError("Action finished, but approval status could not be saved. Refresh and retry.", 503)
    return _public(updated, owner=owner)
