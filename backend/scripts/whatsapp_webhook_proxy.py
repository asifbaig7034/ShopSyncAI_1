"""Temporary webhook-only origin for local Meta and Safepay test tunnels.

Run from the project root with::

    python -m uvicorn backend.scripts.whatsapp_webhook_proxy:app \
        --host 127.0.0.1 --port 8787 --no-access-log

Tunnel port 8787, never the owner API on port 8000. Keep the tunnel and this
proxy running only while testing. Meta's verify token is in the GET query, so
Uvicorn access logging must remain disabled when starting this process.
The Safepay path accepts only signed POST; the proxy preserves signed bytes.
Safepay's redirect destinations are read-only GET pages: they do not confirm
or modify an order's payment status.
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


WEBHOOK_PATH = "/api/webhooks/whatsapp"
SAFEPAY_WEBHOOK_PATH = "/api/webhooks/safepay"
SAFEPAY_RETURN_PATH = "/api/integrations/safepay/return"
SAFEPAY_CANCEL_PATH = "/api/integrations/safepay/cancel"
UPSTREAM = httpx.URL("http://127.0.0.1:8000" + WEBHOOK_PATH)
SAFEPAY_UPSTREAM = httpx.URL("http://127.0.0.1:8000" + SAFEPAY_WEBHOOK_PATH)
PUBLIC_SAFEPAY_GET_PATHS = (SAFEPAY_RETURN_PATH, SAFEPAY_CANCEL_PATH)
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024


def create_app(*, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    """Use a fixed loopback upstream; the public Host header has no authority."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.router.redirect_slashes = False

    @app.api_route(WEBHOOK_PATH, methods=["GET", "POST"])
    @app.api_route(SAFEPAY_WEBHOOK_PATH, methods=["POST"])
    @app.api_route(SAFEPAY_RETURN_PATH, methods=["GET"])
    @app.api_route(SAFEPAY_CANCEL_PATH, methods=["GET"])
    async def forward(request: Request) -> Response:
        # ASGI routers decode %XX before route matching. Keep encoded aliases
        # out so this truly is one public path, even for an unusual URL.
        path = request.scope.get("path")
        if (path not in (WEBHOOK_PATH, SAFEPAY_WEBHOOK_PATH, *PUBLIC_SAFEPAY_GET_PATHS)
                or request.scope.get("raw_path") != path.encode("ascii")):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if path == SAFEPAY_WEBHOOK_PATH and request.scope.get("query_string"):
            return JSONResponse({"detail": "Unexpected webhook query"}, status_code=400)
        if request.method == "GET":
            body = b""
            headers: dict[str, str] = {}
        else:
            lengths = request.headers.getlist("content-length")
            transfer_encoding = request.headers.getlist("transfer-encoding")
            if (len(lengths) > 1 or len(transfer_encoding) > 1
                    or (lengths and (not lengths[0].isdigit() or transfer_encoding))):
                return JSONResponse({"detail": "Invalid webhook framing"}, status_code=400)
            if lengths and int(lengths[0]) > MAX_BODY_BYTES:
                return JSONResponse({"detail": "Webhook payload too large"}, status_code=413)
            chunks = bytearray()
            async for chunk in request.stream():
                if len(chunks) + len(chunk) > MAX_BODY_BYTES:
                    return JSONResponse({"detail": "Webhook payload too large"}, status_code=413)
                chunks.extend(chunk)
            body = bytes(chunks)
            signature_name = ("x-hub-signature-256" if path == WEBHOOK_PATH
                              else "x-sfpy-signature")
            signatures = request.headers.getlist(signature_name)
            if len(signatures) != 1:
                return JSONResponse({"detail": "One webhook signature required"}, status_code=403)
            # Never forward Authorization, Cookie, Host or X-Forwarded-*.
            headers = {
                "content-type": "application/json",
                signature_name: signatures[0],
            }

        # Preserve the verification challenge query and signed POST body bytes.
        # The destination stays fixed regardless of the client-supplied URL.
        if path == WEBHOOK_PATH:
            upstream = UPSTREAM.copy_with(query=request.scope.get("query_string", b""))
        elif path == SAFEPAY_WEBHOOK_PATH:
            upstream = SAFEPAY_UPSTREAM
        else:
            # Redirect data is untrusted and cannot be payment proof. The
            # backend shows static guidance; no query or owner headers pass.
            upstream = httpx.URL("http://127.0.0.1:8000" + path)
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False,
                                         timeout=httpx.Timeout(10.0, connect=2.0)) as client:
                async with client.stream(request.method, upstream, content=body,
                                         headers=headers, follow_redirects=False) as result:
                    content = bytearray()
                    async for part in result.aiter_bytes():
                        if len(content) + len(part) > MAX_RESPONSE_BYTES:
                            return JSONResponse({"detail": "Invalid webhook response"}, status_code=502)
                        content.extend(part)
                    response_type = result.headers.get("content-type", "")
                    if not (response_type.startswith("application/json")
                            or response_type.startswith("text/plain")):
                        response_type = "text/plain; charset=utf-8"
                    return Response(bytes(content), status_code=result.status_code,
                                    headers={"Cache-Control": "no-store"},
                                    media_type=response_type)
        except httpx.RequestError:
            return JSONResponse({"detail": "Local FastAPI webhook unavailable"},
                                status_code=502)

    return app


app = create_app()
