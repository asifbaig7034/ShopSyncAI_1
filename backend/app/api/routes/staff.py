"""UC-1 invitation-only staff access; never resolves as an owner session."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response

from ...application.services import order_service, staff_service
from ...core.config import get_settings
from ...core.security import _is_local_request, require_real_owner
from ...infrastructure.db.mongo import database_for_request
from ...infrastructure.integrations.reset_email import smtp_configured
from ..schemas.orders import RestockIn
from ..schemas.staff import (
    InviteStaff, StaffLogin, StaffResetConfirm, StaffResetRequest, StaffSignup,
)


router = APIRouter(prefix="/api/staff", tags=["UC-1: Limited Staff"])
RESET_MESSAGE = "If an active staff account exists for that email, check your inbox for a recovery code."


def _local_only(request: Request) -> None:
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Local UC-1 staff prototype only.")


def _staff_only(request: Request, authorization: str | None = Header(default=None)) -> dict:
    _local_only(request)
    parts = (authorization or "").split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise HTTPException(status_code=401, detail="Staff login required.")
    staff = staff_service.staff_for_session(database_for_request(request), parts[1])
    if staff is None:
        raise HTTPException(status_code=401, detail="Staff login required.")
    return staff


def _inventory_staff(staff: dict = Depends(_staff_only)) -> dict:
    if "inventory" not in staff["permissions"]:
        raise HTTPException(status_code=403, detail="Inventory permission required.")
    return staff


def _orders_staff(staff: dict = Depends(_staff_only)) -> dict:
    if "orders" not in staff["permissions"]:
        raise HTTPException(status_code=403, detail="Orders permission required.")
    return staff


def _brand_owner(request: Request, staff: dict) -> dict:
    from bson import ObjectId

    owner_id = staff.get("owner_id", "")
    if not ObjectId.is_valid(owner_id):
        raise HTTPException(status_code=403, detail="Staff access is unavailable.")
    owner = database_for_request(request).owners.find_one({
        "_id": ObjectId(owner_id), "role": "owner", "demo": False,
    })
    if owner is None:
        raise HTTPException(status_code=403, detail="Staff access is unavailable.")
    return owner


def _engine(request: Request, staff: dict):
    return order_service.service_for_owner(_brand_owner(request, staff))


def _product(row: dict) -> dict:
    return {key: row[key] for key in ("id", "sku", "name", "stock_qty")}


def _order(row: dict) -> dict:
    return {key: row.get(key) for key in ("id", "status", "created_at")}


@router.post("/invitations", status_code=201)
def invite(payload: InviteStaff, request: Request, response: Response,
           owner: dict = Depends(require_real_owner)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return staff_service.invite_staff(database_for_request(request), owner,
                                          str(payload.email), payload.permissions)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("")
def staff_list(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    return {"items": staff_service.list_staff(database_for_request(request), owner)}


@router.post("/{staff_id}/deactivate")
def deactivate(staff_id: str, request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    staff = staff_service.deactivate_staff(database_for_request(request), owner, staff_id)
    if staff is None:
        raise HTTPException(status_code=404, detail="Staff account not found.")
    return staff


@router.post("/signup", status_code=201)
def signup(payload: StaffSignup, request: Request, response: Response) -> dict:
    _local_only(request)
    staff = staff_service.accept_invite(database_for_request(request), payload.invite_code,
                                        payload.name, str(payload.email), payload.password)
    if staff is None:
        raise HTTPException(status_code=400, detail="Invalid, expired or already used invitation.")
    response.headers["Cache-Control"] = "no-store"
    return staff_service.issue_staff_session(database_for_request(request), staff)


@router.post("/login")
def login(payload: StaffLogin, request: Request, response: Response) -> dict:
    _local_only(request)
    db = database_for_request(request)
    if not staff_service.reserve_staff_login_attempt(db, str(payload.email)):
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
    staff = staff_service.find_staff_by_password(db, str(payload.email), payload.password)
    if staff is None:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    staff_service.clear_staff_login_failures(db, str(payload.email))
    response.headers["Cache-Control"] = "no-store"
    return staff_service.issue_staff_session(db, staff)


@router.get("/me")
def me(staff: dict = Depends(_staff_only)) -> dict:
    return {"staff": staff_service.public_staff(staff)}


@router.post("/logout", status_code=204)
def logout(request: Request, _staff: dict = Depends(_staff_only),
           authorization: str = Header()) -> None:
    staff_service.revoke_staff_session(database_for_request(request), authorization.split(" ", 1)[1])


@router.post("/password-reset/request")
def reset_request(payload: StaffResetRequest, request: Request,
                  background_tasks: BackgroundTasks) -> dict:
    _local_only(request)
    settings = get_settings()
    if not smtp_configured(settings):
        raise HTTPException(status_code=503, detail="Password recovery is unavailable; configure mail delivery.")
    db = database_for_request(request)
    prepared = staff_service.prepare_staff_password_reset(db, str(payload.email))
    if prepared:
        staff_id, address, code = prepared
        background_tasks.add_task(staff_service.deliver_staff_reset, db, settings,
                                  staff_id, address, code)
    return {"message": RESET_MESSAGE}


@router.post("/password-reset/confirm")
def reset_confirm(payload: StaffResetConfirm, request: Request) -> dict:
    _local_only(request)
    if not staff_service.confirm_staff_reset(database_for_request(request),
                                             str(payload.email), payload.code, payload.password):
        raise HTTPException(status_code=400, detail="Invalid or expired recovery code. Request a new one.")
    return {"message": "Password changed. Log in with your new password."}


@router.get("/products")
def products(request: Request, staff: dict = Depends(_inventory_staff)) -> dict:
    return {"items": [_product(item) for item in _engine(request, staff).product_list()]}


@router.post("/products/{product_id}/restock")
def restock(product_id: str, payload: RestockIn, request: Request,
            staff: dict = Depends(_inventory_staff)) -> dict:
    try:
        result = _engine(request, staff).restock_product(product_id, payload.quantity,
                                                        actor=f"staff:{staff['_id']}")
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return _product(result)


@router.get("/orders")
def orders(request: Request, staff: dict = Depends(_orders_staff)) -> dict:
    return {"items": [_order(item) for item in _engine(request, staff).list_orders()]}


@router.post("/orders/{order_id}/ship")
def ship(order_id: str, request: Request, staff: dict = Depends(_orders_staff)) -> dict:
    try:
        result = _engine(request, staff).mark_shipped(order_id, actor=f"staff:{staff['_id']}")
    except order_service.OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return {**_order(result), "shipped_at": result.get("shipped_at")}
