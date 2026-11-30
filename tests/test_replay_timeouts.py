"""The verifier time limit on the fake clock (rsi.replay): when the modelled
service time of a check exceeds verifier_timeout_ns, the simulator decides the
timeout and never calls the verifier. Its validation_finished event is an
infra_error with reason timeout, the simulator's label sim_attempt and
certificate_id null, on the task path and on the macro-gate path alike; the
attempts end timed_out, their feedback carries sim_attempt and no evidence id,
no certificate is written, and the replay invariants hold. schema.validate_event
admits sim_attempt on validation_finished only in that form. Synthetic goal
graphs and injected stand-ins (tests/replay_fakes.py); every outcome is
simulated."""

import dataclasses
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from rsi import replay as R
from rsi import schema as S

from tests.replay_fakes import (MS, FakeSimVerifier, Scenario, action, events_of, linear_graph,
                                load_run, mini_config)


class SlowGateVerifier(FakeSimVerifier):
    """Stand-in whose macro-gate checks (the fake gate binds slot k to 'v')
    take 50 ms of modelled service time; task-proof checks keep 10 ms."""

    def service_ns(self, artifact: S.Artifact) -> int:
        if any(s["binding"].get("k") == "v" for s in artifact.steps):
            return 50 * MS
        return super().service_ns(artifact)


class VerifierTimeLimitLabels(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def run_and_check(self, scn, arm, sub):
        res = R.run_arm(scn.write_config(self.root), arm, runs_root=self.root / sub,
                        repo_root=self.root, deps=scn.deps)
        violations = R.check_invariants(res.run_dir, repo_root=self.root, deps=scn.deps)
        self.assertEqual(violations, [], [f"{v.code}: {v.detail}" for v in violations])
        report = R.replay_log(res.run_dir, repo_root=self.root, deps=scn.deps)
        self.assertTrue(report["ok"] and report["hashes_match"], report["violations"])
        return load_run(res.run_dir)

    def run_scenario(self, verifier_timeout_ns, sub):
        # verify_base_ns is 10 ms in the synthetic config
        cfg = mini_config(budget={"verifier_timeout_ns": verifier_timeout_ns})
        scn = Scenario({"t1": {"graph": linear_graph([("a", 10 * MS)])}}, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS)], cfg)
        return scn, self.run_and_check(scn, "A0", sub)

    def test_timeout_decided_by_the_fake_clock_is_labelled_sim_attempt_without_certificate(self):
        scn, run = self.run_scenario(5 * MS, "limit")
        self.assertEqual(scn.verifiers[-1].calls, 0)          # the verifier is never called
        attempts = sorted((a for a in run["attempts"] if a["task_id"] == "t1"),
                          key=lambda a: a["attempt_no"])
        self.assertEqual([a["status"] for a in attempts], ["timed_out"] * 3)
        self.assertTrue(all(a["certificate_id"] is None for a in attempts))
        fb = [f for f in run["feedback"] if f["task_id"] == "t1"]
        self.assertEqual(len(fb), 3)
        for f in fb:
            self.assertEqual((f["stage"], f["status"], f["evidence_label"], f["evidence_id"],
                              f["reward"]),
                             ("validation", "timed_out", "sim_attempt", None, 0))
        self.assertEqual([c for c in run["certificates"] if c["task_id"] == "t1"], [])
        (vf,) = events_of(run, "validation_finished", "t1")
        self.assertEqual((vf["payload"]["verdict"], vf["payload"]["reason_code"],
                          vf["payload"]["evidence_label"], vf["payload"]["certificate_id"],
                          vf["payload"]["service_ns"]),
                         ("infra_error", "timeout", "sim_attempt", None, 5 * MS))
        self.assertEqual(events_of(run, "evidence_committed", "t1"), [])
        (closed,) = events_of(run, "task_closed", "t1")
        self.assertEqual((closed["payload"]["outcome"], closed["payload"]["y"],
                          closed["payload"]["evidence_label"]), ("timed_out", 0, None))

    def test_within_the_limit_the_verifier_decides(self):
        scn, run = self.run_scenario(60_000 * MS, "control")
        self.assertEqual(scn.verifiers[-1].calls, 1)
        (cert,) = [c for c in run["certificates"] if c["task_id"] == "t1"]
        (f,) = [f for f in run["feedback"] if f["task_id"] == "t1"]
        self.assertEqual((f["status"], f["evidence_label"], f["evidence_id"]),
                         ("proved", "sim_check", cert["certificate_id"]))
        (vf,) = events_of(run, "validation_finished", "t1")
        self.assertEqual((vf["payload"]["evidence_label"], vf["payload"]["certificate_id"]),
                         ("sim_check", cert["certificate_id"]))

    def test_macro_gate_timeout_is_labelled_sim_attempt_without_certificate(self):
        # Two train tasks from different sources share the path [p, q], so the
        # stand-in proposer offers a macro and the gate checks it on both train
        # tasks and the dev task. Task proofs take 10 ms, gate checks 50 ms,
        # and the time limit is 20 ms: only the gate checks time out.
        path = [("p", 5 * MS), ("q", 5 * MS)]
        tasks = {"trA": {"graph": linear_graph(path), "source_group": "src_a"},
                 "trB": {"graph": linear_graph(path), "source_group": "src_b"},
                 "dev1": {"graph": linear_graph(path), "split": "dev", "source_group": "src_d"}}
        scn = Scenario(tasks, [action("p", 5, ranks={"open": 0}), action("q", 5, ranks={"open_1": 0})],
                       [("seq_00", "trA", 0, 100 * MS), ("seq_00", "trB", 100 * MS, 200 * MS)],
                       mini_config(budget={"verifier_timeout_ns": 20 * MS}))
        verifiers = []

        def make_verifier(*args, **kwargs):
            verifiers.append(SlowGateVerifier(*args, **kwargs))
            return verifiers[-1]
        scn.deps = dataclasses.replace(scn.deps,
                                       verifier=SimpleNamespace(SimVerifier=make_verifier))
        run = self.run_and_check(scn, "A3", "gate")
        gate = [e for e in events_of(run, "validation_finished")
                if e["payload"]["subject"] == "macro_gate"]
        self.assertEqual(sorted(e["payload"]["gate_task_id"] for e in gate), ["dev1", "trA", "trB"])
        for e in gate:
            self.assertIsNone(e["task_id"])
            self.assertEqual((e["payload"]["verdict"], e["payload"]["reason_code"],
                              e["payload"]["evidence_label"], e["payload"]["certificate_id"],
                              e["payload"]["service_ns"]),
                             ("infra_error", "timeout", "sim_attempt", None, 20 * MS))
        # the task proofs were checked within the limit; no gate check ran
        self.assertEqual(sorted(c["subject"] for c in run["certificates"]),
                         ["task_proof", "task_proof"])
        task_vf = [e for e in events_of(run, "validation_finished")
                   if e["payload"]["subject"] == "task_proof"]
        self.assertEqual(sorted(e["payload"]["evidence_label"] for e in task_vf),
                         ["sim_check", "sim_check"])
        self.assertEqual(sum(v.calls for v in verifiers), 2)
        # without accepted gate checks the macro is not admitted or published
        decisions = [r for r in run["library"] if r["record_type"] == "gate_decision"]
        self.assertEqual(len(decisions), 1)
        self.assertFalse(decisions[0]["record"]["admitted"])
        self.assertFalse([r for r in run["library"] if r["record_type"] == "macro"])


