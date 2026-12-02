import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import heldout_late_verification as late


class LateVerificationTest(unittest.TestCase):
    def test_extended_window_observes_late_heldout_delivery(self):
        def checkpoint(file):
            return json.loads(late.queue.race.ARCHIVE.with_name(file).read_text())

        records = checkpoint("heldout_lean_service.json")["records"]
        baseline = checkpoint("heldout_verification_queue.json")["A3"]["fallback_historical"]
        measured = checkpoint("heldout_available_cpu.json")
        with TemporaryDirectory() as tmp, patch.object(late.queue.race, "match", return_value=baseline["matched_history"]):
            row = late.observe(Path(tmp) / "A3", None, "A3", measured, records, baseline)
        self.assertIsNone(row["original_window"]["delivery_ns"])
        self.assertLess(row["original_window"]["observation_end_ns"], row["finished_ns"])
        self.assertEqual(row["observation_end_ns"], 80_000_000 + late.TAIL_NS)
        self.assertEqual(row["outcome"], "late_checked")
        for key in ("scheduled_finish_ns", "delivery_ns", "released_ns", "closed_ns"):
            self.assertEqual(row[key], row["finished_ns"])
        self.assertEqual(row["free_verifier_slots_at_end"], 1)
        feedback, = row["validation_feedback"]
        self.assertEqual(row["certificate_ids"], [feedback["evidence_id"]])
        self.assertEqual(feedback["evidence_label"], "sim_check")
        self.assertIs(feedback["timely"], False)
        self.assertIs(feedback["writeback"], False)
