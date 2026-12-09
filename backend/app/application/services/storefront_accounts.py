"""Password-protected local storefront identities, distinct from owner/guest tokens.

The stable customer ID belongs to an account in MongoDB, not an email or a
browser-provided phone number. A returning customer must authenticate again;
we never attach an anonymous visitor thread to an account by assertion.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .account_service import DUMMY_HASH, PASSWORD_HASH
from ...infrastructure.integrations.reset_email import send_customer_password_reset_email


SESSION_LIFETIME = timedelta(hours=12)
LOGIN_WINDOW = timedelta(minutes=15)
MAX_LOGIN_ATTEMPTS = 5


class AccountAlreadyExists(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def public_customer(account: dict) -> dict:
    return {"customer_id": account["customer_id"],
            "customer_name": account["name"], "email": account["email"]}


def register_account(db, owner: dict, name: str, email: str, password: str) -> dict:
    owner_id = str(owner["_id"])
    account_id = ObjectId()
    account = {"_id": account_id, "owner_id": owner_id,
               "customer_id": "shop-" + str(account_id),
               "name": name.strip(), "email": email.strip().casefold(),
               "password_hash": PASSWORD_HASH.hash(password), "created_at": _now()}
    try:
        db.storefront_customers.insert_one(account)
    except DuplicateKeyError as exc:
        raise AccountAlreadyExists("A customer account already uses this email. Sign in instead.") from exc
    return account


def authenticate_account(db, owner: dict, email: str, password: str) -> dict | None:
    account = db.storefront_customers.find_one({
        "owner_id": str(owner["_id"]), "email": email.strip().casefold(),
    })
    encoded = account.get("password_hash") if account else None
    if not PASSWORD_HASH.verify(password, encoded or DUMMY_HASH) or not encoded:
        return None
    return account


def _attempt_key(owner_id: str, email: str, peer: str) -> str:
    data = f"storefront\x00{owner_id}\x00{email.strip().casefold()}\x00{peer}"
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def reserve_login_attempt(db, owner: dict, email: str, peer: str) -> bool:
    key = _attempt_key(str(owner["_id"]), email, peer)
    now = _now()
    db.storefront_login_attempts.delete_one({"_id": key, "expires_at": {"$lte": now}})
    record = db.storefront_login_attempts.find_one_and_update(
        {"_id": key},
        {"$inc": {"attempts": 1}, "$setOnInsert": {"expires_at": now + LOGIN_WINDOW}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    return record["attempts"] <= MAX_LOGIN_ATTEMPTS


def clear_login_attempts(db, owner: dict, email: str, peer: str) -> None:
    db.storefront_login_attempts.delete_one({"_id": _attempt_key(str(owner["_id"]), email, peer)})


def issue_session(db, account: dict) -> dict:
    token = secrets.token_urlsafe(32)
    now = _now()
    expiry = now + SESSION_LIFETIME
    db.storefront_customer_sessions.insert_one({
        "token_hash": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "owner_id": account["owner_id"], "account_id": account["_id"],
        "created_at": now, "expires_at": expiry, "credential_version": account.get("credential_version", 0),
    })
    return {"access_token": token, **public_customer(account), "expires_at": expiry.isoformat()}


def account_for_token(db, token: str) -> dict | None:
    if not isinstance(token, str) or not 32 <= len(token) <= 256:
        return None
    session = db.storefront_customer_sessions.find_one({
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
    })
    if session is None:
        return None
    expiry = session["expires_at"]
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry <= _now():
        return None
    owner_id = session.get("owner_id", "")
    if not ObjectId.is_valid(owner_id) or not db.owners.find_one({
        "_id": ObjectId(owner_id), "role": "owner", "demo": False,
    }):
        return None
    account_id = session.get("account_id")
    if not isinstance(account_id, ObjectId):
        return None
    account = db.storefront_customers.find_one({"_id": account_id, "owner_id": owner_id})
    if (account is None or session.get("credential_version",0)!=account.get("credential_version",0)
            or account.get("customer_id") != "shop-" + str(account_id)):
        return None
    return {"owner_id": owner_id, "customer_id": account["customer_id"],
            "customer_name": account["name"], "email": account["email"],
            "expires_at": expiry.isoformat(), "session_type": "customer_account"}


def revoke_session(db, token: str) -> None:
    db.storefront_customer_sessions.delete_one({
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
    })


def prepare_password_reset(db,owner,email):
    now=_now();owner_id=str(owner['_id'])
    account=db.storefront_customers.find_one({'owner_id':owner_id,'email':email.strip().casefold()},{'_id':1,'email':1})
    if account is None:return None
    code=secrets.token_urlsafe(32)
    match={'_id':account['_id'],'owner_id':owner_id,'$or':[
        {'password_reset_requested_at':{'$exists':False}},
        {'password_reset_requested_at':{'$lte':now-timedelta(seconds=60)}}]}
    result=db.storefront_customers.update_one(match,{'$set':{
        'password_reset':{'code_hash':hashlib.sha256(code.encode()).hexdigest(),'expires_at':now+timedelta(minutes=15)},
        'password_reset_requested_at':now}})
    return (account['_id'],account['email'],code) if result.matched_count else None


def deliver_password_reset(db,settings,account_id,email,code):
    digest=hashlib.sha256(code.encode()).hexdigest()
    try:send_customer_password_reset_email(settings,email,code)
    except Exception:
        db.storefront_customers.update_one({'_id':account_id,'password_reset.code_hash':digest},{'$unset':{'password_reset':''}})


def confirm_password_reset(db,owner,email,code,password):
    match={'owner_id':str(owner['_id']),'email':email.strip().casefold(),
           'password_reset.code_hash':hashlib.sha256(code.encode()).hexdigest(),
           'password_reset.expires_at':{'$gt':_now()}}
    if not db.storefront_customers.find_one(match,{'_id':1}):return False
    updated=db.storefront_customers.find_one_and_update(match,{
        '$set':{'password_hash':PASSWORD_HASH.hash(password)},'$inc':{'credential_version':1},
        '$unset':{'password_reset':''}},return_document=ReturnDocument.AFTER)
    if not updated:return False
    try:
        db.storefront_customer_sessions.delete_many({'account_id':updated['_id'],'$or':[
            {'credential_version':{'$lt':updated['credential_version']}},{'credential_version':{'$exists':False}}]})
    except Exception:pass  # Version checks reject old sessions even if cleanup fails.
    return True
