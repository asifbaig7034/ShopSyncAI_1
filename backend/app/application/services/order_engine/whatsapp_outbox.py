"""Bridge explicitly verified UC-4 order notices into UC-3's durable Meta sender.

The old SQLite outbox also contains simulator messages and has no ownership
metadata. Only rows with an order ID whose order was linked to a signed Meta
inbound are eligible. The actual POST, safe retries, and signed delivery receipts
remain in the existing owner-scoped Mongo WhatsApp outbox. A deterministic
message ID makes a crash between the two databases safe to replay.
"""

from __future__ import annotations

import re
import hashlib
from contextlib import closing
from datetime import datetime, timedelta, timezone

from bson import ObjectId

from .db import connect, transaction
from .. import customer_service


_ORDER_ID = re.compile(r"[A-F0-9]{16}\Z")
_PHONE = re.compile(r"[0-9]{8,15}\Z")
_NUMBER_ID = re.compile(r"[0-9]{1,30}\Z")
_LEASE = timedelta(seconds=90)
_JOB_STATUS = {
    "queued": "QUEUED", "sending": "QUEUED", "accepted": "ACCEPTED",
    "sent": "SENT", "delivered": "DELIVERED", "read": "READ",
    "failed": "FAILED", "uncertain": "UNCERTAIN", "expired": "EXPIRED",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def register_verified_order(database, owner: dict, order_id: str, *,
                            recipient: str, phone_number_id: str,
                            external_id: str) -> None:
    """Bind a live UC-4 order to the exact signed inbound that created it.

    Call only from the HMAC-verified Meta webhook after it has persisted the
    customer's inbound message. A browser-supplied phone or owner-entered
    number cannot authorize an order notification. Replays must preserve the
    initial owner, number, recipient and credential fingerprint.
    """
    if (not isinstance(order_id, str) or not _ORDER_ID.fullmatch(order_id)
            or not isinstance(recipient, str) or not _PHONE.fullmatch(recipient)
            or not isinstance(phone_number_id, str)
            or not _NUMBER_ID.fullmatch(phone_number_id)
            or not isinstance(external_id, str) or not 1 <= len(external_id) <= 180
            or owner.get("role") != "owner" or owner.get("demo") is not False):
        raise ValueError("Verified WhatsApp order identity is required")
    owner_id = str(owner["_id"])
    actual_owner = database.owners.find_one({
        "_id": owner["_id"], "singleton_key": "primary_owner", "role": "owner", "demo": False,
    })
    connection = database.integration_connections.find_one({
        "owner_id": owner_id, "channel": "whatsapp",
        "phone_number_id": phone_number_id, "status": "meta_read_verified",
    })
    if actual_owner is None or connection is None:
        raise ValueError("Verified WhatsApp owner and connection are required")
    cid = customer_service._id(owner_id, recipient, f"whatsapp:{phone_number_id}")
    inbound_id = customer_service._message_id(cid, external_id, "customer")
    fingerprint = customer_service._connection_fingerprint(connection)
    doc = database.conversations.find_one({
        "_id": cid, "owner_id": owner_id, "channel": "whatsapp",
        "phone_number_id": phone_number_id, "customer_id": recipient,
        "connection_fingerprint": fingerprint,
    })
    if (doc is None or not customer_service._can_reply(doc)
            or not any(msg.get("id") == inbound_id and msg.get("role") == "customer"
                       and msg.get("delivery_status") == "received"
                       for msg in doc.get("messages", []))):
        raise ValueError("A recent signed customer order message is required")
    with transaction() as sqlite:
        row = sqlite.execute(
            "SELECT o.channel,o.source_key,c.phone FROM orders o "
            "JOIN customers c ON c.id=o.customer_id WHERE o.id=?", (order_id,),
        ).fetchone()
        if (row is None or row["channel"] != "whatsapp" or row["phone"] != recipient
                or row["source_key"] != "chat:" + inbound_id):
            raise ValueError("The signed message does not own this order")
        sqlite.execute(
            "INSERT OR IGNORE INTO verified_whatsapp_orders "
            "(order_id,owner_id,phone_number_id,recipient,conversation_id,"
            "source_message_id,connection_fingerprint,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (order_id, owner_id, phone_number_id, recipient, cid, inbound_id,
             fingerprint, _stamp(_now())),
        )
        saved = sqlite.execute(
            "SELECT * FROM verified_whatsapp_orders WHERE order_id=?", (order_id,),
        ).fetchone()
        if any(saved[key] != value for key, value in (
            ("owner_id", owner_id), ("phone_number_id", phone_number_id),
            ("recipient", recipient), ("conversation_id", cid),
            ("source_message_id", inbound_id), ("connection_fingerprint", fingerprint),
        )):
            raise ValueError("The order belongs to a different verified connection")


