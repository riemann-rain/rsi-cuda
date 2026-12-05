"""Stage-3 variants of the acceptance tests on the virtual clock (fake
workers; every time here is simulated). T13 and T14 are not applicable in
this stage: the library index never changes, which a test asserts."""

import unittest

from rsi import metrics as MT
from rsi.liveproto import CheckRequest
from rsi.schema import Artifact
from tests import live_fakes as F

TASKS = ["tr_affine_01", "tr_ring_01", "tr_ring_02", "ho_det_01", "ho_norm_01"]


class AcceptanceLive(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.st = F.store()
        self.table = F.synthetic_verdict_table(self.st)

    def run_core(self, arm="A0", **kw):
        core = F.make_core(TASKS, arm=arm, **kw)
        return core, core.run()

    def test_T02_recheck_queue_serves_each_accept_once(self):
        b = F.FakeChecker(self.table, self.st.actions(), role="B")
        core, res = self.run_core(checker_b=b)
        accepts = [c for c in core.records["checks"] if c["role"] == "A"
                   and c["verdict"] == "accept"]
        self.assertEqual(len(b.requests), len(accepts))
        self.assertEqual(len({r.job_id for r in b.requests}), len(b.requests))

    def test_T03_feedback_consumed_exactly_once(self):
        core, _ = self.run_core(arm="A2", router=F.FakeRouter("A2", learns=True))
        ids = [e["payload"]["feedback_event_id"] for e in core.records["events"]
               if e["type"] == "feedback_consumed"]
        self.assertTrue(ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_T05_censored_outcomes_never_negative(self):
        bud = F.fake_budget()
        slow = F.FakeChecker(self.table, self.st.actions(), role="A",
                             service_ns=bud.deadline_ns + bud.grace_ns + bud.horizon_ns)
        _, res = self.run_core(checker_a=slow)
        for o in res.outcomes:
            if o.outcome in ("pending", "timed_out", "cancelled", "not_attempted"):
                self.assertEqual(MT.label_at(o, o.deadline_ns + 10 ** 12), "unknown")

    def test_T09_T10_y_needs_both_checkers_and_the_deadline(self):
        core, res = self.run_core()
        b_stamp = {c["subscribers"][0]: c["finished_ns"] for c in core.records["checks"]
                   if c["role"] == "B" and c["verdict"] == "accept"}
        for o in res.outcomes:
            proved = [a for a in core.records["attempts"]
                      if a["task_id"] == o.task_id and a["status"] == "proved"]
            timely = bool(proved) and b_stamp[proved[0]["attempt_id"]] <= o.deadline_ns
            self.assertEqual(o.y, 1 if timely else 0, o.task_id)

    def test_T11_decisions_carry_exact_probabilities(self):
        core, _ = self.run_core()
        for d in core.records["decisions"]:
            self.assertTrue(all("/" in p for p in d["probabilities"].values()))

    def test_T12_session_precheck_refuses_the_trap(self):
        a = F.FakeChecker(self.table, self.st.actions(), role="A")
        view = self.st.view_of("tr_ring_01")
        art = Artifact(task_id="tr_ring_01", theorem_fingerprint=view.theorem_fingerprint,
                       env_fingerprint=F.FAKE_ENV, steps=({"action_id": "native_decide_close",
                                                           "binding": {}},),
                       tactic_text="native_decide")
        o = a.check(CheckRequest(job_id="j1", role="A", artifact=art, submitted_ns=0))
        self.assertEqual((o.verdict, o.reason, o.check_file_sha256), ("reject",
                                                                      "forbidden_token", None))

    def test_T13_T14_index_version_stays_zero(self):
        core, _ = self.run_core()
        self.assertEqual({d["library_version"] for d in core.records["decisions"]}, {0})
        self.assertEqual([r["library_version"] for r in core.records["library"]], [0])

    def test_T17_fixed_rule_over_the_same_history_reproduces_greedy_A2(self):
        import json
        import shutil
        import tempfile
        from pathlib import Path
        from rsi import livemetrics as LM
        from fractions import Fraction
        from rsi.events import RunDir, read_jsonl
        from rsi.schema import canonical_json
        tmp = Path(tempfile.mkdtemp(prefix="t17-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "blocks" / "A2-fixed-seq_00-r0"
        d.mkdir(parents=True)
        F.make_core(TASKS * 2, arm="A2", out=RunDir(d)).run()
        (d / "config.json").write_text(json.dumps(F.STAGE3), encoding="utf-8")
        t17 = LM.fixed_history_diagnosis([d], config=F.STAGE3, repo_root=F.REPO)
        self.assertEqual(t17["status"], "run")
        self.assertGreater(t17["decisions"], 0)
        self.assertTrue(t17["reproduces"], t17)
        self.assertEqual(LM.learner_flag(t17, 2), "underpowered")
        self.assertEqual(LM.learner_flag(t17, 3), "fixed_rule_reproduces")
        # an edited probability table moves the greedy action: no longer reproduced
        rows = read_jsonl(d / "decisions.jsonl")
        k = next(i for i, r in enumerate(rows) if len(r["probabilities"]) > 1)
        greedy = max(rows[k]["probabilities"], key=lambda a: Fraction(
            rows[k]["probabilities"][a]))
        other = next(a for a in rows[k]["probabilities"] if a != greedy)
        p = rows[k]["probabilities"]
        p[greedy], p[other] = p[other], p[greedy]
        (d / "decisions.jsonl").write_bytes("".join(
            canonical_json(r) + "\n" for r in rows).encode("utf-8"))
        self.assertFalse(LM.fixed_history_diagnosis([d], config=F.STAGE3,
                                                    repo_root=F.REPO)["reproduces"])

    def test_T18_menu_unreachable_tasks_stay_in_denominators(self):
        _, res = self.run_core()
        floor = [o for o in res.outcomes if o.task_id == "ho_norm_01"]
        self.assertEqual([(o.outcome, o.y) for o in floor], [("kernel_reject", 0)])
        self.assertEqual(len(res.outcomes), len(TASKS))


if __name__ == "__main__":
    unittest.main()
