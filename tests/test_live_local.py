"""Local tests of the persistent session checkers with real Lean, and of the
frozen scorer on a real device. Skipped unless the resources are named:

* LeanSessionLocalTests: RSI_LEAN_TOOLCHAIN_FILE (a toolchain record) and
  RSI_LEAN_SESSION_FILE (a session record); they start up to two persistent
  checkers and, for one plan, the two fresh processes of LeanVerifier.verify;
* ScorerDeviceTests: RSI_PHYSICAL_DEVICE_TESTS=1, a CUDA device and
  RSI_PHYSICAL_MODEL_CONFIG (a model pin); torch must be importable.
"""

import dataclasses
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from rsi import verifier as V
from rsi.grammar import enumerate_plans, grammar_from_config
from rsi.liveproto import CheckRequest
from rsi.schema import Artifact
from rsi.theorem import FixtureStore

REPO = Path(__file__).resolve().parents[1]
CONFIG = json.loads((REPO / "configs" / "stage3.json").read_text(encoding="utf-8"))
NEED_LEAN = (f"local Lean tests need {V.TOOLCHAIN_FILE_ENV} and {V.SESSION_FILE_ENV} naming a "
             "toolchain record and a session record")
DEVICE_ENV = "RSI_PHYSICAL_DEVICE_TESTS"
PIN_ENV = "RSI_PHYSICAL_MODEL_CONFIG"


def _lean_ready():
    tc_file, s_file = os.environ.get(V.TOOLCHAIN_FILE_ENV), os.environ.get(V.SESSION_FILE_ENV)
    return bool(tc_file and s_file and Path(tc_file).is_file() and Path(s_file).is_file())


def clock():
    return time.perf_counter_ns()


@unittest.skipUnless(_lean_ready(), NEED_LEAN)
class LeanSessionLocalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.tc, cls.limits = V.load_toolchain(Path(os.environ[V.TOOLCHAIN_FILE_ENV]))
        cls.slimits = V.load_session_limits(Path(os.environ[V.SESSION_FILE_ENV]))
        cls.st = FixtureStore(REPO / "fixtures")
        cls.menu = cls.st.actions()
        g = grammar_from_config(CONFIG["grammar"])
        cls.lv = V.LeanVerifier(cls.tc, cls.limits, cls.st, cls.st.grant_hidden("lean_verifier"),
                                cls.tmp / "fresh")
        cls.allow, cls.plans = {}, {}
        for t in cls.st.tasks():
            for p in enumerate_plans(cls.menu, g, cls.st.view_of(t.task_id)):
                key = (t.task_id, tuple(s.action_id for s in p))
                cls.plans[key] = p
                if p[-1].action_id != "native_decide_close":
                    text = V.check_file_text(cls.st.spec(t.task_id), cls.menu.render_steps(p))
                    cls.allow[V.sha256_text(text)] = t.task_id
        cls.a = cls.checker("A", 0)
        cls.a.start()

    @classmethod
    def tearDownClass(cls):
        cls.a.close()
        cls._tmp.cleanup()

    @classmethod
    def checker(cls, role, instance):
        return V.LeanSessionChecker(cls.lv, cls.slimits, role=role,
                                    work_dir=cls.tmp / f"session-{role}-{instance}",
                                    allowlist=cls.allow, clock=clock, instance=instance)

    def artifact(self, task_id, actions, env):
        steps = self.plans[(task_id, tuple(actions))]
        return Artifact(task_id=task_id,
                        theorem_fingerprint=self.st.spec(task_id).task.theorem_fingerprint,
                        env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                        tactic_text=self.menu.render_steps(steps))

    def request(self, art, job_id, role="A"):
        return CheckRequest(job_id=job_id, role=role, artifact=art, submitted_ns=clock())

    def test_trap_refused_without_process(self):
        n = self.a._requests
        out = self.a.check(self.request(self.artifact("tr_ring_01", ["native_decide_close"],
                                                      self.a.env_fingerprint()), "trap-1"))
        self.assertEqual((out.verdict, out.reason, out.check_file_sha256, out.service_ns),
                         ("reject", "forbidden_token", None, 0))
        self.assertEqual(self.a._requests, n + 1)

    def test_tr_ring_01_ring_close_accept_digest_equals_fresh(self):
        out = self.a.check(self.request(self.artifact("tr_ring_01", ["ring_close"],
                                                      self.a.env_fingerprint()), "ring-1"))
        self.assertEqual((out.verdict, out.replay), ("accept", "ok"))
        table = V.FreshTableChecker(self.lv, clock=clock)
        fresh = table.check(self.request(self.artifact("tr_ring_01", ["ring_close"],
                                                       self.lv.env_fingerprint()), "ring-t",
                                         role="table"))
        self.assertEqual((fresh.verdict, fresh.reason, fresh.axioms),
                         (out.verdict, out.reason, out.axioms))
        self.assertEqual(fresh.message_lines, (out.messages_digest, out.messages_digest))
        self.assertEqual(fresh.check_file_sha256, out.check_file_sha256)

    def test_tr_ring_01_induction_simp_reject_blames_step_0(self):
        out = self.a.check(self.request(self.artifact("tr_ring_01", ["induction_simp"],
                                                      self.a.env_fingerprint()), "ind-1"))
        self.assertEqual((out.verdict, out.reason, out.failing_step, out.blame_kind),
                         ("reject", "lean_error", 0, "in_step"))

    def test_requests_isolated_declaration_not_visible_next(self):
        header = "".join(f"import {m}\n" for m in V.fixture_import_set(self.st))
        first = header + "\nnamespace RsiLean.Check\ntheorem rsi_probe_decl : True := trivial\n" \
            "end RsiLean.Check\n"
        second = header + "\nnamespace RsiLean.Check\nexample : True := rsi_probe_decl\n" \
            "end RsiLean.Check\n"
        kind, msg, _s, _f, _cpu = self.a._exchange("iso-1", first)
        self.assertEqual((kind, msg["n_errors"]), ("reply", 0))
        kind, msg, _s, _f, _cpu = self.a._exchange("iso-2", second)
        self.assertEqual(kind, "reply")
        self.assertGreater(msg["n_errors"], 0)
        self.assertIn("rsi_probe_decl", " ".join(msg["message_lines"]))

    def test_backstop_restart_then_correct_verdict(self):
        ch = self.checker("sentinel", 2)
        ch.start()
        try:
            art = self.artifact("tr_ring_01", ["ring_close"], ch.env_fingerprint())
            ch._limits = dataclasses.replace(self.slimits, request_timeout_ns=1_000_000)
            out = ch.check(self.request(art, "slow-1", role="sentinel"))
            self.assertEqual((out.verdict, out.reason, out.restarted),
                             ("infra_error", "timeout", True))
            ch._limits = self.slimits
            again = ch.check(self.request(art, "slow-2", role="sentinel"))
            self.assertEqual((again.verdict, again.restarted), ("accept", False))
        finally:
            ch.close()

    def test_two_checkers_run_at_once(self):
        b = self.checker("B", 1)
        b.start()
        try:
            outs = {}

            def run(ch, role, job):
                art = self.artifact("tr_affine_01", ["inv_intro", "inv_step", "inv_conclude"],
                                    ch.env_fingerprint())
                outs[role] = ch.check(self.request(art, job, role=role))

            threads = [threading.Thread(target=run, args=(self.a, "A", "two-a")),
                       threading.Thread(target=run, args=(b, "B", "two-b"))]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=300)
            self.assertEqual({r: o.verdict for r, o in outs.items()}, {"A": "accept", "B": "accept"})
            self.assertEqual(outs["A"].messages_digest, outs["B"].messages_digest)
        finally:
            b.close()


