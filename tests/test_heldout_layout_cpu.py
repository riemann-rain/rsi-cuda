"""Check the published single-request Qwen evidence without model inference."""
from pathlib import Path
import json
import unittest
from zipfile import ZipFile

from examples.retraction_latency import ARCHIVE, SHA256
from rsi.workload import select


class HeldoutLayoutEvidenceTest(unittest.TestCase):
    def test_scores_accounting_and_cancellation(self):
        report = json.loads((Path(ARCHIVE).parent / "heldout_layout_cpu.json").read_text())
        with ZipFile(ARCHIVE) as z:
            arm = json.loads(z.read("pair.json"))["masked"]
            self.assertEqual(report["model"], json.loads(z.read("model.json")))
        reference = arm["scores"][0]
        request = report["request"]
        self.assertEqual(report["archive_sha256"], SHA256)
        self.assertEqual(request["input_digest"], reference["input_digest"])
        self.assertEqual(request["menu"], reference["menu"])
        self.assertEqual(request["reference_bits_digest"], reference["bits_digest"])
        self.assertEqual(request["request_id"], reference["decision_id"])
        cold, prefetch, twin = report["cells"]
        self.assertEqual([c["label"] for c in (cold, prefetch, twin)], ["B0", "B1", "B0-twin"])
        for c in (cold, prefetch, twin):
            score = select(c["bits"])
            self.assertEqual(c["bits"], cold["bits"])
            self.assertTrue(c["matches_B0_bits"])
            self.assertEqual(score.bits_sha256, c["bits_sha256"])
            self.assertFalse(c["matches_reference_bits"])
            self.assertNotEqual(score.bits_sha256, reference["bits_digest"])
            self.assertEqual([str(x) for x in score.means], c["means"])
            self.assertEqual(list(score.n_tokens), request["candidate_tokens"])
            self.assertEqual(list(score.ranking), c["ranking"])
            self.assertEqual(request["menu"][score.choice_index], c["chosen"])
            self.assertEqual(c["chosen"], reference["chosen"])
            self.assertTrue(c["matches_reference_choice"])
            hot = 2 if c is prefetch else 0
            self.assertEqual(c["stats"]["cold_loads"], 2 - hot)
            for key in ("hot_loads", "prefetch_loads", "prefetch_used"):
                self.assertEqual(c["stats"][key], hot)
            self.assertEqual(c["stats"]["prefetch_wasted"], 0)
            self.assertEqual(c["prefetch_ns"] > 0, c is prefetch)
            self.assertEqual(c["total_ns"], c["prefetch_ns"] + c["on_path_ns"])
            for field in ("on_path_ns", "total_ns"):
                replay = c["schedule"][field]
                self.assertEqual(replay["added_first_score_ns"], c[field])
                self.assertEqual(replay["first_request"]["decision_id"], request["request_id"])
                self.assertEqual(replay["outcome"], "timed_out")
                self.assertEqual(replay["score_slot_ns"], 280_000_000)
                self.assertEqual((replay["choices"], replay["completed"], replay["artifacts"]), (0, 0, []))