def register_verified_storefront_order(database, owner: dict, order_id: str, *,
                                      recipient: str, phone_number_id: str,
                                      external_id: str) -> None:
    """Allow later owner notices only after an exact signed YES to a web quote.

    The prompt and its decision_event are supplied by the existing signed
    Meta webhook. Merely entering a phone in the web checkout creates no link.
    A NO, failed template, stale quote or different phone cannot authorize it.
    """
    if (not isinstance(order_id, str) or not _ORDER_ID.fullmatch(order_id)
            or not isinstance(recipient, str) or not _PHONE.fullmatch(recipient)
            or not isinstance(phone_number_id, str)
            or not _NUMBER_ID.fullmatch(phone_number_id)
            or not isinstance(external_id, str) or not 1 <= len(external_id) <= 180
            or owner.get("role") != "owner" or owner.get("demo") is not False):
        raise ValueError("Verified storefront order identity is required")
    owner_id = str(owner["_id"])
    actual_owner = database.owners.find_one({
        "_id": owner["_id"], "singleton_key": "primary_owner", "role": "owner", "demo": False,
    })
    connection = database.integration_connections.find_one({
        "owner_id": owner_id, "channel": "whatsapp",
        "phone_number_id": phone_number_id, "status": "meta_read_verified",
    })
    if actual_owner is None or connection is None:
        raise ValueError("Verified WhatsApp owner and connection are required")
    fingerprint = customer_service._connection_fingerprint(connection)
    prompt = database.storefront_order_prompts.find_one({
        "_id": order_id, "owner_id": owner_id,
        "recipient": recipient, "phone_number_id": phone_number_id,
        "connection_fingerprint": fingerprint, "opt_in": True,
        "decision": "YES", "decision_event": external_id,
        "status": {"$in": ["confirmed", "risk_hold"]},
    })
    if (prompt is None or not isinstance(prompt.get("provider_message_id"), str)
            or not prompt.get("provider_message_id")):
        raise ValueError("A signed affirmative order decision is required")
    cid = customer_service._id(owner_id, recipient, f"whatsapp:{phone_number_id}")
    inbound_id = customer_service._message_id(cid, external_id, "customer")
    doc = database.conversations.find_one({
        "_id": cid, "owner_id": owner_id, "channel": "whatsapp",
        "phone_number_id": phone_number_id, "customer_id": recipient,
        "connection_fingerprint": fingerprint,
    })
    if (doc is None or not customer_service._can_reply(doc)
            or not any(msg.get("id") == inbound_id and msg.get("role") == "customer"
                       and msg.get("delivery_status") == "received"
                       for msg in doc.get("messages", []))):
        raise ValueError("A recent signed YES message is required")
    with transaction() as sqlite:
        row = sqlite.execute(
            "SELECT o.channel,c.phone FROM orders o "
            "JOIN customers c ON c.id=o.customer_id WHERE o.id=?", (order_id,),
        ).fetchone()
        if row is None or row["channel"] != "storefront" or row["phone"] != recipient:
            raise ValueError("The signed YES does not own this storefront order")
        sqlite.execute(
            "INSERT OR IGNORE INTO verified_whatsapp_orders "
            "(order_id,owner_id,phone_number_id,recipient,conversation_id,"
            "source_message_id,connection_fingerprint,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (order_id, owner_id, phone_number_id, recipient, cid, inbound_id,
             fingerprint, _stamp(_now())),
        )
        saved = sqlite.execute(
            "SELECT * FROM verified_whatsapp_orders WHERE order_id=?", (order_id,),
        ).fetchone()
        if any(saved[key] != value for key, value in (
            ("owner_id", owner_id), ("phone_number_id", phone_number_id),
            ("recipient", recipient), ("conversation_id", cid),
            ("source_message_id", inbound_id), ("connection_fingerprint", fingerprint),
        )):
            raise ValueError("The order belongs to a different verified connection")


