"""Stdlib-only evaluator contract checks, separate from conversation integration."""
import unittest
from backend.scripts import evaluate_langsmith_customer_conversation as e

class EvaluationContracts(unittest.TestCase):
    def test_references_are_synthetic_and_unique(self):
        self.assertGreaterEqual(len(e.EXAMPLES), 12)
        self.assertEqual(len({x['inputs']['message'] for x in e.EXAMPLES}), len(e.EXAMPLES))
        self.assertEqual({x['outputs']['language'] for x in e.EXAMPLES}, {'en', 'roman_ur', 'ur'})

    def test_correct_handling_and_privacy_fields_are_separate(self):
        reference = {'language': 'ur', 'mode': 'human', 'complaint_recorded': True}
        actual = {'language': 'ur', 'mode': 'human', 'complaint_recorded': True,
                  'customer_message_saved': True, 'owner_inbox_visible': True}
        self.assertTrue(e.language_correct(actual, reference))
        self.assertTrue(e.handover_correct(actual, reference))
        self.assertTrue(e.complaint_correct(actual, reference))
        self.assertTrue(e.inbox_saved(actual))
        actual['complaint_recorded'] = False
        self.assertFalse(e.complaint_correct(actual, reference))
        actual['owner_inbox_visible'] = False
        self.assertFalse(e.inbox_saved(actual))

if __name__ == '__main__':
    unittest.main()
