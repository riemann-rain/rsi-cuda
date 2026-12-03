"""Verify the historical request selection and paired CUDA scores on the CPU."""
from fractions import Fraction
import hashlib
from itertools import permutations
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from examples.competitive_cuda_request import load, same_forward, select_request
from examples.heldout_cuda_grouped_summary import summarize
from rsi.schema import sha256_hex
from rsi.workload import ids_key, select


RESULTS = Path(__file__).resolve().parents[1] / "examples" / "results"
CHOICES_SHA = "89dcce3c034be196bad71b317a3018ca4ff45833e071ffeda7370dbf628ae3dc"


class CompetitiveCUDA(unittest.TestCase):
    def test_historical_selection_from_all_choices(self):
        with ZipFile(RESULTS / "competitive_cuda_choices.zip") as archive:
            raw = archive.read("choices.jsonl")
        self.assertEqual(hashlib.sha256(raw).hexdigest(), CHOICES_SHA)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(len(rows), 438)
        self.assertEqual(len({r["request_id"] for r in rows}), len(rows))
        eligible = []
        for row in rows:
            lengths = row["n_tokens"]
            means = [Fraction(value) / n for value, n in zip(row["score_sum"], lengths)]
            ranking = sorted(range(len(means)), key=lambda i: (-means[i], i))
            self.assertEqual(ranking, row["ranking"])
            if len(ranking) < 2:
                continue
            first, second = ranking[:2]
            margin = means[first] - means[second]
            self.assertEqual(margin, Fraction(row["margin"]))
            if lengths[first] > 1 and lengths[first] == lengths[second]:
                bucket = [i for i, n in enumerate(lengths) if n == lengths[first]]
                if bucket.index(first) // 4 == bucket.index(second) // 4:
                    eligible.append((margin, row["seq_id"], row["ordinal"], row["request_id"]))
        evidence, req, deps = load()
        self.assertEqual(evidence["session_id"], "ffd5ce489c80-s0")
        self.assertEqual(evidence["eligible_count"], len(eligible))
        self.assertEqual(req.request_id, min(eligible)[-1])
        selected = next(row for row in rows if row["request_id"] == req.request_id)
        self.assertEqual(evidence["historical"], selected)
        self.assertEqual(list(map(len, req.candidate_ids)), selected["n_tokens"])
        env, lib = deps[req.env_key].ids, deps[req.lib_key].ids
        self.assertEqual(req.env_key, ids_key(env))
        self.assertEqual(req.lib_key, ids_key(tuple(env) + tuple(lib)))
        self.assertEqual(deps[req.lib_key].parent, req.env_key)
        self.assertEqual(sha256_hex(dict(env=env, lib=lib, task=req.task_ids, candidates=req.candidate_ids)),
                         evidence["input_digest"])

    def test_group_boundary_and_margin_tie_break(self):
        lengths = [3, 5, 3, 3, 3, 3]
        self.assertTrue(same_forward(lengths, [2, 4, 0, 1, 3, 5]))
        self.assertFalse(same_forward(lengths, [4, 5, 0, 1, 2, 3]))
        self.assertFalse(same_forward([1, 1], [0, 1]))
        rows = [dict(seq_id=seq, ordinal=ordinal, request_id=key, n_tokens=[2, 2],
                     ranking=[0, 1], margin="0/1")
                for seq, ordinal, key in (("b", 0, "a"), ("a", 2, "b"),
                                          ("a", 1, "z"), ("a", 1, "c"))]
        winner, count = select_request(rows)
        self.assertEqual((winner["request_id"], count), ("c", 4))

    def test_all_paired_measurements(self):
        evidence, req, deps = load()
        report = json.loads((RESULTS / "competitive_cuda_grouped.json").read_bytes())
        margins = summarize(report)["top_two_margin_by_digest"]
        historical = evidence["historical"]
        self.assertEqual(report["historical"], historical)
        self.assertEqual(report["request"]["input_digest"], evidence["input_digest"])
        self.assertEqual(report["request"]["menu"], historical["option_ids"])
        self.assertEqual(report["selection_sha256"], sha256_hex(evidence))
        self.assertEqual(report["historical_model"], evidence["model"])
        self.assertEqual(report["model"], evidence["reference_model"])
        self.assertEqual(report["stack"], evidence["stack"])
        self.assertIs(report["model_files_unchanged"], True)
        lengths = historical["n_tokens"]
        self.assertEqual(len(lengths), 3)
        self.assertEqual(len(set(lengths)), 1)
        prefix = len(deps[req.env_key].ids) + len(deps[req.lib_key].ids) + len(req.task_ids)
        historical_matches = []
        distinct = set()
        modes = ("serial", "grouped", "serial-twin")
        self.assertEqual(len(report["rows"]), 18)
        for block, order in enumerate(permutations(modes)):
            rows = report["rows"][3 * block:3 * block + 3]
            self.assertEqual(tuple(r["mode"] for r in rows), order)
            for position, row in enumerate(rows):
                with self.subTest(block=block, mode=row["mode"]):
                    self.assertEqual((row["position"], row["block"], row["label"]), (position, block, "B1"))
                    digest = row["bits_sha256"]
                    distinct.add(digest)
                    bits = report["scores"][digest]
                    self.assertEqual(list(map(len, bits)), lengths)
                    scores = select(bits)
                    self.assertEqual(scores.bits_sha256, digest)
                    self.assertEqual(list(scores.ranking), row["ranking"])
                    self.assertEqual(Fraction(margins[digest]), scores.margin)
                    self.assertEqual(list(map(Fraction, row["means"])), list(scores.means))
                    self.assertEqual(historical["option_ids"][scores.choice_index], row["chosen"])
                    checks = dict(bits=digest == historical["logprob_bits_sha256"],
                                  sums=list(scores.sums) == list(map(Fraction, historical["score_sum"])),
                                  ranking=list(scores.ranking) == historical["ranking"],
                                  winner=scores.choice_index == historical["choice_index"],
                                  margin=scores.margin == Fraction(historical["margin"]))
                    self.assertEqual(checks, report["historical_comparisons"][digest])
                    self.assertEqual(row["matches_reference_bits"], checks["bits"])
                    self.assertEqual(row["matches_reference_winner"], checks["winner"])
                    if row["mode"] != "grouped":
                        historical_matches.append(all(checks.values()))
                    counters = row["counters"]
                    self.assertEqual(counters["forward_calls"], 4 if row["mode"] == "grouped" else 6)
                    self.assertEqual(counters["positions"], prefix + sum(n - 1 for n in lengths))
                    self.assertEqual(counters["h2d_bytes"], 8 * (prefix + sum(lengths)))
                    self.assertEqual(counters["d2h_bytes"], 4 * sum(lengths))
                    self.assertEqual((counters["h2d_calls"], counters["d2h_calls"]), (2, 1))
                    self.assertEqual(row["total_ns"], row["prefetch_ns"] + row["on_path_ns"])
                    for key in ("prefetch_ns", "on_path_ns", "decision_device_ns", "peak_allocated_bytes"):
                        self.assertGreater(row[key], 0)
        self.assertEqual(set(report["scores"]), distinct)
        self.assertEqual(report["historical_serial_reproduced"], all(historical_matches))
        self.assertEqual(historical_matches, [True] * 12)
