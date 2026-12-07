"""Single-brand catalogue backed by the UC-4 transactional order ledger."""

from __future__ import annotations

import os
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ...application.services import order_service, storefront_service
from ...core.config import get_settings
from ...core.security import _is_local_request, require_real_owner
from ...infrastructure.db.mongo import database_for_request
from ..schemas.orders import ProductIn, RestockIn


router = APIRouter(prefix="/api/products", tags=["UC-4: Products and Stock"])


def _call(owner: dict, operation: str, *args, **kwargs):
    try:
        engine = order_service.service_for_owner(owner)
        return getattr(engine, operation)(*args, **kwargs)
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("")
def list_products(owner: dict = Depends(require_real_owner)) -> list[dict]:
    return _call(owner, "product_list")


@router.post("", status_code=201)
def add_product(payload: ProductIn, owner: dict = Depends(require_real_owner)) -> dict:
    return _call(owner, "add_product", **payload.model_dump())


@router.delete("/{product_id}")
def remove_product(product_id: str, owner: dict = Depends(require_real_owner)) -> dict:
    return _call(owner, "remove_product", product_id)


@router.post("/{product_id}/media/{kind}")
async def upload_product_media(product_id: str, kind: str, request: Request,
                               owner: dict = Depends(require_real_owner)) -> dict:
    """Owner-only upload, one image/video at a time with no filename in the URL."""
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Local product media uploads are disabled.")
    engine = order_service.service_for_owner(owner)
    media_type = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if kind not in engine.MEDIA_TYPES or media_type not in engine.MEDIA_TYPES[kind]:
        raise HTTPException(status_code=415, detail="Use JPEG, PNG, WebP, MP4 or WebM for product media.")
    limit = engine.MEDIA_MAX_BYTES[kind]
    try:
        if int(request.headers.get("Content-Length", "0")) > limit:
            raise HTTPException(status_code=413, detail="Product media is too large.")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid media size.") from None
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail="Product media is too large.")
        content.extend(chunk)
    try:
        return engine.save_product_media(product_id, kind, media_type, bytes(content))
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/{product_id}/media/{kind}")
def view_product_media(product_id: str, kind: str, request: Request):
    """Show only media linked to an active product in the local storefront."""
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Local product media is disabled.")
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Local product media only.")
    owner = storefront_service._owner(database_for_request(request))
    if owner is None:
        raise HTTPException(status_code=404, detail="Product media not found.")
    try:
        path, media_type = order_service.service_for_owner(owner).product_media(product_id, kind)
        source = path.open("rb")
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Product media not found.") from exc
    size = os.fstat(source.fileno()).st_size
    start, end, status = 0, size - 1, 200
    requested = request.headers.get("Range")
    if requested:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested.strip()) if len(requested) <= 100 else None
        if not match or not any(match.groups()):
            source.close()
            raise HTTPException(status_code=416, detail="Unsupported byte range.",
                                headers={"Content-Range": f"bytes */{size}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(size - 1, int(last)) if last else size - 1
        else:
            start = max(0, size - int(last))
        if start >= size or end < start:
            source.close()
            raise HTTPException(status_code=416, detail="Byte range is out of bounds.",
                                headers={"Content-Range": f"bytes */{size}"})
        status = 206
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store",
               "X-Content-Type-Options": "nosniff", "Content-Length": str(end - start + 1)}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def stream():
        try:
            source.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = source.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            source.close()

    return StreamingResponse(stream(), status_code=status, media_type=media_type, headers=headers)


@router.post("/{product_id}/restock")
def restock(product_id: str, payload: RestockIn,
            owner: dict = Depends(require_real_owner)) -> dict:
    return _call(owner, "restock_product", product_id, payload.quantity)