class SimAttemptEventSchema(unittest.TestCase):
    """schema.validate_event: sim_attempt on validation_finished only as a
    certificate-free infra_error with reason timeout."""

    @staticmethod
    def event(**payload):
        p = {"validation_id": "val-1", "subject": "task_proof", "verdict": "infra_error",
             "reason_code": "timeout", "evidence_label": "sim_attempt", "finished_ns": 5,
             "service_ns": 5, "certificate_id": None}
        p.update(payload)
        return {"schema_version": S.SCHEMA_VERSION, "event_id": "ev-1", "run_id": "run-1",
                "seq_id": "seq_00", "event_seq": 0, "type": "validation_finished",
                "recorded_ns": 5, "task_id": "t1", "idempotency_key": "validation_finished|x",
                "clock_domain": "fake", "payload": p, "host_meta": {}}

    def test_accepted_form(self):
        S.validate_event(self.event())
        S.validate_event(self.event(evidence_label="sim_check", verdict="accept",
                                    reason_code=None, certificate_id="cert-1"))

    def test_other_forms_refused(self):
        for bad in (dict(certificate_id="cert-1"), dict(verdict="reject"),
                    dict(verdict="accept", reason_code=None), dict(reason_code="memory_limit"),
                    dict(evidence_label="sim_recheck")):
            with self.assertRaises(S.SchemaError, msg=str(bad)):
                S.validate_event(self.event(**bad))


if __name__ == "__main__":
    unittest.main()