def queue_live_order_notice(database, owner: dict, order: dict, *,
                            event_key: str, text: str) -> bool:
    """Queue an idempotent owner status only for an already signed web order.

    Call only after the owner action committed and after the private web status
    has been recorded. Absent consent/link leaves that private status intact.
    Eligibility for an external send is checked again by the background worker.
    """
    order_id = order.get("id")
    if (owner.get("role") != "owner" or owner.get("demo") is not False
            or order.get("channel") != "storefront"
            or not isinstance(order_id, str) or not _ORDER_ID.fullmatch(order_id)
            or not isinstance(event_key, str)
            or not re.fullmatch(r"[a-z0-9_-]{1,100}", event_key)
            or not isinstance(text, str) or not 1 <= len(text) <= 2000):
        return False
    owner_id = str(owner["_id"])
    notice_id = hashlib.sha256(f"uc4-notice:{order_id}:{event_key}".encode()).hexdigest()[:16].upper()
    with transaction() as sqlite:
        row = sqlite.execute(
            "SELECT o.channel,c.phone,l.owner_id,l.recipient FROM orders o "
            "JOIN customers c ON c.id=o.customer_id "
            "JOIN verified_whatsapp_orders l ON l.order_id=o.id "
            "WHERE o.id=?", (order_id,),
        ).fetchone()
        if (row is None or row["channel"] != "storefront" or row["owner_id"] != owner_id
                or row["phone"] != row["recipient"]):
            return False
        prompt = database.storefront_order_prompts.find_one({
            "_id": order_id, "owner_id": owner_id, "recipient": row["recipient"],
            "opt_in": True,
        })
        if prompt is None:
            return False
        sqlite.execute(
            "INSERT OR IGNORE INTO outbox "
            "(id,phone,body,status,next_attempt_at,created_at,order_id) "
            "VALUES(?,?,?,?,?,?,?)",
            (notice_id, row["recipient"], text, "PENDING", _stamp(_now()),
             _stamp(_now()), order_id),
        )
        old = sqlite.execute("SELECT body,phone,order_id FROM outbox WHERE id=?",
                             (notice_id,)).fetchone()
        if (old["body"], old["phone"], old["order_id"]) != (text, row["recipient"], order_id):
            raise ValueError("Order notification replay does not match its original status")
    return True


def _attention(database, link: dict, message_id: str, reason: str) -> None:
    database.conversations.update_one({
        "_id": link["conversation_id"], "owner_id": link["owner_id"],
        "channel": "whatsapp", "customer_id": link["recipient"],
    }, {"$set": {"delivery_attention": {
        "message_id": message_id,
        "status": ("expired" if reason == "service_window_closed" else
                   "uncertain" if reason == "notification_identity_changed" else "failed"),
        "reason": reason,
        "at": _now().isoformat(),
    }, "updated_at": _now()}})


def _mark(notice: dict, status: str, reason: str | None = None) -> None:
    with transaction() as sqlite:
        sqlite.execute(
            "UPDATE outbox SET status=?,last_error=? WHERE id=? AND order_id=? "
            "AND status IN ('BRIDGING','PENDING','QUEUED','ACCEPTED','SENT')",
            (status, reason, notice["id"], notice["order_id"]),
        )


