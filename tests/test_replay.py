"""Unit tests for rsi.replay: fake clock, event queue, the discrete-event
simulator's timing semantics, credit for applied steps, the answer-reuse map,
verifier-built admission certificates, crash/resume, reproduction and offline
replay.

The simulator tests run on tiny synthetic goal graphs through injected
stand-ins (tests/replay_fakes.py); every outcome here is simulated.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import replay as R
from rsi import schema as S
from rsi.resource import PhysicalLayout

from tests.replay_fakes import (MS, Scenario, action, events_of, linear_graph, load_run,
                                mini_config)


def label_at(outcome, y):
    """Correctness label at a later horizon (local copy of the T05 rule)."""
    if y == 1:
        return "timely"
    if outcome == "late_checked":
        return "late"
    return "unknown" if outcome in S.CENSORED_OUTCOMES else "negative"


class SimTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_scn(self, scn, arm="A0", *, sub="runs", repeat=0, layout=PhysicalLayout.ON_DEMAND,
                crash=None):
        cfg = scn.write_config(self.root)
        return R.run_arm(cfg, arm, runs_root=self.root / sub, repo_root=self.root,
                         repeat_index=repeat, layout=layout, crash=crash, deps=scn.deps)

    def closed(self, run, tid):
        (ev,) = events_of(run, "task_closed", tid)
        return ev["payload"]

    def attempts_of(self, run, tid):
        return sorted((a for a in run["attempts"] if a["task_id"] == tid),
                      key=lambda a: a["attempt_no"])

    def assert_clean(self, scn, run_dir):
        v = R.check_invariants(run_dir, repo_root=self.root, deps=scn.deps)
        self.assertEqual(v, [], [f"{x.code}: {x.detail}" for x in v])


class ClockQueueTests(unittest.TestCase):
    def test_fake_clock_monotonic(self):
        c = R.FakeClock()
        c.advance_to(5)
        c.advance_to(5)
        self.assertEqual(c.now_ns(), 5)
        with self.assertRaises(ValueError):
            c.advance_to(4)
        with self.assertRaises(ValueError):
            c.advance_to(6.0)
        self.assertEqual(R.FakeClock.domain, "fake")

    def test_queue_orders_time_priority_insertion(self):
        q = R.EventQueue()
        q.push(10, R.PRIORITY_DISPATCH, "dispatch")
        q.push(10, R.PRIORITY_ARRIVAL, "arrival")
        q.push(10, R.PRIORITY_DEADLINE, "deadline-1")
        q.push(10, R.PRIORITY_COMMIT, "commit")
        q.push(10, R.PRIORITY_COMPLETION, "completion")
        q.push(10, R.PRIORITY_DEADLINE, "deadline-2")
        q.push(3, R.PRIORITY_DISPATCH, "early")
        self.assertEqual(q.peek_time(), 3)
        order = [q.pop()[2] for _ in range(len(q))]
        self.assertEqual(order, ["early", "completion", "commit", "deadline-1", "deadline-2",
                                 "arrival", "dispatch"])
        with self.assertRaises(ValueError):
            q.push(1, 9, "bad")

    def test_crash_point(self):
        self.assertEqual(R.CrashPoint.parse("validation_finished:3"),
                         R.CrashPoint("validation_finished", 3))
        with self.assertRaises(S.SchemaError):
            R.CrashPoint("no_such_event", 1)
        with self.assertRaises(ValueError):
            R.CrashPoint("task_closed", 0)

    def test_monotonic_clock_is_separate_domain(self):
        self.assertEqual(R.MonotonicClock.domain, "monotonic")
        self.assertGreaterEqual(R.MonotonicClock().now_ns(), 0)


class DeadlineTests(SimTestCase):
    def test_completion_at_deadline_is_timely(self):
        # step 90 ms + verification 10 ms finishes exactly at d_t = 100 ms.
        scn = Scenario({"t1": {"graph": linear_graph([("a", 90 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["c_ns"]), ("timely_checked", 1, 100 * MS))
        self.assertEqual(p["evidence_label"], "sim_check")
        (dl,) = events_of(run, "task_deadline", "t1")
        self.assertEqual(dl["payload"]["status_at_deadline"], "delivered")
        self.assert_clean(scn, res.run_dir)

    def test_one_ns_late_is_a_deadline_miss(self):
        scn = Scenario({"t1": {"graph": linear_graph([("a", 90 * MS + 1)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        run = load_run(self.run_scn(scn).run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["c_ns"]), ("late_checked", 0, 100 * MS + 1))
        (dl,) = events_of(run, "task_deadline", "t1")
        self.assertEqual(dl["payload"]["status_at_deadline"], "pending_verification")
        (fb,) = [f for f in run["feedback"] if f["stage"] == "validation"]
        self.assertEqual((fb["status"], fb["reward"], fb["timely"]), ("proved", 0, False))
        self.assertEqual(label_at(p["outcome"], p["y"]), "late")

    def test_index_delay_is_not_a_deadline_miss(self):
        # T14: accept at 90 ms (deadline 100 ms), index visible at 110 ms.
        tasks = {"t1": {"graph": linear_graph([("a", 80 * MS)])},
                 "t2": {"graph": linear_graph([("a", 1 * MS)])},
                 "t3": {"graph": linear_graph([("a", 1 * MS)])}}
        arrivals = [("seq_00", "t1", 0, 100 * MS), ("seq_00", "t2", 105 * MS, 300 * MS),
                    ("seq_00", "t3", 115 * MS, 300 * MS)]
        scn = Scenario(tasks, [action("a", 0)], arrivals, mini_config())
        res = self.run_scn(scn, "A1")
        run = load_run(res.run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["c_ns"]), ("timely_checked", 1, 90 * MS))
        self.assertEqual(p["index_visible_ns"], 110 * MS)
        self.assertEqual(p["resources"]["index_delay_ns"], 20 * MS)
        self.assertLessEqual(p["c_ns"], p["deadline_ns"])
        self.assertGreater(p["index_visible_ns"], p["deadline_ns"])
        vis = events_of(run, "index_version_visible")
        self.assertEqual(vis[0]["recorded_ns"], 110 * MS)
        self.assertEqual(vis[0]["payload"]["index_version"], 1)
        dec = {d["task_id"]: d for d in run["decisions"] if d["attempt_id"]}
        self.assertEqual(dec["t2"]["decision_ns"], 105 * MS)
        self.assertEqual(dec["t2"]["library_version"], 0)      # cannot see the certificate
        self.assertEqual(dec["t3"]["library_version"], 1)
        self.assert_clean(scn, res.run_dir)

    def test_cancel_at_50ms_leaves_label_unknown(self):
        # T05: closes after 80 ms, deadline 500 ms, cancel_after 50 ms.
        tasks = {"t1": {"graph": linear_graph([("a", 80 * MS)])},
                 "t2": {"graph": linear_graph([("a", 5 * MS)])}}
        cfg = mini_config(budget={"cancel_after_ns": 50 * MS})
        arrivals = [("seq_00", "t1", 0, 500 * MS), ("seq_00", "t2", 10 * MS, 510 * MS)]
        scn = Scenario(tasks, [action("a", 0)], arrivals, cfg)
        res = self.run_scn(scn, "A2")
        run = load_run(res.run_dir)
        router = scn.routers[0]
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["closed_ns"]), ("cancelled", 0, 50 * MS))
        self.assertEqual(label_at(p["outcome"], p["y"]), "unknown")   # at 500 ms: censored
        (a1,) = self.attempts_of(run, "t1")
        self.assertEqual((a1["status"], a1["ended_ns"]), ("cancelled", 50 * MS))
        ended = [e for e in events_of(run, "attempt_ended", "t1")]
        self.assertEqual(ended[0]["payload"]["status"], "cancelled")
        fb = [f for f in run["feedback"] if f["task_id"] == "t1"]
        self.assertEqual([(f["status"], f["reward"]) for f in fb], [("cancelled", None)])
        (dl,) = events_of(run, "task_deadline", "t1")
        self.assertEqual(dl["payload"]["status_at_deadline"], "closed_before")
        # The freed prover slot starts t2 at 50 ms; t2 is cancelled while pending.
        (a2,) = self.attempts_of(run, "t2")
        self.assertEqual((a2["started_ns"], a2["wait_ns"], a2["status"]),
                         (50 * MS, 40 * MS, "cancelled"))
        (vf,) = events_of(run, "validation_finished", "t2")
        self.assertEqual(vf["payload"]["subscribers"], [])
        self.assertEqual(vf["payload"]["unsubscribed"][0]["attempt_id"], a2["attempt_id"])
        self.assertEqual(self.closed(run, "t2")["outcome"], "cancelled")
        # A2 posterior unchanged: null rewards update nothing.
        self.assertEqual(res.sequences[0].end_state_digest, S.sha256_hex([]))
        self.assertEqual(router.counts, {})
        self.assert_clean(scn, res.run_dir)

    def test_grace_horizon_times_out_running_attempt(self):
        tasks = {"t1": {"graph": linear_graph([("a", 150 * MS)])},
                 "t2": {"graph": linear_graph([("a", 5 * MS)])}}
        cfg = mini_config(budget={"late_grace_ns": 20 * MS})
        arrivals = [("seq_00", "t1", 0, 100 * MS), ("seq_00", "t2", 10 * MS, 400 * MS)]
        scn = Scenario(tasks, [action("a", 0)], arrivals, cfg)
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["closed_ns"]), ("timed_out", 0, 120 * MS))
        self.assertIsNone(p["evidence_label"])          # no checker verdict decided it
        (dl,) = events_of(run, "task_deadline", "t1")
        self.assertEqual(dl["payload"]["status_at_deadline"], "running")
        fb = [f for f in run["feedback"] if f["task_id"] == "t1"]
        self.assertEqual([(f["status"], f["reward"], f["evidence_label"]) for f in fb],
                         [("timed_out", 0, "sim_attempt")])
        (a2,) = self.attempts_of(run, "t2")
        self.assertEqual(a2["started_ns"], 120 * MS)
        self.assertEqual(self.closed(run, "t2")["outcome"], "timely_checked")
        self.assert_clean(scn, res.run_dir)

    def test_late_evidence_within_grace(self):
        # Closes at 110 ms (> d_t = 100 ms) inside the 200 ms grace: late_checked.
        scn = Scenario({"t1": {"graph": linear_graph([("a", 100 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config(budget={"late_grace_ns": 200 * MS}))
        run = load_run(self.run_scn(scn).run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["c_ns"]), ("late_checked", 0, 110 * MS))

    def test_pending_at_run_horizon_stays_pending(self):
        cfg = mini_config(budget={"horizon_after_last_deadline_ns": 50 * MS},
                          costs={"verify_base_ns": 1000 * MS})
        scn = Scenario({"t1": {"graph": linear_graph([("a", 10 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], cfg)
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        p = self.closed(run, "t1")
        self.assertEqual((p["outcome"], p["y"], p["closed_ns"]), ("pending", 0, 150 * MS))
        (a1,) = self.attempts_of(run, "t1")
        self.assertEqual(a1["status"], "pending")
        self.assertEqual(events_of(run, "validation_finished"), [])
        self.assertEqual(label_at(p["outcome"], p["y"]), "unknown")
        self.assert_clean(scn, res.run_dir)

    def test_verifier_time_limit_times_out_pending(self):
        cfg = mini_config(budget={"verifier_timeout_ns": 5 * MS})
        scn = Scenario({"t1": {"graph": linear_graph([("a", 10 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], cfg)
        run = load_run(self.run_scn(scn).run_dir)
        statuses = [a["status"] for a in self.attempts_of(run, "t1")]
        self.assertEqual(statuses, ["timed_out"] * 3)
        (vf,) = events_of(run, "validation_finished", "t1")
        self.assertEqual((vf["payload"]["verdict"], vf["payload"]["reason_code"]),
                         ("infra_error", "timeout"))
        self.assertEqual(self.closed(run, "t1")["outcome"], "timed_out")


class AttemptTests(SimTestCase):
    def test_stop_at_decision_zero_is_not_attempted(self):
        # A1's live-budget filter removes the only action: STOP before running.
        scn = Scenario({"t1": {"graph": linear_graph([("a", 10 * MS)])}},
                       [action("a", 0, est_ms=500)], [("seq_00", "t1", 0, 100 * MS)],
                       mini_config())
        res = self.run_scn(scn, "A1")
        run = load_run(res.run_dir)
        (a1,) = self.attempts_of(run, "t1")
        self.assertEqual((a1["status"], a1["started_ns"]), ("not_attempted", None))
        self.assertEqual(events_of(run, "attempt_started"), [])
        self.assertEqual(self.closed(run, "t1")["outcome"], "not_attempted")
        (d,) = [d for d in run["decisions"] if d["attempt_id"]]
        self.assertEqual((d["chosen"], d["excluded"]), ("STOP", {"a": "over_budget"}))
        self.assert_clean(scn, res.run_dir)
        # A0 ignores the live budget and runs it.
        run0 = load_run(self.run_scn(scn, "A0", sub="runs0").run_dir)
        self.assertEqual(self.closed(run0, "t1")["outcome"], "timely_checked")

    def test_inapplicable_step_and_tried_failed(self):
        graph = linear_graph([("a", 10 * MS)])
        scn = Scenario({"t1": {"graph": graph}}, [action("x", 0), action("a", 1)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        decs = [d for d in run["decisions"] if d["attempt_id"]]
        self.assertEqual([d["chosen"] for d in decs], ["x", "a"])
        self.assertEqual(decs[1]["excluded"], {"x": "tried_failed"})
        self.assertEqual(decs[1]["decision_ns"], 1 * MS)        # inapplicable cost
        (art,) = run["artifacts"]
        self.assertEqual([s["action_id"] for s in art["steps"]], ["a"])
        self.assertEqual(self.closed(run, "t1")["c_ns"], 21 * MS)
        self.assert_clean(scn, res.run_dir)

    def test_stuck_ends_attempt_and_next_attempt_avoids_it(self):
        graph = linear_graph([("a", 10 * MS)], extra=[
            {"from": "g0", "action_id": "x", "to": "gs", "cost_ns": 5 * MS}])
        scn = Scenario({"t1": {"graph": graph}}, [action("x", 0), action("a", 1)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        atts = self.attempts_of(run, "t1")
        self.assertEqual([a["status"] for a in atts], ["inapplicable", "proved"])
        fb = [f for f in run["feedback"] if f["stage"] == "attempt"]
        self.assertEqual([(f["status"], f["reward"], f["evidence_label"]) for f in fb],
                         [("inapplicable", 0, "sim_attempt")])
        self.assertEqual(self.closed(run, "t1")["outcome"], "timely_checked")
        self.assert_clean(scn, res.run_dir)

    def test_inapplicable_outcome_has_no_checker_label(self):
        graph = {"start": "g0", "states": {"g0": "open", "gs": "stuck"},
                 "edges": [{"from": "g0", "action_id": "x", "to": "gs", "cost_ns": 5 * MS}],
                 "inapplicable_cost_ns": 1 * MS}
        scn = Scenario({"t1": {"graph": graph}}, [action("x", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        res = self.run_scn(scn)
        p = self.closed(load_run(res.run_dir), "t1")
        self.assertEqual(p["outcome"], "inapplicable")
        self.assertIsNone(p["evidence_label"])
        self.assert_clean(scn, res.run_dir)

    def test_engine_claim_is_not_a_check(self):
        # The engine says 'closed' (sim_attempt); the checker rejects (sim_check).
        graph = linear_graph([("trap", 2 * MS)])
        scn = Scenario({"t1": {"graph": graph}}, [action("trap", 0, forbidden=True)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        atts = self.attempts_of(run, "t1")
        self.assertEqual([a["status"] for a in atts], ["kernel_reject"] * 3)
        self.assertEqual({a["sim_claim"] for a in atts}, {"closed"})
        self.assertEqual(len(events_of(run, "validation_started")), 1)   # shared certificate
        fb = [f for f in run["feedback"] if f["stage"] == "validation"]
        self.assertEqual(len({f["event_id"] for f in fb}), 3)             # feedback per attempt
        self.assertEqual(len({f["evidence_id"] for f in fb}), 1)
        self.assertEqual({f["evidence_label"] for f in fb}, {"sim_check"})
        (cert,) = run["certificates"]
        self.assertEqual((cert["kernel_verdict"], cert["reason_code"]), ("reject", "forbidden_axiom"))
        ended = events_of(run, "attempt_ended", "t1")
        self.assertEqual({e["payload"]["sim_claim_label"] for e in ended}, {"sim_attempt"})
        self.assertEqual(self.closed(run, "t1")["outcome"], "kernel_reject")
        # the outcome carries the label of the checker verdict, not sim_attempt
        self.assertEqual(self.closed(run, "t1")["evidence_label"], "sim_check")
        self.assert_clean(scn, res.run_dir)

    def test_cold_env_load_charged_once_and_prefetch_is_physical(self):
        tasks = {"t1": {"graph": linear_graph([("a", 10 * MS)])},
                 "t2": {"graph": linear_graph([("a", 10 * MS)])}}
        cfg = mini_config(costs={"env_cold_ns": 30 * MS})
        arrivals = [("seq_00", "t1", 0, 100 * MS), ("seq_00", "t2", 200 * MS, 300 * MS)]
        scn = Scenario(tasks, [action("a", 0)], arrivals, cfg)
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        a1, = self.attempts_of(run, "t1")
        a2, = self.attempts_of(run, "t2")
        self.assertEqual((a1["cold_ns"], a2["cold_ns"]), (30 * MS, 0))
        self.assertEqual(self.closed(run, "t1")["c_ns"], 50 * MS)   # 30 cold + 10 step + 10 check
        self.assertEqual(self.closed(run, "t1")["resources"]["cold_ns"], 30 * MS)
        self.assertEqual(self.closed(run, "t2")["resources"]["hot_ns"], 0)
        # Same logical choices under the prefetch layout; only timing differs.
        pre = self.run_scn(scn, layout=PhysicalLayout.PREFETCH_DEPS, sub="pre")
        run_p = load_run(pre.run_dir)
        proj = lambda r: [(d["task_id"], d["step_index"], d["chosen"]) for d in r["decisions"]]
        self.assertEqual(proj(run), proj(run_p))
        self.assertEqual(self.closed(run_p, "t1")["c_ns"], 20 * MS)
        rep = json.loads((pre.run_dir / R.SIM_REPORT_FILE).read_text(encoding="utf-8"))
        self.assertEqual(rep["sequences"][0]["cache"]["prefetch_ns"], 30 * MS)
        self.assertEqual(rep["totals"]["cold_ns"], 0)
        self.assertTrue(pre.run_dir.name.endswith("-prefetch_deps-r0"))

    def test_admission_reject(self):
        cfg = mini_config()
        cfg["admission"]["max_queue"] = 0
        scn = Scenario({"t1": {"graph": linear_graph([("a", 10 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], cfg)
        res = self.run_scn(scn)
        run = load_run(res.run_dir)
        self.assertEqual(self.closed(run, "t1")["outcome"], "admission_reject")
        (adm,) = events_of(run, "admission_decision")
        self.assertFalse(adm["payload"]["admitted"])
        self.assertEqual(run["attempts"], [])
        self.assert_clean(scn, res.run_dir)

    def test_reserved_arm(self):
        scn = Scenario({"t1": {"graph": linear_graph([("a", 1)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], mini_config())
        for arm in ("A4", "B0", "M1"):
            with self.assertRaises(NotImplementedError):
                self.run_scn(scn, arm)


def phase_scenario():
    """Two train tasks, then one held-out task in the eval phase."""
    tasks = {"tr1": {"graph": linear_graph([("a", 10 * MS)])},
             "tr2": {"graph": linear_graph([("a", 10 * MS)])},
             "ho1": {"graph": linear_graph([("a", 10 * MS)]), "split": "heldout", "phase": "eval"}}
    arrivals = [("seq_00", "tr1", 0, 100 * MS), ("seq_00", "tr2", 100 * MS, 200 * MS),
                ("seq_00", "ho1", 400 * MS, 500 * MS)]
    return Scenario(tasks, [action("x", 0), action("a", 1)], arrivals, mini_config())


def macro_scenario(seq_ids=("seq_00",)):
    """Two train tasks from different sources share the path [p, q]; a dev task
    exists for the gate; a held-out task arrives after the macro is visible."""
    path = [("p", 5 * MS), ("q", 5 * MS)]
    tasks = {"trA": {"graph": linear_graph(path), "source_group": "src_a"},
             "trB": {"graph": linear_graph(path), "source_group": "src_b"},
             "dev1": {"graph": linear_graph(path), "split": "dev", "source_group": "src_d"},
             "ho1": {"graph": linear_graph(path), "split": "heldout", "phase": "eval",
                     "source_group": "src_h"}}
    acts = [action("p", 5, ranks={"open": 0}), action("q", 5, ranks={"open_1": 0})]
    arrivals = []
    for s in seq_ids:
        arrivals += [(s, "trA", 0, 100 * MS), (s, "trB", 100 * MS, 200 * MS),
                     (s, "ho1", 400 * MS, 500 * MS)]
    return Scenario(tasks, acts, arrivals, mini_config(seq_ids=seq_ids))


class LearningTests(SimTestCase):
    def test_phase_boundary_freezes_consumption(self):
        scn = phase_scenario()
        res = self.run_scn(scn, "A2")
        run = load_run(res.run_dir)
        consumed = events_of(run, "feedback_consumed")
        fb = {f["event_id"]: f for f in run["feedback"]}
        self.assertTrue(consumed)
        for e in consumed:
            self.assertIn(fb[e["payload"]["feedback_event_id"]]["task_id"], ("tr1", "tr2"))
            self.assertLess(e["recorded_ns"], 400 * MS)
        self.assertTrue(all(not f["writeback"] for f in fb.values() if f["task_id"] == "ho1"))
        seq = res.sequences[0]
        self.assertEqual(seq.boundary_state_digest, seq.end_state_digest)
        self.assertNotEqual(scn.routers[0].counts, {})
        self.assert_clean(scn, res.run_dir)

    def test_a1_reads_history_without_consuming(self):
        scn = phase_scenario()
        res = self.run_scn(scn, "A1")
        run = load_run(res.run_dir)
        self.assertEqual(events_of(run, "feedback_consumed"), [])
        later = [d for d in run["decisions"] if d["task_id"] == "tr2" and d["attempt_id"]]
        self.assertTrue(later[0]["visible_evidence_ids"])     # read the visible success
        self.assert_clean(scn, res.run_dir)

    def test_credit_only_applied_steps(self):
        # tr1: decision 0 picks x (inapplicable, not applied), decision 1 picks a
        # (applied, closes). Only the decision of a earns credit from the accept.
        for arm in ("A2", "A1"):
            scn = phase_scenario()
            res = self.run_scn(scn, arm, sub=f"runs-{arm}")
            run = load_run(res.run_dir)
            router = scn.routers[0]
            decs = [d for d in run["decisions"] if d["task_id"] == "tr1" and d["attempt_id"]]
            self.assertEqual([d["chosen"] for d in decs], ["x", "a"])
            failed, applied = decs[0]["decision_id"], decs[1]["decision_id"]
            (fb,) = [f for f in run["feedback"] if f["task_id"] == "tr1"]
            self.assertEqual((fb["status"], fb["reward"]), ("proved", 1))
            self.assertEqual(fb["decision_ids"], [failed, applied])
            if arm == "A2":
                self.assertEqual(router.applied_seen[fb["event_id"]], (applied,))
                self.assertEqual(router.counts["a"][0], 1)          # success from tr1
                self.assertEqual(router.counts["x"], [0, 1])        # failed step: a failure
            else:
                # A1 reads the same visible history; the failed decision is not offered
                offered = {i for seen in router.history_seen for i in seen}
                self.assertIn(applied, offered)
                self.assertNotIn(failed, offered)
            self.assert_clean(scn, res.run_dir)

    def test_answer_reuse_map_reaches_the_verifier(self):
        scn = phase_scenario()
        res = self.run_scn(scn, "A0")
        run = load_run(res.run_dir)
        calls = scn.verifiers[-1].accepted_seen
        self.assertEqual([(c[0], c[1]) for c in calls],
                         [("tr1", "task_proof"), ("tr2", "task_proof"), ("ho1", "task_proof")])
        self.assertEqual(calls[0][2], {})                   # nothing accepted yet
        (art1,) = [a for a in run["artifacts"] if a["task_id"] == "tr1"]
        (cert1,) = [c for c in run["certificates"] if c["task_id"] == "tr1"]
        key = S.sha256_text(art1["tactic_text"])
        self.assertEqual(calls[1][2], {key: (cert1["theorem_fingerprint"],
                                             cert1["certificate_id"])})
        # tr2 was accepted with the same text: the first accept stays in the map
        self.assertEqual(calls[2][2], calls[1][2])

    def test_macro_use_is_tied_to_admission_evidence(self):
        scn = macro_scenario()
        res = self.run_scn(scn, "A3")
        run = load_run(res.run_dir)
        lib = {r["record_type"]: r["record"] for r in run["library"]}
        cand, macro = lib["candidate"], lib["macro"]
        proved = {c["task_id"]: c["certificate_id"] for c in run["certificates"]
                  if c["subject"] == "task_proof" and c["task_id"] in ("trA", "trB")}
        self.assertEqual(sorted(cand["parent_trace_ids"]), sorted(proved.values()))
        gate = [e for e in events_of(run, "validation_started")
                if e["payload"]["subject"] == "macro_gate"]
        self.assertEqual(sorted(e["payload"]["gate_task_id"] for e in gate),
                         ["dev1", "trA", "trB"])
        self.assertTrue(all(e["task_id"] is None for e in gate))
        adm = [c for c in run["certificates"] if c["cert_key"].startswith("adm-")]
        self.assertEqual(len(adm), 1)
        self.assertEqual(macro["certificate_id"], adm[0]["certificate_id"])
        # built by the verifier as the aggregate of its accepted gate checks
        self.assertEqual(scn.verifiers[-1].admissions, 1)
        self.assertEqual(adm[0]["diagnostic"]["kind"], "aggregate_of_gate_checks")
        gate_certs = {c["certificate_id"] for c in run["certificates"]
                      if c["subject"] == "macro_gate" and c["task_id"] is not None}
        self.assertEqual(len(gate_certs), 3)
        self.assertEqual(set(adm[0]["dependency_ids"]),
                         set(cand["parent_trace_ids"]) | gate_certs)
        self.assertEqual((adm[0]["evidence_label"], adm[0]["recheck_label"]),
                         ("sim_check", "sim_recheck"))
        uses = [d for d in run["decisions"] if d["used_macro_id"]]
        self.assertEqual({d["task_id"] for d in uses}, {"ho1"})
        self.assertGreaterEqual(uses[0]["decision_ns"], macro["visible_ns"])
        (ho_cert,) = [c for c in run["certificates"] if c["task_id"] == "ho1"]
        self.assertEqual(ho_cert["used_macro_id"], macro["macro_id"])
        self.assertEqual(ho_cert["macro_certificate_id"], adm[0]["certificate_id"])
        self.assertEqual(ho_cert["origin_trace_ids"], macro["origin_trace_ids"])
        self.assertEqual(self.closed(run, "ho1")["used_macro_ids"], [macro["macro_id"]])
        gate_fb = [f for f in run["feedback"] if f["attempt_id"].startswith("gatechk-")]
        self.assertTrue(gate_fb and not any(f["writeback"] for f in gate_fb))
        self.assert_clean(scn, res.run_dir)
        report = R.replay_log(res.run_dir, repo_root=self.root, deps=scn.deps)
        self.assertTrue(report["ok"], report["violations"])
        self.assertEqual(report["macros_published"], 1)
        self.assertEqual(report["label"], "simulated")


class ReproductionTests(SimTestCase):
    def test_pair_hashes_equal_and_replay_ok(self):
        scn = macro_scenario(("seq_00", "seq_01"))
        cfg = scn.write_config(self.root)
        a, b = R.run_pair(cfg, "A3", runs_root=self.root / "runs", repo_root=self.root,
                          deps=scn.deps)
        self.assertNotEqual(a.run_dir, b.run_dir)
        self.assertEqual(R.pair_mismatches(a, b), [])
        self.assertEqual(a.hashes["events"], b.hashes["events"])
        self.assertEqual(a.hashes["decisions"], b.hashes["decisions"])
        self.assertIsNone(R.first_difference(a.run_dir, b.run_dir))
        self.assertEqual(R.run_hashes(a.run_dir), a.hashes)
        host = json.loads((a.run_dir / "host.json").read_text(encoding="utf-8"))
        self.assertEqual(host["status"], "complete")
        # interpreter and platform names only: no host name, user name or path
        self.assertEqual(set(host), {"note", "python_version", "python_implementation",
                                     "platform_system", "platform_machine", "repeat_index",
                                     "layout", "seed_set", "wall_start_ns", "wall_end_ns",
                                     "real_elapsed_ns", "status"})
        self.assertNotIn("/", json.dumps(host))
        self.assertNotIn("\\", json.dumps(host))
        self.assertEqual(len(a.sequences), 2)
        self.assertEqual(R.replay_log(b.run_dir, repo_root=self.root, deps=scn.deps)["ok"], True)

    def test_crash_before_ack_then_resume(self):
        # T04: crash after the 2nd validation_finished (before evidence_committed).
        scn = macro_scenario()
        ref = self.run_scn(scn, "A3", sub="ref")
        crash = R.CrashPoint("validation_finished", 2)
        with self.assertRaises(R.SimulatedCrash):
            self.run_scn(scn, "A3", sub="crash", crash=crash)
        run_dir = self.root / "crash" / ref.run_dir.name
        with open(run_dir / "events.jsonl", "a", encoding="utf-8", newline="\n") as fh:
            fh.write('{"torn": ')                              # torn final line
        before = load_run(run_dir)
        self.assertLess(len(before["events"]), len(load_run(ref.run_dir)["events"]))
        host = json.loads((run_dir / "host.json").read_text(encoding="utf-8"))
        self.assertEqual(host["status"], "crashed")
        resumed = R.resume(run_dir, repo_root=self.root, deps=scn.deps)
        self.assertEqual(resumed.hashes, ref.hashes)
        self.assertEqual(R.run_hashes(run_dir), R.run_hashes(ref.run_dir))
        self.assertIsNone(R.first_difference(run_dir, ref.run_dir))
        self.assert_clean(scn, run_dir)
        host = json.loads((run_dir / "host.json").read_text(encoding="utf-8"))
        self.assertEqual((host["status"], host["repeat_index"], host["seed_set"]),
                         ("resumed", 0, "fixed"))
        # Resuming a finished run (duplicate ACK replay) changes nothing.
        again = R.resume(run_dir, repo_root=self.root, deps=scn.deps)
        self.assertEqual(again.hashes, ref.hashes)

    def test_crash_after_feedback_consumed(self):
        scn = phase_scenario()
        ref = self.run_scn(scn, "A2", sub="ref")
        with self.assertRaises(R.SimulatedCrash):
            self.run_scn(scn, "A2", sub="crash", crash=R.CrashPoint("feedback_consumed", 1))
        run_dir = self.root / "crash" / ref.run_dir.name
        self.assertEqual(R.resume(run_dir, repo_root=self.root, deps=scn.deps).hashes, ref.hashes)

    def test_invariants_detect_tampering(self):
        scn = phase_scenario()
        res = self.run_scn(scn, "A2")
        bad = self.root / "tampered"
        shutil.copytree(res.run_dir, bad)
        lines = (bad / "events.jsonl").read_text(encoding="utf-8").split("\n")
        closed = [i for i, l in enumerate(lines) if '"type":"task_closed"' in l][0]
        ev = json.loads(lines[closed])
        ev["payload"]["y"] = 1 - ev["payload"]["y"]
        ev["payload"]["outcome"] = "timely_checked" if ev["payload"]["y"] else "inapplicable"
        lines[closed] = S.canonical_json(ev)
        lines.insert(1, lines[1])                               # duplicated event
        with open(bad / "events.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines))
        codes = {v.code for v in R.check_invariants(bad, repo_root=self.root, deps=scn.deps)}
        self.assertTrue({"I1", "I2", "I7", "I12"} <= codes, codes)
        self.assertFalse(R.replay_log(bad, repo_root=self.root, deps=scn.deps)["ok"])

    def _rewrite_events(self, run_dir, edit):
        """Apply edit(event) -> event to every event line (in place)."""
        lines = (run_dir / "events.jsonl").read_text(encoding="utf-8").split("\n")[:-1]
        out = [S.canonical_json(edit(json.loads(line))) for line in lines]
        with open(run_dir / "events.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(out) + "\n")

    def test_invariants_detect_visibility_before_commit(self):
        scn = macro_scenario()
        res = self.run_scn(scn, "A3")
        self.assert_clean(scn, res.run_dir)
        vis = {i for e in events_of(load_run(res.run_dir), "index_version_visible")
               for i in e["payload"]["added_ids"]}
        self.assertTrue(vis)
        # (a) the commit of a certificate is moved after its index visibility
        late = self.root / "commit-late"
        shutil.copytree(res.run_dir, late)

        def delay(ev):
            if ev["type"] == "evidence_committed" and ev["payload"]["evidence_kind"] == "certificate":
                ev["payload"]["commit_ns"] += 10_000 * MS
            return ev
        self._rewrite_events(late, delay)
        found = [v for v in R.check_invariants(late, repo_root=self.root, deps=scn.deps)
                 if v.code == "I3"]
        self.assertTrue(any("before its commit" in v.detail for v in found), found)
        # (b) the macro's admission certificate was never committed
        uncommitted = self.root / "commit-missing"
        shutil.copytree(res.run_dir, uncommitted)

        def drop(ev):
            if ev["type"] == "evidence_committed" and ev["payload"]["evidence_kind"] == "macro":
                ev["payload"]["evidence_id"] = "cert-never-committed"
            return ev
        self._rewrite_events(uncommitted, drop)
        found = [v for v in R.check_invariants(uncommitted, repo_root=self.root, deps=scn.deps)
                 if v.code == "I3"]
        self.assertTrue(any("without a durable commit" in v.detail for v in found), found)

    def test_invariants_require_an_aggregate_admission_certificate(self):
        scn = macro_scenario()
        res = self.run_scn(scn, "A3")
        bad = self.root / "adm-tampered"
        shutil.copytree(res.run_dir, bad)
        rows = [json.loads(line) for line in
                (bad / "certificates.jsonl").read_text(encoding="utf-8").split("\n")[:-1]]
        for r in rows:
            if r["cert_key"].startswith("adm-"):
                r["diagnostic"] = {"kind": "made_up_by_the_simulator"}
                r["dependency_ids"] = r["dependency_ids"][:2]       # origin traces only
        with open(bad / "certificates.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            fh.writelines(S.canonical_json(r) + "\n" for r in rows)
        found = [v for v in R.check_invariants(bad, repo_root=self.root, deps=scn.deps)
                 if v.code == "I9"]
        self.assertTrue(any("aggregate of gate checks" in v.detail for v in found), found)

    def test_float_and_local_path_detection(self):
        scn = phase_scenario()
        res = self.run_scn(scn, "A0")
        bad = self.root / "floaty"
        shutil.copytree(res.run_dir, bad)
        drive = chr(67) + ":" + "\\\\"            # a drive-letter path, built at runtime
        with open(bad / "decisions.jsonl", "a", encoding="utf-8", newline="\n") as fh:
            fh.write('{"decision_id":"dec-x","p":0.5,"where":"' + drive + 'data"}\n')
        found = R.check_invariants(bad, repo_root=self.root, deps=scn.deps)
        details = " ".join(v.detail for v in found if v.code == "I11")
        self.assertIn("float", details)
        self.assertIn("local path", details)
        self.assertTrue(R._LOCAL_PATH.search("/" + "home" + "/x"))
        self.assertFalse(R._LOCAL_PATH.search("bucket b:10100, theorem x : y"))


REPO = Path(__file__).resolve().parents[1]


class RealModuleTests(unittest.TestCase):
    """End-to-end on the real modules and fixtures, in a temporary copy of the
    repository. Simulated outcomes."""

    def test_real_a3_pair_crash_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("rsi", "fixtures", "configs"):
                shutil.copytree(REPO / name, root / name,
                                ignore=shutil.ignore_patterns("__pycache__"))
            cfg = root / "configs" / "stage1.json"
            arr = root / json.loads(cfg.read_text(encoding="utf-8"))["arrivals_path"]
            self.assertTrue(arr.is_file())            # the committed arrival manifest
            a, b = R.run_pair(cfg, "A3", runs_root=root / "runs", repo_root=root)
            self.assertEqual(R.pair_mismatches(a, b), [])
            report = R.replay_log(a.run_dir, repo_root=root)
            self.assertTrue(report["ok"], report["violations"][:5])
            self.assertEqual(report["arrivals"], sum(report["task_outcomes"].values()))
            with self.assertRaises(R.SimulatedCrash):
                R.run_arm(cfg, "A3", runs_root=root / "crash", repo_root=root,
                          crash=R.CrashPoint("validation_finished", 3))
            crashed = root / "crash" / a.run_dir.name
            self.assertEqual(R.resume(crashed, repo_root=root).hashes, a.hashes)


if __name__ == "__main__":
    unittest.main()
