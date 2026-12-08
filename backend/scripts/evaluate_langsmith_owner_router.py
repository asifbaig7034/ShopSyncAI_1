"""Evaluate ShopSync's local owner intent router on synthetic examples.

This evaluates ONLY intent_router.detect_intents, not owner-chat execution,
LLM classification, security, WhatsApp, or end-to-end response quality.
No database, network, customer, order, or live provider is accessed locally.
Pass --langsmith explicitly to upload this synthetic dataset and scores.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.application.orchestrator.intent_router import detect_intents

DATASET_PATH = Path(__file__).with_name("langsmith_eval_dataset.json")


def route(inputs: dict) -> dict:
    """Route only; wall time excludes agent processing and is not end-to-end."""
    start = time.perf_counter()
    intents = detect_intents(inputs["message"])
    elapsed_ms = (time.perf_counter() - start) * 1000
    return {"intents": intents, "router_elapsed_ms": elapsed_ms}


def routing_exact_match(outputs: dict, reference_outputs: dict) -> bool:
    return set(outputs["intents"]) == set(reference_outputs["expected_intents"])


def evaluate_local(examples: list[dict]) -> dict:
    rows = []
    counts = Counter()
    for example in examples:
        result = route(example["inputs"])
        reference = example["outputs"]
        passed = routing_exact_match(result, reference)
        counts[(reference["category"], "total")] += 1
        counts[(reference["category"], "passed")] += int(passed)
        rows.append({"input": example["inputs"]["message"],
                     "category": reference["category"],
                     "expected_intents": reference["expected_intents"],
                     "actual_intents": result["intents"],
                     "passed": passed, "router_elapsed_ms": result["router_elapsed_ms"]})
    passed = sum(row["passed"] for row in rows)
    return {"scope": "local deterministic intent router only",
            "total": len(rows), "passed": passed,
            "exact_match_rate": passed / len(rows) if rows else None,
            "by_category": {category: {"total": counts[(category, "total")],
                                      "passed": counts[(category, "passed")]}
                            for category, kind in sorted(counts) if kind == "total"},
            "rows": rows}


def upload_langsmith(examples: list[dict]) -> None:
    try:
        from langsmith import Client
    except ImportError as exc:
        raise RuntimeError("Install the project's langsmith dependency first.") from exc
    client = Client()
    dataset_name = "shopsync-owner-router-synthetic-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
    dataset = client.create_dataset(dataset_name=dataset_name,
        description="Synthetic, read-only owner local router evaluation; not live agent or LLM evaluation")
    client.create_examples(dataset_id=dataset.id, examples=examples)
    results = client.evaluate(route, data=dataset_name, evaluators=[routing_exact_match],
        experiment_prefix="shopsync-owner-local-router", max_concurrency=0,
        description="Local rule routing only. No live business actions are run.")
    # Ensure evaluation is consumed and upload errors are not mistaken for success.
    list(results)
    print(f"LangSmith dataset: {dataset_name}")
    print("Review the resulting experiment and scores in LangSmith.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langsmith", action="store_true", help="Upload synthetic examples and run an experiment")
    parser.add_argument("--output", type=Path, help="Write local JSON report to this path")
    args = parser.parse_args()
    examples = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    if not isinstance(examples, list) or not examples:
        raise ValueError("Evaluation dataset must be a non-empty list")
    result = evaluate_local(examples)
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Local routing exact match: {result['passed']}/{result['total']} "
          f"({result['exact_match_rate']:.1%})")
    print("Scope: local rule router only; not a full agent or safety evaluation.")
    if args.langsmith:
        upload_langsmith(examples)


if __name__ == "__main__":
    main()
