import json
import unittest

from examples.retraction_latency import ARCHIVE
from rsi.workload import select


class A2DeliveryTest(unittest.TestCase):
    def test_factorial_evidence(self):
        def load(name):
            return json.loads(ARCHIVE.with_name(name).read_text())

        measurement = load("heldout_a2_cpu.json")
        delivery = load("heldout_a2_delivery.json")
        request = load("heldout_a2_request.json")
        self.assertEqual(measurement["request"], request)
        self.assertEqual(delivery["prefix_sha256"], request["prefix_sha256"])
        self.assertEqual(delivery["visible_versions"], list(range(1, 21)))
        cold, hot, twin = measurement["cells"]
        self.assertEqual([r["label"] for r in (cold, hot, twin)], ["B0", "B1", "B0-twin"])
        for row in measurement["cells"]:
            self.assertEqual(row["bits"], cold["bits"])
            scores = select(row["bits"])
            self.assertEqual(row["bits_sha256"], scores.bits_sha256)
            self.assertEqual(row["means"], [str(m) for m in scores.means])
            self.assertEqual(row["ranking"], list(scores.ranking))
            self.assertEqual(request["menu"][scores.choice_index], row["chosen"])
            self.assertEqual(list(scores.n_tokens), request["candidate_lengths"])
            self.assertEqual(row["total_ns"], row["prefetch_ns"] + row["on_path_ns"])
        self.assertLess(delivery["longest_idle_ns"], hot["prefetch_ns"])
        self.assertGreaterEqual(delivery["arrival_ns"] - delivery["sequence_start_ns"], hot["prefetch_ns"])
        self.assertEqual(delivery["A2_effective_layout"], dict(dedicated="B1", shared="B0"))
        for row in (cold, hot):
            case = delivery["A2"][row["label"]]
            self.assertEqual(case["first_request"]["decision_id"], request["request_id"])
            self.assertEqual(case["added_first_score_ns"], row["on_path_ns"])
            self.assertEqual(case["free_slots_after_stop"], [dict(at_ns=9680000000, free_slots=1)])
            self.assertEqual(case["score_slot_ns"], request["budget_remaining_ns"])
            self.assertEqual(case["attempts"], ["timed_out"])
            self.assertEqual((case["choices"], case["completed"], case["applied"], case["artifacts"]), (0, 0, 0, []))
        self.assertEqual(delivery["A3"], load(delivery["A3_source"])["cases"])
