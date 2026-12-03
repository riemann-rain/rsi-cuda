"""CPU tests of native-time opportunity counts and historical service joins."""
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest

from examples.score_visibility import Request, audit, check_schedule, measure_opportunities, opportunities, physical_intervals
from rsi.physical import schedule_digest


def request(ordinal, time_ns, *, name=None, key="k", phase="eval", menu_size=2):
    return Request(name or f"r{ordinal}", "sequence", "task", ordinal, time_ns,
                   phase, menu_size, key, "scores")


def counts(ready, not_ready, unknown):
    return dict(total=ready + not_ready + unknown, ready=ready, not_ready=not_ready, unknown=unknown)


class ScoreVisibilityTests(unittest.TestCase):
    def test_schedule_requires_all_planned_and_warmup_blocks(self):
        planned = dict(regime="asap", block_no=0, seq_id="s", cell="one")
        warm = dict(regime="soak", block_no=0, cycle=0, seq_id="s", cell="one")
        schedule = dict(schema=1, seed=7, regimes={"asap": {"cells": ["one"]}}, block_gap_ns=0, blocks=[planned])
        schedule["schedule_digest"] = schedule_digest(schedule)
        frozen = dict(soak={"rounds": 1}, schedule_digest=schedule["schedule_digest"])
        check_schedule([warm, planned], schedule, frozen, ["s"])
        for invalid in ([planned], [warm], [warm, dict(planned, cell="other")], [warm, warm, planned]):
            with self.subTest(blocks=invalid), self.assertRaises(ValueError):
                check_schedule(invalid, schedule, frozen, ["s"])

    @unittest.skipUnless(os.environ.get("RSI_SCORE_REUSE_SOURCE"), "local pinned physical session required")
    def test_local_session_reproduces_public_aggregate(self):
        archived = Path(__file__).resolve().parents[1] / "examples/results/score_visibility_public.json"
        rebuilt = audit(os.environ["RSI_SCORE_REUSE_SOURCE"])
        self.assertEqual(json.loads(json.dumps(rebuilt)), json.loads(archived.read_bytes()))

    def test_older_nonadjacent_source_can_be_the_only_ready_source(self):
        first, other, recent, last = (request(0, 0), request(1, 11, key="other"),
                                      request(2, 17), request(3, 20))
        pairs, census = opportunities([last, recent, first, other])
        self.assertEqual(pairs, {recent: [first], last: [first, recent]})
        self.assertEqual(census["strictly_earlier_same_task_pairs"], 6)
        self.assertEqual(census["exact_pairs"], 3)
        self.assertEqual(census["adjacent_exact_pairs"], 1)
        self.assertEqual(census["nonadjacent_exact_pairs"], 2)
        self.assertEqual(census["targets_with_exact_source"], 2)
        self.assertEqual(census["targets_without_exact_source"], 2)
        self.assertEqual(census["sources_per_matched_target"], {1: 1, 2: 1})
        observed = measure_opportunities(pairs, [(first.seq_id, {first.request_id: 18, recent.request_id: 9})])
        self.assertEqual(observed["source_target_repetitions"], counts(1, 2, 0))
        self.assertEqual(observed["target_repetitions"], counts(1, 1, 0))
        self.assertEqual(observed["complete_target_max_slack_ns"], dict(n=2, min=-1, median=0.5, max=2))

    def test_native_arrival_strictly_after_completion(self):
        source, target = request(0, 10), request(1, 20)
        pairs, _ = opportunities([source, target])
        for duration, slack, ready in ((9, 1, True), (10, 0, False), (11, -1, False)):
            with self.subTest(slack=slack):
                result = measure_opportunities(pairs, [(source.seq_id, {source.request_id: duration})])
                self.assertEqual(result["target_repetitions"], counts(int(ready), int(not ready), 0))
                self.assertEqual(result["source_target_repetitions"], result["target_repetitions"])
                self.assertEqual(result["complete_target_max_slack_ns"]["min"], slack)
        for invalid in (0, -1, True, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                measure_opportunities(pairs, [(source.seq_id, {source.request_id: invalid})])

    def test_unknown_source_services_preserve_three_way_outcome(self):
        old, recent, target = request(0, 0), request(1, 1), request(2, 10)
        pairs = {target: [old, recent]}
        blocks = [(old.seq_id, {old.request_id: 9}),                       # one known ready
                  (old.seq_id, {old.request_id: 11, recent.request_id: None}),  # one known late
                  (old.seq_id, {}),                                        # both missing
                  (old.seq_id, {old.request_id: 10, recent.request_id: 9}),   # both exactly at arrival
                  ("another-sequence", {old.request_id: 1})]
        result = measure_opportunities(pairs, blocks)
        self.assertEqual(result["target_repetitions"], counts(1, 1, 2))
        self.assertEqual(result["source_target_repetitions"], counts(1, 3, 4))
        self.assertEqual(result["complete_target_max_slack_ns"], dict(n=1, min=0, median=0, max=0))
        self.assertEqual(result["partially_observed_target_max_slack_ns"], dict(n=2, min=-1, median=0, max=1))

    def test_scopes_phase_singletons_and_simultaneous_decisions(self):
        source, target = request(0, 10), request(1, 20)
        for a, b in ((source, replace(target, key="other-binding")),
                     (source, replace(target, task_id="other-task")),
                     (source, replace(target, seq_id="other-sequence", ordinal=0)),
                     (source, replace(target, phase="train")), (replace(source, phase="train"), target),
                     (source, replace(target, menu_size=1)), (replace(source, menu_size=1), target),
                     (source, replace(target, decision_ns=source.decision_ns))):
            with self.subTest(a=a, b=b):
                matches, census = opportunities([a, b])
                self.assertEqual(matches, {})
                self.assertEqual(census["exact_pairs"], 0)
                self.assertIsNone(census["native_gap_ns"])
                self.assertEqual(census["targets_without_exact_source"], int(a.eligible) + int(b.eligible))

    def test_malformed_requests_do_not_inflate_the_census(self):
        first, second = request(0, 10), request(1, 20)
        for changed in (replace(second, request_id=first.request_id), replace(second, ordinal=0),
                        replace(second, ordinal=2), replace(second, decision_ns=9),
                        replace(second, score_signature="another-score-or-winner")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                opportunities([first, changed])

    def test_measured_intervals_stay_with_their_physical_block(self):
        req = request(0, 0)
        block = dict(regime="asap", block_no=0, seq_id=req.seq_id, cell="on_demand", layout="serial",
                     clock="perf_counter_ns", start_ns=100, end_ns=150, status="measured",
                     complete=True, n_requests=1)
        chunk = dict(block, kind="decision", start_ns=105, end_ns=118,
                     select_ns=3, service_ns=13, request_id=req.request_id)
        restarted = dict(block, regime="soak", start_ns=200, end_ns=280)
        second = dict(chunk, regime="soak", start_ns=210, end_ns=230, service_ns=20)
        intervals = physical_intervals([block, restarted], [second, chunk], [req])
        self.assertEqual(intervals["asap", "on_demand"], [(req.seq_id, {req.request_id: 13})])
        self.assertEqual(intervals["soak", "on_demand"], [(req.seq_id, {req.request_id: 20})])
        incomplete = physical_intervals([dict(block, complete=False)], [chunk], [req])
        self.assertEqual(incomplete["asap", "on_demand"], [(req.seq_id, {req.request_id: None})])
        for blocks, chunks in (([block, block], [chunk]), ([block], []), ([block], [chunk, chunk]),
                               ([block], [dict(chunk, block_no=2)]), ([block], [dict(chunk, cell="other")]),
                               ([block], [dict(chunk, seq_id="other")]), ([block], [dict(chunk, layout="other")]),
                               ([block], [dict(chunk, clock="other")]), ([block], [dict(chunk, request_id="other")]),
                               ([block], [dict(chunk, end_ns=151, service_ns=46)]),
                               ([block], [dict(chunk, service_ns=14)]), ([block], [dict(chunk, select_ns=14)])):
            with self.subTest(blocks=blocks, chunks=chunks), self.assertRaises(ValueError):
                physical_intervals(blocks, chunks, [req])
