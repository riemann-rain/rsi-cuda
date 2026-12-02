import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import heldout_budget_race as race


class BudgetRaceTest(unittest.TestCase):
    def test_live_tie_and_stale_score(self):
        data = json.loads(race.ARCHIVE.with_name("heldout_available_cpu.json").read_text())
        with TemporaryDirectory() as tmp, patch.object(race, "match", return_value=[]):
            for offset, source, timing in ((-1, "score", "late_checked"), (0, "score", "late_checked"),
                                           (1, "cutoff", "timely_checked")):
                report = race.run_case(Path(tmp) / str(offset), "A3", data["request"], data["cells"][1],
                                       race.CUTOFF_NS + offset, None)
                submit, publish, stale = report["race"]
                self.assertEqual(publish["source"], source)
                self.assertEqual(publish["free_before_launch"], 1)
                self.assertEqual(publish["at_ns"]-submit["at_ns"], race.CUTOFF_NS + min(0, offset))
                self.assertEqual((stale["event"], stale["status"]), ("stale", "running"))
                self.assertEqual(stale["kind"], "score" if source == "cutoff" else "cutoff")
                self.assertEqual(report["outcome"], timing)
                self.assertEqual(len(report["choices"]), 1 if source == "cutoff" else 4)

    def test_measured_artifacts_match_immediate_controls(self):
        budget = json.loads(race.ARCHIVE.with_name("heldout_budget_race.json").read_text())
        immediate = json.loads(race.ARCHIVE.with_name("heldout_immediate_native.json").read_text())
        for arm, rows in budget.items():
            for layout in ("B0", "B1"):
                row = rows["measured_" + layout]
                native = immediate[arm]
                self.assertEqual(row["wait_ns"], race.CUTOFF_NS)
                self.assertEqual(row["race"][1]["source"], "cutoff")
                self.assertEqual(row["choices"], native["choices"])
                self.assertEqual(row["atomic"], native["atomic"])
                self.assertEqual(row["artifacts"], native["matched_artifacts"])
                self.assertEqual(row["delivery_after_ns"], native["delivery_after_ns"] + race.CUTOFF_NS)
                self.assertEqual(row["outcome"], "timely_checked")
