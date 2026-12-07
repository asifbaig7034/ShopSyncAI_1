"""Whapi.Cloud text adapter; only owner-verified private recipients are supported.

HTTP acceptance means the channel accepted the message, not that a customer
received it. An ambiguous transport outcome must never be retried blindly.
"""

from __future__ import annotations

import re

import httpx


class WhapiSendError(Exception):
    """Safe provider error category; never expose a response or token."""


class WhapiAccessDenied(WhapiSendError):
    pass


class WhapiRateLimited(WhapiSendError):
    pass


class WhapiUnavailable(WhapiSendError):
    """Connection failed before the request could be sent."""


class WhapiRejected(WhapiSendError):
    pass


class WhapiOutcomeUncertain(WhapiSendError):
    """The provider might have accepted this message; manual review required."""


def send_text_message(*, access_token: str, recipient: str, text: str) -> str:
    """Send to an E.164 private phone; never forward a group/channel Chat ID."""
    if (not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{7,14}", recipient)
            or not isinstance(text, str) or not 1 <= len(text) <= 2000
            or not isinstance(access_token, str) or not 1 <= len(access_token) <= 1024
            or not access_token.isascii()
            or any(ord(char) <= 32 or ord(char) >= 127 for char in access_token)):
        raise WhapiRejected()
    try:
        # The endpoint and redirects are fixed; neither a provider webhook nor
        # a process proxy can redirect the encrypted owner credential.
        with httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0),
                          follow_redirects=False, trust_env=False) as client:
            response = client.post(
                "https://gate.whapi.cloud/messages/text",
                json={"to": recipient, "body": text},
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise WhapiUnavailable() from exc
    except httpx.RequestError as exc:
        # A read timeout can happen after the server accepted the send.
        raise WhapiOutcomeUncertain() from exc

    if response.status_code == 401:
        raise WhapiAccessDenied()
    if response.status_code == 429:
        raise WhapiRateLimited()
    if response.status_code >= 500 or 300 <= response.status_code < 400:
        raise WhapiOutcomeUncertain()
    if response.status_code not in (200, 201):
        raise WhapiRejected()
    try:
        payload = response.json()
        # Whapi's sent-message response has a `message` object; support their
        # other documented `sent_message` envelope as well.
        if not isinstance(payload, dict):
            raise ValueError("No response object")
        if payload.get("sent") is False:
            raise WhapiRejected()
        message = payload.get("message") or payload.get("sent_message") or payload
        if isinstance(message, dict) and message.get("status") == "failed":
            raise WhapiRejected()
        message_id = message["id"]
    except (TypeError, ValueError, KeyError) as exc:
        raise WhapiOutcomeUncertain() from exc
    if not isinstance(message_id, str) or not 1 <= len(message_id) <= 180:
        raise WhapiOutcomeUncertain()
    return message_id
