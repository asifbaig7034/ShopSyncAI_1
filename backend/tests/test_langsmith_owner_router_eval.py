"""The evaluation must remain read-only and fail visibly on routing errors."""
import json
import unittest
from unittest.mock import patch

from backend.scripts import evaluate_langsmith_owner_router as evaluation


class LocalRouterEvaluationTests(unittest.TestCase):
    def test_exact_match_is_order_independent_but_detects_extraneous_labels(self):
        expected = {"expected_intents": ["orders", "stock"]}
        self.assertTrue(evaluation.routing_exact_match({"intents": ["stock", "orders"]}, expected))
        self.assertFalse(evaluation.routing_exact_match({"intents": ["stock", "orders", "risk"]}, expected))

    def test_report_counts_success_and_failure_by_category(self):
        examples = [
            {"inputs": {"message": "show orders"},
             "outputs": {"expected_intents": ["orders"], "category": "normal"}},
            {"inputs": {"message": "show stock"},
             "outputs": {"expected_intents": ["orders"], "category": "normal"}},
        ]
        result = evaluation.evaluate_local(examples)
        self.assertEqual((result["passed"], result["total"]), (1, 2))
        self.assertEqual(result["by_category"]["normal"], {"passed": 1, "total": 2})
        self.assertEqual([r["passed"] for r in result["rows"]], [True, False])
        self.assertTrue(all(r["router_elapsed_ms"] >= 0 for r in result["rows"]))

    def test_local_evaluation_never_calls_langsmith(self):
        with patch.object(evaluation, "upload_langsmith", side_effect=AssertionError("unexpected upload")):
            evaluation.evaluate_local([{ "inputs": {"message": "show orders"},
                "outputs": {"expected_intents": ["orders"], "category": "normal"}}])

    def test_dataset_has_independent_examples_and_required_fields(self):
        examples = json.loads(evaluation.DATASET_PATH.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(examples), 50)
        self.assertEqual(len(examples), len({x["inputs"]["message"] for x in examples}))
        for example in examples:
            self.assertIsInstance(example["outputs"]["expected_intents"], list)
            self.assertTrue(example["outputs"]["expected_behavior"])
            self.assertTrue(example["outputs"]["category"])


if __name__ == "__main__":
    unittest.main()
