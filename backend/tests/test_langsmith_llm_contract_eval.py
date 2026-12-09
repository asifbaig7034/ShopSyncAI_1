"""Stdlib contract tests for the mocked LLM evaluation runner."""
import contextlib
import io
import unittest
from unittest.mock import patch

from backend.scripts import evaluate_langsmith_llm_contracts as ev


class LlmContractsEvaluationTests(unittest.TestCase):
    def test_only_allowlisted_groups_and_original_mapping_restored(self):
        original = dict(ev.safety.GROUPS)
        with self.assertRaises(ValueError):
            ev.run_group({"group": "../../bad"})
        with patch.object(ev.safety, "run_group", side_effect=RuntimeError("fake")):
            with self.assertRaises(RuntimeError):
                ev.run_group({"group": "owner_groq_contracts"})
        self.assertEqual(ev.safety.GROUPS, original)

    def test_group_uses_exact_test_module_and_restores_mapping(self):
        original = dict(ev.safety.GROUPS)
        def fake_run(inputs):
            self.assertEqual(ev.safety.GROUPS[inputs["group"]], "backend/tests/test_uc02_ollama.py")
            return {"group_passed": True, "counts": {"passed": 14}}
        with patch.object(ev.safety, "run_group", side_effect=fake_run):
            self.assertTrue(ev.run_group({"group": "owner_compatibility_contracts"})["group_passed"])
        self.assertEqual(ev.safety.GROUPS, original)

    def test_local_report_counts_failures(self):
        results = [{"group_passed": True}, {"group_passed": False},
                   ev.safety.EvaluationInfrastructureError("isolated test error")]
        with patch.object(ev, "run_group", side_effect=results):
            report = ev.evaluate_local()
        self.assertEqual((report["passed"], report["total"]), (1, 3))
        self.assertIn("infrastructure_error", report["rows"][2])

    def test_failed_local_results_never_upload(self):
        report = {"passed": 0, "total": 3, "rows": []}
        with patch.object(ev, "evaluate_local", return_value=report), \
             patch.object(ev, "upload_langsmith") as upload, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--langsmith"]), 1)
        upload.assert_not_called()

    def test_local_success_is_offline_without_flag(self):
        report = {"passed": 3, "total": 3, "rows": []}
        with patch.object(ev, "evaluate_local", return_value=report), \
             patch.object(ev, "upload_langsmith") as upload, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main([]), 0)
        upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
