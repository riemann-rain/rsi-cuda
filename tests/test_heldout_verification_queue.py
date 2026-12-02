import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import heldout_verification_queue as queue


class VerificationQueueTest(unittest.TestCase):
    def setUp(self):
        self.records = json.loads(queue.race.ARCHIVE.with_name("heldout_lean_service.json").read_text())["records"]

    def test_reject_unknown_expanded_and_falsified_keys(self):
        for key in ("wrong", self.records["available"]["expanded_hash"], self.records["falsifier"]["expanded_hash"], None):
            with self.assertRaisesRegex(ValueError, "no matched accepted"):
                queue.accepted_service(self.records, key)

    def test_live_pending_service_and_deadline_completion(self):
        measured = json.loads(queue.race.ARCHIVE.with_name("heldout_available_cpu.json").read_text())
        with TemporaryDirectory() as tmp, patch.object(queue.race, "match", return_value=[]):
            for name, duration, outcome in (("historical", None, "pending"), ("tie", 14320000, "timely_checked"),
                                            ("after", 14320001, "late_checked")):
                r = queue.run(Path(tmp)/name, None, "A3", measured, self.records, queue.race.CUTOFF_NS,
                              "historical" if duration is None else "synthetic", synthetic_ns=duration)
                self.assertEqual(r["outcome"], outcome)
                self.assertEqual(r["started_ns"], r["produced_ns"])
                self.assertEqual(r["produced_ns"], 65680000)
                self.assertEqual(r["finished_ns"], r["delivery_ns"])
                self.assertEqual(r["released_ns"], r["finished_ns"])
                if duration is None:
                    self.assertIsNone(r["delivery_ns"])
                    self.assertEqual(r["certificate_ids"], [])
                    self.assertGreater(r["scheduled_finish_ns"], r["observation_end_ns"])
                    self.assertEqual(r["unsubscribed"], [])
                    self.assertEqual(r["free_verifier_slots_at_end"], 0)
                else:
                    self.assertEqual(r["delivery_ns"], r["started_ns"] + duration)
                    self.assertEqual(r["free_verifier_slots_at_end"], 1)
