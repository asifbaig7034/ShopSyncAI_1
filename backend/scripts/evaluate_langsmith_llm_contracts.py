"""Evaluate existing LLM integration contracts, not live LLM quality or speed.

This uses the previously installed safety-contract runner: isolated temporary
working directory, sanitized child environment, blocked ordinary network,
and the project's fake Mongo/SQLite fixtures. --langsmith explicitly uploads
only synthetic group names, pass/fail counts and evaluator results.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.scripts import evaluate_langsmith_safety_contracts as safety

GROUPS = {
    "owner_groq_contracts": "backend/tests/test_uc02_llm.py",
    "owner_compatibility_contracts": "backend/tests/test_uc02_ollama.py",
    "customer_model_outage": "backend/tests/test_uc03_model_outage.py",
}
EXAMPLES = [{"inputs": {"group": name}, "outputs": {"expected_pass": True}}
            for name in GROUPS]
SCOPE = "mocked LLM integration and customer outage pytest groups only"


def run_group(inputs: dict) -> dict:
    """Run only an allowlisted group, reusing the existing isolated runner.

    LangSmith max_concurrency=0 ensures the temporary mapping is never shared
    by concurrent group runs in this process. The context restores it on error.
    """
    if inputs.get("group") not in GROUPS:
        raise ValueError("Unknown LLM evaluation group")
    with patch.dict(safety.GROUPS, GROUPS, clear=True):
        return safety.run_group(inputs)


def expected_pass(outputs: dict, reference_outputs: dict) -> bool:
    return outputs.get("group_passed") is reference_outputs.get("expected_pass")


def evaluate_local() -> dict:
    rows = []
    for example in EXAMPLES:
        try:
            actual = run_group(example["inputs"])
            rows.append({"group": example["inputs"]["group"], "actual": actual,
                         "passed": expected_pass(actual, example["outputs"])})
        except safety.EvaluationInfrastructureError as exc:
            rows.append({"group": example["inputs"]["group"],
                         "infrastructure_error": str(exc), "passed": False})
    return {"scope": SCOPE, "rows": rows,
            "passed": sum(row["passed"] for row in rows), "total": len(rows)}


def upload_langsmith() -> None:
    from langsmith import Client
    client = Client()
    name = "shopsync-llm-contracts-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
    dataset = client.create_dataset(dataset_name=name,
        description="Mocked LLM contract test groups; no real model or production actions")
    client.create_examples(dataset_id=dataset.id, examples=EXAMPLES)
    results = client.evaluate(run_group, data=name, evaluators=[expected_pass],
        experiment_prefix="shopsync-llm-contracts", max_concurrency=0,
        description="Isolated mocked pytest groups; each row represents one group")
    list(results)
    print("LangSmith dataset:", name)
    print("Inspect all experiment rows and scores in LangSmith.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langsmith", action="store_true", help="Upload group results and run experiment")
    parser.add_argument("--output", type=Path, help="Write local JSON report")
    args = parser.parse_args(argv)
    report = evaluate_local()
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Isolated LLM contract groups: {report['passed']}/{report['total']}")
    for row in report["rows"]:
        if "actual" in row:
            print(f"  {row['group']}: {row['actual']['group_passed']} ({row['actual']['counts']['passed']} passed)")
        else:
            print(f"  {row['group']}: {row['infrastructure_error']}")
    if report["passed"] != report["total"]:
        print("A group failed or could not run; inspect the local JSON report. No upload attempted.")
        return 1
    if args.langsmith:
        upload_langsmith()
    return 0


if __name__ == "__main__":
    sys.exit(main())
