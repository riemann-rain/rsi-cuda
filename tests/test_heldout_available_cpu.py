import json
import unittest
from zipfile import ZipFile

from examples.retraction_latency import ARCHIVE
from rsi.workload import select


class AvailableCPUReportTest(unittest.TestCase):
    def test_measured_service_and_unmasked_deadline(self):
        report = json.loads(ARCHIVE.with_name("heldout_available_cpu.json").read_text())
        with ZipFile(ARCHIVE) as z:
            score = json.loads(z.read("pair.json"))["available"]["scores"][0]
            self.assertEqual(report["model"], json.loads(z.read("model.json")))
        self.assertEqual(report["historical"], {k: score[k] for k in report["historical"]})
        menu = score["menu"]
        self.assertEqual(report["request"]["menu"], menu)
        baseline, prefetch, twin = report["cells"]
        for row in (baseline, prefetch, twin):
            self.assertEqual(row["bits"], baseline["bits"])
            selection = select(row["bits"])
            self.assertEqual(selection.bits_sha256, row["bits_sha256"])
            self.assertEqual(list(selection.n_tokens), report["request"]["candidate_tokens"])
            self.assertEqual(list(selection.ranking), row["ranking"])
            self.assertEqual([str(x) for x in selection.means], row["means"])
            self.assertEqual(menu[selection.choice_index], row["chosen"])
            self.assertEqual(row["chosen"], score["chosen"])
            self.assertEqual(row["total_ns"], row["on_path_ns"] + row["prefetch_ns"])
        self.assertEqual(prefetch["stats"]["prefetch_used"], 2)
        for name, cell in (("dedicated", prefetch), ("shared", baseline)):
            case = report["cases"][name]
            self.assertEqual(case["available_ns"] >= prefetch["prefetch_ns"], cell is prefetch)
            self.assertEqual(case["layout"], cell["label"])
            result = case["schedule"]
            self.assertEqual(result["first_request"]["decision_id"], score["decision_id"])
            self.assertEqual(result["added_first_score_ns"], cell["on_path_ns"])
            self.assertEqual(result["attempts"], ["timed_out"])
            self.assertEqual(result["score_slot_ns"], 280_000_000)
            self.assertEqual(result["free_slots_after_stop"], [dict(at_ns=9680000000, free_slots=1)])
            self.assertEqual((result["choices"], result["completed"], result["applied"], result["artifacts"]),
                             (0, 0, 0, []))
