"""Owner-scoped Whapi.Cloud connection and private webhook credentials.

Whapi health verifies a paired, authorized channel before saving anything.
Saving a channel does not prove that its public HTTPS webhook is configured.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from bson import ObjectId
from cryptography.fernet import InvalidToken
from pymongo.errors import DuplicateKeyError

from ...core.config import Settings
from .integration_service import EncryptionUnavailable, _fernet


class WhapiError(Exception):
    """A safe Whapi failure category: never propagate provider response bodies."""


class WhapiAccessDenied(WhapiError):
    """The channel token was rejected or has expired."""


class WhapiUnavailable(WhapiError):
    """The health endpoint did not return a trustworthy response."""


class WhapiNotAuthorized(WhapiError):
    """The channel has not finished pairing with a WhatsApp number."""


class WhapiOwnershipConflict(WhapiError):
    """A different ShopSync owner already connected this channel or number."""


class NoWhapiConnection(WhapiError):
    """There is no saved Whapi channel for this owner."""


def _filter(owner_id: str) -> dict:
    return {"owner_id": owner_id, "channel": "whapi"}


def _health_client() -> httpx.Client:
    # Fixed HTTPS host, no redirects, no inherited proxy: the bearer token
    # must never reach a provider-supplied or environment-configured host.
    return httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0),
                        follow_redirects=False, trust_env=False)


def _settings_client() -> httpx.Client:
    """Use the same fixed-host, proxy-free transport for channel settings."""
    return _health_client()


def check_whapi_health(access_token: str) -> tuple[str, str]:
    try:
        with _health_client() as client:
            response = client.get("https://gate.whapi.cloud/health", params={"wakeup": "false"},
                                  headers={"Authorization": f"Bearer {access_token}"})
    except httpx.RequestError as exc:
        raise WhapiUnavailable() from exc
    if response.status_code in (401, 403):
        raise WhapiAccessDenied()
    if response.status_code != 200:
        raise WhapiUnavailable()
    try:
        value = response.json()
    except ValueError as exc:
        raise WhapiUnavailable() from exc
    if not isinstance(value, dict):
        raise WhapiUnavailable()
    state = value.get("status")
    if not isinstance(state, dict) or state.get("text") != "AUTH":
        raise WhapiNotAuthorized()
    channel_id = value.get("channel_id")
    user = value.get("user")
    user_id = user.get("id") if isinstance(user, dict) else None
    if not isinstance(channel_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,100}", channel_id):
        raise WhapiUnavailable()
    match = (re.fullmatch(r"([1-9][0-9]{7,14})(?:@(?:s\.whatsapp\.net|c\.us))?", user_id)
             if isinstance(user_id, str) else None)
    if not match:
        # A @lid or opaque identity is not an E.164 phone number. Without
        # that mapping, the shared customer inbox cannot isolate the sender.
        raise WhapiUnavailable()
    return channel_id, match.group(1)


def _public(record: dict | None, *, attention: bool = False) -> dict:
    if record is None:
        return {"status": "not_connected", "whapi_channel_id": None,
                "phone_number_id": None, "verified_at": None}
    return {"status": "needs_attention" if attention else record.get("status", "needs_attention"),
            "whapi_channel_id": record.get("whapi_channel_id"),
            "phone_number_id": record.get("phone_number_id"),
            "verified_at": record.get("verified_at")}


def whapi_status(db, owner_id: str, settings: Settings) -> dict:
    record = db.integration_connections.find_one(_filter(owner_id))
    if record is None:
        return _public(None)
    try:
        cipher = _fernet(settings)
        cipher.decrypt(record["token_ciphertext"].encode("ascii"))
        cipher.decrypt(record["webhook_secret_ciphertext"].encode("ascii"))
    except (EncryptionUnavailable, InvalidToken, KeyError, ValueError, UnicodeError):
        return _public(record, attention=True)
    return _public(record)


_AUDIT_FIELDS = frozenset({
    "integrations.whapi.connected", "integrations.whapi.verified",
    "integrations.whapi.needs_attention", "integrations.whapi.disconnected",
    "integrations.whapi.webhook_configured",
})


def _audit_change(db, owner_id: str, field: str) -> None:
    if field not in _AUDIT_FIELDS:
        raise ValueError("Unsupported Whapi audit event")
    db.owners.update_one(
        {"_id": ObjectId(owner_id), "role": "owner", "demo": False},
        {"$push": {"settings_audit": {"$each": [{
            "id": uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "changes": [field],
        }], "$slice": -100}}},
    )


def connect_whapi(db, owner_id: str, settings: Settings, *, access_token: str) -> dict:
    cipher = _fernet(settings)
    channel_id, phone_number = check_whapi_health(access_token)
    # One linked WhatsApp number and one channel belong to one ShopSync owner.
    # The unique sparse indexes close races between simultaneous owners.
    conflict = db.integration_connections.find_one({
        "channel": "whapi", "owner_id": {"$ne": owner_id},
        "$or": [{"whapi_channel_id": channel_id}, {"whapi_phone_number": phone_number}],
    })
    if conflict:
        raise WhapiOwnershipConflict()
    webhook_secret = secrets.token_urlsafe(32)
    existing = db.integration_connections.find_one(_filter(owner_id))
    record = {
        **_filter(owner_id), "whapi_channel_id": channel_id,
        "whapi_phone_number": phone_number, "phone_number_id": phone_number,
        "token_ciphertext": cipher.encrypt(access_token.encode("utf-8")).decode("ascii"),
        "webhook_secret_ciphertext": cipher.encrypt(webhook_secret.encode("utf-8")).decode("ascii"),
        "status": "whapi_connected", "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    previous_url = ((existing.get("whapi_webhook_url") or existing.get("whapi_webhook_previous_url"))
                    if existing else None)
    if previous_url:
        record["whapi_webhook_previous_url"] = previous_url
    try:
        # A reconnect rotates the private callback secret. The old provider
        # webhook must be registered again before we claim delivery works.
        db.integration_connections.update_one(_filter(owner_id), {
            "$set": record,
            "$unset": {"whapi_webhook_url": "", "whapi_webhook_configured_at": "",
                       "whapi_webhook_last_received_at": ""},
        }, upsert=True)
    except DuplicateKeyError as exc:
        raise WhapiOwnershipConflict() from exc
    _audit_change(db, owner_id, "integrations.whapi.connected")
    # The webhook secret is returned only once on connect for manual
    # registration in Whapi. GET and verify never expose saved secrets.
    return {**_public(record), "webhook_secret": webhook_secret}


def _mark_attention(db, owner_id: str, record: dict) -> dict:
    updated = db.integration_connections.update_one(
        {**_filter(owner_id), "token_ciphertext": record.get("token_ciphertext")},
        {"$set": {"status": "needs_attention"}},
    )
    if updated.modified_count:
        _audit_change(db, owner_id, "integrations.whapi.needs_attention")
    return _public(record, attention=True)


def verify_whapi(db, owner_id: str, settings: Settings) -> dict:
    cipher = _fernet(settings)
    record = db.integration_connections.find_one(_filter(owner_id))
    if record is None:
        raise NoWhapiConnection()
    try:
        token = cipher.decrypt(record["token_ciphertext"].encode("ascii")).decode("utf-8")
        cipher.decrypt(record["webhook_secret_ciphertext"].encode("ascii"))
    except (InvalidToken, KeyError, ValueError, UnicodeError):
        return _mark_attention(db, owner_id, record)
    try:
        channel_id, phone_number = check_whapi_health(token)
    except (WhapiAccessDenied, WhapiNotAuthorized):
        return _mark_attention(db, owner_id, record)
    if (record.get("whapi_channel_id") != channel_id or record.get("phone_number_id") != phone_number):
        return _mark_attention(db, owner_id, record)
    values = {"status": "whapi_connected", "verified_at": datetime.now(timezone.utc).isoformat()}
    updated = db.integration_connections.update_one(
        {**_filter(owner_id), "token_ciphertext": record["token_ciphertext"]},
        {"$set": values},
    )
    if not updated.matched_count:
        return _public(record, attention=True)
    _audit_change(db, owner_id, "integrations.whapi.verified")
    return _public({**record, **values})


def disconnect_whapi(db, owner_id: str) -> dict:
    deleted = db.integration_connections.delete_one(_filter(owner_id))
    if deleted.deleted_count:
        _audit_change(db, owner_id, "integrations.whapi.disconnected")
    return _public(None)


_WEBHOOK_PATH = "/api/webhooks/whapi"
_WEBHOOK_EVENTS = ({"type": "messages", "method": "post"},
                   {"type": "statuses", "method": "post"})
_WEBHOOK_HEADER = "X-ShopSync-Whapi-Secret"
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")


class WhapiInvalidWebhookUrl(WhapiError):
    """Only a public HTTPS backend callback URL is accepted."""


def validate_webhook_url(value: str) -> str:
    if not isinstance(value, str) or not 20 <= len(value) <= 2048 or value != value.strip():
        raise WhapiInvalidWebhookUrl()
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise WhapiInvalidWebhookUrl() from exc
    if (parsed.scheme != "https" or not host or port not in (None, 443)
            or parsed.username is not None or parsed.password is not None
            or parsed.path != _WEBHOOK_PATH or parsed.query or parsed.fragment
            or not host.isascii() or len(host) > 253):
        raise WhapiInvalidWebhookUrl()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise WhapiInvalidWebhookUrl()
    labels = host.split(".")
    if (len(labels) < 2 or any(not _DNS_LABEL.fullmatch(label) for label in labels)
            or labels[-1].lower() in {"local", "localhost", "lan", "internal", "test", "invalid", "onion"}):
        raise WhapiInvalidWebhookUrl()
    return value


def whapi_webhook_status(db, owner_id: str) -> dict:
    record = db.integration_connections.find_one(_filter(owner_id))
    registered = bool(record and record.get("status") == "whapi_connected"
                      and record.get("whapi_webhook_url") and record.get("whapi_webhook_configured_at"))
    received = record.get("whapi_webhook_last_received_at") if registered else None
    return {"webhook_url": record["whapi_webhook_url"] if registered else None,
            "provider_configured": registered,
            "last_received_at": received if isinstance(received, str) else None,
            "delivery_verified": bool(registered and received)}


def _channel_settings(client: httpx.Client, token: str) -> dict:
    try:
        response = client.get("https://gate.whapi.cloud/settings",
                              headers={"Authorization": f"Bearer {token}"})
    except httpx.RequestError as exc:
        raise WhapiUnavailable() from exc
    if response.status_code in (401, 403):
        raise WhapiAccessDenied()
    if response.status_code != 200 or len(response.content) > 256 * 1024:
        raise WhapiUnavailable()
    try:
        document = response.json()
    except ValueError as exc:
        raise WhapiUnavailable() from exc
    if not isinstance(document, dict):
        raise WhapiUnavailable()
    value = document.get("settings") if isinstance(document.get("settings"), dict) else document
    if not isinstance(value.get("webhooks"), list) or len(value["webhooks"]) > 100:
        raise WhapiUnavailable()
    if not all(isinstance(item, dict) and isinstance(item.get("url"), str)
               for item in value["webhooks"]):
        raise WhapiUnavailable()
    return value


def configure_whapi_webhook(db, owner_id: str, settings: Settings, *, webhook_url: str) -> dict:
    """Register a callback using saved credentials, preserving other provider hooks.

    Whapi PATCH resets omitted settings with defaults, so send the provider's
    current settings with only our own webhook entry replaced. No token or
    webhook secret is sent to the browser or placed in a callback URL.
    """
    url = validate_webhook_url(webhook_url)
    record = db.integration_connections.find_one(_filter(owner_id))
    if not record or record.get("status") != "whapi_connected":
        raise NoWhapiConnection()
    try:
        cipher = _fernet(settings)
        token = cipher.decrypt(record["token_ciphertext"].encode("ascii")).decode("utf-8")
        secret = cipher.decrypt(record["webhook_secret_ciphertext"].encode("ascii")).decode("utf-8")
    except (InvalidToken, KeyError, ValueError, UnicodeError) as exc:
        raise WhapiUnavailable() from exc
    hook = {"url": url, "mode": "body", "events": list(_WEBHOOK_EVENTS),
            "headers": {_WEBHOOK_HEADER: secret}}
    try:
        with _settings_client() as client:
            current = _channel_settings(client, token)
            previous_url = record.get("whapi_webhook_url") or record.get("whapi_webhook_previous_url")
            # Keep every other webhook and the channel's non-webhook settings.
            webhooks = [item for item in current["webhooks"]
                        if item["url"] not in (url, previous_url)]
            update = {**current, "webhooks": [*webhooks, hook]}
            response = client.patch("https://gate.whapi.cloud/settings", json=update,
                                    headers={"Authorization": f"Bearer {token}"})
            if response.status_code in (401, 403):
                raise WhapiAccessDenied()
            if response.status_code != 200:
                raise WhapiUnavailable()
            verified = _channel_settings(client, token)
    except httpx.RequestError as exc:
        raise WhapiUnavailable() from exc
    if not any(item.get("url") == url and item.get("mode") == "body"
               and isinstance(item.get("headers"), dict)
               and item["headers"].get(_WEBHOOK_HEADER) == secret
               and isinstance(item.get("events"), list)
               and all(event in item["events"] for event in _WEBHOOK_EVENTS)
               for item in verified["webhooks"]):
        raise WhapiUnavailable()
    match = {**_filter(owner_id), "status": "whapi_connected",
             "token_ciphertext": record["token_ciphertext"],
             "webhook_secret_ciphertext": record["webhook_secret_ciphertext"]}
    now = datetime.now(timezone.utc).isoformat()
    saved = db.integration_connections.update_one(match, {
        "$set": {"whapi_webhook_url": url, "whapi_webhook_configured_at": now},
        "$unset": {"whapi_webhook_last_received_at": "", "whapi_webhook_previous_url": ""},
    })
    if not saved.matched_count:
        raise WhapiUnavailable()
    _audit_change(db, owner_id, "integrations.whapi.webhook_configured")
    return whapi_webhook_status(db, owner_id)