def _eligible(database, notice: dict, link: dict) -> tuple[dict | None, str | None]:
    if (not isinstance(notice.get("body"), str)
            or not 1 <= len(notice["body"]) <= 2000
            or notice.get("phone") != link["recipient"]):
        return None, "order_recipient_mismatch"
    owner_id = link["owner_id"]
    owner = database.owners.find_one({
        "_id": ObjectId(owner_id) if ObjectId.is_valid(owner_id) else owner_id,
        "singleton_key": "primary_owner", "role": "owner", "demo": False,
    })
    connection = database.integration_connections.find_one({
        "owner_id": owner_id, "channel": "whatsapp",
        "phone_number_id": link["phone_number_id"], "status": "meta_read_verified",
    })
    if (owner is None or connection is None or
            customer_service._connection_fingerprint(connection) != link["connection_fingerprint"]):
        return None, "verified_connection_unavailable"
    doc = database.conversations.find_one({
        "_id": link["conversation_id"], "owner_id": owner_id,
        "channel": "whatsapp", "phone_number_id": link["phone_number_id"],
        "customer_id": link["recipient"],
        "connection_fingerprint": link["connection_fingerprint"],
    })
    if doc is None:
        return None, "signed_conversation_unavailable"
    erasure = database.customer_erasure_tombstones.find_one({
        "_id": link["conversation_id"], "owner_id": owner_id,
    })
    if erasure and (erasure.get("status") == "erasing" or
                    link["source_message_id"] in (erasure.get("erased_inbound_ids") or ())):
        return None, "customer_data_erasure"
    if not any(msg.get("id") == link["source_message_id"] and msg.get("role") == "customer"
               for msg in doc.get("messages", [])):
        return None, "signed_message_unavailable"
    if not customer_service._can_reply(doc):
        return None, "service_window_closed"
    return doc, None


def _sync_notice(database, notice: dict, link: dict) -> bool:
    message_id = "uc4-order-" + notice["id"]
    job = database.whatsapp_outbox.find_one({
        "_id": f"wa:{link['conversation_id']}:{message_id}",
        "owner_id": link["owner_id"],
        "phone_number_id": link["phone_number_id"],
        "recipient": link["recipient"],
    })
    if job is None:
        return False
    if (job.get("text") != notice["body"] or
            job.get("connection_fingerprint") != link["connection_fingerprint"]):
        _mark(notice, "UNCERTAIN", "notification_identity_changed")
        _attention(database, link, message_id, "notification_identity_changed")
        return True
    status = _JOB_STATUS.get(job.get("status"))
    if status is None:
        return False
    with transaction() as sqlite:
        sqlite.execute(
            "UPDATE outbox SET status=?,attempts=?,provider_id=?,last_error=?,"
            "next_attempt_at=? "
            "WHERE id=? AND order_id=? "
            "AND (status IN ('BRIDGING','QUEUED','ACCEPTED','SENT','DELIVERED') "
            "OR (status='FAILED' AND provider_id IS NOT NULL))",
            # This SQLite lease protected only the handoff to Mongo. Once an
            # exact owner-scoped job exists, its own outbox controls delivery.
            # Clear the lease so a recovered PENDING row can be reconciled
            # immediately against that same job without sending again.
            (status, int(job.get("attempts", 0)), job.get("provider_message_id"),
             job.get("error_code"), _stamp(_now()), notice["id"], notice["order_id"]),
        )
    return True


