"""Local customer storefront with private enquiries and explicit UC-4 checkout."""

from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from ...application.services import storefront_service as shop
from ...application.services import storefront_accounts as accounts
from ...application.services import storefront_reviews as reviews
from ...application.services import storefront_assistant as assistant
from ...application.services import storefront_order_actions as order_actions
from ...application.services import storefront_browser_checkout as browser_checkout
from ...application.services import storefront_order_confirmation as confirmation
from ...core.config import get_settings
from ...infrastructure.integrations.reset_email import smtp_configured
from ..schemas.account import PasswordResetRequest, PasswordResetConfirm
from ...core.security import _is_local_request
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/storefront", tags=["UC-3: Local Customer Storefront"])


def _local_demo(request: Request) -> None:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Local customer storefront is disabled")
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Local customer storefront only")


def _persistent_accounts_only(request: Request) -> None:
    # The default mongomock fallback loses account/history on restart. The
    # injected test database is explicitly controlled and survives each test.
    if request.app.state.database is None and not get_settings().mongodb_uri:
        raise HTTPException(status_code=503, detail="Customer sign-in needs persistent MongoDB. Set MONGODB_URI and restart the backend.")


def _token(authorization: str | None) -> str:
    parts = (authorization or "").split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise HTTPException(status_code=401, detail="Customer sign-in required")
    return parts[1]


def _account(request: Request, authorization: str | None = Header(default=None)) -> dict:
    _local_demo(request)
    _persistent_accounts_only(request)
    account = accounts.account_for_token(database_for_request(request), _token(authorization))
    if account is None:
        raise HTTPException(status_code=401, detail="Customer session expired; sign in again")
    return account


def _guest(request: Request, authorization: str | None = Header(default=None)) -> dict:
    _local_demo(request)
    token = _token(authorization)
    db = database_for_request(request)
    guest = accounts.account_for_token(db, token) or shop.guest_for_token(db, token)
    if guest is None:
        raise HTTPException(status_code=401, detail="Customer session expired; sign in again")
    return guest


def _raise_storefront_error(exc: shop.StorefrontError) -> None:
    if isinstance(exc, shop.StorefrontUnavailable):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, shop.GuestSessionInvalid):
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    raise HTTPException(status_code=409, detail=str(exc)) from exc


class CustomerMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    external_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message cannot be blank")
        return value.strip()


class CustomerAssistantMessage(CustomerMessage):
    # Questions and complaints are private to signed-in customer accounts.
    kind: Literal["query", "complaint"] = "query"


class RequestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: str = Field(min_length=1, max_length=80)
    quantity: int = Field(ge=1, le=10)


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[RequestItem] = Field(min_length=1, max_length=5)
    note: str = Field(default="", max_length=250)
    # Customer-supplied contact details are for owner review; they do not
    # establish identity, create a delivery booking, or initiate payment.
    contact_phone: str | None = Field(default=None, min_length=7, max_length=25,
                                      pattern=r"^\+?[0-9][0-9 ()-]{6,24}$")
    delivery_address: str | None = Field(default=None, min_length=5, max_length=240)
    payment_preference: Literal["cash_on_delivery", "bank_transfer"] | None = None
    whatsapp_confirmation_opt_in: bool = False
    external_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("contact_phone", mode="before")
    @classmethod
    def strip_contact_phone(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @field_validator("contact_phone")
    @classmethod
    def valid_contact_phone(cls, value: str | None) -> str | None:
        if value is not None and not 8 <= sum(char.isdigit() for char in value) <= 15:
            raise ValueError("Enter a phone number with 8 to 15 digits")
        return value

    @field_validator("delivery_address")
    @classmethod
    def safe_delivery_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip()
        if len(clean) < 5 or any(ord(char) < 32 or ord(char) == 127 for char in clean):
            raise ValueError("Enter a delivery address on one line")
        return clean


class BrowserCheckoutDraft(BaseModel):
    """An explicit, session-bound checkout quote; no Meta opt-in is implied."""
    model_config = ConfigDict(extra="forbid")
    items: list[RequestItem] = Field(min_length=1, max_length=5)
    contact_phone: str = Field(pattern=r"^\+?[1-9][0-9]{7,14}$")
    delivery_address: str = Field(min_length=5, max_length=240)
    payment_preference: Literal["cash_on_delivery", "bank_transfer"]
    note: str = Field(default="", max_length=250)
    external_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("delivery_address")
    @classmethod
    def safe_address(cls, value: str) -> str:
        clean = value.strip()
        if len(clean) < 5 or any(ord(char) < 32 or ord(char) == 127 for char in clean):
            raise ValueError("Enter a delivery address on one line")
        return clean


class CustomerReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["RETURN", "REFUND"]
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value: str) -> str:
        clean = " ".join(value.split())
        if len(clean) < 3:
            raise ValueError("Tell us why you need a return or refund")
        return clean


class ReplaceCustomerDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[RequestItem] = Field(min_length=1, max_length=5)
    delivery_address: str = Field(min_length=5, max_length=240)
    payment_preference: Literal["cash_on_delivery", "bank_transfer"]
    note: str = Field(default="", max_length=250)
    external_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    # Consent is per request. Editing requires a new template and an explicit
    # new checkbox; the original customer opt-in is never silently recycled.
    whatsapp_confirmation_opt_in: Literal[True]

    @field_validator("delivery_address")
    @classmethod
    def safe_address(cls, value: str) -> str:
        clean = value.strip()
        if len(clean) < 5 or any(ord(char) < 32 or ord(char) == 127 for char in clean):
            raise ValueError("Enter a delivery address on one line")
        return clean


class CustomerSignup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=80)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if len(value.strip()) < 2:
            raise ValueError("Enter your name")
        return value.strip()


class CustomerLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ProductReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stars: int = Field(strict=True, ge=1, le=5)
    comment: str = Field(min_length=1, max_length=500)

    @field_validator("comment")
    @classmethod
    def public_comment(cls, value: str) -> str:
        clean = " ".join(value.split())
        if not clean or len(clean) > 500:
            raise ValueError("Write a review up to 500 characters")
        # Comments are public. Do not accidentally publish a customer's
        # contact information on every visitor's product page.
        if ("@" in clean or re.search(r"(?<!\w)\+?\d(?:[\s().-]*\d){8,14}(?!\w)", clean)
                or re.search(r"(?i)(?<![a-z0-9])(?:[0-9a-f]{16}|[0-9a-f]{24}|[0-9a-f]{32})(?![a-z0-9])", clean)):
            raise ValueError("Do not include an email, phone number or order ID in a public review")
        return clean


@router.get("")
def catalog(request: Request) -> dict:
    _local_demo(request)
    try:
        return shop.public_catalog(database_for_request(request))
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)


@router.get("/products/{product_id}/reviews")
def product_reviews(product_id: str, request: Request,
                    limit: int = Query(default=20, ge=1, le=50),
                    offset: int = Query(default=0, ge=0),
                    authorization: str | None = Header(default=None)) -> dict:
    _local_demo(request)
    db = database_for_request(request)
    account = None
    if authorization:
        try:
            account = accounts.account_for_token(db, _token(authorization))
        except HTTPException:
            pass  # Public reviews stay readable even if an optional session expired.
    try:
        return reviews.public_reviews(db, product_id, account, limit=limit, offset=offset)
    except reviews.ReviewProductUnavailable as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)


@router.post("/products/{product_id}/reviews")
def post_product_review(product_id: str, payload: ProductReview, request: Request,
                        account: dict = Depends(_account)) -> dict:
    try:
        return reviews.save_review(database_for_request(request), account,
                                   product_id, payload.stars, payload.comment)
    except reviews.ReviewProductUnavailable as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)


@router.delete("/products/{product_id}/reviews/me")
def withdraw_product_review(product_id: str, request: Request,
                            account: dict = Depends(_account)) -> dict:
    try:
        return reviews.delete_review(database_for_request(request), account, product_id)
    except reviews.ReviewProductUnavailable as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)


@router.post("/accounts/signup", status_code=status.HTTP_201_CREATED)
def signup(payload: CustomerSignup, request: Request) -> dict:
    _local_demo(request)
    _persistent_accounts_only(request)
    db = database_for_request(request)
    owner = shop._owner(db)
    if owner is None:
        raise HTTPException(status_code=503, detail="Owner has not set up this shop yet")
    try:
        account = accounts.register_account(db, owner, payload.name, str(payload.email), payload.password)
    except accounts.AccountAlreadyExists as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return accounts.issue_session(db, account)


