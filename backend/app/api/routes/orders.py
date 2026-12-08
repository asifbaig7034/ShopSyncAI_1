"""UC-4 owner order lifecycle; customer-facing commands remain in UC-3.

All endpoints use a UC-1 real owner session. No separate password, live
WhatsApp webhook or background sender is exposed by this router.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse

from ...application.services import order_service, storefront_order_confirmation
from ...core.config import get_settings
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request
from ...infrastructure.integrations import safepay as safepay_provider
from ..schemas.orders import ChatIn, DecisionIn, DraftIn, EditDraftIn, InspectionIn, ReturnIn, SandboxPaymentIn


router = APIRouter(tags=["UC-4: Manage Orders"])


def _call(owner: dict, operation: str, *args, **kwargs):
    try:
        engine = order_service.service_for_owner(owner)
        if operation in ("confirm", "decide_risk", "request_return"):
            kwargs["policy"] = order_service.owner_order_policy(owner)
        return getattr(engine, operation)(*args, **kwargs)
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


def _sandbox_only() -> None:
    """This test-only capability is never offered when demo mode is off."""
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Local payment sandbox is disabled.")


def _existing_sandbox_only(owner: dict, order_id: str) -> None:
    """Do not advance older test orders after the local demo is disabled."""
    method = _call(owner, "get_order", order_id)["payment_method"]
    if not get_settings().demo_mode and method == "SANDBOX_CARD":
        _sandbox_only()
    if method == "SAFEPAY_SANDBOX" and not safepay_provider.ready(get_settings()):
        raise HTTPException(status_code=404, detail="Safepay test checkout is disabled.")


def _safepay_only() -> None:
    if not safepay_provider.ready(get_settings()):
        raise HTTPException(status_code=503, detail="Safepay sandbox is not ready. Configure test keys and webhook secret privately.")


@router.get("/api/integrations/safepay/status")
def safepay_status(owner: dict = Depends(require_real_owner)) -> dict:
    settings = get_settings()
    ready = bool(safepay_provider.ready(settings))
    if ready:
        try:
            safepay_provider.validate_return_urls(settings)
        except safepay_provider.SafepayError:
            ready = False
    return {"enabled": bool(settings.demo_mode and settings.safepay_sandbox_enabled),
            "ready": ready}


@router.get("/api/integrations/safepay/return", response_class=PlainTextResponse)
def safepay_return() -> str:
    return "Safepay sandbox checkout returned. Open the original ShopSync AI owner tab and refresh Orders. Only a signed webhook can confirm payment."


@router.get("/api/integrations/safepay/cancel", response_class=PlainTextResponse)
def safepay_cancel() -> str:
    return "Safepay sandbox checkout closed. Open the original ShopSync AI owner tab and refresh Orders. Confirm payment status before retrying."


@router.get("/api/orders")
def orders(owner: dict = Depends(require_real_owner)) -> list[dict]:
    return _call(owner, "list_orders")


@router.post("/api/orders/drafts", status_code=201)
def draft(payload: DraftIn, owner: dict = Depends(require_real_owner)) -> dict:
    if payload.payment_method == "SANDBOX_CARD":
        _sandbox_only()
    elif payload.payment_method == "SAFEPAY_SANDBOX":
        _safepay_only()
    return _call(owner, "create_draft", **payload.model_dump())


@router.get("/api/orders/{order_id}")
def order(order_id: str, owner: dict = Depends(require_real_owner)) -> dict:
    return _call(owner, "get_order", order_id)


@router.patch("/api/orders/{order_id}/draft")
def edit_draft(order_id: str, payload: EditDraftIn,
               owner: dict = Depends(require_real_owner)) -> dict:
    if payload.payment_method == "SANDBOX_CARD":
        _sandbox_only()
    elif payload.payment_method == "SAFEPAY_SANDBOX":
        _safepay_only()
    if payload.payment_method is None:
        _existing_sandbox_only(owner, order_id)
    return _call(owner, "edit_draft", order_id,
                 [item.model_dump() for item in payload.items],
                 payload.delivery_address, payload.payment_method)


@router.post("/api/orders/{order_id}/confirm")
def confirm(order_id: str, owner: dict = Depends(require_real_owner)) -> dict:
    _existing_sandbox_only(owner, order_id)
    current = _call(owner, "get_order", order_id)
    if current.get("channel") == "storefront" and current.get("status") == "DRAFT":
        # Only a matching signed WhatsApp reply or session-bound browser
        # checkout can confirm this customer-created draft. A subsequent risk
        # hold has its separate owner decision endpoint.
        raise HTTPException(status_code=409,
            detail="This customer must confirm the storefront order in their own checkout first.")
    return _call(owner, "confirm", order_id)


@router.post("/api/orders/{order_id}/sandbox-payment")
def sandbox_payment(order_id: str, payload: SandboxPaymentIn,
                    owner: dict = Depends(require_real_owner)) -> dict:
    """Record a fictional result; this cannot charge a card or call a gateway."""
    _sandbox_only()
    return _call(owner, "simulate_payment", order_id, payload.outcome, payload.attempt_key)


@router.post("/api/orders/{order_id}/safepay-checkout")
def safepay_checkout(order_id: str, owner: dict = Depends(require_real_owner)) -> dict:
    """A real Safepay *test* tracker, never a payment confirmation."""
    _safepay_only()
    settings = get_settings()
    try:
        safepay_provider.validate_return_urls(settings)
        tracker = _call(
            owner, "prepare_safepay_checkout", order_id,
            lambda **data: safepay_provider.create_tracker(settings=settings, **data),
        )
        auth_token = safepay_provider.create_auth_token(settings=settings)
        url = safepay_provider.checkout_url(
            tracker=tracker, auth_token=auth_token, order_id=order_id, settings=settings,
        )
    except safepay_provider.SafepayError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"checkout_url": url, "order": _call(owner, "get_order", order_id)}


@router.post("/api/orders/{order_id}/safepay-reconcile")
def safepay_reconcile(order_id: str, owner: dict = Depends(require_real_owner)) -> dict:
    """Safely cancel a pending test checkout only after provider terminal proof.

    A failed card attempt is retryable; a successful tracker still requires a
    signed payment.succeeded webhook and cannot be cancelled here.
    """
    _safepay_only()
    pending = _call(owner, "pending_safepay_checkout", order_id)
    try:
        state = safepay_provider.fetch_tracker_state(
            tracker=pending["tracker"], order_id=order_id,
            amount_cents=pending["amount_cents"], settings=get_settings(),
        )
    except safepay_provider.SafepayError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return _call(owner, "reconcile_terminal_safepay_checkout",
                 order_id, pending["tracker"], state)


@router.post("/api/orders/{order_id}/risk-decision")
def risk_decision(order_id: str, payload: DecisionIn, request: Request,
                  owner: dict = Depends(require_real_owner)) -> dict:
    _existing_sandbox_only(owner, order_id)
    order = _call(owner, "decide_risk", order_id, payload.approve, payload.reason)
    if order.get("channel") == "storefront":
        try:
            storefront_order_confirmation.record_owner_decision(
                database_for_request(request), owner, order,
            )
        except Exception as exc:
            # UC-4 has already committed the risk decision. A repeated owner
            # request can safely repair the web-status notification.
            raise HTTPException(status_code=503,
                detail="Order decision saved; customer status update needs a retry") from exc
    return order


def _record_customer_status(request: Request, owner: dict, order: dict, action: str) -> dict:
    if order.get("channel") != "storefront":
        return order
    try:
        storefront_order_confirmation.record_owner_order_action(
            database_for_request(request), owner, order, action,
        )
    except Exception as exc:
        # SQLite already committed the owner action. The same endpoint is
        # replay-safe and repairs a failed private Mongo status note.
        raise HTTPException(status_code=503,
            detail="Order action saved; customer status update needs a retry") from exc
    return order


@router.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, request: Request,
           owner: dict = Depends(require_real_owner)) -> dict:
    return _record_customer_status(request, owner, _call(owner, "cancel", order_id), "cancel")


@router.post("/api/orders/{order_id}/ship")
def ship(order_id: str, request: Request,
         owner: dict = Depends(require_real_owner)) -> dict:
    _existing_sandbox_only(owner, order_id)
    return _record_customer_status(request, owner, _call(owner, "mark_shipped", order_id), "ship")


@router.post("/api/orders/{order_id}/returns", status_code=201)
def return_request(order_id: str, payload: ReturnIn, request: Request,
                   owner: dict = Depends(require_real_owner)) -> dict:
    return _record_customer_status(request, owner,
        _call(owner, "request_return", order_id, payload.kind, payload.reason), "return_request")


@router.post("/api/returns/{request_id}/decision")
def return_decision(request_id: str, payload: DecisionIn, request: Request,
                    owner: dict = Depends(require_real_owner)) -> dict:
    return _record_customer_status(request, owner,
        _call(owner, "decide_return", request_id, payload.approve, payload.reason), "return_decision")


@router.post("/api/returns/{request_id}/inspect")
def inspect_return(request_id: str, payload: InspectionIn, request: Request,
                   owner: dict = Depends(require_real_owner)) -> dict:
    return _record_customer_status(request, owner,
        _call(owner, "receive_return", request_id, payload.accept, payload.reason), "return_inspect")


@router.post("/api/chat/simulate")
def simulate(payload: ChatIn, owner: dict = Depends(require_real_owner)) -> dict:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Local customer simulator is disabled.")
    try:
        reply = order_service.process_customer_command(
            owner, payload.message_id, payload.phone, payload.text, payload.name
        )
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return {"reply": reply}


@router.get("/api/finance")
def finance(owner: dict = Depends(require_real_owner)) -> dict:
    return _call(owner, "financial_summary")


@router.get("/api/audit")
def audit(owner: dict = Depends(require_real_owner)) -> list[dict]:
    return _call(owner, "audit_log")


@router.get("/api/notifications")
def notifications(owner: dict = Depends(require_real_owner)) -> list[dict]:
    """Read UC-4 order notice statuses without message/recipient contents."""
    return _call(owner, "list_notifications")
