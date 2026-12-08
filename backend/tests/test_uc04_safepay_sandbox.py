"""Safepay checkout tests never contact a provider or use merchant credentials."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest

from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations import safepay


PUBLIC_TEST_KEY = "sec_fictional_sandbox_only"
SECRET_TEST_KEY = "fictional-secret-api-key-never-real"
WEBHOOK_TEST_SECRET = "fictional-webhook-secret-never-real"
ACTUAL_CREATE_AUTH_TOKEN = safepay.create_auth_token


@pytest.fixture
def shop(demo, monkeypatch, tmp_path):
    # Every checkout uses an isolated ledger; never consult the user's .env keys.
    # Other tests simulate a browser token too; only the fake HTTP contract test
    # restores the real token creation code, behind a fully local MockTransport.
    monkeypatch.setattr(safepay, "create_auth_token", lambda settings: "tbt_" + uuid4().hex)
    monkeypatch.setenv("SHOPSYNC_DB", str(tmp_path / "safepay-sandbox.sqlite3"))
    monkeypatch.setenv("SAFEPAY_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("SAFEPAY_SANDBOX_API_KEY", PUBLIC_TEST_KEY)
    monkeypatch.setenv("SAFEPAY_SANDBOX_SECRET_KEY", SECRET_TEST_KEY)
    monkeypatch.setenv("SAFEPAY_SANDBOX_WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    monkeypatch.setenv("SAFEPAY_SANDBOX_RETURN_URL", "http://127.0.0.1:5173/?checkout=return")
    monkeypatch.setenv("SAFEPAY_SANDBOX_CANCEL_URL", "http://127.0.0.1:5173/?checkout=cancel")
    get_settings.cache_clear()
    client, _db, _sample, demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Test Merchant", "business_name": "Imaginary Store",
        "email": "safepay-fake-owner@example.com", "password": "fake-owner-password-123",
    })
    assert signup.status_code == 201, signup.text
    owner_headers = {"Authorization": f"Bearer {signup.json()['access_token']}"}
    return client, owner_headers, demo_headers


def _item(client, owner_headers):
    response = client.post("/api/products", headers=owner_headers, json={
        "sku": "FAKE-TEE", "name": "Imaginary shirt", "price_cents": 1200, "stock_qty": 5,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _draft(client, owner_headers, product_id, *, method="SAFEPAY_SANDBOX"):
    response = client.post("/api/orders/drafts", headers=owner_headers, json={
        "phone": "923001234567", "name": "Fictional Customer",
        "delivery_address": "Imaginary Lahore Street", "payment_method": method,
        "source_key": uuid4().hex,
        "items": [{"product_id": product_id, "quantity": 1}],
    })
    assert response.status_code == 201, response.text
    return response.json()


def _confirmed_order(shop):
    client, owner_headers, _demo_headers = shop
    item = _item(client, owner_headers)
    draft = _draft(client, owner_headers, item["id"])
    confirmed = client.post(f"/api/orders/{draft['id']}/confirm", headers=owner_headers)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "CONFIRMED", confirmed.text
    return confirmed.json()


def _stock(client, owner_headers):
    return client.get("/api/products", headers=owner_headers).json()[0]["stock_qty"]


def _event(order, tracker, *, amount=1200, currency="PKR", order_id=None, kind="payment.succeeded", state="TRACKER_ENDED", event_id=None):
    return {
        "token": event_id or f"evt_{uuid4().hex}", "type": kind,
        "merchant_api_key": PUBLIC_TEST_KEY,
        "data": {"tracker": tracker, "state": state, "amount": amount,
                 "currency": currency, "metadata": {"order_id": order_id or order["id"]}},
    }


def _signed(client, event, *, signature_secret=WEBHOOK_TEST_SECRET):
    body = json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    signature = hmac.new(signature_secret.encode(), body, hashlib.sha512).hexdigest()
    return client.post("/api/webhooks/safepay", content=body,
                       headers={"Content-Type": "application/json", "X-SFPY-SIGNATURE": signature})


def _report(order, tracker, state="TRACKER_CANCELLED"):
    return {"data": {"token": tracker, "environment": "sandbox", "state": state,
                     "client": {"api_key": PUBLIC_TEST_KEY},
                     "metadata": {"order_id": {"value": order["id"]}},
                     "purchase_totals": {"quote_amount": {"amount": 1200, "currency": "PKR"}}}}


def _mock_reporter(monkeypatch, tracker, response_body, *, status_code=200):
    original_client = httpx.Client

    def report_request(request):
        assert request.method == "GET"
        assert str(request.url) == f"https://sandbox.api.getsafepay.com/reporter/api/v1/payments/{tracker}"
        assert request.headers["X-SFPY-MERCHANT-SECRET"] == SECRET_TEST_KEY
        return httpx.Response(status_code, json=response_body)

    def fake_client(*args, **kwargs):
        assert kwargs.get("trust_env") is False and kwargs.get("follow_redirects") is False
        return original_client(*args, **kwargs, transport=httpx.MockTransport(report_request))

    monkeypatch.setattr(safepay.httpx, "Client", fake_client)


def test_safepay_sandbox_requires_opt_in_owner_and_all_secret_fields(shop, monkeypatch):
    client, owner_headers, demo_headers = shop
    status = client.get("/api/integrations/safepay/status", headers=owner_headers)
    assert status.status_code == 200, status.text
    assert status.json()["enabled"] is True and status.json()["ready"] is True
    for secret in (PUBLIC_TEST_KEY, SECRET_TEST_KEY, WEBHOOK_TEST_SECRET):
        assert secret not in status.text
    assert client.get("/api/integrations/safepay/status").status_code == 401

    # "Ready" includes the checkout redirect URLs, not just the test keys.
    for variable in ("SAFEPAY_SANDBOX_RETURN_URL", "SAFEPAY_SANDBOX_CANCEL_URL"):
        original_url = os.environ[variable]
        for bad_url in ("http://invalid-remote.example/checkout", "https://[invalid",
                        "https://example.com:notaport/return"):
            monkeypatch.setenv(variable, bad_url)
            get_settings.cache_clear()
            invalid = client.get("/api/integrations/safepay/status", headers=owner_headers)
            assert invalid.status_code == 200 and invalid.json() == {"enabled": True, "ready": False}
            assert bad_url not in invalid.text
        monkeypatch.setenv(variable, original_url)
        get_settings.cache_clear()
    assert client.get("/api/integrations/safepay/status", headers=owner_headers).json()["ready"] is True

    item = _item(client, owner_headers)
    draft = _draft(client, owner_headers, item["id"])
    checkout = f"/api/orders/{draft['id']}/safepay-checkout"
    assert client.post(checkout).status_code == 401
    assert client.post(checkout, headers=demo_headers).status_code == 403
    assert client.post(checkout, headers=owner_headers).status_code == 409  # Confirm first.

    # Two API keys alone are insufficient; a signed webhook secret is required.
    monkeypatch.setenv("SAFEPAY_SANDBOX_WEBHOOK_SECRET", "")
    get_settings.cache_clear()
    missing_webhook_secret = client.get("/api/integrations/safepay/status", headers=owner_headers)
    assert missing_webhook_secret.status_code == 200 and missing_webhook_secret.json()["ready"] is False
    assert client.post(checkout, headers=owner_headers).status_code == 503

    monkeypatch.setenv("SAFEPAY_SANDBOX_ENABLED", "false")
    get_settings.cache_clear()
    disabled = client.get("/api/integrations/safepay/status", headers=owner_headers)
    assert disabled.status_code == 200 and disabled.json()["ready"] is False
    assert client.post(checkout, headers=owner_headers).status_code in (403, 404, 503)
    assert client.post("/api/orders/drafts", headers=owner_headers, json={
        "phone": "923001234567", "delivery_address": "Imaginary Lahore Street",
        "payment_method": "SAFEPAY_SANDBOX", "source_key": uuid4().hex,
        "items": [{"product_id": item["id"], "quantity": 1}],
    }).status_code in (403, 404, 503)


def test_checkout_remains_unpaid_until_verified_webhook_and_is_idempotent(shop, monkeypatch):
    client, owner_headers, demo_headers = shop
    calls = []
    tracker = "track_" + uuid4().hex

    def fake_tracker(*, amount_cents, order_id, settings):
        calls.append((amount_cents, order_id))
        assert amount_cents == 1200
        return tracker

    monkeypatch.setattr(safepay, "create_tracker", fake_tracker)
    order = _confirmed_order(shop)
    url = f"/api/orders/{order['id']}/safepay-checkout"
    first = client.post(url, headers=owner_headers)
    assert first.status_code == 200, first.text
    checkout_url = first.json()["checkout_url"]
    parsed = urlparse(checkout_url)
    assert parsed.scheme == "https" and parsed.netloc == "sandbox.api.getsafepay.com"
    assert parsed.path == "/embedded/"
    assert parse_qs(parsed.query)["tracker"] == [tracker]
    assert parse_qs(parsed.query)["order_id"] == [order["id"]]
    assert parse_qs(parsed.query)["environment"] == ["sandbox"]
    for secret in (PUBLIC_TEST_KEY, SECRET_TEST_KEY, WEBHOOK_TEST_SECRET):
        assert secret not in first.text
    assert client.post(url, headers=demo_headers).status_code == 403
    again = client.post(url, headers=owner_headers)
    assert again.status_code == 200
    assert parse_qs(urlparse(again.json()["checkout_url"]).query)["tracker"] == [tracker]
    assert parse_qs(urlparse(again.json()["checkout_url"]).query)["tbt"] != parse_qs(parsed.query)["tbt"]
    assert calls == [(1200, order["id"])]
    # A checkout link and a browser redirect are not proof of a payment.
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    assert client.post(f"/api/orders/{order['id']}/ship", headers=owner_headers).status_code == 409
    assert client.get("/api/finance", headers=owner_headers).json()["booked_net_cents"] == 1200

    # A failed attempt on this tracker can be retried; a later verified success
    # remains possible, so failure must not release the reserved stock.
    attempt_failed = _signed(client, {"type": "payment.failed", "data": {"tracker": tracker}})
    assert attempt_failed.status_code == 200, attempt_failed.text
    assert _stock(client, owner_headers) == 4
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    payment = _event(order, tracker)
    rejected = _signed(client, payment, signature_secret="wrong-secret")
    assert rejected.status_code in (400, 401, 403)
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    completed = _signed(client, payment)
    assert completed.status_code == 200, completed.text
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "PAID_SAFEPAY_TEST"
    assert _signed(client, payment).status_code == 200
    finance = client.get("/api/finance", headers=owner_headers).json()
    assert finance["booked_net_cents"] == 1200
    assert [entry["kind"] for entry in finance["entries"]] == ["SALE"]
    assert client.post(f"/api/orders/{order['id']}/ship", headers=owner_headers).status_code == 200


def test_real_sandbox_http_contract_is_mocked_and_reused_checkout_gets_fresh_browser_token(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    order = _confirmed_order(shop)
    tracker = "track_" + uuid4().hex
    calls = []
    original_client = httpx.Client

    def safepay_only(request):
        assert request.method == "POST"
        assert request.url.scheme == "https"
        assert request.url.host == "sandbox.api.getsafepay.com"
        body = json.loads(request.content) if request.content else None
        calls.append((request.url.path, body))
        if request.url.path == "/order/payments/v3/":
            assert request.headers["X-SFPY-MERCHANT-SECRET"] == SECRET_TEST_KEY
            assert body["merchant_api_key"] == PUBLIC_TEST_KEY
            assert body["amount"] == 1200 and type(body["amount"]) is int
            assert body["currency"] == "PKR"
            assert body["metadata"]["order_id"] == order["id"]
            return httpx.Response(201, json={"data": {"tracker": {"token": tracker}}})
        if request.url.path == "/client/passport/v1/token":
            assert body is None
            assert request.headers["X-SFPY-MERCHANT-SECRET"] == SECRET_TEST_KEY
            return httpx.Response(200, json={"data": f"mock_browser_token_{len(calls):03d}"})
        raise AssertionError(f"Unexpected Safepay HTTP path: {request.url.path}")

    def fake_client(*args, **kwargs):
        assert kwargs.get("trust_env") is False  # Never send secrets to an ambient proxy.
        assert kwargs.get("follow_redirects") is False
        return original_client(*args, **kwargs, transport=httpx.MockTransport(safepay_only))

    monkeypatch.setattr(safepay.httpx, "Client", fake_client)
    monkeypatch.setattr(safepay, "create_auth_token", ACTUAL_CREATE_AUTH_TOKEN)
    url = f"/api/orders/{order['id']}/safepay-checkout"
    first = client.post(url, headers=owner_headers)
    assert first.status_code == 200, first.text
    second = client.post(url, headers=owner_headers)
    assert second.status_code == 200, second.text
    checkout_1 = urlparse(first.json()["checkout_url"])
    checkout_2 = urlparse(second.json()["checkout_url"])
    assert checkout_1.scheme == checkout_2.scheme == "https"
    assert checkout_1.netloc == checkout_2.netloc == "sandbox.api.getsafepay.com"
    assert checkout_1.path == checkout_2.path == "/embedded/"
    assert parse_qs(checkout_1.query)["tracker"] == parse_qs(checkout_2.query)["tracker"] == [tracker]
    assert parse_qs(checkout_1.query)["order_id"] == parse_qs(checkout_2.query)["order_id"] == [order["id"]]
    assert parse_qs(checkout_1.query)["environment"] == parse_qs(checkout_2.query)["environment"] == ["sandbox"]
    token_1 = parse_qs(checkout_1.query)["tbt"][0]
    token_2 = parse_qs(checkout_2.query)["tbt"][0]
    assert token_1 != token_2
    for secret in (PUBLIC_TEST_KEY, SECRET_TEST_KEY, WEBHOOK_TEST_SECRET):
        assert secret not in first.text and secret not in second.text
    assert [path for path, _ in calls] == [
        "/order/payments/v3/", "/client/passport/v1/token", "/client/passport/v1/token",
    ]
    order_response = client.get(f"/api/orders/{order['id']}", headers=owner_headers)
    assert order_response.json()["payment_status"] == "UNPAID"
    audit_response = client.get("/api/audit", headers=owner_headers)
    for token in (token_1, token_2):
        assert token not in order_response.text and token not in audit_response.text
    with sqlite3.connect(os.environ["SHOPSYNC_DB"]) as ledger:
        for table in ("safepay_sandbox_sessions", "orders", "audit_events"):
            rows = ledger.execute(f"SELECT * FROM {table}").fetchall()
            for token in (token_1, token_2):
                assert token not in str(rows)


def test_browser_token_failure_retries_the_saved_tracker_without_marking_paid(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    calls = []

    def create_tracker(*, amount_cents, order_id, settings):
        calls.append((amount_cents, order_id))
        return tracker

    token_attempts = []

    def create_token(*, settings):
        token_attempts.append(True)
        if len(token_attempts) == 1:
            raise safepay.SafepayError("Safepay test checkout could not be authenticated.", 502)
        return "mock_browser_token_12345678"

    monkeypatch.setattr(safepay, "create_tracker", create_tracker)
    monkeypatch.setattr(safepay, "create_auth_token", create_token)
    order = _confirmed_order(shop)
    checkout = f"/api/orders/{order['id']}/safepay-checkout"
    failed = client.post(checkout, headers=owner_headers)
    assert failed.status_code == 502
    assert _stock(client, owner_headers) == 4
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    retry = client.post(checkout, headers=owner_headers)
    assert retry.status_code == 200, retry.text
    assert parse_qs(urlparse(retry.json()["checkout_url"]).query)["tracker"] == [tracker]
    assert len(token_attempts) == 2 and calls == [(1200, order["id"])]


@pytest.mark.parametrize("changes", [
    {"amount": 1300}, {"amount": 1199}, {"amount": 12.0}, {"amount": True}, {"amount": "1200"},
    {"currency": "USD"}, {"order_id": "B" * 16}, {"tracker": "track_forged"},
    {"state": "AUTHORIZED"}, {"kind": "payment.failed"},
    {"merchant_api_key": "sec_other_merchant"}, {"merchant_api_key": None},
    {"order_id": None}, {"metadata": "invalid"},
])
def test_signed_mismatch_or_non_success_event_does_not_mark_paid(shop, monkeypatch, changes):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    setup = client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers)
    assert setup.status_code == 200, setup.text
    event = _event(order, tracker)
    event["type"] = changes.get("kind", event["type"])
    event["data"].update({key: value for key, value in changes.items() if key in ("amount", "currency", "tracker", "state")})
    if "merchant_api_key" in changes:
        if changes["merchant_api_key"] is None:
            event.pop("merchant_api_key")
        else:
            event["merchant_api_key"] = changes["merchant_api_key"]
    if "order_id" in changes and changes["order_id"] is None:
        event["data"]["metadata"].pop("order_id")
    elif "order_id" in changes:
        event["data"]["metadata"]["order_id"] = changes["order_id"]
    if "metadata" in changes:
        event["data"]["metadata"] = changes["metadata"]
    response = _signed(client, event)
    assert response.status_code in (200, 400, 404, 409, 422), response.text
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"


def test_signed_duplicate_json_field_or_signature_header_is_never_accepted(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    original = _event(order, tracker)
    body = json.dumps(original, separators=(",", ":"))
    # Duplicate top-level key changes event semantics depending on parser implementation.
    tampered = (body[:-1] + ',"type":"payment.succeeded"}').encode("utf-8")
    signature = hmac.new(WEBHOOK_TEST_SECRET.encode(), tampered, hashlib.sha512).hexdigest()
    rejected = client.post("/api/webhooks/safepay", content=tampered, headers={
        "Content-Type": "application/json", "X-SFPY-SIGNATURE": signature,
    })
    assert rejected.status_code in (400, 403), rejected.text
    valid_body = body.encode("utf-8")
    valid_signature = hmac.new(WEBHOOK_TEST_SECRET.encode(), valid_body, hashlib.sha512).hexdigest()
    duplicate_headers = client.post("/api/webhooks/safepay", content=valid_body, headers=[
        ("Content-Type", "application/json"),
        ("X-SFPY-SIGNATURE", valid_signature), ("X-SFPY-SIGNATURE", "invalid"),
    ])
    assert duplicate_headers.status_code in (400, 403), duplicate_headers.text
    oversized = valid_body[:-1] + b',"pad":"' + (b"a" * (129 * 1024)) + b'"}'
    oversized_signature = hmac.new(WEBHOOK_TEST_SECRET.encode(), oversized, hashlib.sha512).hexdigest()
    too_large = client.post("/api/webhooks/safepay", content=oversized, headers={
        "Content-Type": "application/json", "X-SFPY-SIGNATURE": oversized_signature,
    })
    assert too_large.status_code == 413, too_large.text[:200]
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"


def test_legacy_signed_checkout_event_cannot_mark_a_modern_sandbox_order_paid(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    legacy = {
        "token": f"evt_{uuid4().hex}", "type": "payment:created",
        "notification": {"tracker": tracker, "state": "PAID", "amount": "13.00",
                         "currency": "PKR", "metadata": {"order_id": order["id"]}},
    }
    assert _signed(client, legacy).status_code == 200
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    legacy["notification"]["amount"] = "12.00"
    ignored = _signed(client, legacy)
    assert ignored.status_code == 200 and ignored.json().get("ignored"), ignored.text
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    assert _stock(client, owner_headers) == 4


def test_pending_checkout_cannot_be_cancelled_while_provider_result_is_unknown(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    assert _stock(client, owner_headers) == 4
    assert client.post("/api/webhooks/safepay", json=_event(order, tracker)).status_code == 403
    assert _signed(client, _event(order, "track_unknown")).status_code in (400, 409)
    assert _signed(client, _event(order, tracker, amount=1199)).status_code in (400, 409)
    assert _signed(client, {"type": "payment.failed", "data": {"tracker": tracker}}).status_code == 200
    assert _stock(client, owner_headers) == 4
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "UNPAID"
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=owner_headers)
    assert cancelled.status_code == 409, cancelled.text
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["status"] == "CONFIRMED"
    assert _stock(client, owner_headers) == 4
    assert client.get("/api/finance", headers=owner_headers).json()["booked_net_cents"] == 1200


@pytest.mark.parametrize("terminal_state", ["TRACKER_CANCELLED", "TRACKER_EXPIRED"])
def test_owner_reconcile_terminal_report_atomically_cancels_and_restocks(shop, monkeypatch, terminal_state):
    client, owner_headers, demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    assert _stock(client, owner_headers) == 4
    reconcile = f"/api/orders/{order['id']}/safepay-reconcile"
    assert client.post(reconcile).status_code == 401
    assert client.post(reconcile, headers=demo_headers).status_code == 403
    _mock_reporter(monkeypatch, tracker, _report(order, tracker, terminal_state))
    settled = client.post(reconcile, headers=owner_headers)
    assert settled.status_code == 200, settled.text
    assert settled.json()["status"] == "CANCELLED"
    assert settled.json()["safepay_checkout"]["status"] == "CLOSED"
    assert settled.json()["payment_status"] != "PAID_SAFEPAY_TEST"
    assert _stock(client, owner_headers) == 5
    finance = client.get("/api/finance", headers=owner_headers).json()
    assert finance["booked_net_cents"] == 0
    assert sorted(entry["kind"] for entry in finance["entries"]) == ["CANCELLATION", "SALE"]
    late_success = _signed(client, _event(order, tracker))
    assert late_success.status_code in (200, 409), late_success.text
    after_late_success = client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()
    assert after_late_success["status"] == "CANCELLED"
    assert after_late_success["payment_status"] != "PAID_SAFEPAY_TEST"
    assert _stock(client, owner_headers) == 5
    assert client.get("/api/finance", headers=owner_headers).json()["booked_net_cents"] == 0


@pytest.mark.parametrize("changes", [
    {"state": "TRACKER_STARTED"}, {"state": "TRACKER_ENROLLED"},
    {"state": "TRACKER_AUTHORIZED"}, {"state": "TRACKER_ENDED"},
    {"amount": 1199}, {"currency": "USD"}, {"merchant": "sec_other_merchant"},
    {"order_id": "OTHER_ORDER_ID"}, {"environment": "production"},
    {"tracker": "track_different"}, {"charge": {"token": "fake_charge"}},
    {"malformed": True}, {"status_code": 503},
])
def test_reconcile_rejects_nonterminal_or_mismatched_report_without_releasing_stock(shop, monkeypatch, changes):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    report = _report(order, tracker, changes.get("state", "TRACKER_CANCELLED"))
    body = report["data"]
    body["purchase_totals"]["quote_amount"]["amount"] = changes.get("amount", 1200)
    body["purchase_totals"]["quote_amount"]["currency"] = changes.get("currency", "PKR")
    body["client"]["api_key"] = changes.get("merchant", PUBLIC_TEST_KEY)
    body["metadata"]["order_id"]["value"] = changes.get("order_id", order["id"])
    body["environment"] = changes.get("environment", "sandbox")
    body["token"] = changes.get("tracker", tracker)
    if "charge" in changes:
        body["charge"] = changes["charge"]
    if changes.get("malformed"):
        report = {"data": []}
    _mock_reporter(monkeypatch, tracker, report, status_code=changes.get("status_code", 200))
    checked = client.post(f"/api/orders/{order['id']}/safepay-reconcile", headers=owner_headers)
    assert checked.status_code in (400, 409, 422, 502), checked.text
    current = client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()
    assert current["status"] == "CONFIRMED"
    assert current["payment_status"] == "UNPAID"
    assert current["safepay_checkout"]["status"] == "PENDING"
    assert _stock(client, owner_headers) == 4
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=owner_headers).status_code == 409
    assert client.get("/api/finance", headers=owner_headers).json()["booked_net_cents"] == 1200


def test_approved_refund_is_manual_only_and_local_simulator_cannot_pay_provider_order(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/sandbox-payment", headers=owner_headers,
                       json={"outcome": "success", "attempt_key": uuid4().hex}).status_code == 409
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    assert _signed(client, _event(order, tracker)).status_code == 200
    requested = client.post(f"/api/orders/{order['id']}/returns", headers=owner_headers,
                            json={"kind": "REFUND", "reason": "Fictional refund test"})
    assert requested.status_code == 201, requested.text
    rid = requested.json()["return_request"]["id"]
    approved = client.post(f"/api/returns/{rid}/decision", headers=owner_headers,
                           json={"approve": True, "reason": "Provider refund done separately"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["payment_status"] == "REFUND_REQUIRES_MANUAL_ACTION"
    # A later signed success notification cannot undo an owner-approved refund decision.
    duplicate = _signed(client, _event(order, tracker))
    assert duplicate.status_code in (200, 409), duplicate.text
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "REFUND_REQUIRES_MANUAL_ACTION"
    finance = client.get("/api/finance", headers=owner_headers).json()
    assert finance["booked_net_cents"] == 0
    assert sorted(row["kind"] for row in finance["entries"]) == ["REFUND", "SALE"]


def test_paid_test_checkout_cancellation_requires_separate_provider_refund(shop, monkeypatch):
    client, owner_headers, _demo_headers = shop
    tracker = "track_" + uuid4().hex
    monkeypatch.setattr(safepay, "create_tracker", lambda **_kwargs: tracker)
    order = _confirmed_order(shop)
    assert client.post(f"/api/orders/{order['id']}/safepay-checkout", headers=owner_headers).status_code == 200
    event = _event(order, tracker)
    assert _signed(client, event).status_code == 200
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=owner_headers)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["payment_status"] == "REFUND_REQUIRES_MANUAL_ACTION"
    assert _signed(client, event).status_code == 200
    assert client.get(f"/api/orders/{order['id']}", headers=owner_headers).json()["payment_status"] == "REFUND_REQUIRES_MANUAL_ACTION"
    entries = client.get("/api/finance", headers=owner_headers).json()
    assert entries["booked_net_cents"] == 0
    assert sorted(entry["kind"] for entry in entries["entries"]) == ["CANCELLATION", "SALE"]
