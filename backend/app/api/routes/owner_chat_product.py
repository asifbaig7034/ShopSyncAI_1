"""Owner chat product photo publishing; no image bytes enter chat history."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ...application.orchestrator.chat_action_receipts import (
    ChatRequestConflict, fail as fail_chat_request, finish as finish_chat_request,
    record_direct, reserve as reserve_chat_request,
)
from ...application.services import order_service
from ...core.config import get_settings
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/owner/chat", tags=["UC-2: Owner Orchestrator Chat"])


class OwnerChatProductRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    price_cents: StrictInt = Field(ge=0, le=100_000_000)
    stock_qty: StrictInt = Field(ge=0, le=1_000_000)
    image_mime: Literal["image/jpeg", "image/png", "image/webp"]
    image_base64: str = Field(min_length=4, max_length=7_000_000)
    client_request_id: str = Field(min_length=8, max_length=100,
                                   pattern=r"^[A-Za-z0-9_-]+$")
    conversation_id: str | None = Field(default=None, min_length=1, max_length=100)


def _response(cid: str, product: dict) -> dict:
    return {
        "conversation_id": cid,
        "reply": f"Product {product['name']} published with its picture and "
                 f"unique ID {product['id']}. Price: "
                 f"{order_service.service.format_pkr(product['price_cents'])}; "
                 f"starting stock: {product['stock_qty']}. "
                 "Customers can see it in the shop after refreshing.",
        "product": product,
        "routed_agents": ["inventory_logistics"],
        "needs_clarification": False,
        "mode": "owner-command", "routing_seconds": 0.0,
        "warnings": [], "approval_request_id": None, "pending_review": None,
    }


@router.post("/products", status_code=201)
def publish_product_from_owner_chat(
    payload: OwnerChatProductRequest, request: Request,
    owner: dict = Depends(require_real_owner),
) -> dict:
    """Publish one complete owner-submitted product; an image alone is never live."""
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404,
                            detail="Local product photo publishing is unavailable.")
    owner_id = str(owner["_id"])
    try:
        content = base64.b64decode(payload.image_base64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise HTTPException(status_code=415, detail="Choose a valid product picture.") from exc
    if not content or len(content) > order_service.service.MEDIA_MAX_BYTES["image"]:
        raise HTTPException(status_code=413, detail="Product picture is empty or too large.")

    # The receipt stores only this digest. No raw photo or base64 text goes to
    # owner chat history, audit, trace, MongoDB or the customer conversation.
    name = " ".join(payload.name.split())
    if not name:
        raise HTTPException(status_code=400, detail="Enter a product name.")
    picture_hash = hashlib.sha256(content).hexdigest()
    fingerprint = hashlib.sha256(json.dumps([
        name, payload.price_cents, payload.stock_qty,
        payload.image_mime, picture_hash,
    ], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    request_marker = "owner-product-create:v1:" + fingerprint
    db = database_for_request(request)
    receipt_id = None
    try:
        receipt_id, stable_cid, previous = reserve_chat_request(
            db, owner_id, payload.conversation_id, request_marker,
            payload.client_request_id, review_agents=False,
        )
        if previous is not None:
            if not isinstance(previous.get("product"), dict):
                raise ChatRequestConflict("Product creation reference belongs to another chat action.")
            return previous
        product = order_service.service_for_owner(owner).create_product_with_image_from_owner_chat(
            name, payload.price_cents, payload.stock_qty,
            payload.image_mime, content, owner_id, payload.client_request_id,
        )["product"]
        response = _response(stable_cid, product)
        # Preserve the owner's exact decision in history, without the photo.
        history_message = (f"Publish product {name} with photo at "
                           f"{order_service.service.format_pkr(payload.price_cents)} "
                           f"and starting stock {payload.stock_qty}")
        record_direct(db, owner_id, response, history_message, payload.client_request_id)
        finish_chat_request(db, receipt_id, owner_id, response)
        return response
    except ChatRequestConflict as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except order_service.OrderError as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except Exception:
        fail_chat_request(db, receipt_id, owner_id)
        raise