def _device_ready():
    if os.environ.get(DEVICE_ENV) != "1" or not os.environ.get(PIN_ENV):
        return False
    try:
        import torch  # noqa: F401  (the optional stack must be importable)
    except ImportError:
        return False
    return Path(os.environ[PIN_ENV]).is_file()


@unittest.skipUnless(_device_ready(), f"device tests need {DEVICE_ENV}=1, {PIN_ENV} and torch")
class ScorerDeviceTests(unittest.TestCase):
    def test_live_bits_equal_table_bits_three_requests(self):
        from rsi import scorer as SC
        from rsi.backend import make_backend
        from rsi.grammar import grammar_from_config as gfc
        physical = json.loads((REPO / "configs" / "physical.json").read_text(encoding="utf-8"))
        st = FixtureStore(REPO / "fixtures")
        menu = st.actions()
        g = gfc(CONFIG["grammar"])
        points = [SC.make_request(st.spec(t), st.view_of(t), menu, g, "open", [])
                  for t in ("tr_ring_01", "tr_affine_01", "ho_det_01")]

        def scorer():
            backend = make_backend("torch", device="cuda", model_config=Path(os.environ[PIN_ENV]),
                                   execution=physical["execution"], budget=physical["budget"],
                                   toy={}, repo_root=REPO)
            s = SC.LiveScorer(backend, menu, st.spec, clock=clock)
            s.start()
            return s

        live = scorer()
        rows = [SC.table_row(p, live.score(p), pass_index=0) for p in points]
        table = SC.WTable(rows, model_digest=live.record()["model_record_digest"])
        live._table = table
        live.reset()
        again = [live.score(p) for p in points]
        self.assertEqual([s.table_match for s in again], [True, True, True])
        self.assertEqual([s.bits_sha256 for s in again], [r.bits_sha256 for r in rows])
        checked = SC.TableScorer(table, lambda req: 0)
        for p, s in zip(points, again):
            self.assertEqual(checked.score(p).ranking, s.ranking)


if __name__ == "__main__":
    unittest.main()
