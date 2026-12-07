"""Authenticated Whapi.Cloud events for one owner-scoped linked-device channel.

Whapi callbacks are not Meta signed webhooks. The channel is chosen by its
allowlisted channel ID and authenticated with a private, per-connection custom
header before any customer message or receipt can affect local state. Order
template YES/NO processing belongs exclusively to the Meta signed route.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from datetime import datetime, timezone

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request

from ...application.services import customer_service
from ...application.services.integration_service import EncryptionUnavailable, _fernet
from ...core.config import get_settings
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/webhooks/whapi", tags=["UC-3: Whapi Webhook"])
logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 4 * 1024 * 1024
_MAX_TEXT_CHARS = 2000
_CHANNEL = re.compile(r"[A-Za-z0-9_-]{4,100}\Z")
_PHONE = re.compile(r"[1-9][0-9]{7,14}\Z")
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:/+=-]{1,180}\Z")
_CHAT_ID = re.compile(r"([1-9][0-9]{7,14})@s\.whatsapp\.net\Z")


async def _read_bounded(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Webhook payload too large")
        body.extend(chunk)
    return bytes(body)


def _when(value: object) -> datetime | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}", value):
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _authorize(request: Request, record: dict) -> None:
    provided = request.headers.getlist("x-shopsync-whapi-secret")
    if len(provided) != 1 or not 24 <= len(provided[0]) <= 512:
        raise HTTPException(status_code=403, detail="Invalid webhook credentials")
    try:
        cipher = record.get("webhook_secret_ciphertext")
        if not isinstance(cipher, str):
            raise ValueError("Missing encrypted webhook credential")
        expected = _fernet(get_settings()).decrypt(cipher.encode("ascii")).decode("utf-8")
    except (EncryptionUnavailable, InvalidToken, UnicodeError, ValueError):
        raise HTTPException(status_code=503, detail="Whapi connection needs attention") from None
    if not hmac.compare_digest(provided[0], expected):
        raise HTTPException(status_code=403, detail="Invalid webhook credentials")


def _valid_sender(message: dict) -> str | None:
    if message.get("from_me") is not False:
        return None
    customer = message.get("from")
    chat_id = message.get("chat_id")
    if not isinstance(customer, str) or not _PHONE.fullmatch(customer):
        return None
    # A group, channel, LID or mismatch must never become a private customer
    # profile by merely trusting its untyped `from` attribute.
    if not isinstance(chat_id, str) or _CHAT_ID.fullmatch(chat_id) is None:
        return None
    return customer if chat_id == f"{customer}@s.whatsapp.net" else None


def _content(message: dict) -> tuple[str, str | None]:
    kind = message.get("type")
    if kind == "text":
        text = message.get("text")
        body = text.get("body") if isinstance(text, dict) else None
        if not isinstance(body, str) or not body.strip():
            return "", "invalid_text"
        if len(body) > _MAX_TEXT_CHARS:
            return body[:_MAX_TEXT_CHARS], "oversized_text"
        return body, None
    # Never turn a quick-reply title or bare YES into a privileged order
    # decision. Unsupported media/button events are shown to the owner.
    if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,30}", kind):
        return "", kind
    return "", "unknown"


@router.post("")
async def receive_webhook(request: Request) -> dict[str, bool]:
    settings = get_settings()
    if getattr(request.app.state, "database", None) is None and not settings.mongodb_uri:
        raise HTTPException(status_code=503, detail="Whapi customer messaging is not configured")
    body = await _read_bounded(request)
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    channel_id = payload.get("channel_id")
    if not isinstance(channel_id, str) or not _CHANNEL.fullmatch(channel_id):
        raise HTTPException(status_code=400, detail="Missing channel identifier")

    db = await asyncio.to_thread(database_for_request, request)
    owner = await asyncio.to_thread(
        db.owners.find_one, {"singleton_key": "primary_owner", "role": "owner", "demo": False},
    )
    if owner is None:
        raise HTTPException(status_code=503, detail="Whapi owner is not configured")
    # Match the provider channel exactly once. A duplicate connection is
    # ambiguous, even if just one row belongs to the primary owner.
    matches = await asyncio.to_thread(
        lambda: list(db.integration_connections.find({
            "channel": "whapi", "status": "whapi_connected",
            "whapi_channel_id": channel_id,
        }).limit(2))
    )
    if len(matches) != 1 or matches[0].get("owner_id") != str(owner["_id"]):
        # Never reveal whether a given foreign channel exists under another
        # business. Do not process data from disconnected or old channels.
        raise HTTPException(status_code=403, detail="Invalid webhook credentials")
    connection = matches[0]
    _authorize(request, connection)
    phone_number_id = connection.get("phone_number_id")
    if not isinstance(phone_number_id, str) or not _PHONE.fullmatch(phone_number_id):
        raise HTTPException(status_code=503, detail="Whapi connection needs attention")
    event = payload.get("event")
    if not isinstance(event, dict):
        return {"accepted": True}
    if event.get("type") == "messages" and event.get("event") == "post":
        messages = payload.get("messages")
        if not isinstance(messages, list):
            raise HTTPException(status_code=400, detail="Invalid webhook payload")
        customer_message_processed = False
        for message in messages:
            if not isinstance(message, dict):
                continue
            customer = _valid_sender(message)
            event_id = message.get("id")
            if customer is None or not isinstance(event_id, str) or not _MESSAGE_ID.fullmatch(event_id):
                continue
            text, unsupported_type = _content(message)
            try:
                await asyncio.to_thread(
                    customer_service.receive_live_message, db, owner, customer,
                    text, event_id, phone_number_id=phone_number_id,
                    received_at=_when(message.get("timestamp")),
                    unsupported_type=unsupported_type, provider="whapi",
                )
                customer_message_processed = True
            except customer_service.ErasedMessageReplay:
                continue
            except Exception as exc:
                logger.error("Whapi inbound persistence failed: %s", type(exc).__name__)
                # Whapi will retry. Stable provider message IDs deduplicate
                # already-persisted events without sending a second reply.
                raise HTTPException(status_code=503, detail="Webhook processing temporarily unavailable") from None
        if customer_message_processed and connection.get("whapi_webhook_configured_at"):
            # Only a real, authenticated customer message proves this callback
            # reached ShopSync; provider setup alone cannot prove delivery.
            await asyncio.to_thread(db.integration_connections.update_one, {
                "_id": connection["_id"], "owner_id": str(owner["_id"]),
                "channel": "whapi", "status": "whapi_connected",
                "whapi_webhook_configured_at": connection["whapi_webhook_configured_at"],
                "webhook_secret_ciphertext": connection["webhook_secret_ciphertext"],
            }, {"$set": {"whapi_webhook_last_received_at": datetime.now(timezone.utc).isoformat()}})
    elif event.get("type") == "statuses" and event.get("event") == "post":
        statuses = payload.get("statuses")
        if not isinstance(statuses, list):
            raise HTTPException(status_code=400, detail="Invalid webhook payload")
        for receipt in statuses:
            if not isinstance(receipt, dict):
                continue
            message_id, state = receipt.get("id"), receipt.get("status")
            if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
                continue
            if state not in ("sent", "delivered", "read", "failed"):
                continue
            try:
                await asyncio.to_thread(
                    customer_service.record_delivery_status, db, str(owner["_id"]),
                    message_id, state, phone_number_id=phone_number_id,
                    received_at=_when(receipt.get("timestamp")), provider="whapi",
                )
            except Exception as exc:
                logger.error("Whapi receipt persistence failed: %s", type(exc).__name__)
                raise HTTPException(status_code=503, detail="Webhook processing temporarily unavailable") from None
    return {"accepted": True}
