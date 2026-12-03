"""Verify the score-reuse controls without loading a model or opening a device."""
from dataclasses import replace
from fractions import Fraction
from itertools import permutations
import json
import os
from pathlib import Path
import unittest

from examples.score_reuse_cuda import ScoreSlot, measure_pair
from examples.score_reuse_inputs import live_key, load
from rsi.backend import DecisionInput, DependencyInput
from rsi.schema import sha256_hex
from rsi.toy_backend import ToyEngine
from rsi.workload import ids_key, select


RESULTS = Path(__file__).resolve().parents[1] / "examples/results"


def request(env=(3, 5), lib=(4, 2)):
    e, l = ids_key(env), ids_key(env + lib)
    req = DecisionInput("source", e, l, (6, 9), ((0, 7), (1, 7)))
    return req, {e: DependencyInput(e, "env", None, env), l: DependencyInput(l, "lib", e, lib)}


def members():
    menu = ["a", "b"]
    source = dict(seq_id="seq", task_id="task", phase="eval", theorem_fingerprint="T",
                  env_fingerprint="E", library_version=1, scoring_rule="mean", menu=menu,
                  bound_candidates=[dict(option_id=m, check_input_hash=m) for m in menu],
                  request_id="source", ordinal=1, decision_ns=23, decision_id="first")
    target = dict(source, request_id="target", ordinal=2, decision_ns=38, decision_id="second")
    return {"source": source, "target": target}


IDENTITY = ({"weights_sha256": "mock"}, {"libraries": {"torch": "mock"}}, [{"capability": "mock"}])


