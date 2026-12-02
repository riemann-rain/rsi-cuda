import unittest

from examples.native_rejection_visibility import classify


class VisibilityTest(unittest.TestCase):
    def test_prior_effective_boundary_and_older_observation(self):
        earlier = {"effective_ns": 10}
        self.assertEqual(classify([], 10), ("cold", None))
        self.assertEqual(classify([earlier], 9), ("premature", None))
        self.assertEqual(classify([earlier], 10), ("tie_order_unresolved", None))
        self.assertEqual(classify([earlier, {"effective_ns": 12}], 11), ("eligible", earlier))
