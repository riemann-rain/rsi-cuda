"""Offline checks of the archived first-request CUDA measurements."""
import hashlib
from itertools import permutations
import json
from pathlib import Path
import unittest

from rsi.workload import select


RESULTS = Path(__file__).resolve().parents[1] / "examples" / "results"
CPU_INPUTS = {"A2": "heldout_a2_cpu.json", "A3": "heldout_available_cpu.json"}
LABELS = ("B0", "B1", "B0-twin")


class HeldoutCUDAReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((RESULTS / "heldout_cuda.json").read_text(encoding="utf-8"))
        cls.cpu = {arm: json.loads((RESULTS / name).read_text(encoding="utf-8"))
                   for arm, name in CPU_INPUTS.items()}

    def test_frozen_request_model_and_crossed_orders(self):
        digest = hashlib.sha256((RESULTS / "heldout_qwen_cpu.zip").read_bytes()).hexdigest()
        self.assertEqual(self.report["archive_sha256"], digest)
        self.assertIs(self.report["model_files_unchanged"], True)
        self.assertEqual(self.report["device"]["class"], "cuda")
        self.assertEqual(set(self.report["arms"]), set(self.cpu))
        stack = self.report["stack"]
        self.assertNotIn(stack["device_runtime"], ("", "not_recorded", None))
        self.assertEqual(stack["allocator"], "native")
        self.assertIs(stack["inference_mode"], True)
        self.assertIs(stack["gradients"], False)
        orders_by_arm = []
        for arm, checkpoint in self.cpu.items():
            with self.subTest(arm=arm):
                group = self.report["arms"][arm]
                self.assertEqual(self.report["model"], checkpoint["model"]["model"])
                self.assertEqual(group["request"], checkpoint["request"])
                trials = group["trials"]
                self.assertEqual([row["block"] for row in trials],
                                 [block for block in range(6) for _ in LABELS])
                orders = [tuple(row["label"] for row in trials[start:start + 3])
                          for start in range(0, len(trials), 3)]
                self.assertCountEqual(orders, permutations(LABELS))
                orders_by_arm.append(orders)
        self.assertEqual(orders_by_arm[0], orders_by_arm[1])

    def test_token_scores_costs_and_fresh_state(self):
        for arm, group in self.report["arms"].items():
            req = self.cpu[arm]["request"]
            if arm == "A2":
                prompt_tokens = sum(req["segment_lengths"])
                lengths = req["candidate_lengths"]
            else:
                prompt_tokens = req["env_tokens"] + req["library_tokens"] + req["task_tokens"]
                lengths = req["candidate_tokens"]
            stats = {row["label"]: row["stats"] for row in self.cpu[arm]["cells"]}
            for row in group["trials"]:
                label = row["label"]
                with self.subTest(arm=arm, block=row["block"], label=label):
                    bits = row["bits"]
                    self.assertEqual(list(map(len, bits)), lengths)
                    selected = select(bits)
                    self.assertEqual(selected.bits_sha256, row["bits_sha256"])
                    self.assertEqual([str(value) for value in selected.means], row["means"])
                    self.assertEqual(list(selected.ranking), row["ranking"])
                    self.assertEqual(req["menu"][selected.choice_index], row["chosen"])
                    self.assertEqual(row["stats"], stats[label])
                    self.assertGreater(row["on_path_ns"], 0)
                    if label == "B1":
                        self.assertGreater(row["prefetch_ns"], 0)
                    else:
                        self.assertEqual(row["prefetch_ns"], 0)
                    self.assertEqual(row["on_path_ns"] + row["prefetch_ns"], row["total_ns"])
                    self.assertGreater(row["peak_allocated_bytes"], 0)
                    counters = row["counters"]
                    self.assertEqual(counters["h2d_bytes"], 8 * (prompt_tokens + sum(lengths)))
                    self.assertEqual(counters["d2h_bytes"], 4 * sum(lengths))
                    self.assertEqual(counters["h2d_calls"], 2 if label == "B1" else 1)
                    self.assertEqual(counters["d2h_calls"], 1)
                    self.assertEqual(counters["forward_calls"], 3 + sum(n > 1 for n in lengths))
                    self.assertEqual(counters["positions"], prompt_tokens + sum(n - 1 for n in lengths))

    def test_profile_ranges_and_result_comparison(self):
        from examples.heldout_cuda_profile import matches_bits

        profile = json.loads((RESULTS / "heldout_cuda_profile.json").read_bytes())
        raw_hash = hashlib.sha256((RESULTS / "heldout_cuda.json").read_bytes()).hexdigest()
        self.assertEqual(profile["cuda_reference_sha256"], raw_hash)
        self.assertIs(profile["model_files_unchanged"], True)
        for key in ("model", "stack", "archive_sha256"):
            self.assertEqual(profile[key], self.report[key])
        arm = self.report["arms"]["A3"]
        for key, value in profile["request"].items():
            self.assertEqual(value, arm["request"][key])
        reference = next(row for row in arm["trials"] if row["label"] == "B1")
        rows = profile["rows"]
        self.assertEqual([(r["pair"], r["position"]) for r in rows],
                         [(pair, pos) for pair in range(4) for pos in (0, 1)])
        for pair in range(4):
            self.assertEqual({r["profiled"] for r in rows if r["pair"] == pair}, {False, True})
        for row in rows:
            self.assertEqual(row["warmup"], row["pair"] == 0)
            self.assertEqual(row["matches_reference_bits"], row["bits"] == reference["bits"])
            self.assertEqual(row["matches_reference_winner"], row["chosen"] == reference["chosen"])
            self.assertEqual(select(row["bits"]).bits_sha256, row["bits_sha256"])
            if row["profiled"]:
                self.assertEqual(row["score_calls"], len(arm["request"]["menu"]))
                self.assertGreater(row["candidate_group_device_ns"], 0)
                self.assertLessEqual(row["candidate_group_device_ns"], row["decision_device_ns"])
            else:
                self.assertNotIn("candidate_group_device_ns", row)
        self.assertTrue(matches_bits(((11, 12), (13,)), [[11, 12], [13]]))
        self.assertFalse(matches_bits(((11, 12), (14,)), [[11, 12], [13]]))
