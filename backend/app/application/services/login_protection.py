"""Small persistent login throttle for the local owner account.

The key includes the account address and the socket peer, then is hashed so
attempted email addresses are not copied into a second Mongo collection.
Counters live in MongoDB and survive backend restarts; TTL removes stale keys.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument


MAX_ATTEMPTS = 5
WINDOW = timedelta(minutes=15)


def _key(email: str, peer: str) -> str:
    value = f"{email.strip().casefold()}\x00{peer}".encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def _email_key(email: str) -> str:
    return hashlib.sha256(email.strip().casefold().encode("utf-8")).hexdigest()


def reserve_login_attempt(db, email: str, peer: str) -> bool:
    """Count attempts before the expensive password hash, even for unknown users.

    A fixed window makes a forged stream of bad passwords unable to extend a
    legitimate owner's wait indefinitely. Upserts and increments are atomic on
    one Mongo document; a concurrent burst cannot exceed the limit unnoticed.
    """
    key = _key(email, peer)
    now = datetime.now(timezone.utc)
    db.login_attempts.delete_one({"_id": key, "expires_at": {"$lte": now}})
    record = db.login_attempts.find_one_and_update(
        {"_id": key},
        {"$inc": {"attempts": 1},
         "$setOnInsert": {"expires_at": now + WINDOW, "email_hash": _email_key(email)}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return record["attempts"] <= MAX_ATTEMPTS


def clear_login_attempts(db, email: str, peer: str) -> None:
    db.login_attempts.delete_one({"_id": _key(email, peer)})


def clear_login_attempts_for_email(db, email: str) -> None:
    """Successful one-time email recovery lifts lockouts for that owner."""
    db.login_attempts.delete_many({"email_hash": _email_key(email)})
