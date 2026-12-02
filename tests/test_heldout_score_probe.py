"""Cross-check the diagnostic endpoints against both existing archives."""
from fractions import Fraction
import json
import unittest

from examples.heldout_score_drift import ARCHIVE, audit
from rsi.workload import select


class HeldoutScoreProbeTest(unittest.TestCase):
    def test_first_changed_option_and_endpoints(self):
        baseline = audit()
        layout = json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())
        probe = json.loads(ARCHIVE.with_name("heldout_score_probe.json").read_text())
        i = layout["request"]["menu"].index(probe["option"])
        self.assertEqual(probe["input_digest"], baseline["input_digest"])
        self.assertEqual(probe["option"], baseline["first_changed_option"])
        self.assertEqual(baseline["reference_ranking"], baseline["layout_ranking"])
        self.assertTrue(all(Fraction(c["delta"]) != 0 for c in baseline["candidates"]))
        self.assertGreater(Fraction(baseline["reference_gap"]), 2 * Fraction(baseline["max_abs_observed_delta"]))
        rows = probe["rows"]
        for row in rows.values():
            self.assertEqual(len(row["bits"]), len(probe["token_ids"]))
            self.assertEqual(row["mean"], str(select([row["bits"]]).means[0]))
        self.assertEqual(rows["reference"]["mean"], baseline["candidates"][i]["reference"])
        self.assertEqual(rows["env_lib_task"]["bits"], layout["cells"][0]["bits"][i])
        self.assertEqual(rows["reference"], rows["reference_twin"])
        for key, indices in probe["mismatching_token_indices"].items():
            left, right = key.split("/")
            self.assertEqual(indices, [j for j, (a, b) in enumerate(zip(rows[left]["bits"], rows[right]["bits"]))
                                       if a != b])
        self.assertEqual(probe["mismatching_token_indices"]["reference/joined_prompt"], [1])
        self.assertEqual(probe["mismatching_token_indices"]["joined_prompt/env_lib_task"], [0, 1])