def _claim_due(limit: int) -> list[dict]:
    due = _stamp(_now())
    lease = _stamp(_now() + _LEASE)
    claimed = []
    with transaction() as sqlite:
        for row in sqlite.execute(
            "SELECT o.*,l.owner_id,l.phone_number_id,l.recipient,l.conversation_id,"
            "l.source_message_id,l.connection_fingerprint FROM outbox o "
            "JOIN verified_whatsapp_orders l ON l.order_id=o.order_id "
            "JOIN orders ord ON ord.id=o.order_id "
            "AND ord.channel IN ('whatsapp','storefront') "
            "JOIN customers c ON c.id=ord.customer_id AND c.phone=o.phone "
            "WHERE o.status IN ('PENDING','BRIDGING') AND o.next_attempt_at<=? "
            "ORDER BY o.created_at,o.rowid LIMIT ?", (due, limit),
        ).fetchall():
            if sqlite.execute(
                "UPDATE outbox SET status='BRIDGING',next_attempt_at=? "
                "WHERE id=? AND order_id=? AND status IN ('PENDING','BRIDGING') "
                "AND next_attempt_at<=?", (lease, row["id"], row["order_id"], due),
            ).rowcount:
                claimed.append(dict(row))
    return claimed


def bridge_due_order_notices(database, *, limit: int = 25) -> int:
    """Bridge only signed, owner-scoped orders; local test notices never send."""
    # UC-3's sender may start before anyone has opened the UC-4 order ledger.
    from ..order_service import ensure_order_engine
    ensure_order_engine()
    limit = max(1, min(int(limit), 100))
    count = 0
    for notice in _claim_due(limit):
        count += 1
        link = notice  # joined owner and signed inbound fields
        message_id = "uc4-order-" + notice["id"]
        try:
            if _sync_notice(database, notice, link):
                continue  # Idempotent crash recovery; Meta may have accepted it.
            doc, reason = _eligible(database, notice, link)
            if reason is not None:
                _mark(notice, "EXPIRED" if reason == "service_window_closed" else "FAILED", reason)
                if reason != "customer_data_erasure":
                    _attention(database, link, message_id, reason)
                continue
            message = customer_service._live_message(message_id, "owner", notice["body"], doc)
            customer_service._append(database, link["owner_id"], link["conversation_id"], message)
            customer_service._enqueue_live_messages(database, link["owner_id"], link["conversation_id"])
            if not _sync_notice(database, notice, link):
                raise RuntimeError("Delivery handoff was not persisted")
        except customer_service.ConversationConflict as exc:
            if "message limit reached" in str(exc):
                _mark(notice, "FAILED", "conversation_capacity_reached")
                _attention(database, link, message_id, "conversation_capacity_reached")
                continue
            with transaction() as sqlite:
                sqlite.execute(
                    "UPDATE outbox SET status='PENDING',next_attempt_at=?,"
                    "last_error='notification_handoff_deferred' "
                    "WHERE id=? AND order_id=? AND status='BRIDGING'",
                    (_stamp(_now() + timedelta(seconds=5)), notice["id"], notice["order_id"]),
                )
        except Exception:
            # The database may have appended the message already. A retry uses
            # the same ID and never creates another provider submission.
            with transaction() as sqlite:
                sqlite.execute(
                    "UPDATE outbox SET status='PENDING',next_attempt_at=?,"
                    "last_error='notification_handoff_deferred' "
                    "WHERE id=? AND order_id=? AND status='BRIDGING'",
                    (_stamp(_now() + timedelta(seconds=5)), notice["id"], notice["order_id"]),
                )
    return count


def sync_order_notice_status(database, *, limit: int = 100) -> int:
    """Surface Meta acceptance, signed delivery receipt and failures in UC-4."""
    from ..order_service import ensure_order_engine
    ensure_order_engine()
    changed = 0
    with closing(connect()) as sqlite:
        rows = [dict(row) for row in sqlite.execute(
            "SELECT o.*,l.owner_id,l.phone_number_id,l.recipient,l.conversation_id,"
            "l.connection_fingerprint "
            "FROM outbox o JOIN verified_whatsapp_orders l ON l.order_id=o.order_id "
            "WHERE (o.status IN ('QUEUED','ACCEPTED','SENT','DELIVERED') "
            "OR (o.status='FAILED' AND o.provider_id IS NOT NULL)) "
            "ORDER BY o.created_at LIMIT ?", (max(1, min(int(limit), 200)),),
        )]
    for row in rows:
        if _sync_notice(database, row, row):
            changed += 1
    return changed
