"""UC-1 owner signup and login for the local single-brand prototype."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from ...application.services.account_service import (
    SettingsUpdateConflict, SignupUnavailable, authenticate_owner, confirm_password_reset, deliver_password_reset,
    issue_session, list_settings_audit, notify_password_changed, prepare_password_reset, public_owner,
    public_owner_settings, register_owner, revoke_session, update_owner_settings,
)
from ...application.services.account_credentials import change_owner_password
from ...application.services.login_protection import (
    clear_login_attempts, clear_login_attempts_for_email, reserve_login_attempt,
)
from ...core.config import get_settings
from ...core.security import _is_local_request, require_owner, require_real_owner
from ...infrastructure.db.mongo import database_for_request
from ...infrastructure.integrations.reset_email import smtp_configured
from ..schemas.account import (
    AuthResponse, OwnerInfo, OwnerLogin, OwnerSettingsResponse, OwnerSettingsUpdate, OwnerSignup,
    PasswordResetConfirm, PasswordResetRequest,
)


router = APIRouter(prefix="/api/account", tags=["UC-1: Owner Account"])
RESET_REQUEST_MESSAGE = "If an owner account exists for that email, check your inbox for a recovery code."


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


def _local_auth_only(request: Request) -> None:
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="Local UC-1 account prototype only.")


def _persistent_account_storage(request: Request) -> None:
    """Never promise a saved owner account in the disposable demo database.

    Tests inject an isolated database explicitly; a normal running app must
    configure MongoDB so signup, sessions and settings survive a restart.
    """
    if request.app.state.database is None and not get_settings().mongodb_uri:
        raise HTTPException(
            status_code=503,
            detail="Owner account and settings require persistent MongoDB. Set MONGODB_URI and restart the backend.",
        )


@router.get('/signup-status')
def signup_status(request: Request) -> dict[str,bool]:
    _local_auth_only(request);_persistent_account_storage(request)
    db=database_for_request(request)
    return {'signup_available':not bool(db.owners.find_one({'role':'owner','demo':False},{'_id':1}))}


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: OwnerSignup, request: Request) -> AuthResponse:
    _local_auth_only(request)
    _persistent_account_storage(request)
    db = database_for_request(request)
    try:
        owner = register_owner(db, payload)
    except SignupUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return AuthResponse.model_validate(issue_session(db, owner))


@router.post("/login", response_model=AuthResponse)
def login(payload: OwnerLogin, request: Request) -> AuthResponse:
    _local_auth_only(request)
    _persistent_account_storage(request)
    db = database_for_request(request)
    # Reserve before Argon2 so repeatedly guessing either a known or unknown
    # account cannot force unlimited expensive password checks.
    peer = request.client.host if request.client else "unknown"
    if not reserve_login_attempt(db, str(payload.email), peer):
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again later.")
    owner = authenticate_owner(db, payload)
    if owner is None:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    result = issue_session(db, owner)
    clear_login_attempts(db, str(payload.email), peer)
    return AuthResponse.model_validate(result)


@router.post("/password-reset/request")
def password_reset_request(payload: PasswordResetRequest, request: Request,
                           background_tasks: BackgroundTasks) -> dict[str, str]:
    _local_auth_only(request)
    _persistent_account_storage(request)
    settings = get_settings()
    if not smtp_configured(settings):
        raise HTTPException(status_code=503, detail="Password recovery is unavailable; configure mail delivery.")
    db = database_for_request(request)
    prepared = prepare_password_reset(db, str(payload.email))
    if prepared is not None:
        owner_id, address, code = prepared
        background_tasks.add_task(deliver_password_reset, db, settings, owner_id, address, code)
    return {"message": RESET_REQUEST_MESSAGE}


@router.post("/password-reset/confirm")
def password_reset_confirm(payload: PasswordResetConfirm, request: Request,
                           background_tasks: BackgroundTasks) -> dict[str, str]:
    _local_auth_only(request)
    _persistent_account_storage(request)
    db = database_for_request(request)
    if not confirm_password_reset(db, payload):
        raise HTTPException(status_code=400, detail="Invalid or expired recovery code. Request a new one.")
    clear_login_attempts_for_email(db, str(payload.email))
    settings = get_settings()
    if smtp_configured(settings):
        background_tasks.add_task(notify_password_changed, settings, str(payload.email))
    return {"message": "Password changed. Log in with your new password."}


@router.post("/password/change")
def password_change(payload: PasswordChange, request: Request,
                    background_tasks: BackgroundTasks,
                    owner: dict = Depends(require_real_owner)) -> dict[str, str]:
    """Change the password only after confirming the current owner password."""
    _persistent_account_storage(request)
    db = database_for_request(request)
    if not change_owner_password(db, owner,
                                 payload.current_password, payload.new_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect or could not be changed.")
    clear_login_attempts_for_email(db, str(owner["email"]))
    settings = get_settings()
    if smtp_configured(settings):
        background_tasks.add_task(notify_password_changed, settings, str(owner["email"]))
    return {"message": "Password changed. Log in again."}


@router.get("/me", response_model=OwnerInfo)
def me(owner: dict = Depends(require_owner)) -> OwnerInfo:
    return OwnerInfo.model_validate(public_owner(owner))


@router.get("/settings", response_model=OwnerSettingsResponse)
def settings(request: Request, owner: dict = Depends(require_real_owner)) -> OwnerSettingsResponse:
    _persistent_account_storage(request)
    return OwnerSettingsResponse.model_validate(public_owner_settings(owner))


@router.get("/settings/audit")
def settings_audit(request: Request,
                   limit: int = Query(default=50, ge=1, le=100),
                   owner: dict = Depends(require_real_owner)) -> dict:
    """Owner-scoped history of settings field changes, without old or new values."""
    _persistent_account_storage(request)
    return {"items": list_settings_audit(database_for_request(request), owner, limit=limit)}


@router.patch("/settings", response_model=OwnerSettingsResponse)
def edit_settings(
    payload: OwnerSettingsUpdate,
    request: Request,
    owner: dict = Depends(require_real_owner),
) -> OwnerSettingsResponse:
    _persistent_account_storage(request)
    try:
        updated = update_owner_settings(database_for_request(request), owner, payload)
    except SettingsUpdateConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Business owner account is unavailable.")
    return OwnerSettingsResponse.model_validate(public_owner_settings(updated))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, _owner: dict = Depends(require_owner), authorization: str = Header()) -> None:
    token = authorization.split(" ", 1)[1]
    revoke_session(database_for_request(request), token)
