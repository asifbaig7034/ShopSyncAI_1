"""Safepay Checkout SANDBOX signed callback; never accepts browser redirects."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ...application.services import order_service
from ...application.services.order_engine import service as order_engine
from ...core.config import get_settings
from ...infrastructure.integrations import safepay


router = APIRouter(tags=["UC-4: Safepay test checkout"])
MAX_WEBHOOK_BYTES = 128 * 1024


@router.post("/api/webhooks/safepay")
async def safepay_webhook(request: Request) -> dict:
    """HMAC verification precedes all JSON parsing and order mutations."""
    settings = get_settings()
    if not safepay.ready(settings):
        raise HTTPException(status_code=404, detail="Safepay test webhook is disabled.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Safepay webhook requires JSON.")
    signatures = request.headers.getlist("x-sfpy-signature")
    if len(signatures) != 1:
        raise HTTPException(status_code=403, detail="Invalid Safepay webhook signature.")
    try:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > MAX_WEBHOOK_BYTES:
                raise HTTPException(status_code=413, detail="Safepay webhook is too large.")
        event = safepay.verify_webhook(
            bytes(raw), signatures[0],
            settings.safepay_sandbox_webhook_secret.get_secret_value(),
        )
    except safepay.SafepayError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if event is None:
        # A signed event that is not an allowed success does not change money.
        return {"ok": True, "ignored": True}
    order_service.ensure_order_engine()
    try:
        return order_engine.record_safepay_webhook(
            event, settings.safepay_sandbox_api_key.get_secret_value().strip(),
        )
    except order_engine.OrderError as exc:
        # No order, tracker, amount or key is disclosed by the public route.
        raise HTTPException(status_code=exc.status, detail="Safepay test payment could not be matched.") from exc
