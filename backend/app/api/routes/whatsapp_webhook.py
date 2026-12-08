"""Authenticated inbound WhatsApp webhook for the one-brand owner account.

Meta authenticates the callback with a shared verification token (GET) and
signs each notification with the app secret (POST). A verified inbound
notification is persisted and queued by the customer service; this HTTP
request does not claim that an outbound message has reached a customer.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from ...application.services import customer_service, storefront_order_confirmation
from ...application.services.order_engine.whatsapp_outbox import register_verified_storefront_order
from ...core.config import get_settings
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/webhooks/whatsapp", tags=["UC-3: WhatsApp Webhook"])
logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 4 * 1024 * 1024
_MAX_TEXT_CHARS = 2000
_PHONE_ID = re.compile(r"[0-9]{8,20}\Z")
_BSUID = re.compile(r"[A-Z]{2}\.[A-Za-z0-9]{1,128}\Z")
_SIGNATURE = re.compile(r"sha256=([a-fA-F0-9]{64})\Z")
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:/+=-]{1,180}\Z")


def _secrets(request: Request) -> tuple[str, str]:
    settings = get_settings()
    verify_token = settings.whatsapp_verify_token.get_secret_value()
    app_secret = settings.whatsapp_app_secret.get_secret_value()
    if (not settings.whatsapp_live_enabled or len(verify_token) < 16 or len(app_secret) < 16
            or (getattr(request.app.state, "database", None) is None and not settings.mongodb_uri)):
        raise HTTPException(status_code=503, detail="WhatsApp customer messaging is not configured")
    return verify_token, app_secret


@router.get("")
def verify_webhook(request: Request) -> PlainTextResponse:
    """Meta callback subscription challenge, never an owner-authenticated UI API."""
    verify_token, _app_secret = _secrets(request)
    query = request.query_params
    mode, token, challenge = (query.getlist(name) for name in
                              ("hub.mode", "hub.verify_token", "hub.challenge"))
    if (len(mode) != 1 or mode[0] != "subscribe" or len(token) != 1
            or not hmac.compare_digest(token[0], verify_token)):
        raise HTTPException(status_code=403, detail="Webhook verification failed")
    if len(challenge) != 1 or not re.fullmatch(r"[0-9]{1,128}", challenge[0]):
        raise HTTPException(status_code=400, detail="Invalid webhook challenge")
    return PlainTextResponse(challenge[0])


async def _read_bounded(request: Request) -> bytes:
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Webhook payload too large")
        chunks.extend(chunk)
    return bytes(chunks)


def _signed(request: Request, body: bytes, app_secret: str) -> bool:
    values = request.headers.getlist("x-hub-signature-256")
    if len(values) != 1:
        return False
    match = _SIGNATURE.fullmatch(values[0])
    if not match:
        return False
    digest = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, match[1].lower())


def _time_of(message: dict) -> datetime | None:
    raw = message.get("timestamp")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,15}", raw):
        return None
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _customer_id(message: dict, contacts: object = None) -> str | None:
    # Some Meta accounts send a BSUID instead of a numeric WhatsApp user ID.
    # Preserve the original identifier for the provider to address; never
    # synthesize a phone number from a BSUID or use unvalidated usernames.
    sender = message.get("from")
    if isinstance(sender, str) and (_PHONE_ID.fullmatch(sender) or _BSUID.fullmatch(sender)):
        return sender
    sender = message.get("from_user_id")
    if isinstance(sender, str) and (_PHONE_ID.fullmatch(sender) or _BSUID.fullmatch(sender)):
        return sender
    # The business-scoped user ID can arrive only in contacts metadata. It is
    # safe to infer the recipient when that list has exactly one entry.
    if isinstance(contacts, list) and len(contacts) == 1 and isinstance(contacts[0], dict):
        sender = contacts[0].get("user_id")
        if isinstance(sender, str) and _BSUID.fullmatch(sender):
            return sender
    return None


def _text_and_type(message: dict) -> tuple[str, str | None]:
    kind = message.get("type")
    if kind == "text":
        text = message.get("text")
        text = text.get("body") if isinstance(text, dict) else None
        if not isinstance(text, str) or not text.strip():
            return "", "invalid_text"
        if len(text) > _MAX_TEXT_CHARS:
            return text[:_MAX_TEXT_CHARS], "oversized_text"
        return text, None
    # Media and interactive messages are retained as unsupported messages
    # and handed to an owner; never guess intent or process an order from them.
    return "", kind if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,30}", kind) else "unknown"


@router.post("")
async def receive_webhook(request: Request) -> dict[str, bool]:
    """Accept only signed messages addressed to this owner's saved number."""
    _verify_token, app_secret = _secrets(request)
    body = await _read_bounded(request)
    if not _signed(request, body, app_secret):
        raise HTTPException(status_code=403, detail="Invalid webhook signature")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    if payload.get("object") != "whatsapp_business_account":
        return {"accepted": True}

    db = await asyncio.to_thread(database_for_request, request)
    owner = None
    connection = None
    for entry in payload.get("entry", []) if isinstance(payload.get("entry"), list) else []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes", []) if isinstance(entry.get("changes"), list) else []:
            if not isinstance(change, dict) or change.get("field") != "messages":
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            messages = value.get("messages")
            statuses = value.get("statuses")
            if not isinstance(messages, list) and not isinstance(statuses, list):
                continue
            metadata = value.get("metadata")
            phone_number_id = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
            if not isinstance(phone_number_id, str) or not phone_number_id:
                continue
            if owner is None:
                owner = await asyncio.to_thread(
                    db.owners.find_one, {"singleton_key": "primary_owner", "role": "owner", "demo": False},
                )
                if owner is None:
                    raise HTTPException(status_code=503, detail="WhatsApp connection is not configured")
                connection = await asyncio.to_thread(
                    db.integration_connections.find_one,
                    {"owner_id": str(owner["_id"]), "channel": "whatsapp", "status": "meta_read_verified"},
                )
                if connection is None:
                    # The owner explicitly disconnected or needs to reconnect.
                    # Acknowledge signed callbacks without taking live action.
                    logger.info("WhatsApp notification ignored without a verified owner connection")
                    return {"accepted": True}
            if entry.get("id") != connection.get("waba_id") or phone_number_id != connection.get("phone_number_id"):
                continue
            for receipt in statuses if isinstance(statuses, list) else []:
                if not isinstance(receipt, dict):
                    continue
                wamid, state = receipt.get("id"), receipt.get("status")
                if not isinstance(wamid, str) or not _MESSAGE_ID.fullmatch(wamid):
                    continue
                if state not in ("sent", "delivered", "read", "failed"):
                    continue
                try:
                    options = {"phone_number_id": phone_number_id}
                    signed_at = _time_of(receipt)
                    if signed_at is not None:
                        options["received_at"] = signed_at
                    await asyncio.to_thread(
                        customer_service.record_delivery_status,
                        db, str(owner["_id"]), wamid, state, **options,
                    )
                    await asyncio.to_thread(
                        storefront_order_confirmation.record_template_receipt,
                        db, str(owner["_id"]), phone_number_id, wamid, state,
                    )
                except Exception as exc:
                    logger.error("WhatsApp delivery status persistence failed: %s", type(exc).__name__)
                    raise HTTPException(status_code=503, detail="Webhook processing temporarily unavailable") from None
            for message in messages if isinstance(messages, list) else []:
                if not isinstance(message, dict):
                    continue
                external_id = message.get("id")
                # When the event batches messages, one contacts entry does not
                # prove which missing sender belongs to each message.
                contacts = value.get("contacts") if len(messages) == 1 else None
                customer_id = _customer_id(message, contacts)
                if not isinstance(external_id, str) or not _MESSAGE_ID.fullmatch(external_id) or customer_id is None:
                    # Do not invent an idempotency key or outbound recipient.
                    logger.warning("WhatsApp inbound message skipped: missing supported ID or recipient")
                    continue
                text, unsupported_type = _text_and_type(message)
                button = message.get("button") if message.get("type") == "button" else None
                button_payload = button.get("payload") if isinstance(button, dict) else None
                decision_text = (button.get("text") if isinstance(button, dict)
                                 and isinstance(button.get("text"), str) else text)
                context = message.get("context")
                context_id = context.get("id") if isinstance(context, dict) else None
                if not isinstance(context_id, str) or not _MESSAGE_ID.fullmatch(context_id):
                    context_id = None
                received_at = _time_of(message)
                try:
                    # The callback is HMAC verified above. A raw website phone
                    # or an uncontextualized YES is never enough to book stock.
                    order_decision = await asyncio.to_thread(
                        storefront_order_confirmation.process_signed_decision,
                        db, owner, customer_id, phone_number_id, decision_text, external_id,
                        context_id=context_id, button_payload=button_payload,
                        received_at=received_at,
                    )
                    if order_decision:
                        reply, owner_review, utterance = order_decision
                        # A trusted quick reply is saved as an explicit YES/NO
                        # with its exact order reference in the owner inbox.
                        text, unsupported_type = utterance, None
                    await asyncio.to_thread(
                        customer_service.receive_live_message,
                        db, owner, customer_id, text, external_id,
                        phone_number_id=phone_number_id,
                        received_at=received_at, unsupported_type=unsupported_type,
                        **({"order_confirmation_reply": reply,
                            "order_confirmation_requires_owner": owner_review}
                           if order_decision else {}),
                    )
                    # The web checkout's contact phone alone cannot authorize
                    # later order notices. Link only after this signed YES has
                    # been persisted in the verified WhatsApp conversation;
                    # NO, a stale quote and owner handovers create no link.
                    if order_decision and re.fullmatch(r"YES [A-F0-9]{16}", utterance):
                        order_id = utterance.split(" ", 1)[1]
                        prompt = db.storefront_order_prompts.find_one({
                            "_id": order_id, "owner_id": str(owner["_id"]),
                            "decision_event": external_id,
                            "status": {"$in": ["confirmed", "risk_hold"]},
                        })
                        if prompt is not None:
                            await asyncio.to_thread(
                                register_verified_storefront_order,
                                db, owner, order_id, recipient=customer_id,
                                phone_number_id=phone_number_id,
                                external_id=external_id,
                            )
                except customer_service.ErasedMessageReplay:
                    # A previously erased message is a valid signed event, but
                    # retrying it must not restore a customer's deleted chat.
                    continue
                except Exception as exc:
                    logger.error("WhatsApp inbound persistence failed: %s", type(exc).__name__)
                    # Meta retries non-2xx; the service deduplicates message IDs
                    # even if an earlier message in this batch already committed.
                    raise HTTPException(status_code=503, detail="Webhook processing temporarily unavailable") from None
    return {"accepted": True}
