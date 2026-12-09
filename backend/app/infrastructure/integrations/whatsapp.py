"""Read-only Meta ownership check for one WhatsApp Business phone number.

This proves the supplied token can list a matching number on the WABA. It
does not prove permission to send messages, webhook delivery, or registration.
"""

from __future__ import annotations

import httpx
import re


MAX_PAGES = 5


class MetaVerificationError(Exception):
    """A safe provider failure category; never include provider error bodies."""


class MetaAccessDenied(MetaVerificationError):
    """Meta refused access with the submitted token or WABA ID."""


class MetaAccountInvalid(MetaVerificationError):
    """The supplied account cannot expose the WhatsApp phone-number edge."""


class PhoneNumberNotFound(MetaVerificationError):
    """The requested phone number was not found under this WABA."""


class MetaUnavailable(MetaVerificationError):
    """No trustworthy Meta result was obtained."""


class MetaRateLimited(MetaVerificationError):
    """Meta explicitly rejected a send because of rate limiting."""


class MetaRejected(MetaVerificationError):
    """Meta definitively rejected this message; do not retry unchanged."""


class MetaOutcomeUncertain(MetaVerificationError):
    """The message may have been accepted; never blindly retry it."""


def _meta_client() -> httpx.Client:
    # No redirect or inherited proxy may receive an owner's bearer token.
    return httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0),
                        follow_redirects=False, trust_env=False)


def verify_phone_number(*, version: str, waba_id: str, phone_number_id: str,
                        access_token: str) -> tuple[str | None, str | None]:
    """Query ONLY graph.facebook.com; use cursor, never a provider-supplied URL."""
    url = f"https://graph.facebook.com/{version}/{waba_id}/phone_numbers"
    cursor = None
    seen_cursors: set[str] = set()
    try:
        with _meta_client() as client:
            for _ in range(MAX_PAGES):
                params = {"fields": "id,display_phone_number,verified_name", "limit": "100"}
                if cursor:
                    params["after"] = cursor
                response = client.get(url, params=params,
                                      headers={"Authorization": f"Bearer {access_token}"})
                if response.status_code in (401, 403):
                    raise MetaAccessDenied()
                if response.status_code == 400:
                    try:
                        body = response.json()
                        error = body.get("error", {}) if isinstance(body, dict) else {}
                        if not isinstance(error, dict):
                            error = {}
                    except ValueError:
                        error = {}
                    code = error.get("code")
                    message = str(error.get("message", "")).lower()
                    if code == 100 and "phone_numbers" in message and "nonexisting field" in message:
                        raise MetaAccountInvalid()
                    if code in (10, 100, 190, 200):
                        raise MetaAccessDenied()
                if response.status_code != 200:
                    raise MetaUnavailable()
                try:
                    result = response.json()
                except ValueError as exc:
                    raise MetaUnavailable() from exc
                if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                    raise MetaUnavailable()
                for number in result["data"]:
                    if isinstance(number, dict) and str(number.get("id")) == phone_number_id:
                        display = number.get("display_phone_number")
                        name = number.get("verified_name")
                        return (display[:100] if isinstance(display, str) else None,
                                name[:100] if isinstance(name, str) else None)
                paging = result.get("paging")
                if not isinstance(paging, dict) or not paging.get("next"):
                    raise PhoneNumberNotFound()
                cursors = paging.get("cursors")
                next_cursor = cursors.get("after") if isinstance(cursors, dict) else None
                if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                    raise MetaUnavailable()
                seen_cursors.add(next_cursor)
                cursor = next_cursor
    except httpx.RequestError as exc:
        raise MetaUnavailable() from exc
    # Refuse to claim a mismatch if there may be additional unexamined pages.
    raise MetaUnavailable()