@router.post("/accounts/login")
def login(payload: CustomerLogin, request: Request) -> dict:
    _local_demo(request)
    _persistent_accounts_only(request)
    db = database_for_request(request)
    owner = shop._owner(db)
    if owner is None:
        raise HTTPException(status_code=503, detail="Owner has not set up this shop yet")
    peer = request.client.host if request.client else "unknown"
    if not accounts.reserve_login_attempt(db, owner, str(payload.email), peer):
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again later.")
    account = accounts.authenticate_account(db, owner, str(payload.email), payload.password)
    if account is None:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    accounts.clear_login_attempts(db, owner, str(payload.email), peer)
    return accounts.issue_session(db, account)


@router.post('/accounts/password-reset/request')
def request_customer_password_reset(payload: PasswordResetRequest,request: Request,background_tasks: BackgroundTasks) -> dict:
    _local_demo(request);_persistent_accounts_only(request)
    settings=get_settings()
    if not smtp_configured(settings):raise HTTPException(status_code=503,detail='Password recovery is unavailable; configure mail delivery.')
    db=database_for_request(request);owner=shop._owner(db)
    if owner is None:raise HTTPException(status_code=503,detail='Owner has not set up this shop yet')
    peer=request.client.host if request.client else 'unknown'
    if not accounts.reserve_login_attempt(db,owner,'reset-request:'+str(payload.email),peer):
        raise HTTPException(status_code=429,detail='Too many recovery requests. Try again later.')
    prepared=accounts.prepare_password_reset(db,owner,str(payload.email))
    if prepared:background_tasks.add_task(accounts.deliver_password_reset,db,settings,*prepared)
    return {'message':'If a customer account uses that email, check your inbox for a recovery code.'}


@router.post('/accounts/password-reset/confirm')
def confirm_customer_password_reset(payload: PasswordResetConfirm,request: Request) -> dict:
    _local_demo(request);_persistent_accounts_only(request)
    db=database_for_request(request);owner=shop._owner(db)
    if owner is None:raise HTTPException(status_code=503,detail='Owner has not set up this shop yet')
    peer=request.client.host if request.client else 'unknown'
    if not accounts.reserve_login_attempt(db,owner,'reset-confirm:'+str(payload.email),peer):
        raise HTTPException(status_code=429,detail='Too many recovery attempts. Try again later.')
    if not accounts.confirm_password_reset(db,owner,str(payload.email),payload.code,payload.password):
        raise HTTPException(status_code=400,detail='Invalid or expired recovery code. Request a new one.')
    accounts.clear_login_attempts(db,owner,str(payload.email),peer)
    return {'message':'Password changed. Sign in with your new customer password.'}


@router.get("/accounts/me")
def current_account(account: dict = Depends(_account)) -> dict:
    return {key: account[key] for key in ("customer_id", "customer_name", "email", "expires_at")}


@router.post("/accounts/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, _customer: dict = Depends(_account),
           authorization: str | None = Header(default=None)) -> None:
    accounts.revoke_session(database_for_request(request), _token(authorization))


@router.post("/sessions", status_code=201)
def start_session(request: Request) -> dict:
    _local_demo(request)
    try:
        return shop.create_guest_session(database_for_request(request))
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)


@router.post("/sessions/logout", status_code=status.HTTP_204_NO_CONTENT)
def end_visitor_session(request: Request,
                        authorization: str | None = Header(default=None)) -> None:
    _local_demo(request)
    # A guest token alone can revoke that guest. An account token is not a
    # guest token and must keep using the protected account logout endpoint.
    if not shop.revoke_guest_session(database_for_request(request), _token(authorization)):
        raise HTTPException(status_code=401, detail="Visitor session has expired")


@router.get("/conversation")
def conversation(request: Request, guest: dict = Depends(_guest)) -> dict:
    return {"conversation": shop.public_thread(database_for_request(request), guest)}


@router.post("/assistant/messages")
def assistant_message(payload: CustomerAssistantMessage, request: Request,
                      account: dict = Depends(_account)) -> dict:
    try:
        return assistant.send(database_for_request(request), account, payload.text,
                              payload.external_id, kind=payload.kind)
    except assistant.AssistantUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except shop.customer_service.ConversationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/messages")