class ScoreReuseTest(unittest.TestCase):
    def test_completed_slot_and_strict_visibility(self):
        slot = ScoreSlot()
        self.assertIsNone(slot.lookup("source", 12))
        source_words = [[1, 2], [3]]
        slot.publish("source", source_words, 12)
        source_words[0][1] = 99
        self.assertIsNone(slot.lookup("source", 11))
        self.assertIsNone(slot.lookup("source", 12))
        self.assertIsNone(slot.lookup("other", 13))
        self.assertEqual(slot.lookup("source", 13), ((1, 2), (3,)))
        slot.publish("replacement", ((4,),), 14)
        self.assertIsNone(slot.lookup("source", 15))
        self.assertIsNone(ScoreSlot().lookup("source", 13))

    def test_key_binds_only_live_inputs(self):
        manifest = members()
        source, target = manifest["source"], manifest["target"]
        req, deps = request()
        model, stack, device = IDENTITY
        mode = "serial"
        key = live_key(req, deps, source, model, stack, device, mode)
        self.assertNotEqual(source["decision_id"], target["decision_id"])
        self.assertLess(source["decision_ns"], target["decision_ns"])
        self.assertEqual(target["ordinal"], source["ordinal"] + 1)
        self.assertEqual(live_key(replace(req, request_id=target["request_id"]), deps, target,
                                  model, stack, device, mode), key)
        unrelated = dict(source, decision_ns=1, historical_choice="changed", historical_bits_sha256="changed")
        self.assertEqual(live_key(replace(req, request_id="later"), deps, unrelated, model, stack, device, mode), key)

        def check_miss(changed_req=req, changed_deps=deps, member=source, m=model, s=stack, d=device, algo=mode):
            self.assertNotEqual(live_key(changed_req, changed_deps, member, m, s, d, algo), key)

        for field in ("seq_id", "task_id", "phase", "theorem_fingerprint", "env_fingerprint", "scoring_rule"):
            with self.subTest(field=field):
                check_miss(member=dict(source, **{field: "other"}))
        check_miss(member=dict(source, library_version=source["library_version"] + 1))
        bound = [dict(c) for c in source["bound_candidates"]]
        bound[0]["check_input_hash"] = "0" * 64
        check_miss(member=dict(source, bound_candidates=bound))
        with self.assertRaises(ValueError):
            live_key(req, deps, dict(source, bound_candidates=bound[:-1]), model, stack, device, mode)
        check_miss(member=dict(source, menu=list(reversed(source["menu"])),
                               bound_candidates=list(reversed(source["bound_candidates"]))),
                   changed_req=replace(req, candidate_ids=tuple(reversed(req.candidate_ids))))
        check_miss(changed_req=replace(req, task_ids=req.task_ids + (1,)))
        changed = (req.candidate_ids[0] + (1,),) + req.candidate_ids[1:]
        check_miss(changed_req=replace(req, candidate_ids=changed))
        for dep_key in (req.env_key, req.lib_key):
            stale = {**deps, dep_key: replace(deps[dep_key], ids=deps[dep_key].ids + (1,))}
            with self.assertRaises(ValueError):
                live_key(req, stale, source, model, stack, device, mode)
        check_miss(*request(env=(5, 3)))
        check_miss(*request(lib=(2, 4)))
        check_miss(m=dict(model, weights_sha256="1" * 64))
        check_miss(s=dict(stack, libraries={**stack["libraries"], "torch": "other"}))
        check_miss(d=[dict(device[0], capability="other")])
        check_miss(algo="grouped")

    def test_toy_pair_scores_on_mismatch_and_resets_between_pairs(self):
        cfg = json.loads((RESULTS.parents[1] / "configs/physical.json").read_bytes())
        engine = ToyEngine(cfg["toy"])
        req, deps = request()
        pair = {"source": (req, deps), "target": (replace(req, request_id="target"), deps)}
        manifest = members()

        for mode, change_binding, expect_hit in (("uncached", False, False), ("cached", False, True),
                                                ("uncached-twin", False, False), ("cached", True, False)):
            if change_binding:
                manifest["target"]["bound_candidates"] = [dict(c, check_input_hash="changed")
                                                          for c in manifest["target"]["bound_candidates"]]
            with self.subTest(mode=mode, changed_binding=change_binding):
                result = measure_pair(engine, manifest, pair, IDENTITY, mode, {})
                source, target = result["requests"]
                self.assertFalse(source["cache_hit"])
                self.assertGreater(source["counters"]["forward_calls"], 0)
                self.assertEqual(expect_hit, target["cache_hit"])
                self.assertEqual(source["bits_sha256"], target["bits_sha256"])
                self.assertEqual(source["chosen"], target["chosen"])
                expected = dict.fromkeys(source["counters"], 0) if expect_hit else source["counters"]
                self.assertEqual(target["counters"], expected)
                self.assertEqual(source["key"] == target["key"], not change_binding)

    def test_anonymous_aggregate_accounting(self):
        summary = json.loads((RESULTS / "score_reuse_public.json").read_bytes())
        self.assertEqual(set(summary), {"pair_blocks", "modes", "paired"})
        self.assertEqual(summary["pair_blocks"], 6)
        modes = summary["modes"]
        self.assertEqual(set(modes), {"cached", "uncached", "uncached-twin"})
        baseline = modes["uncached"]
        for name, mode in modes.items():
            self.assertEqual(set(mode), {"source_wall_ns", "target_wall_ns", "both_requests_wall_ns",
                                         "measured_pair_wall_ns", "same_bits_as_history", "same_winner_as_history",
                                         "target_hits", "source_ready_at_native_arrival", "target_wall_within_40ms",
                                         "ready_hit_within_40ms_at_native_arrival", "forward_calls",
                                         "h2d_bytes", "d2h_bytes"})
            self.assertEqual(mode["target_hits"], 6 if name == "cached" else 0)
            self.assertEqual(mode["same_bits_as_history"], 12)
            self.assertEqual(mode["same_winner_as_history"], 12)
            for clock in ("source_wall_ns", "target_wall_ns", "both_requests_wall_ns", "measured_pair_wall_ns"):
                self.assertEqual(set(mode[clock]), {"min", "median", "max"})
                self.assertLessEqual(0, mode[clock]["min"])
                self.assertLessEqual(mode[clock]["min"], mode[clock]["median"])
                self.assertLessEqual(mode[clock]["median"], mode[clock]["max"])
            ready_hits = mode["ready_hit_within_40ms_at_native_arrival"]
            self.assertGreaterEqual(ready_hits, 0)
            for total in ("source_ready_at_native_arrival", "target_wall_within_40ms", "target_hits"):
                self.assertLessEqual(ready_hits, mode[total])
                self.assertLessEqual(mode[total], 6)
        self.assertEqual(set(summary["paired"]), {"cached", "uncached-twin"})
        for name in summary["paired"]:
            paired = summary["paired"][name]
            self.assertEqual(set(paired), {"target_delta_ns", "both_requests_delta_ns", "target_faster",
                                          "both_requests_faster", "target_same_bits", "target_same_winner",
                                          "measured_pair_delta_ns", "measured_pair_faster",
                                          "forward_calls_saved", "h2d_bytes_saved", "d2h_bytes_saved"})
            for metric in ("target_delta_ns", "both_requests_delta_ns", "measured_pair_delta_ns"):
                self.assertEqual(set(paired[metric]), {"min", "median", "max"})
                self.assertLessEqual(paired[metric]["min"], paired[metric]["median"])
                self.assertLessEqual(paired[metric]["median"], paired[metric]["max"])
            for metric in ("forward_calls", "h2d_bytes", "d2h_bytes"):
                self.assertGreater(baseline[metric], 0)
                self.assertEqual(baseline[metric] - modes[name][metric], paired[metric + "_saved"])
                self.assertEqual(modes[name][metric] * (2 if name == "cached" else 1), baseline[metric])
            for metric in ("target_faster", "both_requests_faster", "measured_pair_faster",
                           "target_same_bits", "target_same_winner"):
                self.assertIn(paired[metric], range(7))


