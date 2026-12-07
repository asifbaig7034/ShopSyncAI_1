"""Invitation-only staff identities, scoped to the single real brand owner.

Staff bearer tokens live in a separate collection; the owner authentication
dependency never reads them. Only the explicit stock and shipment endpoints
may resolve a staff session to the corresponding real owner.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pwdlib import PasswordHash
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from ...core.config import Settings
from ...infrastructure.integrations.reset_email import _send


PASSWORD_HASH = PasswordHash.recommended()
DUMMY_HASH = PASSWORD_HASH.hash("unused-staff-password-for-timing")
INVITE_HOURS = 24
SESSION_HOURS = 12
RESET_MINUTES = 15
RESET_COOLDOWN_SECONDS = 60
LOGIN_LIMIT = 5
LOGIN_LOCK_MINUTES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _email(value: str) -> str:
    return value.strip().lower()


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def public_staff(staff: dict) -> dict:
    return {
        "id": str(staff["_id"]),
        "name": staff["name"],
        "email": staff["email"],
        "permissions": list(staff["permissions"]),
        "active": bool(staff.get("active")),
        "status": "active" if staff.get("active") else "inactive",
    }


def invite_staff(db, owner: dict, email: str, permissions: list[str]) -> dict:
    """Return the one-time invite code only at creation; persist a hash."""
    address = _email(email)
    if db.owners.find_one({"email": address}) or db.staff_users.find_one({"email": address}):
        raise ValueError("This email already belongs to an account.")
    code = secrets.token_urlsafe(32)
    expires_at = _now() + timedelta(hours=INVITE_HOURS)
    db.staff_invites.insert_one({
        "_id": _digest(code), "owner_id": str(owner["_id"]),
        "email": address, "permissions": sorted(permissions),
        "created_at": _now(), "expires_at": expires_at,
    })
    return {"invite_code": code, "email": address,
            "permissions": sorted(permissions), "expires_at": _timestamp(expires_at)}


def accept_invite(db, code: str, name: str, email: str, password: str) -> dict | None:
    """Claim once before insertion; an interrupted signup fails closed."""
    address = _email(email)
    if db.owners.find_one({"email": address}) or db.staff_users.find_one({"email": address}):
        return None
    invite = db.staff_invites.find_one_and_update(
        {"_id": _digest(code), "email": address,
         "claimed_at": {"$exists": False}, "expires_at": {"$gt": _now()}},
        {"$set": {"claimed_at": _now()}},
        return_document=ReturnDocument.BEFORE,
    )
    if invite is None:
        return None
    owner_id = invite["owner_id"]
    if not ObjectId.is_valid(owner_id) or not db.owners.find_one(
            {"_id": ObjectId(owner_id), "role": "owner", "demo": False}):
        return None
    staff = {
        "owner_id": owner_id, "role": "staff", "name": name.strip(),
        "email": address, "password_hash": PASSWORD_HASH.hash(password),
        "permissions": invite["permissions"], "active": True,
        "credential_version": 0, "created_at": _now(),
    }
    try:
        staff["_id"] = db.staff_users.insert_one(staff).inserted_id
    except DuplicateKeyError:
        return None
    return staff


def find_staff_by_password(db, email: str, password: str) -> dict | None:
    staff = db.staff_users.find_one({"email": _email(email)})
    encoded = staff.get("password_hash") if staff and staff.get("active") else None
    if not PASSWORD_HASH.verify(password, encoded or DUMMY_HASH) or not encoded:
        return None
    return staff


def reserve_staff_login_attempt(db, email: str) -> bool:
    """Reserve one attempt atomically before running the password hash."""
    key = _digest(_email(email))
    now = _now()
    db.staff_login_attempts.delete_one({"_id": key, "expires_at": {"$lte": now}})
    attempts = db.staff_login_attempts.find_one_and_update(
        {"_id": key},
        {"$inc": {"failures": 1},
         "$setOnInsert": {"expires_at": now + timedelta(minutes=LOGIN_LOCK_MINUTES)}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    return attempts["failures"] <= LOGIN_LIMIT


def clear_staff_login_failures(db, email: str) -> None:
    db.staff_login_attempts.delete_one({"_id": _digest(_email(email))})


def issue_staff_session(db, staff: dict) -> dict:
    code = secrets.token_urlsafe(32)
    db.staff_sessions.insert_one({
        "_id": _digest(code), "staff_id": str(staff["_id"]),
        "credential_version": staff.get("credential_version", 0),
        "expires_at": _now() + timedelta(hours=SESSION_HOURS),
    })
    return {"access_token": code, "token_type": "bearer", "staff": public_staff(staff)}


def staff_for_session(db, token: str) -> dict | None:
    if not isinstance(token, str) or not 32 <= len(token) <= 256:
        return None
    session = db.staff_sessions.find_one({"_id": _digest(token)})
    if session is None:
        return None
    expires_at = session["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= _now() or not ObjectId.is_valid(session.get("staff_id", "")):
        return None
    staff = db.staff_users.find_one({"_id": ObjectId(session["staff_id"]),
                                     "role": "staff", "active": True})
    if staff is None or session.get("credential_version") != staff.get("credential_version", 0):
        return None
    return staff


def revoke_staff_session(db, token: str) -> None:
    db.staff_sessions.delete_one({"_id": _digest(token)})


def list_staff(db, owner: dict) -> list[dict]:
    rows = db.staff_users.find({"owner_id": str(owner["_id"])})
    return [public_staff(row) for row in rows]


def deactivate_staff(db, owner: dict, staff_id: str) -> dict | None:
    if not ObjectId.is_valid(staff_id):
        return None
    query = {"_id": ObjectId(staff_id), "owner_id": str(owner["_id"]), "role": "staff"}
    old = db.staff_users.find_one(query)
    if old is None:
        return None
    if old.get("active"):
        db.staff_users.update_one({**query, "active": True},
                                  {"$set": {"active": False}, "$inc": {"credential_version": 1}})
        db.staff_sessions.delete_many({"staff_id": staff_id})
    return public_staff(db.staff_users.find_one(query))


def prepare_staff_password_reset(db, email: str) -> tuple[ObjectId, str, str] | None:
    address = _email(email)
    staff = db.staff_users.find_one({"email": address, "active": True}, {"_id": 1})
    if staff is None:
        return None
    now = _now()
    code = secrets.token_urlsafe(32)
    updated = db.staff_users.update_one({
        "_id": staff["_id"], "active": True,
        "$or": [
            {"password_reset_requested_at": {"$exists": False}},
            {"password_reset_requested_at": {"$lte": now - timedelta(seconds=RESET_COOLDOWN_SECONDS)}},
        ]}, {"$set": {"password_reset": {"code_hash": _digest(code),
                                      "expires_at": now + timedelta(minutes=RESET_MINUTES)},
                      "password_reset_requested_at": now}})
    return (staff["_id"], address, code) if updated.matched_count else None


def send_staff_reset_email(settings: Settings, email: str, code: str) -> None:
    _send(settings, email, "ShopSync AI staff password recovery", (
        "A password reset was requested for your ShopSync AI staff account.\n\n"
        f"Your one-time code: {code}\n\nIt expires in 15 minutes. "
        "If you did not request this, ignore this email. Never share this code."
    ))


def deliver_staff_reset(db, settings: Settings, staff_id: ObjectId,
                        email: str, code: str) -> None:
    try:
        send_staff_reset_email(settings, email, code)
    except Exception:
        db.staff_users.update_one({"_id": staff_id, "password_reset.code_hash": _digest(code)},
                                  {"$unset": {"password_reset": ""}})


def confirm_staff_reset(db, email: str, code: str, password: str) -> bool:
    result = db.staff_users.update_one({
        "email": _email(email), "role": "staff", "active": True,
        "password_reset.code_hash": _digest(code),
        "password_reset.expires_at": {"$gt": _now()},
    }, {"$set": {"password_hash": PASSWORD_HASH.hash(password)},
        "$unset": {"password_reset": ""}, "$inc": {"credential_version": 1}})
    if result.matched_count:
        clear_staff_login_failures(db, email)
        staff = db.staff_users.find_one({"email": _email(email)}, {"_id": 1})
        if staff:
            db.staff_sessions.delete_many({"staff_id": str(staff["_id"])})
    return bool(result.matched_count)
