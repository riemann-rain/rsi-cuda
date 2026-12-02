from types import SimpleNamespace as NS
import unittest

from examples.native_rejection_retry import unchanged


class InitialNodeTest(unittest.TestCase):
    def test_same_kind_different_node_and_prior_progress(self):
        sim = NS(_graph=lambda task_id: NS(start="open_initial"))
        for node, steps, macro, expected in (("open_initial", [], None, True),
                                             ("open_other", [], None, False),
                                             ("open_initial", ["earlier_step"], None, False),
                                             ("open_initial", [], "previous_macro", False)):
            att = NS(state=node, applied=steps, used_macro_id=macro)
            with self.subTest(node=node, steps=steps, macro=macro):
                self.assertEqual(unchanged(sim, NS(task_id="t"), att), expected)
