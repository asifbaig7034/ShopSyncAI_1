"""One live UC-3 timing pass requires signed delivery, not a queued send."""

from __future__ import annotations

import pytest

from backend.scripts import measure_uc3_reply as timing
from backend.scripts.measure_uc3_reply import VerificationError


def _thread(status, latency=None, *, delivered_at=None, role="assistant"):
    answer = {"id": "out-abc", "role": role, "delivery_status": status}
    if latency is not None:
        answer["delivery_latency_seconds"] = latency
    if delivered_at is not None:
        answer["delivered_at"] = delivered_at
    return {"channel": "whatsapp", "mode": "bot", "messages": [
        {"id": "customer-abc", "role": "customer", "delivery_status": "received",
         "created_at": "2026-11-16T09:00:00+00:00", "text": "Do not show customer text"},
        answer,
    ]}


def test_only_signed_delivered_or_read_bot_response_can_pass():
    inbound = _thread("received")["messages"][0]
    for status in ("queued", "sending", "accepted", "sent"):
        assert timing._outcome(_thread(status), inbound) == ("pending", None)
    assert timing._outcome(_thread("delivered", 8.7,
                                  delivered_at="2026-11-16T09:00:08.700+00:00"), inbound) == ("pass", 8.7)
    assert timing._outcome(_thread("read", 10.3,
                                  delivered_at="2026-11-16T09:00:10.300+00:00"), inbound) == ("slow", 10.3)


def test_missing_timestamps_handover_and_delivery_errors_are_failures():
    inbound = _thread("received")["messages"][0]
    for status in ("failed", "uncertain", "expired"):
        with pytest.raises(VerificationError, match="delivery status"):
            timing._outcome(_thread(status), inbound)
    with pytest.raises(VerificationError, match="timestamp or delivery-latency"):
        timing._outcome(_thread("delivered", 0.01), inbound)
    with pytest.raises(VerificationError, match="owner"):
        timing._outcome(_thread("delivered", 8, role="system"), inbound)
    with pytest.raises(VerificationError, match="does not match"):
        timing._outcome(_thread("delivered", 5,
                               delivered_at="2026-11-16T09:00:08+00:00"), inbound)


def test_polling_uses_new_inbound_only_and_never_counts_previous_receipt(monkeypatch, capsys):
    old = _thread("delivered", 1.0, delivered_at="2026-11-16T09:00:01+00:00")
    queries = [old, old, old]
    monkeypatch.setattr(timing, "_thread", lambda *_args: queries.pop(0))
    tick = iter((0.0, 0.25, 0.6, 1.1))
    monkeypatch.setattr(timing.time, "monotonic", lambda: next(tick))
    monkeypatch.setattr(timing.time, "sleep", lambda _seconds: None)
    with pytest.raises(VerificationError, match="No new signed inbound"):
        timing.measure("http://127.0.0.1:8000", "a" * 32, "test-token", wait_seconds=0.5)
    assert "Do not show customer text" not in capsys.readouterr().out


def test_remote_or_malformed_url_and_conversation_id_are_rejected_without_http(monkeypatch):
    assert timing._local_base_url("http://localhost:8000") == "http://localhost:8000"
    assert timing._local_base_url("https://example.com") is None
    assert timing._local_base_url("http://127.0.0.1:badport") is None
    monkeypatch.setattr(timing, "_request_json", lambda *_args, **_kwargs: pytest.fail("HTTP not allowed"))
    assert timing.main(["--conversation-id", "not-a-conversation",
                        "--base-url", "https://example.com"]) == 1