def message(payload: CustomerMessage, request: Request, account: dict = Depends(_account)) -> dict:
    # Legacy endpoint remains for signed-in callers; visitor sessions can
    # submit cart requests but may not send private customer questions.
    try:
        return {"conversation": shop.send_message(database_for_request(request), account,
                                                   payload.text, payload.external_id)}
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)
    except shop.customer_service.ConversationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/order-requests")
def order_request(payload: OrderRequest, request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        db = database_for_request(request)
        thread = shop.request_order(
            db, guest, [item.model_dump() for item in payload.items],
            payload.note, payload.external_id,
            contact_phone=payload.contact_phone,
            delivery_address=payload.delivery_address,
            payment_preference=payload.payment_preference,
            whatsapp_confirmation_opt_in=payload.whatsapp_confirmation_opt_in,
        )
        # Base the result on the persisted, session-bound draft. Meta may
        # become unavailable between checking settings and saving the request.
        prompt = (db.storefront_order_prompts.find_one({
            "owner_id": guest["owner_id"], "customer_id": guest["customer_id"],
            "request_key": confirmation.source_key(guest["owner_id"], guest["customer_id"],
                                                   payload.external_id), "opt_in": True,
        }) if payload.whatsapp_confirmation_opt_in else None)
        can_send_template = bool(prompt and confirmation._request_saved(db, prompt))
        return {"conversation": thread,
                "checkout_mode": "whatsapp" if can_send_template else "contact_request"}
    except shop.StorefrontError as exc:
        _raise_storefront_error(exc)
    except shop.customer_service.ConversationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/checkout/drafts", status_code=status.HTTP_201_CREATED)
def browser_checkout_draft(payload: BrowserCheckoutDraft, request: Request,
                           guest: dict = Depends(_guest)) -> dict:
    """Quote the cart to this private guest/account session; no stock is booked."""
    try:
        return browser_checkout.create_draft(
            database_for_request(request), guest,
            [item.model_dump() for item in payload.items], payload.contact_phone,
            payload.delivery_address, payload.payment_preference,
            payload.external_id, payload.note,
        )
    except browser_checkout.BrowserCheckoutError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.post("/checkout/{order_id}/confirm")
def browser_checkout_confirm(order_id: str, request: Request,
                             guest: dict = Depends(_guest)) -> dict:
    """Explicit customer confirmation; only above-threshold risk waits for owner."""
    try:
        return browser_checkout.confirm(database_for_request(request), guest, order_id)
    except browser_checkout.BrowserCheckoutError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except order_actions.OrderActionError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


def _raise_order_error(exc: order_actions.OrderActionError) -> None:
    raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/orders")
def customer_orders(request: Request, guest: dict = Depends(_guest)) -> dict:
    """List only this customer session's WhatsApp and browser UC-4 orders."""
    try:
        return {"orders": order_actions.list_orders(database_for_request(request), guest)}
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)


@router.get("/orders/{order_id}")
def customer_order(order_id: str, request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        return {"order": order_actions.get_order(database_for_request(request), guest, order_id)}
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)


@router.post("/orders/{order_id}/cancel")
def cancel_customer_order(order_id: str, request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        return {"order": order_actions.cancel_order(database_for_request(request), guest, order_id)}
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)


@router.post("/orders/{order_id}/discard")
def discard_customer_draft(order_id: str, request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        return {"order": order_actions.discard_draft(database_for_request(request), guest, order_id)}
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)


@router.post("/orders/{order_id}/returns")
def customer_return_request(order_id: str, payload: CustomerReturnRequest,
                            request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        return {"order": order_actions.request_return(
            database_for_request(request), guest, order_id, payload.kind, payload.reason,
        )}
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)


@router.patch("/orders/{order_id}/draft")
def replace_customer_draft(order_id: str, payload: ReplaceCustomerDraft,
                           request: Request, guest: dict = Depends(_guest)) -> dict:
    try:
        return order_actions.replace_draft(
            database_for_request(request), guest, order_id,
            items=[item.model_dump() for item in payload.items],
            delivery_address=payload.delivery_address,
            payment_preference=payload.payment_preference,
            external_id=payload.external_id, note=payload.note,
            whatsapp_confirmation_opt_in=payload.whatsapp_confirmation_opt_in,
        )
    except order_actions.OrderActionError as exc:
        _raise_order_error(exc)
