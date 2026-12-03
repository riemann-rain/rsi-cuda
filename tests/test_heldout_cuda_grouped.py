"""Verify the archived equal-length scoring comparison without a device."""
from collections import Counter
import hashlib
from itertools import permutations
import json
from pathlib import Path
import unittest

from examples.heldout_cuda_grouped_summary import summarize
from rsi.workload import select


RESULTS = Path(__file__).resolve().parents[1] / "examples" / "results"


class GroupedMeasurementTest(unittest.TestCase):
    def test_score_ready_at_cutoff(self):
        report = json.loads((RESULTS / "heldout_cuda_grouped.json").read_bytes())
        intervals = {"serial": 39_999_999, "grouped": 40_000_000, "serial-twin": 40_000_001}
        for row in report["rows"]:
            row["on_path_ns"] = intervals[row["mode"]]
            row["total_ns"] = row["on_path_ns"] + row["prefetch_ns"]
        cells = summarize(report)["cells"]
        self.assertEqual([cells[mode]["on_path_by_40ms"] for mode in intervals], [6, 6, 0])
        self.assertEqual([cells[mode]["on_path_under_40ms"] for mode in intervals], [6, 0, 0])

    def test_pairs_match_inputs_scores_and_work(self):
        raw = (RESULTS / "heldout_cuda.json").read_bytes()
        baseline = json.loads(raw)
        report = json.loads((RESULTS / "heldout_cuda_grouped.json").read_bytes())
        self.assertEqual(report["cuda_reference_sha256"], hashlib.sha256(raw).hexdigest())
        for key in ("archive_sha256", "model", "stack"):
            self.assertEqual(report[key], baseline[key])
        self.assertTrue(report["model_files_unchanged"])
        self.assertEqual(report["device"]["devices"], baseline["device"]["devices"])
        arm = baseline["arms"]["A3"]
        request = arm["request"]
        self.assertEqual(report["request"], request)
        ref = next(row for row in arm["trials"] if row["label"] == "B1")
        self.assertEqual(report["reference_B1_bits_sha256"], ref["bits_sha256"])
        lengths = request["candidate_tokens"]
        buckets = Counter(n for n in lengths if n > 1)
        grouped_forwards = 3 + sum((count + 3) // 4 for count in buckets.values())
        seen = set()
        modes = ("serial", "grouped", "serial-twin")
        self.assertEqual(len(report["rows"]), 18)
        for block, order in enumerate(permutations(modes)):
            rows = report["rows"][3 * block:3 * block + 3]
            self.assertEqual(tuple(r["mode"] for r in rows), order)
            for position, row in enumerate(rows):
                with self.subTest(block=block, mode=row["mode"]):
                    self.assertEqual((row["block"], row["position"], row["label"]), (block, position, "B1"))
                    digest = row["bits_sha256"]
                    bits = report["scores"][digest]
                    seen.add(digest)
                    self.assertEqual(list(map(len, bits)), lengths)
                    selected = select(bits)
                    self.assertEqual(selected.bits_sha256, digest)
                    self.assertEqual([str(v) for v in selected.means], row["means"])
                    self.assertEqual(list(selected.ranking), row["ranking"])
                    self.assertEqual(request["menu"][selected.choice_index], row["chosen"])
                    self.assertEqual(bits == ref["bits"], row["matches_reference_bits"])
                    self.assertEqual(row["chosen"] == ref["chosen"], row["matches_reference_winner"])
                    expected = dict(ref["counters"])
                    if row["mode"] == "grouped":
                        expected["forward_calls"] = grouped_forwards
                    self.assertEqual(row["counters"], expected)
                    self.assertEqual(row["stats"], ref["stats"])
                    self.assertEqual(row["total_ns"], row["prefetch_ns"] + row["on_path_ns"])
                    for field in ("prefetch_ns", "on_path_ns", "decision_device_ns", "peak_allocated_bytes"):
                        self.assertGreater(row[field], 0)
        self.assertEqual(seen, set(report["scores"]))
