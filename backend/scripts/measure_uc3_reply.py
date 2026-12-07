"""Measure a signed WhatsApp inbound message to a signed delivery receipt.

Read only an authenticated owner's existing WhatsApp conversation. This script
does not send messages, expose customer content, or equate Graph API acceptance
with customer delivery. Run it before sending a NEW simple customer message.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from getpass import getpass
import json
import math
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


TARGET_SECONDS = 10.0
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
TERMINAL_FAILURES = frozenset({"failed", "expired", "uncertain"})


class VerificationError(Exception):
    """A safe local timing failure; never includes owner or customer content."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


_LOCAL_HTTP = build_opener(ProxyHandler({}), _NoRedirect())


def _request_json(base_url: str, path: str, token: str | None = None,
                  body: dict | None = None, timeout: float = 5) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode("utf-8") if body is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(base_url + path, headers=headers, data=data,
                      method="POST" if data is not None else "GET")
    try:
        with _LOCAL_HTTP.open(request, timeout=timeout) as response:
            # A 500-message owner thread can be large; bound all parsed data.
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise VerificationError("The local API response exceeded the safe size limit.")
            result = json.loads(raw)
    except HTTPError as error:
        # Provider error bodies can include customer data; never read or print them.
        raise VerificationError(f"The local owner API returned HTTP {error.code}.") from None
    except (URLError, OSError, TimeoutError):
        raise VerificationError("Cannot reach the local FastAPI owner API.") from None
    except (ValueError, UnicodeDecodeError):
        raise VerificationError("The local owner API returned invalid JSON.") from None
    if not isinstance(result, dict):
        raise VerificationError("The local owner API did not return a JSON object.")
    return result


def _local_base_url(value: str) -> str | None:
    try:
        address = urlsplit(value)
        port = address.port
    except ValueError:
        return None
    if (address.scheme != "http" or address.hostname not in {"127.0.0.1", "localhost", "::1"}
            or address.username or address.password or address.path not in ("", "/")
            or address.query or address.fragment or port is None):
        return None
    return value.rstrip("/")


def _signed_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _messages(conversation: dict) -> list[dict]:
    if conversation.get("channel") != "whatsapp":
        raise VerificationError("Select a live WhatsApp conversation, not a simulator thread.")
    items = conversation.get("messages")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise VerificationError("Conversation history is unavailable.")
    return items


def _new_inbound(messages: list[dict], previous_ids: set[str]) -> dict | None:
    for message in messages:
        if (message.get("role") == "customer" and message.get("delivery_status") == "received"
                and isinstance(message.get("id"), str) and message["id"] not in previous_ids):
            return message
    return None


def _outcome(conversation: dict, inbound: dict) -> tuple[str, float | None]:
    """Return (pending|pass|slow|failed, seconds) without customer content."""
    items = _messages(conversation)
    customer_id = inbound["id"]
    if not customer_id.startswith("customer-"):
        raise VerificationError("The saved inbound message ID is invalid.")
    answer_id = "out-" + customer_id.removeprefix("customer-")
    answer = next((item for item in items if item.get("id") == answer_id), None)
    if answer is None:
        if conversation.get("mode") == "human":
            raise VerificationError("The customer message requires owner review; no automatic reply to measure.")
        return "pending", None
    if answer.get("role") != "assistant":
        raise VerificationError("The message was handed to the owner; no automatic reply to measure.")
    status = answer.get("delivery_status")
    if status in TERMINAL_FAILURES:
        raise VerificationError(f"The automatic reply ended with delivery status {status}.")
    if status not in ("delivered", "read"):
        # queued, sending, accepted and sent are not signed delivery receipts.
        return "pending", None

    latency = answer.get("delivery_latency_seconds")
    inbound_at = _signed_timestamp(inbound.get("created_at"))
    delivered_at = _signed_timestamp(answer.get("delivered_at"))
    if (type(latency) not in (int, float) or not math.isfinite(latency)
            or latency < 0 or inbound_at is None or delivered_at is None
            or delivered_at < inbound_at):
        raise VerificationError("A signed inbound timestamp or delivery-latency record is missing.")
    measured = (delivered_at - inbound_at).total_seconds()
    if abs(latency - measured) > 1.5:
        raise VerificationError("The saved delivery interval does not match its timestamps.")
    return ("pass" if latency <= TARGET_SECONDS else "slow"), latency


def _thread(base_url: str, conversation_id: str, token: str) -> dict:
    payload = _request_json(base_url, f"/api/conversations/{conversation_id}", token, timeout=5)
    thread = payload.get("conversation")
    if not isinstance(thread, dict):
        raise VerificationError("The owner API did not return a conversation.")
    _messages(thread)
    return thread


def measure(base_url: str, conversation_id: str, token: str, *, wait_seconds: float) -> float:
    initial = _thread(base_url, conversation_id, token)
    if initial.get("mode") != "bot":
        raise VerificationError("Switch this WhatsApp conversation to Bot in the owner inbox first.")
    previous_ids = {msg["id"] for msg in _messages(initial)
                    if msg.get("role") == "customer" and isinstance(msg.get("id"), str)}
    print("Send a NEW simple WhatsApp message to the connected business number now; waiting for a signed delivered receipt.", flush=True)
    deadline = time.monotonic() + wait_seconds
    inbound = None
    while time.monotonic() < deadline:
        thread = _thread(base_url, conversation_id, token)
        if inbound is None:
            inbound = _new_inbound(_messages(thread), previous_ids)
        if inbound is not None:
            outcome, latency = _outcome(thread, inbound)
            if outcome == "pass":
                assert latency is not None
                print(f"PASS: Signed inbound to signed delivered receipt: {latency:.3f}s (target <= {TARGET_SECONDS:.1f}s).")
                return latency
            if outcome == "slow":
                assert latency is not None
                raise VerificationError(f"Signed delivery took {latency:.3f}s; the 10-second target was exceeded.")
        time.sleep(0.5)
    raise VerificationError("No new signed inbound and delivered bot reply were both observed before the timeout. Graph API acceptance is not delivery.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure one real UC-3 WhatsApp reply using owner-scoped signed-delivery records.")
    parser.add_argument("--conversation-id", required=True, help="ID shown in the owner WhatsApp inbox (32 hex characters).")
    parser.add_argument("--owner-email", help="Real owner email; password is requested privately for local login.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Local FastAPI URL (default: %(default)s).")
    parser.add_argument("--wait-seconds", type=float, default=90.0, help="Time to wait for a new message and receipt (default: 90).")
    args = parser.parse_args(argv)
    base_url = _local_base_url(args.base_url)
    if (base_url is None or not re.fullmatch(r"[0-9a-f]{32}", args.conversation_id)
            or not math.isfinite(args.wait_seconds) or not 5 <= args.wait_seconds <= 300):
        print("FAIL: Provide a loopback API URL, 32-character conversation ID, and 5–300 second wait.", file=sys.stderr)
        return 1
    try:
        token = os.getenv("UC3_OWNER_TOKEN", "").strip()
        if not token and args.owner_email:
            password = getpass("Owner password (not echoed): ")
            if not password:
                raise VerificationError("An owner password is required for local login.")
            response = _request_json(base_url, "/api/account/login", body={
                "email": args.owner_email, "password": password,
            })
            token = str(response.get("access_token") or "")
            del password
        if not token:
            raise VerificationError("Set UC3_OWNER_TOKEN privately or use --owner-email for local login.")
        measure(base_url, args.conversation_id, token, wait_seconds=args.wait_seconds)
        return 0
    except VerificationError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
