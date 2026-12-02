"""Recorded scores become usable at completion; grace can interrupt scoring."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.retraction_latency import measure


class RetractionLatencyTest(unittest.TestCase):
    def test_measured_timeout_and_completion_tie(self):
        with TemporaryDirectory() as work:
            report = measure(Path(work) / "replay")
        self.assertIsNone(report["available_first_score_ns"])
        self.assertEqual(report["zero"]["outcome"], "late_checked")
        self.assertEqual(report["measured"]["status_at_deadline"], "running")
        self.assertIsNone(report["measured"]["first_choice"])
        self.assertEqual(report["measured"]["score_slot_ns"], 280_000_000)
        self.assertEqual(report["at_grace"]["first_choice"], "inv_intro")
        self.assertEqual(report["at_grace"]["first_choice_after_ns"], 280_000_000)
        self.assertEqual(report["at_grace"]["completed"], 0)
        self.assertIsNone(report["after_grace"]["first_choice"])
