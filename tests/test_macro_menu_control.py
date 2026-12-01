"""End-to-end controls for the single-decision A3 experiment."""
import tempfile
import unittest
from pathlib import Path

from examples.macro_menu_control import experiment


class MacroMenuControlTests(unittest.TestCase):
    def test_published_macro_is_removed_only_at_pivot(self):
        with tempfile.TemporaryDirectory() as root:
            r = experiment("dec-ed037db7543a6d7dea53e87a", Path(root) / "pair")
        normal, masked = r["normal"], r["masked"]
        self.assertEqual(r["removed"], [normal["pivot"]["chosen"]])
        self.assertEqual(masked["pivot"]["chosen"], "inv_intro")
        self.assertEqual(normal["attempts"][0]["steps"], masked["attempts"][0]["steps"])
        for arm in (normal, masked):
            self.assertEqual(arm["closed"]["outcome"], "timely_checked")
            self.assertEqual(arm["attempts"][0]["certificate"]["evidence_label"], "sim_check")

    def test_empty_mask_reproduces_every_hashed_log(self):
        with tempfile.TemporaryDirectory() as root:
            r = experiment("dec-eead164ae58cc3b399d8c217", Path(root) / "pair")
        self.assertEqual(r["removed"], [])
        self.assertEqual(r["normal"]["hashes"], r["masked"]["hashes"])
