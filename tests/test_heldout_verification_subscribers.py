import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import heldout_verification_subscribers as probes


class SubscriberReplayTest(unittest.TestCase):
    def test_shared_service_and_delivery(self):
        def read(file):
            return json.loads(probes.queue.race.ARCHIVE.with_name(file).read_text())

        baseline = read("heldout_late_verification.json")["A3"]
        with TemporaryDirectory() as tmp, patch.object(probes.queue.race, "match",
                                                      return_value=baseline["matched_history"]):
            for mode in ("running", "completed", "unsubscribe"):
                with self.subTest(mode=mode):
                    r = probes.run(Path(tmp) / mode, None, "A3", read("heldout_available_cpu.json"),
                                   read("heldout_lean_service.json")["records"], baseline, mode)
                    p = r["probe"]
                    self.assertEqual(len(r["starts"]), 1)
                    self.assertEqual(len(r["finishes"]), 1)
                    self.assertEqual(r["service_ns"], baseline["charged_ns"])
                    original, *others = r["deliveries"]
                    self.assertEqual(original["at_ns"], baseline["delivery_ns"])
                    self.assertFalse(any(d["writeback"] for d in r["deliveries"]))
                    self.assertIs(p["committed_on_join"], mode == "completed")
                    self.assertFalse(p["certificate_index_visible_on_join"])
                    if mode == "unsubscribe":
                        self.assertEqual(others, [])
                        self.assertEqual(r["unsubscribed"], [p["attempt_id"]])
                    else:
                        second, = others
                        self.assertEqual(second["attempt_id"], p["attempt_id"])
                        self.assertEqual(second["certificate"], original["certificate"])
                        self.assertEqual(second["at_ns"], original["at_ns"] + int(mode == "completed"))
                        self.assertEqual(second["service_ns"], 0 if mode == "completed" else r["service_ns"])
                    if mode == "completed":
                        self.assertEqual(set(p["mismatch_refusals"]),
                                         {"theorem_fingerprint", "env_fingerprint", "tactic_text"})