LOCAL_INPUTS = ("RSI_SCORE_REUSE_REPORT", "RSI_SCORE_REUSE_SOURCE", "RSI_SCORE_REUSE_TOKENIZER")


@unittest.skipUnless(all(os.getenv(var) for var in LOCAL_INPUTS), "requires local score-reuse evidence")
class LocalScoreReuseEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        report_file, source_dir, tokenizer = (Path(os.environ[var]) for var in LOCAL_INPUTS)
        cls.report = json.loads(report_file.read_bytes())
        cls.manifest, cls.pair = load(source_dir, tokenizer)
        cls.choices_file = source_dir / "prefetch_deps" / "choices.jsonl"

    def test_source_and_target_match_the_historical_choices(self):
        rows = [json.loads(line) for line in self.choices_file.read_bytes().splitlines()]
        self.assertEqual(len(rows), self.manifest["counts"]["requests"])
        ledger = {row["request_id"]: row for row in rows}
        for role in ("source", "target"):
            member = self.manifest[role]
            historical = ledger[member["request_id"]]
            for field in ("seq_id", "ordinal", "task_id", "attempt_no", "step_index"):
                self.assertEqual(member[field], historical[field])
            self.assertEqual(member["menu"], historical["option_ids"])
            self.assertEqual(self.manifest["input_lengths"]["candidates"], historical["n_tokens"])
            self.assertEqual((member["historical_bits_sha256"], member["historical_choice"]),
                             (historical["logprob_bits_sha256"], historical["choice_id"]))

    def test_real_pair_and_cold_twin(self):
        from examples.score_reuse_summary import summarize

        report = self.report
        self.assertEqual(summarize(report, self.manifest), json.loads((RESULTS / "score_reuse_public.json").read_bytes()))
        self.assertIs(report["model_files_unchanged"], True)
        self.assertEqual(report["input_manifest_sha256"], sha256_hex(self.manifest))
        times = [self.manifest[role]["decision_ns"] for role in ("source", "target")]
        gap = times[1] - times[0]
        self.assertEqual([report["source_native_decision_ns"], report["target_native_decision_ns"]], times)
        self.assertEqual(report["native_gap_ns"], gap)
        self.assertGreater(gap, 0)
        selected = {digest: select(bits) for digest, bits in report["scores"].items()}
        self.assertTrue(all(result.bits_sha256 == digest for digest, result in selected.items()))
        sizes = self.manifest["input_lengths"]
        candidates = sizes["candidates"]
        prefix = sizes["env"] + sizes["lib"] + sizes["task"]
        cold = dict(h2d_bytes=8 * (prefix + sum(candidates)), d2h_bytes=4 * sum(candidates),
                    h2d_calls=1, d2h_calls=1, positions=prefix + sum(n - 1 for n in candidates),
                    forward_calls=3 + sum(n > 1 for n in candidates))
        modes = ("uncached", "cached", "uncached-twin")
        self.assertEqual(len(report["blocks"]), 18)
        seen = set()
        for block, order in enumerate(permutations(modes)):
            blocks = report["blocks"][3 * block:3 * block + 3]
            for pos, (mode, record) in enumerate(zip(order, blocks)):
                self.assertEqual((record["mode"], record["block"], record["position"]), (mode, block, pos))
                source, target = record["requests"]
                self.assertEqual(source["key"], target["key"])
                self.assertLessEqual(source["host_end_offset_ns"], target["host_start_offset_ns"])
                self.assertEqual(record["sum_request_wall_ns"], source["wall_ns"] + target["wall_ns"])
                delta = target["host_start_offset_ns"] - source["host_start_offset_ns"]
                self.assertEqual(record["measured_target_start_after_source_start_ns"], delta)
                self.assertEqual(record["measured_pair_wall_ns"], target["host_end_offset_ns"] - source["host_start_offset_ns"])
                ready = source["published_after_start_ns"] if mode == "cached" else source["wall_ns"]
                self.assertEqual(record["source_ready_elapsed_ns"], ready)
                self.assertEqual(record["source_ready_before_target"], ready < gap)
                self.assertEqual(record["source_completed_before_target"], source["wall_ns"] < gap)
                for role, row in zip(("source", "target"), record["requests"]):
                    with self.subTest(block=block, mode=mode, role=role):
                        member = self.manifest[role]
                        self.assertEqual((row["role"], row["request_id"]), (role, member["request_id"]))
                        expected_key = live_key(*self.pair[role], member, report["model"], report["stack"],
                                                report["device"]["devices"], "serial")
                        self.assertEqual(row["key"], expected_key)
                        self.assertEqual(row["wall_ns"], row["host_end_offset_ns"] - row["host_start_offset_ns"])
                        self.assertGreater(row["key_ns"], 0)
                        self.assertGreater(row["selection_ns"], 0)
                        self.assertGreaterEqual(row["wall_ns"], row["key_ns"] + row["selection_ns"])
                        self.assertGreater(row["peak_allocated_bytes"], 0)
                        digest = row["bits_sha256"]
                        seen.add(digest)
                        proof = selected[digest]
                        self.assertEqual(list(proof.n_tokens), candidates)
                        self.assertEqual(list(proof.ranking), row["ranking"])
                        self.assertEqual(list(proof.means), list(map(Fraction, row["means"])))
                        self.assertEqual(member["menu"][proof.choice_index], row["chosen"])
                        self.assertEqual(digest, member["historical_bits_sha256"])
                        self.assertEqual(row["chosen"], member["historical_choice"])
                        hit = role == "target" and mode == "cached"
                        self.assertEqual(row["cache_hit"], hit)
                        if hit:
                            self.assertEqual(digest, source["bits_sha256"])
                            self.assertIsNone(row["decision_device_ns"])
                            self.assertEqual(row["counters"], dict.fromkeys(cold, 0))
                        else:
                            self.assertGreater(row["decision_device_ns"], 0)
                            self.assertEqual(row["counters"], cold)
                        if role == "source" and mode == "cached":
                            self.assertGreater(row["published_after_start_ns"], 0)
                            self.assertLessEqual(row["published_after_start_ns"], row["wall_ns"])
                            self.assertLess(row["published_after_start_ns"], delta + target["lookup_after_start_ns"])
                        else:
                            self.assertIsNone(row["published_after_start_ns"])
        self.assertEqual(seen, set(report["scores"]))
