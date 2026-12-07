"""Durable, opt-in UC-3 WhatsApp text delivery from authenticated conversations.

Graph accepting a message is not customer delivery. For any ambiguous send
outcome the job is marked uncertain and never retried automatically, avoiding
duplicate customer messages. An interrupted in-flight job is likewise unsafe
to retry. Known pre-send connection failures and explicit 429s can retry.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken
from bson import ObjectId

from . import customer_service, integration_service
from ...infrastructure.integrations import whatsapp, whapi_sender


MAX_ATTEMPTS = 3
STALE_CLAIM = timedelta(seconds=90)
_NO_OWNER_ALERT = frozenset({
    # These queued bot replies were deliberately cancelled by an owner action
    # or by customer-data removal, not rejected by WhatsApp.
    "bot_reply_suppressed", "customer_agent_disabled", "customer_data_erasure",
    "conversation_changed", "source_message_missing",
})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _message_for_job(db, job: dict) -> tuple[dict | None, int | None, dict | None]:
    doc = db.conversations.find_one({"_id": job["conversation_id"],
                                     "owner_id": job["owner_id"], "channel": "whatsapp"})
    if doc is None:
        return None, None, None
    for idx, msg in enumerate(doc.get("messages", [])):
        if msg.get("id") == job["message_id"]:
            return doc, idx, msg
    return doc, None, None


def _set_source_status(db, job: dict, old: str, new: str, *, provider_id: str | None = None,
                       error_code: str | None = None,
                       accepted_at: datetime | None = None,
                       suppress_alert: bool = False) -> None:
    doc, idx, msg = _message_for_job(db, job)
    if idx is None or msg.get("delivery_status") != old:
        return
    values = {f"messages.{idx}.delivery_status": new}
    if provider_id:
        values[f"messages.{idx}.provider_message_id"] = provider_id
    if error_code and new in ("failed", "uncertain", "expired"):
        values[f"messages.{idx}.failure_reason"] = error_code
    if accepted_at is not None:
        values[f"messages.{idx}.accepted_at"] = customer_service._utc(accepted_at).isoformat()
    # An old failed receipt may arrive after a newer reply was confirmed
    # delivered. Keep its message-level failure, but do not reopen a resolved
    # owner alert or return a healthy newer conversation to human mode.
    newer_delivered = any(
        later.get("role") != "customer" and later.get("delivery_status") in ("delivered", "read")
        for later in doc.get("messages", [])[idx + 1:]
    )
    needs_attention = (not suppress_alert and not newer_delivered
                       and new in ("failed", "uncertain", "expired")
                       and error_code not in _NO_OWNER_ALERT)
    if needs_attention:
        values["updated_at"] = _now()
        values["delivery_attention"] = {
            "message_id": job["message_id"], "status": new,
            "reason": error_code or "whatsapp_delivery_unavailable",
            "at": _now().isoformat(),
        }
    # When a bot reply cannot be delivered, hand the conversation to the owner.
    # Preserve an existing human/complaint handover instead of replacing it.
    switch_to_human = needs_attention and msg["role"] == "assistant" and doc.get("mode") == "bot"
    if switch_to_human:
        values["mode"] = "human"
        values["handover_reason"] = "WhatsApp reply was not delivered; owner review needed"
    # Array elements are append-only. Index+ID+state preconditions ensure this
    # update cannot accidentally edit a different message across workers.
    query = {"_id": job["conversation_id"], "owner_id": job["owner_id"],
             f"messages.{idx}.id": job["message_id"],
             f"messages.{idx}.delivery_status": old}
    if switch_to_human:
        query["mode"] = "bot"
    result = db.conversations.update_one(query, {"$set": values})
    if switch_to_human and not result.modified_count:
        # An owner may have taken over between our read and write. Still
        # record the outcome, without overwriting their handover reason.
        query.pop("mode")
        for key in ("mode", "handover_reason"):
            values.pop(key, None)
        db.conversations.update_one(query, {"$set": values})


def _finish(db, job: dict, status: str, *, provider_id: str | None = None,
            error_code: str | None = None) -> None:
    finished_at = _now()
    values = {"status": status, "updated_at": finished_at}
    if provider_id is not None:
        values["provider_message_id"] = provider_id
    if error_code is not None:
        values["error_code"] = error_code  # fixed safe code, never a provider body
    if status == "accepted":
        values["accepted_at"] = finished_at
    update = {"$set": values}
    if status == "accepted":
        # A successful later attempt must not inherit an earlier retry reason
        # (for example, the first request's safe 429 error code).
        update["$unset"] = {"error_code": ""}
    updated = db.whatsapp_outbox.update_one({"_id": job["_id"], "status": "sending"}, update)
    if updated.modified_count:
        _set_source_status(db, job, "queued", status, provider_id=provider_id,
                           error_code=error_code,
                           accepted_at=finished_at if status == "accepted" else None)


def _retry_or_fail(db, job: dict, reason: str) -> None:
    attempts = job["attempts"] + 1
    if attempts >= MAX_ATTEMPTS:
        _finish(db, job, "failed", error_code=reason)
        return
    # Short bounded exponential delay, preserving the original 24h window.
    next_attempt = _now() + timedelta(seconds=min(60, 2 ** attempts))
    db.whatsapp_outbox.update_one({"_id": job["_id"], "status": "sending"},
                                  {"$set": {"status": "queued", "attempts": attempts,
                                            "next_attempt_at": next_attempt,
                                            "error_code": reason, "updated_at": _now()}})


def _recover_interrupted_jobs(db, now: datetime) -> None:
    for job in db.whatsapp_outbox.find({"status": "sending",
                                       "claimed_at": {"$lt": now - STALE_CLAIM}}).limit(25):
        # No way to know whether Meta accepted an in-flight message. The
        # conservative outcome is visible to the owner, with no blind replay.
        _finish(db, job, "uncertain", error_code="interrupted_send")


def _send_job(db, settings, job: dict) -> None:
    now = _now()
    claimed = db.whatsapp_outbox.update_one(
        {"_id": job["_id"], "status": "queued", "next_attempt_at": {"$lte": now}},
        {"$set": {"status": "sending", "claimed_at": now, "updated_at": now}},
    )
    if not claimed.modified_count:
        return
    doc, idx, msg = _message_for_job(db, job)
    if doc is None or msg is None or msg.get("delivery_status") != "queued":
        _finish(db, job, "failed", error_code="source_message_missing")
        return
    # Legacy jobs did not store a provider, so they continue to use Meta.
    # A queued job must never be sent through a different provider simply
    # because the owner has since switched their connection.
    provider = job.get("provider", "meta")
    if provider not in ("meta", "whapi") or doc.get("provider", "meta") != provider:
        _finish(db, job, "failed", error_code="conversation_changed")
        return
    if provider == "meta" and not getattr(settings, "whatsapp_live_enabled", False):
        _finish(db, job, "failed", error_code="meta_live_disabled")
        return
    if not customer_service._valid_recipient(job["recipient"]):
        _finish(db, job, "failed", error_code="invalid_recipient")
        return
    if (doc.get("phone_number_id") != job["phone_number_id"]
            or doc.get("customer_id") != job["recipient"]):
        _finish(db, job, "failed", error_code="conversation_changed")
        return
    if (now >= customer_service._utc(job["expires_at"])
            or not customer_service._can_reply(doc, now)):
        _finish(db, job, "expired", error_code="service_window_closed")
        return
    owner_key = job["owner_id"]
    owner = db.owners.find_one({"_id": ObjectId(owner_key) if ObjectId.is_valid(owner_key)
                                else owner_key})
    if (owner is None or owner.get("role") != "owner" or owner.get("demo") is not False):
        _finish(db, job, "failed", error_code="owner_unavailable")
        return
    if msg["role"] in ("assistant", "system") and not owner.get("agent_settings", {}).get("customer_commerce", False):
        _finish(db, job, "failed", error_code="customer_agent_disabled")
        return
    if msg["role"] == "assistant" and doc.get("mode") != "bot":
        _finish(db, job, "failed", error_code="bot_reply_suppressed")
        return
    connection = db.integration_connections.find_one({
        "owner_id": job["owner_id"],
        "channel": "whapi" if provider == "whapi" else "whatsapp",
        "phone_number_id": job["phone_number_id"],
        "status": "whapi_connected" if provider == "whapi" else "meta_read_verified",
    })
    if connection is None:
        _finish(db, job, "failed", error_code="verified_connection_unavailable")
        return
    expected_fingerprint = customer_service._connection_fingerprint(connection)
    if (job.get("connection_fingerprint") != expected_fingerprint
            or msg.get("connection_fingerprint") != expected_fingerprint):
        _finish(db, job, "failed", error_code="connection_replaced")
        return
    try:
        token = integration_service._fernet(settings).decrypt(
            connection["token_ciphertext"].encode("ascii")).decode("utf-8")
    except (integration_service.EncryptionUnavailable, InvalidToken,
            KeyError, UnicodeError, ValueError):
        _finish(db, job, "failed", error_code="encrypted_token_unavailable")
        return
    # Decryption/DB lookups can cross the window boundary after the first
    # eligibility check; make the final decision directly before HTTP POST.
    if (_now() >= customer_service._utc(job["expires_at"])
            or not customer_service._can_reply(doc)):
        _finish(db, job, "expired", error_code="service_window_closed")
        return
    # An owner may erase this chat while the worker was validating a queued
    # message. Do not submit text after the erasure marker has been written.
    if db.customer_erasure_tombstones.find_one({
            "_id": job["conversation_id"], "owner_id": job["owner_id"],
            "status": "erasing"}):
        _finish(db, job, "failed", error_code="customer_data_erasure")
        return
    if not db.integration_connections.find_one({
            "_id": connection["_id"],
            "owner_id": job["owner_id"],
            "channel": "whapi" if provider == "whapi" else "whatsapp",
            "token_ciphertext": connection["token_ciphertext"],
            "status": connection["status"],
            "phone_number_id": job["phone_number_id"],
            **({"whapi_channel_id": connection.get("whapi_channel_id")}
               if provider == "whapi" else {}),
    }):
        _finish(db, job, "failed", error_code="connection_replaced")
        return
    if provider == "whapi":
        try:
            provider_id = whapi_sender.send_text_message(
                access_token=token, recipient=job["recipient"], text=job["text"],
            )
        except whapi_sender.WhapiRateLimited:
            _retry_or_fail(db, job, "whapi_rate_limited")
        except whapi_sender.WhapiUnavailable:
            _retry_or_fail(db, job, "connect_failed_before_send")
        except whapi_sender.WhapiAccessDenied:
            db.integration_connections.update_one(
                {"_id": connection["_id"], "token_ciphertext": connection["token_ciphertext"]},
                {"$set": {"status": "needs_attention"}},
            )
            _finish(db, job, "failed", error_code="whapi_access_denied")
        except whapi_sender.WhapiRejected:
            _finish(db, job, "failed", error_code="whapi_rejected_message")
        except whapi_sender.WhapiOutcomeUncertain:
            _finish(db, job, "uncertain", error_code="whapi_outcome_unknown")
        else:
            _finish(db, job, "accepted", provider_id=provider_id)
            customer_service._apply_pending_receipt(
                db, job["owner_id"], provider_id, job["phone_number_id"], provider="whapi")
        return
    try:
        provider_id = whatsapp.send_text_message(
            version=settings.meta_graph_version, phone_number_id=job["phone_number_id"],
            access_token=token, recipient=job["recipient"], text=job["text"],
        )
    except whatsapp.MetaRateLimited:
        _retry_or_fail(db, job, "meta_rate_limited")
    except whatsapp.MetaUnavailable:
        _retry_or_fail(db, job, "connect_failed_before_send")
    except whatsapp.MetaAccessDenied:
        db.integration_connections.update_one(
            {"_id": connection["_id"], "token_ciphertext": connection["token_ciphertext"]},
            {"$set": {"status": "needs_attention"}},
        )
        _finish(db, job, "failed", error_code="meta_access_denied")
    except whatsapp.MetaRejected:
        _finish(db, job, "failed", error_code="meta_rejected_message")
    except whatsapp.MetaOutcomeUncertain:
        _finish(db, job, "uncertain", error_code="meta_outcome_unknown")
    else:
        _finish(db, job, "accepted", provider_id=provider_id)
        customer_service._apply_pending_receipt(db, job["owner_id"], provider_id,
                                                job["phone_number_id"])


def process_pending_messages(db, settings, *, limit: int = 25) -> int:
    """Drain bounded queued sends; call from a scheduled background thread.

    Returns the number of attempted jobs. Meta jobs need the Meta live switch;
    Whapi jobs need an authenticated owner connection and their own provider
    marker. Durable queued source messages survive process restarts and repair
    missing outbox records. Real startup enforces durable MongoDB.
    """
    meta_enabled = bool(getattr(settings, "whatsapp_live_enabled", False))
    whapi_source = {"channel": "whatsapp", "provider": "whapi",
                    "messages.delivery_status": "queued"}
    if (not meta_enabled and not db.conversations.find_one(whapi_source)
            and not db.whatsapp_outbox.find_one({"provider": "whapi",
                                                 "status": {"$in": ["queued", "sending"]}})):
        return 0
    from .order_engine.whatsapp_outbox import (
        bridge_due_order_notices, sync_order_notice_status,
    )
    limit = max(1, min(100, int(limit)))
    now = _now()
    order_attempts = bridge_due_order_notices(db, limit=limit) if meta_enabled else 0
    _recover_interrupted_jobs(db, now)
    source_query = ({"channel": "whatsapp", "messages.delivery_status": "queued"}
                    if meta_enabled else whapi_source)
    for doc in db.conversations.find(source_query).limit(limit * 4):
        customer_service._enqueue_live_messages(db, doc["owner_id"], doc["_id"])
        for message in doc.get("messages", []):
            if message.get("delivery_status") != "queued":
                continue
            job = db.whatsapp_outbox.find_one({
                "_id": f"wa:{doc['_id']}:{message['id']}", "owner_id": doc["owner_id"],
            })
            if job and job.get("status") in (
                "accepted", "sent", "delivered", "read", "failed", "expired", "uncertain"
            ):
                # Crash between committing the outbox and updating the inbox.
                _set_source_status(db, job, "queued", job["status"],
                                   provider_id=job.get("provider_message_id"),
                                   error_code=job.get("error_code"),
                                   accepted_at=job.get("accepted_at"))
    attempts = 0
    job_query = {"status": "queued", "next_attempt_at": {"$lte": now}}
    if not meta_enabled:
        job_query["provider"] = "whapi"
    for job in db.whatsapp_outbox.find(job_query).sort("created_at", 1).limit(limit):
        _send_job(db, settings, job)
        attempts += 1
    # Approved, consented storefront order templates use their own durable
    # queue; a free-form UC-3 reply still requires a signed 24h window.
    from .storefront_order_confirmation import process_pending_prompts
    template_attempts = process_pending_prompts(db, settings, limit=limit) if meta_enabled else 0
    if meta_enabled:
        sync_order_notice_status(db, limit=limit * 4)
    return order_attempts + attempts + template_attempts
