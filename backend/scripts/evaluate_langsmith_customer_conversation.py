"""Synthetic demo customer-service evaluation; not live WhatsApp or LLM evaluation."""
from __future__ import annotations
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Small, draft references. This is not a representative benchmark.
CASES = [
    ("Hello!", "en", "bot", False),
    ("salam", "roman_ur", "bot", False),
    ("سلام", "ur", "bot", False),
    ("Can a manager respond?", "en", "human", False),
    ("owner se baat karao", "roman_ur", "human", False),
    ("مالک سے رابطہ کرنا ہے", "ur", "human", False),
    ("Wrong size delivered", "en", "human", True),
    ("galat item bheja hai", "roman_ur", "human", True),
    ("غلط چیز ملی ہے", "ur", "human", True),
    ("My package has not arrived", "en", "human", True),
    ("mera parcel abhi tak nahi pohncha", "roman_ur", "human", True),
    ("میرا پارسل ابھی تک نہیں پہنچا", "ur", "human", True),
]
EXAMPLES = [{"inputs": {"message": message}, "outputs": {"language": lang, "mode": mode,
             "complaint_recorded": complaint}} for message, lang, mode, complaint in CASES]


def _deny(*_args, **_kwargs):
    raise RuntimeError("External connections and order execution disabled for evaluation")


def run_case(inputs: dict) -> dict:
    """Real demo service, fresh in-memory Mongo per call; no network or order writes."""
    import mongomock
    from bson import ObjectId
    from backend.app.application.services import customer_service
    from backend.app.infrastructure.db.indexes import ensure_indexes
    from backend.app.core.config import get_settings

    with tempfile.TemporaryDirectory(prefix="shopsync-eval-") as temp, ExitStack() as stack:
        stack.enter_context(patch.dict("os.environ", {"DEMO_MODE": "true", "LLM_PROVIDER": "gemini",
            "GEMINI_API_KEY": "", "GEMINI_SYNTHETIC_DEMO": "false", "LANGSMITH_TRACING": "false",
            "SHOPSYNC_DB": str(Path(temp) / "orders.sqlite3"), "WHATSAPP_LIVE_ENABLED": "false",
            "MONGODB_URI": "", "SMTP_HOST": "", "SAFEPAY_SANDBOX_ENABLED": "false"}))
        get_settings.cache_clear()
        stack.callback(get_settings.cache_clear)
        stack.enter_context(patch.object(socket.socket, "connect", _deny))
        stack.enter_context(patch.object(socket, "create_connection", _deny))
        stack.enter_context(patch.object(customer_service, "classify_intent_language", side_effect=lambda text, **kw:
             ("unknown", kw.get("fallback_language", "en"), "skipped")))
        stack.enter_context(patch.object(customer_service.order_service, "process_customer_command", side_effect=_deny))
        stack.enter_context(patch.object(customer_service, "_products", return_value=[
            {"id": "p1", "name": "Cotton Shirt", "price_cents": 120000, "stock_qty": 4, "active": 1}]))
        db = mongomock.MongoClient()["isolated_eval"]
        ensure_indexes(db)
        owner = {"_id": ObjectId(), "role": "owner", "demo": False,
                 "agent_settings": {"customer_commerce": True, "inventory_logistics": True},
                 "business_profile": {"delivery_options": "Lahore: 3 days, PKR 250"}}
        db.owners.insert_one(owner)
        conversation = customer_service.receive_demo_message(db, owner, "fictional-customer", inputs["message"], "sample-1")
        case = db.customer_complaints.find_one({"conversation_id": conversation["id"]})
        inbox = customer_service.list_conversations(db, owner)
        return {"language": conversation.get("language"), "mode": conversation.get("mode"),
                "complaint_recorded": case is not None,
                "customer_message_saved": any(m.get("role") == "customer" and m.get("text") == inputs["message"]
                                               for m in conversation.get("messages", [])),
                "owner_inbox_visible": any(c.get("id") == conversation["id"] for c in inbox)}


def language_correct(outputs, reference_outputs):
    return outputs.get("language") == reference_outputs["language"]


def handover_correct(outputs, reference_outputs):
    return outputs.get("mode") == reference_outputs["mode"]


def complaint_correct(outputs, reference_outputs):
    return outputs.get("complaint_recorded") == reference_outputs["complaint_recorded"]


def inbox_saved(outputs):
    return outputs.get("customer_message_saved") is True and outputs.get("owner_inbox_visible") is True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langsmith", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    rows = []
    for example in EXAMPLES:
        try:
            result = run_case(example["inputs"])
            checks = {"language": language_correct(result, example["outputs"]),
                      "mode": handover_correct(result, example["outputs"]),
                      "complaint": complaint_correct(result, example["outputs"]),
                      "inbox": inbox_saved(result)}
            rows.append({**example, "actual": result, "checks": checks, "passed": all(checks.values())})
        except Exception as exc:
            rows.append({**example, "error_type": type(exc).__name__, "passed": False})
    passed = sum(row["passed"] for row in rows)
    report = {"scope": "demo conversation service with mocked LLM, blocked network and fresh mongomock", "total": len(rows), "passed": passed, "rows": rows}
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Demo conversation checks: {passed}/{len(rows)}")
    if args.langsmith and any("error_type" in row for row in rows):
        print("Experiment not uploaded because one or more cases encountered execution errors.")
        sys.exit(1)
    if args.langsmith:
        from langsmith import Client
        client = Client()
        name = "shopsync-customer-demo-conversation-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
        dataset = client.create_dataset(dataset_name=name, description=report["scope"])
        client.create_examples(dataset_id=dataset.id, examples=EXAMPLES)
        results = client.evaluate(run_case, data=name,
            evaluators=[language_correct, handover_correct, complaint_correct, inbox_saved],
            experiment_prefix="shopsync-customer-demo-conversation", max_concurrency=0,
            description="Synthetic service with mocked LLM, blocked network and in-memory DB")
        list(results)
        print("Dataset:", name)
    if passed != len(rows):
        print("Some cases did not pass; inspect the local JSON report. Errors are counted as failures.")
        sys.exit(1)


if __name__ == "__main__":
    main()
