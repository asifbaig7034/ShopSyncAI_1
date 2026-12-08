"""Safepay hosted checkout in TEST MODE only; never handles card details."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from urllib.parse import urlencode, urlsplit

import httpx


SANDBOX_API = "https://sandbox.api.getsafepay.com"
SANDBOX_CHECKOUT = SANDBOX_API + "/embedded/"


class SafepayError(Exception):
    """A safe-to-display error with no keys, response body or customer data."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def ready(settings) -> bool:
    """Do not expose checkout until the private signing secret is available."""
    public = settings.safepay_sandbox_api_key.get_secret_value().strip()
    private = settings.safepay_sandbox_secret_key.get_secret_value().strip()
    webhook_secret = settings.safepay_sandbox_webhook_secret.get_secret_value().strip()
    def usable(value: str) -> bool:
        return bool(value) and not value.lower().startswith(
            ("your_", "replace_", "change_me", "<your", "paste_", "example_"))
    return (settings.demo_mode and settings.safepay_sandbox_enabled
            and usable(public) and usable(private)
            and len(webhook_secret) >= 32 and usable(webhook_secret))


def _return_url(value: str) -> str:
    """Avoid silently accepting an insecure remote redirect from the server config."""
    try:
        parts = urlsplit(value)
        # urlsplit defers validation of a malformed port until .port is read.
        _ = parts.port
        if (not parts.hostname or parts.username or parts.password or
                (parts.scheme != "https" and not (parts.scheme == "http" and
                 parts.hostname in ("localhost", "127.0.0.1")))):
            raise SafepayError("Configure a safe Safepay return URL.", 503)
    except ValueError as exc:
        raise SafepayError("Configure a safe Safepay return URL.", 503) from exc
    return value


def validate_return_urls(settings) -> None:
    _return_url(settings.safepay_sandbox_return_url)
    _return_url(settings.safepay_sandbox_cancel_url)


