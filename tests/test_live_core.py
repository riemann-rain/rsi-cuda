"""The live core on the virtual clock with fake workers (every time here is
simulated), the watermark rule, and blocks on the real clock with fake
workers (no Lean, no scorer model)."""

import heapq
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import live as L
from rsi import pilot as P
from rsi import schema as S
from rsi.events import RunDir, read_jsonl
from rsi.schema import TaskArrival
from tests import live_fakes as F

MS = F.MS


def _run(*args, **kw):
    core = F.make_core(*args, **kw)
    return core, core.run()


def _outcome(res, task_id):
    return next(o for o in res.outcomes if o.task_id == task_id)


class VirtualBlock(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.st = F.store()
        self.menu = self.st.actions()
        self.table = F.synthetic_verdict_table(self.st)

    def test_virtual_block_twice_identical_hashes(self):
        tasks = ["tr_affine_01", "tr_ring_01", "tr_frob_01", "ho_norm_01", "ho_det_01"]
        _, a = _run(tasks)
        _, b = _run(tasks)
        self.assertEqual(a.hashes, b.hashes)
        self.assertEqual(a.status, "complete")
        self.assertEqual(_outcome(a, "tr_affine_01").outcome, "timely_checked")
        self.assertEqual(_outcome(a, "ho_norm_01").y, 0)

    def test_recheck_stamped_at_deadline_is_timely(self):
        bud = F.fake_budget()
        # chain: 3 decisions x 100 ms + A 100 ms + B 100 ms = 500 ms after arrival
        arr = [TaskArrival(seq_id="seq_00", task_id="tr_affine_01", phase="train",
                           arrival_ns=0, deadline_ns=500 * MS)]
        mk = lambda role: F.FakeChecker(self.table, self.menu, role=role,  # noqa: E731
                                        service_ns=100 * MS)
        core, res = _run(arrivals_list=arr, budget=bud, scorer=F.fake_scorer(latency_ns=100 * MS),
                         checker_a=mk("A"), checker_b=mk("B"))
        o = _outcome(res, "tr_affine_01")
        self.assertEqual((o.c_ns, o.outcome, o.y), (500 * MS, "timely_checked", 1))
        arr2 = [TaskArrival(seq_id="seq_00", task_id="tr_affine_01", phase="train",
                            arrival_ns=0, deadline_ns=500 * MS - 1)]
        _, res2 = _run(arrivals_list=arr2, budget=bud,
                       scorer=F.fake_scorer(latency_ns=100 * MS),
                       checker_a=mk("A"), checker_b=mk("B"))
        self.assertEqual(_outcome(res2, "tr_affine_01").outcome, "late_checked")

    def test_ordering_violation_flagged_not_hidden(self):
        core = F.make_core()
        core._ordered(10, L.DEADLINE, "deadline", None)
        item = core._ordered(5, L.COMPLETION, "done", "x")
        self.assertEqual(item, (5, L.COMPLETION, "done", "x"))
        self.assertIn("ordering", core.flags)
        self.assertFalse(L.processing_order_ok([(10, 2), (5, 0)]))
        self.assertTrue(L.processing_order_ok([(5, 0), (5, 2), (10, 0)]))

    def test_grace_stops_running_attempt_timed_out(self):
        bud = F.fake_budget()
        slow = F.fake_scorer(latency_ns=bud.deadline_ns + bud.grace_ns + MS)
        core, res = _run(["tr_affine_01"], scorer=slow, budget=bud)
        self.assertEqual(_outcome(res, "tr_affine_01").outcome, "timed_out")
        self.assertTrue(any(s["discarded"] for s in core.records["scores"]))

    def test_pending_check_survives_deadline_and_grace(self):
        bud = F.fake_budget()
        svc = bud.deadline_ns + bud.grace_ns
        core, res = _run(["tr_ring_01"], budget=bud, router=F.FakeRouter(),
                         checker_a=F.FakeChecker(self.table, self.menu, role="A",
                                                 verdicts={("tr_ring_01", ("induction_simp",)):
                                                           "accept"}, service_ns=svc),
                         table=P.VerdictTable([dict(r, verdict="accept", reason=None,
                                                    failing_step=None, blame_kind="none",
                                                    first_error=None, replay="ok")
                                               if r["steps"] == ["induction_simp"]
                                               and r["task_id"] == "tr_ring_01" else r
                                               for r in self.table.rows()]))
        o = _outcome(res, "tr_ring_01")
        self.assertEqual(o.outcome, "late_checked")
        self.assertGreater(o.c_ns, o.deadline_ns + bud.grace_ns)

    def test_stopped_attempt_check_completes_discarded(self):
        bud = F.fake_budget()
        svc = bud.deadline_ns + bud.grace_ns + bud.horizon_ns + MS
        core, res = _run(["tr_affine_01"], budget=bud,
                         checker_a=F.FakeChecker(self.table, self.menu, role="A",
                                                 service_ns=svc))
        self.assertEqual(_outcome(res, "tr_affine_01").outcome, "pending")
        self.assertEqual([c["discarded"] for c in core.records["checks"]], [True])

    def test_run_horizon_pending_stays_pending(self):
        bud = F.fake_budget()
        svc = bud.deadline_ns + bud.grace_ns + bud.horizon_ns + MS
        core, res = _run(["tr_affine_01"], budget=bud,
                         checker_a=F.FakeChecker(self.table, self.menu, role="A",
                                                 service_ns=svc))
        o = _outcome(res, "tr_affine_01")
        self.assertEqual((o.outcome, o.y, o.c_ns), ("pending", 0, None))
        self.assertIn("pending", S.CENSORED_OUTCOMES)

    def test_recheck_disagreement_infra_and_flag(self):
        b = F.FakeChecker(self.table, self.menu, role="B",
                          verdicts={("tr_affine_01", F.CHAIN): "reject"})
        core, res = _run(["tr_affine_01"], checker_b=b)
        self.assertIn("recheck_disagrees", res.flags)
        self.assertNotIn(_outcome(res, "tr_affine_01").outcome, ("timely_checked",))
        self.assertTrue(any(f["status"] == "infra_error" for f in core.records["feedback"]))

    def test_table_disagreement_infra_and_flag(self):
        a = F.FakeChecker(self.table, self.menu, role="A",
                          verdicts={("tr_ring_01", ("induction_simp",)): "accept"})
        core, res = _run(["tr_ring_01"], checker_a=a)
        self.assertIn("table_disagrees", res.flags)
        first = core.records["checks"][0]
        self.assertEqual((first["verdict"], first["table_verdict"]), ("accept", "reject"))

    def test_trap_kernel_reject_no_check_job(self):
        a = F.FakeChecker(self.table, self.menu, role="A")
        core, res = _run(["tr_ring_01"], checker_a=a)
        trap = [d for d in core.records["decisions"] if d["chosen"] == "native_decide_close"]
        self.assertTrue(trap)
        att = trap[0]["attempt_id"]
        self.assertFalse([c for c in core.records["checks"] if att in c["subscribers"]])
        self.assertFalse([r for r in a.requests
                          if any(s["action_id"] == "native_decide_close"
                                 for s in r.artifact.steps)])
        rec = next(x for x in core.records["attempts"] if x["attempt_id"] == att)
        self.assertEqual((rec["status"], rec["reason"]), ("kernel_reject", "forbidden_token"))

    def test_B_receives_only_accepted_plans(self):
        a = F.FakeChecker(self.table, self.menu, role="A")
        b = F.FakeChecker(self.table, self.menu, role="B")
        _run(["tr_ring_01", "tr_affine_01", "ho_norm_01"], checker_a=a, checker_b=b)
        self.assertTrue(b.requests)
        for r in b.requests:
            ids = tuple(s["action_id"] for s in r.artifact.steps)
            self.assertEqual(self.table.by_plan(r.artifact.task_id, ids)["verdict"], "accept")
        self.assertEqual({r.role for r in b.requests}, {"B"})

    def test_next_attempt_requeued_at_back_after_reject_commit(self):
        bud = F.fake_budget()
        arr = [TaskArrival(seq_id="seq_00", task_id="tr_ring_01", phase="train", arrival_ns=0,
                           deadline_ns=bud.deadline_ns),
               TaskArrival(seq_id="seq_00", task_id="tr_affine_01", phase="train",
                           arrival_ns=MS, deadline_ns=MS + bud.deadline_ns)]
        core, _ = _run(arrivals_list=arr, budget=bud)
        started = [e["payload"]["attempt_id"] for e in core.records["events"]
                   if e["type"] == "attempt_started"]
        self.assertEqual(started[:3], ["tr_ring_01.000.a1", "tr_affine_01.001.a1",
                                       "tr_ring_01.000.a2"])

    def test_feedback_effective_at_commit_after_fsync(self):
        core, _ = _run(["tr_ring_01", "tr_affine_01"])
        checks = {c["subscribers"][0]: c for c in core.records["checks"]}
        for f in core.records["feedback"]:
            c = checks.get(f["attempt_id"])
            if c is not None and f["stage"] == "validation":
                self.assertGreaterEqual(f["effective_ns"], c["finished_ns"])
        eff = {f["event_id"]: f["effective_ns"] for f in core.records["feedback"]}
        for d in core.records["decisions"]:
            for fid in d["live"]["feedback_ids"]:
                self.assertLessEqual(eff[fid], d["decision_ns"])

    def test_w_request_identical_across_arms(self):
        seen = {}
        for arm in ("A0", "A1", "A2"):
            core, _ = _run(["tr_ring_01", "tr_affine_01"], arm=arm, router=F.FakeRouter(arm))
            for s in core.records["scores"]:
                key = (s["task_id"], s["state_kind"], tuple(s["prefix"]))
                seen.setdefault(key, set()).add((s["request_id"], tuple(s["options"])))
        self.assertTrue(seen)
        self.assertTrue(all(len(v) == 1 for v in seen.values()))

    def test_events_are_contract_kinds_only(self):
        core, _ = _run(["tr_ring_01", "tr_affine_01", "ho_norm_01"])
        for ev in core.records["events"]:
            S.validate_event(ev)
            self.assertIn(ev["type"], S.EVENT_KINDS)
        self.assertNotIn("index_version_visible", {e["type"] for e in core.records["events"]})


class Watermark(unittest.TestCase):
    def test_watermark_processes_late_enqueued_completion_first(self):
        d_t, lag = 1000 * MS, 20 * MS
        heap = [(d_t, L.DEADLINE, 1, "deadline", None)]
        self.assertEqual(L.select_next(d_t, L.DEADLINE, d_t + 5 * MS, lag),
                         ("wait", lag - 5 * MS))
        # a completion stamped before d_t reaches the queue after d_t
        heapq.heappush(heap, (d_t - 1, L.COMPLETION, 2, "done", None))
        t, prio, *_ = heap[0]
        self.assertEqual((t, prio), (d_t - 1, L.COMPLETION))
        self.assertEqual(L.select_next(t, prio, d_t + 6 * MS, lag)[0], "process")
        self.assertEqual(L.select_next(d_t, L.DEADLINE, d_t + lag, lag)[0], "process")


def _pilot(root: Path, table) -> None:
    pilot = root / "pilot"
    pilot.mkdir(parents=True)
    P.write_verdict_table(pilot / P.PILOT_FILES["table"], table)
    cal = {"unit_ns": MS, "w_p50_ns": 300_000, "a_p50_ns": 700_000,
           "samples": {"w": [300_000], "a": [700_000]}, "rule": P.UNIT_RULE}
    P._write_json(pilot / P.PILOT_FILES["calibration"], cal)
    P._write_json(pilot / P.PILOT_FILES["estimates"],
                  F.fake_estimates(F.store().actions(), w_ns=300_000, s_ns=700_000).to_dict())


class RealClockBlocks(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.tmp = Path(tempfile.mkdtemp(prefix="live-"))
        self.st = F.store()
        self.table = F.synthetic_verdict_table(self.st)
        _pilot(self.tmp, self.table)
        self.spec = L.BlockSpec("A0", "fixed", "seq_00", 0, 0)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def workers(self, spec, scorer=None):
        menu = self.st.actions()
        return (scorer or F.fake_scorer(),
                F.FakeChecker(self.table, menu, role="A"),
                F.FakeChecker(self.table, menu, role="B"))

    def test_guard_failure_starts_nothing(self):
        called = []
        with self.assertRaises(L.LiveRefused):
            L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                        make_workers=lambda s: called.append(s), guards=lambda: "busy")
        self.assertEqual(called, [])
        self.assertFalse((self.tmp / "blocks").exists())

    def test_crashed_block_never_resumed_rerun_new_index(self):
        class Boom(F.P.RowScorer):
            def score(self, request):
                raise RuntimeError("scorer failed")
        boom = Boom(F.synthetic_w_table(self.st), lambda r: 1)
        res = L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                          make_workers=lambda s: self.workers(s, boom), guards=lambda: None)
        self.assertEqual((res.status, res.block_dir.name), ("crashed", "A0-fixed-seq_00-r0"))
        res2 = L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                           make_workers=self.workers, guards=lambda: None)
        self.assertEqual((res2.status, res2.block_dir.name), ("complete", "A0-fixed-seq_00-r1"))
        self.assertTrue((res2.block_dir / "manifest.json").is_file())
        man = json.loads((res2.block_dir / "manifest.json").read_text(encoding="utf-8"))
        S.LiveManifest.from_dict(man).validate()
        self.assertEqual(len(read_jsonl(res2.block_dir / "events.jsonl")) > 0, True)

    def test_env_check_failure_at_end_marks_incomplete(self):
        answers = iter([None, "environment changed"])
        res = L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                          make_workers=self.workers, guards=lambda: None,
                          env_check=lambda: next(answers))
        self.assertEqual(res.status, "incomplete")
        self.assertIn("env_end_failed", res.flags)

    def test_env_check_failure_at_start_starts_nothing(self):
        called = []
        with self.assertRaises(L.LiveRefused):
            L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                        make_workers=lambda s: called.append(s), guards=lambda: None,
                        env_check=lambda: "environment changed")
        self.assertEqual(called, [])
        self.assertFalse((self.tmp / "blocks").exists())

    def test_block_origin_after_worker_start(self):
        # the order of the two events, not a duration: the clock that the
        # block runs on is created after every worker has started
        order = []

        class NotedChecker(F.FakeChecker):
            def start(self):
                facts = super().start()
                order.append(f"{self.role} started")
                return facts

        class NotedClock(L.RealClock):
            def __init__(self):
                super().__init__()
                order.append("clock")

        menu = self.st.actions()

        def workers(spec):
            return (F.fake_scorer(), NotedChecker(self.table, menu, role="A"),
                    NotedChecker(self.table, menu, role="B"))

        with mock.patch.object(L, "RealClock", NotedClock):
            res = L.run_block(self.spec, root=self.tmp, config=F.STAGE3, repo_root=F.REPO,
                              make_workers=workers, guards=lambda: None)
        self.assertEqual(res.status, "complete")
        self.assertEqual(sorted(order[-3:-1]), ["A started", "B started"])
        self.assertEqual(order[-1], "clock")
        first = [p for p in read_jsonl(res.block_dir / "processing.jsonl")
                 if p["kind"] == "arrival"][0]
        self.assertGreaterEqual(first["lag_ns"], 0)


if __name__ == "__main__":
    unittest.main()
