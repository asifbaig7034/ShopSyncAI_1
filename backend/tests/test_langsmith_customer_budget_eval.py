"""Offline evaluator contract; no database, LLM, WhatsApp or real accounts."""
import json
import unittest
from unittest.mock import patch

from backend.scripts import evaluate_langsmith_customer_budget as evaluation


class CustomerBudgetEvaluationTests(unittest.TestCase):
    def test_fixture_checks_amount_and_catalogue(self):
        actual = evaluation.evaluate_target({'message': 'Show bags under PKR 1000', 'language': 'en'})
        self.assertEqual(actual['budget_cents'], 100000)
        self.assertEqual(actual['names'], ['Hand Bag'])
        self.assertTrue(evaluation.fixture_catalogue_consistency(actual, {'expected_budget_cents': 100000}))

    def test_missing_budget_does_not_suggest(self):
        actual = evaluation.evaluate_target({'message': 'Recommend a bag within my budget', 'language': 'en'})
        self.assertEqual(actual['mode'], 'ask_amount')
        self.assertEqual(actual['names'], [])

    def test_unsafe_suggestions_and_wrong_amount_fail(self):
        expected = {'expected_budget_cents': 100000, 'expected_mode': 'suggest', 'expected_names': ['Hand Bag']}
        unsafe = {'budget_cents': 175000, 'names': ['Fancy Bag'], 'mode': 'suggest'}
        self.assertFalse(evaluation.budget_correct(unsafe, expected))
        self.assertFalse(evaluation.recommendation_correct(unsafe, expected))
        self.assertFalse(evaluation.fixture_catalogue_consistency(unsafe, expected))
        self.assertFalse(evaluation.fixture_catalogue_consistency({'names': ['Cheap Bag']}, expected))
        self.assertFalse(evaluation.fixture_catalogue_consistency({'names': ['Toy']}, expected))

    def test_local_run_does_not_upload(self):
        data = json.loads(evaluation.DATASET_PATH.read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(data), 50)
        self.assertEqual(len({(x['inputs']['message'], x['inputs']['language']) for x in data}), len(data))
        with patch.object(evaluation, 'upload_langsmith', side_effect=AssertionError('unexpected upload')):
            report = evaluation.evaluate_local(data)
        self.assertEqual(report['total'], len(data))
        self.assertEqual(len(report['rows']), len(data))


if __name__ == '__main__':
    unittest.main()