def send_text_message(*, version: str, phone_number_id: str,
                      access_token: str, recipient: str, text: str) -> str:
    """Submit one free-form text message; an accepted ID is not proof of delivery.

    Never follow redirects or trust process proxy variables with a bearer token.
    Transport/read failures and server errors are ambiguous: Meta might already
    have accepted a message, so callers must not automatically retry them.
    """
    if (not re.fullmatch(r"v[0-9]{1,3}\.[0-9]{1,2}", version)
            or not re.fullmatch(r"[0-9]{1,30}", phone_number_id)
            or not re.fullmatch(r"(?:[0-9]{8,20}|[A-Z]{2}\.[A-Za-z0-9]{1,128})", recipient)
            or not 1 <= len(text) <= 2000 or not access_token):
        raise MetaRejected()
    url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
    # Newer Meta BSUIDs use `recipient`; the older `to` field is for a phone.
    recipient_key = "recipient" if "." in recipient else "to"
    payload = {"messaging_product": "whatsapp", "recipient_type": "individual",
               recipient_key: recipient, "type": "text",
               "text": {"preview_url": False, "body": text}}
    try:
        with _meta_client() as client:
            response = client.post(url, json=payload,
                                   headers={"Authorization": f"Bearer {access_token}"})
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # A connection failure means the message was not sent to Meta.
        raise MetaUnavailable() from exc
    except httpx.RequestError as exc:
        # In particular a read timeout might occur *after* Meta accepted it.
        raise MetaOutcomeUncertain() from exc
    if response.status_code in (401, 403):
        raise MetaAccessDenied()
    if response.status_code == 429:
        raise MetaRateLimited()
    if response.status_code >= 500:
        raise MetaOutcomeUncertain()
    if response.status_code not in (200, 201):
        raise MetaRejected()
    try:
        body = response.json()
        items = body["messages"]
        message_id = items[0]["id"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise MetaOutcomeUncertain() from exc
    if not isinstance(message_id, str) or not 1 <= len(message_id) <= 180:
        raise MetaOutcomeUncertain()
    return message_id


def send_order_confirmation_template(*, version: str, phone_number_id: str,
                                     access_token: str, recipient: str,
                                     template_name: str, language: str,
                                     order_id: str, items_summary: str,
                                     total_text: str, delivery_address: str) -> str:
    """Submit a pre-approved utility template with two quick-reply buttons.

    The approved template must show the full quote: BODY placeholders
    1 = order reference, 2 = product names/quantities, 3 = PKR total,
    4 = delivery address plus selected payment method; quick replies 0 = Yes
    and 1 = No. The customer must see the actual quoted goods, payment
    choice and destination before deciding. API
    acceptance is not delivery; the signed reply is distinct.
    Web-entered contact data never authorizes a free-form WhatsApp message.
    """
    if (not re.fullmatch(r"v[0-9]{1,3}\.[0-9]{1,2}", version)
            or not re.fullmatch(r"[0-9]{1,30}", phone_number_id)
            or not re.fullmatch(r"[0-9]{8,15}", recipient)
            or not re.fullmatch(r"[a-z0-9_]{1,512}", template_name)
            or not re.fullmatch(r"[a-z]{2,3}(?:_[A-Z]{2})?", language)
            or not re.fullmatch(r"[A-F0-9]{16}", order_id)
            or not isinstance(items_summary, str) or not 1 <= len(items_summary) <= 512
            or not isinstance(total_text, str) or not re.fullmatch(r"PKR [0-9,]+\.[0-9]{2}", total_text)
            or not isinstance(delivery_address, str) or not 1 <= len(delivery_address) <= 240
            or any("\n" in part or "\r" in part for part in
                   (items_summary, total_text, delivery_address))
            or not access_token):
        raise MetaRejected()
    url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
    payload = {"messaging_product": "whatsapp", "recipient_type": "individual",
               "to": recipient, "type": "template", "template": {
                   "name": template_name, "language": {"code": language},
                   "components": [
                       {"type": "body", "parameters": [
                           {"type": "text", "text": order_id},
                           {"type": "text", "text": items_summary},
                           {"type": "text", "text": total_text},
                           {"type": "text", "text": delivery_address},
                       ]},
                       {"type": "button", "sub_type": "quick_reply", "index": "0",
                        "parameters": [{"type": "payload", "payload": f"ORDER:{order_id}:YES"}]},
                       {"type": "button", "sub_type": "quick_reply", "index": "1",
                        "parameters": [{"type": "payload", "payload": f"ORDER:{order_id}:NO"}]},
                   ],
               }}
    try:
        with _meta_client() as client:
            response = client.post(url, json=payload,
                                   headers={"Authorization": f"Bearer {access_token}"})
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise MetaUnavailable() from exc
    except httpx.RequestError as exc:
        raise MetaOutcomeUncertain() from exc
    if response.status_code in (401, 403):
        raise MetaAccessDenied()
    if response.status_code == 429:
        raise MetaRateLimited()
    if response.status_code >= 500:
        raise MetaOutcomeUncertain()
    if response.status_code not in (200, 201):
        raise MetaRejected()
    try:
        message_id = response.json()["messages"][0]["id"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise MetaOutcomeUncertain() from exc
    if not isinstance(message_id, str) or not 1 <= len(message_id) <= 180:
        raise MetaOutcomeUncertain()
    return message_id
