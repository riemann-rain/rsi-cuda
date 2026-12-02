import unittest

from examples.native_positive_retry import leaders


class PositiveRetrySupportTest(unittest.TestCase):
    def test_unique_source_support_and_ties(self):
        self.assertEqual(leaders({}), [])
        self.assertEqual(leaders({"a": {"x": {}}, "b": {"y": {}}}), ["a", "b"])
        self.assertEqual(leaders({"a": {"x": {}, "z": {}}, "b": {"y": {}}}), ["a"])