def create_tracker(*, amount_cents: int, order_id: str, settings) -> str:
    """Create a Safepay *test* tracker; no request-controlled amount or URL."""
    if not ready(settings):
        raise SafepayError("Safepay sandbox is not ready.", 503)
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
        raise SafepayError("A positive order amount is required.", 409)
    public = settings.safepay_sandbox_api_key.get_secret_value().strip()
    private = settings.safepay_sandbox_secret_key.get_secret_value().strip()
    # The official v3 tracker request uses minor units and the merchant API key;
    # the server-only API secret authenticates the HTTPS request.
    body = {"merchant_api_key": public, "intent": "CYBERSOURCE",
            "mode": "payment", "entry_mode": "raw",
            "currency": "PKR", "amount": amount_cents,
            "metadata": {"order_id": order_id, "source": "shopsync"}}
    try:
        # Disable environment proxies: the private API key goes only to
        # Safepay's fixed HTTPS sandbox origin, never to an ambient proxy.
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            response = client.post(
                SANDBOX_API + "/order/payments/v3/", json=body,
                headers={"X-SFPY-MERCHANT-SECRET": private},
            )
        if response.status_code not in (200, 201):
            raise SafepayError("Safepay test checkout could not be created; check sandbox keys.", 502)
        data = response.json()
    except (httpx.RequestError, ValueError, TypeError) as exc:
        raise SafepayError("Safepay sandbox is not reachable or returned an invalid response.", 502) from exc
    if not isinstance(data, dict):
        raise SafepayError("Safepay sandbox returned an invalid tracker.", 502)
    envelope = data.get("data", data)
    tracker_data = envelope.get("tracker") if isinstance(envelope, dict) else None
    tracker = tracker_data.get("token") if isinstance(tracker_data, dict) else None
    if not isinstance(tracker, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", tracker):
        raise SafepayError("Safepay sandbox returned an invalid tracker.", 502)
    if (tracker_data.get("environment", "sandbox") != "sandbox"
            or tracker_data.get("client", public) != public):
        raise SafepayError("Safepay test tracker belongs to a different merchant or environment.", 502)
    totals = tracker_data.get("purchase_totals")
    if totals is not None:
        quote = totals.get("quote_amount") if isinstance(totals, dict) else None
        if (not isinstance(quote, dict) or quote.get("currency") != "PKR"
                or type(quote.get("amount")) is not int or quote["amount"] != amount_cents):
            raise SafepayError("Safepay test tracker amount does not match this order.", 502)
    return tracker


def create_auth_token(*, settings) -> str:
    """Generate a short-lived hosted-checkout token, renewed on each checkout.

    The auth token is only returned inside the provider URL; it is never
    persisted with the tracker or emitted to an audit entry.
    """
    if not ready(settings):
        raise SafepayError("Safepay sandbox is not ready.", 503)
    private = settings.safepay_sandbox_secret_key.get_secret_value().strip()
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            response = client.post(
                SANDBOX_API + "/client/passport/v1/token",
                headers={"X-SFPY-MERCHANT-SECRET": private},
            )
        if response.status_code not in (200, 201):
            raise SafepayError("Safepay test checkout could not be authenticated.", 502)
        data = response.json()
    except (httpx.RequestError, ValueError, TypeError) as exc:
        raise SafepayError("Safepay sandbox is not reachable or returned an invalid response.", 502) from exc
    token = data.get("data") if isinstance(data, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_+/=-]{16,1024}", token):
        raise SafepayError("Safepay sandbox returned an invalid authentication token.", 502)
    return token


def checkout_url(*, tracker: str, auth_token: str, order_id: str, settings) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", tracker):
        raise SafepayError("Invalid Safepay test tracker.", 502)
    if not isinstance(auth_token, str) or not re.fullmatch(r"[A-Za-z0-9_+/=-]{16,1024}", auth_token):
        raise SafepayError("Invalid Safepay test authentication token.", 502)
    if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", order_id):
        raise SafepayError("Invalid Safepay test order reference.", 502)
    params = urlencode({
        "tbt": auth_token, "tracker": tracker, "order_id": order_id,
        "environment": "sandbox", "source": "hosted",
        "redirect_url": _return_url(settings.safepay_sandbox_return_url),
        "cancel_url": _return_url(settings.safepay_sandbox_cancel_url),
    })
    return SANDBOX_CHECKOUT + "?" + params


def fetch_tracker_state(*, tracker: str, order_id: str, amount_cents: int, settings) -> str:
    """Read the *sandbox* gateway's terminal checkout status for safe cancellation.

    A failed attempt is retryable and never qualifies. Even a provider paid
    status cannot itself credit an order; only a signed webhook may do that.
    """
    if not ready(settings):
        raise SafepayError("Safepay sandbox is not ready.", 503)
    if (not isinstance(tracker, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", tracker)
            or not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", order_id)
            or type(amount_cents) is not int or amount_cents <= 0):
        raise SafepayError("Invalid Safepay test checkout reference.", 409)
    private = settings.safepay_sandbox_secret_key.get_secret_value().strip()
    public = settings.safepay_sandbox_api_key.get_secret_value().strip()
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            response = client.get(
                SANDBOX_API + "/reporter/api/v1/payments/" + tracker,
                headers={"X-SFPY-MERCHANT-SECRET": private},
            )
        if response.status_code != 200:
            raise SafepayError("Safepay test checkout status could not be verified.", 502)
        envelope = response.json()
    except (httpx.RequestError, ValueError, TypeError) as exc:
        raise SafepayError("Safepay test checkout status could not be verified.", 502) from exc
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict):
        raise SafepayError("Safepay test checkout status could not be verified.", 502)
    merchant = data.get("client")
    metadata = data.get("metadata")
    reference = metadata.get("order_id") if isinstance(metadata, dict) else None
    if isinstance(reference, dict):
        reference = reference.get("value")
    totals = data.get("purchase_totals")
    quote = totals.get("quote_amount") if isinstance(totals, dict) else None
    if (data.get("token") != tracker or data.get("environment") != "sandbox"
            or not isinstance(merchant, dict) or merchant.get("api_key") != public
            or reference != order_id or not isinstance(quote, dict)
            or quote.get("currency") != "PKR" or type(quote.get("amount")) is not int
            or quote["amount"] != amount_cents):
        raise SafepayError("Safepay test checkout identity or amount could not be verified.", 502)
    state = data.get("state")
    if state not in ("TRACKER_CANCELLED", "TRACKER_EXPIRED", "TRACKER_ENDED",
                     "TRACKER_STARTED", "TRACKER_AUTHORIZED", "TRACKER_ENROLLED"):
        raise SafepayError("Safepay test checkout status could not be verified.", 502)
    # A capture is inconsistent with a terminal no-payment state. It may need
    # manual investigation but must never release stock automatically.
    if data.get("charge") is not None:
        raise SafepayError("Safepay test checkout requires manual payment review.", 409)
    return state


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate webhook JSON property")
        result[key] = value
    return result


def verify_webhook(raw_body: bytes, signature: str | None, secret: str) -> dict | None:
    """Verify HMAC-SHA512 of the exact raw Checkout body, then parse events.

    Raast uses a different signed contract and must never reach this route.
    Only the current Checkout payment.succeeded envelope is understood;
    unknown or retryable failed signed events cannot change any order.
    """
    if not secret or not signature or not re.fullmatch(r"[0-9a-fA-F]{128}", signature):
        raise SafepayError("Invalid Safepay webhook signature.", 403)
    digest = hmac.new(secret.encode("utf-8"), raw_body, "sha512").hexdigest()
    if not hmac.compare_digest(digest, signature.lower()):
        raise SafepayError("Invalid Safepay webhook signature.", 403)
    try:
        event = json.loads(raw_body, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SafepayError("Invalid Safepay webhook JSON.") from exc
    if not isinstance(event, dict):
        raise SafepayError("Invalid Safepay webhook JSON.")
    event_type = event.get("type")
    if event_type == "payment.succeeded":
        details = event.get("data")
        expected_state = "TRACKER_ENDED"
        # The documented current Checkout event carries both fields. Refuse
        # older/partial success envelopes until their account is identified.
        if not isinstance(event.get("merchant_api_key"), str):
            raise SafepayError("Missing Safepay merchant reference.")
    else:
        # Older payment:created examples omit a dependable merchant reference
        # or order ID. A signed event alone cannot prove it belongs to this
        # particular merchant account, so do not book it as a payment.
        return None
    if not isinstance(details, dict) or details.get("state") != expected_state:
        return None
    tracker = details.get("tracker")
    currency = details.get("currency")
    metadata = details.get("metadata") or {}
    if (not isinstance(tracker, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", tracker)
            or currency != "PKR" or not isinstance(metadata, dict)):
        raise SafepayError("Invalid Safepay payment details.")
    amount = details.get("amount")
    if type(amount) is not int or amount <= 0:
        raise SafepayError("Invalid Safepay payment amount.")
    event_id = event.get("token")
    if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", event_id):
        event_id = "body_" + hashlib.sha256(raw_body).hexdigest()
    order_id = metadata.get("order_id")
    if not isinstance(order_id, str):
        raise SafepayError("Missing Safepay order reference.")
    if order_id is not None and not isinstance(order_id, str):
        raise SafepayError("Invalid Safepay order reference.")
    return {
        "event_id": event_id, "event_type": event_type,
        "tracker": tracker, "order_id": order_id,
        "amount_cents": amount, "currency": currency,
        "merchant_api_key": event.get("merchant_api_key"),
    }
