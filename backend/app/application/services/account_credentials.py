"""Atomic owner password change, with immediate invalidation of all sessions."""

from __future__ import annotations

from .account_service import PASSWORD_HASH


def change_owner_password(db, owner: dict, current_password: str, new_password: str) -> bool:
    current_hash = owner.get("password_hash")
    if not current_hash or not PASSWORD_HASH.verify(current_password, current_hash):
        return False
    if current_password == new_password:
        return False

    # A password-reset or simultaneous password change may have updated this
    # record since owner authentication. Only one conditional write succeeds.
    result = db.owners.update_one(
        {"_id": owner["_id"], "role": "owner", "demo": False,
         "password_hash": current_hash},
        {"$set": {"password_hash": PASSWORD_HASH.hash(new_password)},
         "$inc": {"credential_version": 1},
         "$unset": {"password_reset": ""}},
    )
    if not result.matched_count:
        return False

    # The version increment above already invalidates every old session even
    # when MongoDB cannot finish this best-effort storage cleanup.
    try:
        db.owner_sessions.delete_many({"owner_id": str(owner["_id"])})
    except Exception:
        pass
    return True
