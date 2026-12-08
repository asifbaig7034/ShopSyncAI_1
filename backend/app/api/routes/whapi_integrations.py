"""Owner-only Whapi.Cloud channel registration, independent from Meta."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ...application.services.integration_service import EncryptionUnavailable
from ...application.services.whapi_integration_service import (
    NoWhapiConnection, WhapiAccessDenied, WhapiInvalidWebhookUrl,
    WhapiNotAuthorized, WhapiOwnershipConflict, WhapiUnavailable,
    configure_whapi_webhook, connect_whapi, disconnect_whapi,
    verify_whapi, whapi_status, whapi_webhook_status,
)
from ...core.config import get_settings
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/integrations/whapi", tags=["UC-3: Whapi.Cloud"])


class WhapiStatus(BaseModel):
    status: Literal["not_connected", "whapi_connected", "needs_attention"]
    whapi_channel_id: str | None = None
    phone_number_id: str | None = None
    verified_at: str | None = None


class WhapiConnected(WhapiStatus):
    webhook_secret: str


@router.get("", response_model=WhapiStatus)
def status(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    return whapi_status(database_for_request(request), str(owner["_id"]), get_settings())


@router.get("/readiness")
def readiness(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    settings = get_settings()
    db = database_for_request(request)
    owner_id = str(owner["_id"])
    connection = whapi_status(db, owner_id, settings)
    webhook = whapi_webhook_status(db, owner_id)
    return {
        "persistent_database_configured": bool(settings.mongodb_uri),
        "verified_connection": connection["status"] == "whapi_connected",
        "public_webhook_verified": webhook["delivery_verified"],
        "webhook_path": "/api/webhooks/whapi",
    }


@router.get("/webhook")
def webhook_status(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    return whapi_webhook_status(database_for_request(request), str(owner["_id"]))


@router.post("/webhook")
async def configure_webhook(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    if not get_settings().mongodb_uri:
        raise HTTPException(status_code=503, detail="Configure a persistent MONGODB_URI first.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise HTTPException(status_code=413, detail="Webhook setup request is too large.")
        raw.extend(chunk)
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError):
        data = None
    if (not isinstance(data, dict) or set(data) != {"webhook_url"}
            or not isinstance(data["webhook_url"], str)):
        raise HTTPException(status_code=422, detail="Enter a public HTTPS backend webhook URL.")
    try:
        return configure_whapi_webhook(database_for_request(request), str(owner["_id"]),
                                       get_settings(), webhook_url=data["webhook_url"])
    except WhapiInvalidWebhookUrl as exc:
        raise HTTPException(status_code=422, detail="Enter a public HTTPS URL ending /api/webhooks/whapi, without credentials or a query string.") from exc
    except NoWhapiConnection as exc:
        raise HTTPException(status_code=409, detail="Connect and verify your Whapi channel first.") from exc
    except EncryptionUnavailable as exc:
        raise HTTPException(status_code=503, detail="Configure the server integration encryption key.") from exc
    except WhapiAccessDenied as exc:
        raise HTTPException(status_code=400, detail="Whapi rejected the saved channel token; reconnect your channel.") from exc
    except WhapiUnavailable as exc:
        raise HTTPException(status_code=502, detail="Whapi webhook registration could not be confirmed. Check your channel and try again.") from exc


@router.post("/connect", response_model=WhapiConnected)
async def connect(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    settings = get_settings()
    if not settings.mongodb_uri:
        raise HTTPException(status_code=503, detail="Configure a persistent MONGODB_URI before connecting live Whapi messaging.")
    # Validation errors can echo the submitted `input` even for SecretStr.
    # Parse a bounded request ourselves to ensure no credential reflection.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16 * 1024:
            raise HTTPException(status_code=413, detail="Whapi request is too large.")
        raw.extend(chunk)
    try:
        payload = json.loads(raw)
    except (UnicodeError, ValueError):
        payload = None
    access_token = payload.get("access_token") if isinstance(payload, dict) else None
    if (not isinstance(payload, dict) or set(payload) != {"access_token"}
            or not isinstance(access_token, str) or len(access_token) < 16
            or len(access_token) > 4096 or not access_token.isascii()
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in access_token)):
        raise HTTPException(status_code=422, detail="Enter a valid Whapi channel token.")
    try:
        return connect_whapi(database_for_request(request), str(owner["_id"]), settings,
                             access_token=access_token)
    except EncryptionUnavailable as exc:
        raise HTTPException(status_code=503, detail="Configure the server integration encryption key.") from exc
    except WhapiAccessDenied as exc:
        raise HTTPException(status_code=400, detail="Whapi rejected this channel token.") from exc
    except WhapiNotAuthorized as exc:
        raise HTTPException(status_code=409, detail="Pair the channel with your WhatsApp phone in Whapi first, then retry.") from exc
    except WhapiOwnershipConflict as exc:
        raise HTTPException(status_code=409, detail="Another ShopSync owner already connected this Whapi channel or phone number.") from exc
    except WhapiUnavailable as exc:
        raise HTTPException(status_code=502, detail="Could not verify the Whapi channel. No credentials were saved.") from exc


@router.post("/verify", response_model=WhapiStatus)
def verify(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    try:
        return verify_whapi(database_for_request(request), str(owner["_id"]), get_settings())
    except EncryptionUnavailable as exc:
        raise HTTPException(status_code=503, detail="Configure the server integration encryption key.") from exc
    except NoWhapiConnection as exc:
        raise HTTPException(status_code=404, detail="No Whapi channel is saved for this owner.") from exc
    except WhapiUnavailable as exc:
        raise HTTPException(status_code=502, detail="Whapi health could not be reached. Saved credentials were not changed.") from exc


@router.delete("", response_model=WhapiStatus)
def disconnect(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    return disconnect_whapi(database_for_request(request), str(owner["_id"]))
