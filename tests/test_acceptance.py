"""Acceptance tests: T01-T18 (one method per ID; see docs/architecture.md,
section 9) and the experiment contract's five initial_acceptance checks
(AC1-AC5), plus checks on real fixture runs: answer reuse across same-source
variants, outcome labels against the checker verdict, the contrast fixtures,
the tight configuration, summaries, replay, and the held-out outcomes of runs
without the diag_same_source arrivals.

Real-fixture runs use configs/stage1.json (and, for the runs without the
diag_same_source arrivals, configs/stage1_tight.json as well) and write only
to a temporary directory; synthetic cases use the labelled stand-ins in
tests/replay_fakes.py and tests/d_fakes.py. Every outcome here is simulated
(fake clock, stage-1 checker); Lean is not run. No test starts a subprocess.
"""

import inspect
import json
import shutil
import tempfile
import unittest
from collections import Counter
from fractions import Fraction
from pathlib import Path

from rsi import events as E
from rsi import manifest as MF
from rsi import metrics as M
from rsi import proposer as P
from rsi import replay as R
from rsi import router as RT
from rsi import schema as S
from rsi import theorem as T
from rsi import verifier as V
from rsi.events import IndexSnapshot
from rsi.resource import ColdHotCache, CostConfig, CostModel, PhysicalLayout, Subscriber, \
    VerifierPool

from tests import d_fakes as D
from tests.replay_fakes import MS, Scenario, action, events_of, linear_graph, load_run, \
    mini_config

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "configs" / "stage1.json"
FIX = REPO / "fixtures"
EMPTY = IndexSnapshot(index_version=0, visible_ns=0, evidence_ids=(), macro_ids=())

_TMP = None
_RUNS = {}


def setUpModule():
    global _TMP
    _TMP = tempfile.TemporaryDirectory()


def tearDownModule():
    _TMP.cleanup()


def tmp_root() -> Path:
    return Path(_TMP.name)


def real_run(arm, seed_set="fixed", repeat=0):
    """One real-fixture run per (arm, seed set, repeat), cached for the module."""
    key = (arm, seed_set, repeat)
    if key not in _RUNS:
        _RUNS[key] = R.run_arm(CONFIG, arm, runs_root=tmp_root() / "runs", repo_root=REPO,
                               seed_set=seed_set, repeat_index=repeat)
    return _RUNS[key]


def jl(path):
    return E.read_jsonl(Path(path))


def catalog():
    return {t.task_id: t.to_dict() for t in T.FixtureStore(FIX).tasks()}


def stage1_config():
    return MF.load_config(CONFIG)


def env_of(config, version=None):
    desc = MF.sim_env_descriptor(config, repo_root=REPO)
    if version is not None:
        desc = dict(desc, sim_semantics_version=version)
    return MF.env_fingerprint(desc)


def sim_verifier(store, env, config):
    c = config["costs"]
    return V.SimVerifier(store, store.grant_hidden("sim_verifier"), env_fingerprint=env,
                         menu=store.actions(), verify_base_ns=c["verify_base_ns"],
                         verify_per_step_ns=c["verify_per_step_ns"])


def ref_steps(store, task_id):
    return list(store.goal_graph(task_id, store.grant_hidden("sim_engine")).reference_path())


def artifact(store, task_id, steps=None, *, env, fingerprint=None, text=None):
    steps = ref_steps(store, task_id) if steps is None else list(steps)
    if text is None:
        text = store.actions().render_steps(steps) if steps else ""
    return S.Artifact(task_id=task_id,
                      theorem_fingerprint=fingerprint or store.task(task_id).theorem_fingerprint,
                      env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                      tactic_text=text, used_macro_id=None)


def sim_verify(sv, art, task_id=None):
    return sv.verify(art, task_id=task_id or art.task_id, library=EMPTY, macros={}, seed=23,
                     attempt_no=1, checked_ns=1_000)


def synthetic_toolchain(**over):
    """A synthetic toolchain record (no executable exists; nothing is started)."""
    d = dict(lean_executable="/nonexistent/lean", lean_sha256="0" * 64,
             toolchain_name="leanprover/lean4:vSYNTHETIC", mathlib_rev="a" * 40,
             lake_manifest_sha256="b" * 64, lean_path=("/synthetic/lib/lean",),
             olean_digest="c" * 64, max_heartbeats=200000, common_lean_sha256="d" * 64)
    d.update(over)
    return V.LeanToolchain(**d)


LIMITS = V.LeanLimits(timeout_ns=60_000_000_000, memory_bytes=4 << 30, output_bytes=1 << 20)


def lean_run_result(messages, returncode=0):
    """Hand-written synthetic Lean JSON messages (not recorded from a real run)."""
    out = "\n".join(json.dumps(m) for m in messages).encode("utf-8")
    return V.LeanRunResult(returncode=returncode, stdout=out, stderr=b"", wall_ns=1,
                           timed_out=False, output_truncated=False, memory_exceeded=False)


def syn_catalog(tasks):
    """Catalog rows for synthetic scenario tasks (labelled synthetic)."""
    return {tid: {"task_id": tid, "split": spec.get("split", "train"),
                  "family_id": f"fam_{tid}", "source_group": f"src_{tid}",
                  "operation_id": "op_synthetic"} for tid, spec in tasks.items()}


def syn_outcome(arm, i, outcome, *, seq="seq_00", split="heldout", fam="fam_syn",
                src="src_syn"):
    return M.TaskOutcome(arm=arm, seq_id=seq, task_id=f"syn_{i:03d}", split=split,
                         family_id=fam, source_group=src, operation_id="op_synthetic",
                         outcome=outcome, y=1 if outcome == "timely_checked" else 0,
                         c_ns=50 * MS if outcome in ("timely_checked", "late_checked") else None,
                         arrival_ns=0, deadline_ns=100 * MS, evidence_label="sim_check",
                         used_macro_ids=(), costs={})


class SyntheticRunCase(unittest.TestCase):
    """Synthetic fake-clock runs through the injected stand-ins (simulated)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_scn(self, scn, arm="A0", sub="runs", layout=PhysicalLayout.ON_DEMAND):
        cfg = scn.write_config(self.root)
        return R.run_arm(cfg, arm, runs_root=self.root / sub, repo_root=self.root,
                         layout=layout, deps=scn.deps)


# ======================================================================== T01-T18
class T01to18(SyntheticRunCase):

    def test_T01_environment_change(self):
        cfg = stage1_config()
        store = T.FixtureStore(FIX)
        e1, e2 = env_of(cfg), env_of(cfg, "0.1.0-alt")
        self.assertNotEqual(e1, e2)
        sv1, sv2 = sim_verifier(store, e1, cfg), sim_verifier(store, e2, cfg)
        art1 = artifact(store, "tr_affine_01", env=e1)
        c1 = sim_verify(sv1, art1)
        self.assertEqual(c1.kernel_verdict, "accept")
        old = sim_verify(sv2, art1)
        self.assertEqual((old.kernel_verdict, old.reason_code), ("reject", "env_mismatch"))
        self.assertFalse(c1.is_valid_in(e2))
        c2 = sim_verify(sv2, artifact(store, "tr_affine_01", env=e2))
        self.assertEqual(c2.kernel_verdict, "accept")
        self.assertNotEqual(c1.certificate_id, c2.certificate_id)
        lv = V.LeanVerifier(synthetic_toolchain(), LIMITS, store,
                            store.grant_hidden("lean_verifier"), self.root / "verify")
        self.assertEqual(lv.precheck(art1, store.spec("tr_affine_01")), "env_mismatch")

    def test_T02_two_subscriptions(self):
        pool = VerifierPool(1)
        s5 = Subscriber("syn_t", "att-s5", 5 * MS)
        s100 = Subscriber("syn_t", "att-s100", 100 * MS)
        job = pool.submit("K", s5, now_ns=0, service_ns=12 * MS)
        pool.submit("K", s100, now_ns=0, service_ns=12 * MS)
        pool.start_ready(0)
        self.assertTrue(pool.unsubscribe("K", "att-s5", now_ns=5 * MS))
        self.assertFalse(job.cancelled)
        done = pool.finish("K", 12 * MS)
        self.assertEqual(done.finished_ns, 12 * MS)
        status = {s.attempt_id: ("proved_timely" if done.finished_ns <= s.deadline_ns
                                 else "timed_out") for s in done.subscribers}
        status.update({s.attempt_id: "timed_out" for s in done.unsubscribed})
        self.assertEqual(status, {"att-s5": "timed_out", "att-s100": "proved_timely"})
        only = VerifierPool(1, cancel_when_unsubscribed=True)
        j2 = only.submit("K", Subscriber("syn_t", "att-s5", 5 * MS), now_ns=0,
                         service_ns=12 * MS)
        only.start_ready(0)
        self.assertTrue(only.unsubscribe("K", "att-s5", now_ns=5 * MS))
        self.assertTrue(j2.cancelled)
        self.assertEqual(j2.cancelled_ns, 5 * MS)

    def test_T03_dedup(self):
        rd = E.RunDir(self.root / "run").ensure()
        log = E.EventLog(rd, "run-syn")
        payload = {"deadline_ns": 5, "status_at_deadline": "pending_verification"}
        for _ in range(2):
            log.emit("task_deadline", seq_id="seq_00", task_id="syn_t1", recorded_ns=5,
                     payload=payload, idem_parts=("seq_00", "syn_t1"))
        self.assertEqual(len(jl(rd.path("events"))), 1)
        store = E.open_store(rd, "feedback")
        led = E.FeedbackLedger(log, store)

        def fb(att):
            return S.Feedback(
                event_id=S.stable_id("fb", "run-syn", att, "validation", "cert-same"),
                run_id="run-syn", seq_id="seq_00", task_id="syn_t1", attempt_id=att,
                decision_ids=("dec-1",), evidence_id="cert-same", stage="validation",
                status="proved", evidence_label="sim_check", generated_ns=9, checked_ns=9,
                effective_ns=10, service_ns=1, wait_ns=0, censor_cap_ns=110, timely=True,
                reward=1, writeback=True)
        fb1, fb2 = fb("a1"), fb("a2")      # identical artifact hash and evidence id
        led.record(fb1)
        led.record(fb2)
        self.assertTrue(led.consume("router:A2", fb1, seq_id="seq_00", decision_ns=10))
        self.assertFalse(led.consume("router:A2", fb1, seq_id="seq_00", decision_ns=11))
        self.assertTrue(led.consume("router:A2", fb2, seq_id="seq_00", decision_ns=11))
        self.assertEqual(led.count(), 2)
        before = rd.path("events").read_bytes()
        log.close()
        store.close()
        log2, store2 = E.EventLog(rd, "run-syn"), E.open_store(rd, "feedback")
        led2 = E.FeedbackLedger(log2, store2)
        led2.consume("router:A2", fb1, seq_id="seq_00", decision_ns=12)
        self.assertEqual(rd.path("events").read_bytes(), before)    # appends nothing
        self.assertEqual(led2.count(), 2)
        log2.close()
        store2.close()

    def test_T04_crash_before_ack(self):
        ref = real_run("A3")
        crash_root = tmp_root() / "crash"
        with self.assertRaises(R.SimulatedCrash):
            R.run_arm(CONFIG, "A3", runs_root=crash_root, repo_root=REPO,
                      crash=R.CrashPoint("validation_finished", 3))
        r1 = crash_root / ref.run_dir.name
        self.assertLess(len(jl(r1 / "events.jsonl")), len(jl(ref.run_dir / "events.jsonl")))
        resumed = R.resume(r1, repo_root=REPO)
        self.assertEqual(R.run_hashes(r1), R.run_hashes(ref.run_dir))
        self.assertEqual(resumed.hashes, ref.hashes)
        host = json.loads((r1 / "host.json").read_text(encoding="utf-8"))
        self.assertEqual(host["status"], "resumed")             # host metadata only
        a = R.replay_log(r1, repo_root=REPO)
        b = R.replay_log(ref.run_dir, repo_root=REPO)
        self.assertTrue(a["ok"], a["violations"][:3])
        for k in ("macros_published", "feedback_rows", "feedback_consumed", "task_outcomes"):
            self.assertEqual(a[k], b[k], k)
        self.assertGreater(a["macros_published"], 0)

    def test_T05_cancel(self):
        tasks = {"t1": {"graph": linear_graph([("a", 80 * MS)])}}
        cfg = mini_config(budget={"cancel_after_ns": 50 * MS})
        scn = Scenario(tasks, [action("a", 0)], [("seq_00", "t1", 0, 500 * MS)], cfg)
        res = self.run_scn(scn, "A2")
        run = load_run(res.run_dir)
        (att,) = run["attempts"]
        self.assertEqual((att["status"], att["ended_ns"]), ("cancelled", 50 * MS))
        (o,) = M.task_outcomes(res.run_dir, catalog=syn_catalog(tasks))
        self.assertEqual((o.outcome, o.y), ("cancelled", 0))
        self.assertEqual(M.label_at(o, 500 * MS), "unknown")
        self.assertEqual([f["reward"] for f in run["feedback"]], [None])
        self.assertEqual(scn.routers[0].counts, {})                 # A2 posterior unchanged
        self.assertEqual(res.sequences[0].end_state_digest, S.sha256_hex([]))
        self.assertEqual(M.unresolved_interval([o]), (Fraction(0), Fraction(1)))

    def test_T06_complementarity(self):
        g = T.GoalGraph({
            "task_id": "syn_t06", "start": "g0", "inapplicable_cost_ns": 1 * MS,
            "states": {"g0": {"kind": "open"}, "ga": {"kind": "open_step"},
                       "gc": {"kind": "closed"}},
            "edges": [
                {"from": "g0", "action_id": "a", "match": {}, "to": "ga", "cost_ns": MS},
                {"from": "ga", "action_id": "b", "match": {}, "to": "gc", "cost_ns": MS},
                {"from": "g0", "action_id": "c", "match": {}, "to": "gc", "cost_ns": MS,
                 "success_mod": {"mod": 10, "residue": 0}}]})
        n = 20

        def delivered(steps):
            return sum(1 for k in range(1, n + 1)
                       if g.run(steps, seed=23, attempt_no=k).closed)
        recall = {x: Fraction(delivered([S.Step(action_id=x, binding={})]), n)
                  for x in ("a", "b", "c")}
        greedy = max(sorted(recall), key=lambda x: recall[x])
        macro = [S.Step(action_id=x, binding={}, macro_id="mac-syn", macro_step_index=i)
                 for i, x in enumerate(("a", "b"))]
        report = {
            "single_step_recall": recall,
            "greedy_by_marginal": {"choice": greedy,
                                   "delivered": Fraction(delivered(
                                       [S.Step(action_id=greedy, binding={})]), n)},
            "combination": {"a+b": Fraction(delivered([S.Step(action_id="a", binding={}),
                                                       S.Step(action_id="b", binding={})]), n)},
            "macro_one_decision": {"decisions": 1, "delivered": Fraction(delivered(macro), n)},
        }
        self.assertEqual((recall["a"], recall["b"]), (0, 0))
        self.assertLessEqual(recall["c"], Fraction(3, 20))
        self.assertEqual(greedy, "c")
        self.assertLessEqual(report["greedy_by_marginal"]["delivered"], Fraction(3, 20))
        self.assertEqual(report["combination"]["a+b"], 1)
        self.assertEqual(report["macro_one_decision"]["delivered"], 1)
        self.assertNotIn("a+b", report["single_step_recall"])    # reported separately

    def test_T07_split(self):
        store = T.FixtureStore(FIX)
        tasks = store.tasks()
        self.assertEqual(T.check_split(tasks), [])
        self.assertEqual(sorted(T.split_flags(tasks)),
                         ["diag_only:diag_affine_01", "diag_only:diag_affine_02",
                          "diag_only:diag_frob_consec_01", "diag_only:diag_frob_consec_02",
                          "diag_only:diag_frob_units_01", "diag_only:diag_frob_units_02",
                          "diag_only:diag_piles_01", "diag_only:diag_piles_02",
                          "diag_only:diag_piles_zmod_01", "diag_only:diag_piles_zmod_02",
                          "diag_only:diag_ring_diffsq_01", "diag_only:diag_sq_cube_01",
                          "diag_only:diag_sq_cube_02"])
        bad = [S.Task.from_dict(dict(t.to_dict(), split="heldout"))
               if t.task_id == "tr_affine_02" else t for t in tasks]
        joined = "\n".join(T.check_split(bad))
        for group in ("vg_tr_affine", "src_recurrence", "tpl_affine_mod"):
            self.assertIn(group, joined)

    def test_T08_layout_only(self):
        root = self.root / "repo"
        for name in ("rsi", "fixtures", "configs"):
            shutil.copytree(REPO / name, root / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        cfg["budget"]["deadline_ns"] = 10_000_000_000          # ample deadline, 10 s
        cfg["sequences"]["ids"] = ["seq_00"]
        cfg["arrivals_path"] = "configs/arrivals/t08_sequences.json"
        cfg_path = root / "configs" / "t08.json"
        with open(cfg_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(cfg, indent=2) + "\n")
        MF.generate_arrivals(cfg_path, root)
        a = R.run_arm(cfg_path, "A3", runs_root=root / "runs", repo_root=root)
        b = R.run_arm(cfg_path, "A3", runs_root=root / "runs", repo_root=root,
                      layout=PhysicalLayout.PREFETCH_DEPS)
        rep = M.physical_vs_logical(a.run_dir, b.run_dir)
        self.assertTrue(rep["logical_identical"], rep.get("mismatched"))
        self.assertEqual(rep["label"], "physical")
        self.assertTrue(rep["outcomes_equal"])
        self.assertGreater(rep["n_decisions"], 0)
        self.assertLess(rep["total_c_ns_delta"], 0)        # prefetch moves cold loads off path

    def test_T08_layouts_only_toy(self):
        # The physical command on the toy backend (simulated, fake clock): all
        # four cells give identical logical records, and moving the dependency
        # passes off the path changes no total.
        from rsi import physical as PH
        from rsi import physmetrics as PM
        from rsi.backend import make_backend
        cfg_path = REPO / "configs" / "physical.json"
        cfg = PH.load_physical_config(cfg_path)
        backend = make_backend("toy", execution=cfg["execution"], budget=cfg["budget"],
                               toy=cfg["toy"], repo_root=REPO)
        res = PH.run_session(cfg_path, backend, repo_root=REPO, runs_root=self.root / "runs",
                             smoke=True)
        self.assertEqual((res.status, res.label), ("complete", "physical"))
        rep = PM.identity_report(res.session_dir)
        self.assertEqual(rep["label"], "physical")
        self.assertTrue(rep["logical_identical"])
        self.assertGreater(rep["n_requests"], 0)
        cells = ("recompute", "on_demand", "on_demand-twin", "prefetch_deps")
        choices = {c: jl(res.session_dir / c / "choices.jsonl") for c in cells}
        self.assertEqual(len({json.dumps([r["check_input_hash"] for r in rows])
                              for rows in choices.values()}), 1)
        blocks = {(b["unit"], b["cell"]): b for b in jl(res.session_dir / "blocks.jsonl")
                  if b["regime"] == "asap"}
        units = {u for u, _ in blocks}
        self.assertTrue(units)
        for u in units:
            od, pf = blocks[(u, "on_demand")], blocks[(u, "prefetch_deps")]
            self.assertEqual(od["wall_ns"], pf["wall_ns"])
            self.assertEqual(od["off_path_ns"], 0)
            self.assertGreater(pf["off_path_ns"], 0)
            self.assertEqual(od["path_ns"] - pf["path_ns"], pf["off_path_ns"])

    def test_T09_itt(self):
        x = [syn_outcome("X", i, "timely_checked") for i in range(10)] + \
            [syn_outcome("X", 10 + i, "admission_reject") for i in range(90)]
        y = [syn_outcome("Y", i, "timely_checked") for i in range(60)] + \
            [syn_outcome("Y", 60 + i, "kernel_reject") for i in range(20)] + \
            [syn_outcome("Y", 80 + i, "admission_reject") for i in range(20)]
        self.assertEqual(M.itt_rate(x), (10, 100, Fraction(1, 10)))
        self.assertEqual(M.itt_rate(y), (60, 100, Fraction(3, 5)))

    def test_T10_unresolved(self):
        a = [syn_outcome("A", i, "kernel_reject") for i in range(2)] + \
            [syn_outcome("A", 2 + i, "pending") for i in range(8)]
        b = [syn_outcome("B", i, "timely_checked") for i in range(6)] + \
            [syn_outcome("B", 6 + i, "kernel_reject") for i in range(4)]
        self.assertEqual(M.unresolved_interval(a), (Fraction(0), Fraction(4, 5)))
        self.assertFalse(M.dominates(b, a))
        self.assertFalse(M.dominates(a, b))

    def test_T11_support(self):
        run_dir = real_run("A2").run_dir
        decisions = [d for d in jl(run_dir / "decisions.jsonl") if d["attempt_id"]]
        self.assertTrue(decisions)
        self.assertFalse(any(d["used_macro_id"] for d in decisions))
        with self.assertRaises(M.NotIdentifiable):
            M.offline_value(decisions, lambda rec: {"mac-x": Fraction(1)})
        reward = {}
        for f in jl(run_dir / "feedback.jsonl"):
            if f["writeback"] and f["reward"] in (0, 1):
                for did in f["decision_ids"]:
                    reward.setdefault(did, f["reward"])
        logged = [dict(d, reward=reward[d["decision_id"]]) for d in decisions
                  if d["decision_id"] in reward]
        self.assertGreater(len(logged), 10)

        def on_policy(rec):
            return {a: Fraction(p) for a, p in rec["probabilities"].items()}
        value = M.offline_value(logged, on_policy)
        self.assertIsInstance(value, Fraction)
        self.assertEqual(value, Fraction(sum(r["reward"] for r in logged), len(logged)))

    def test_T12_trust_gate(self):
        cfg = stage1_config()
        store = T.FixtureStore(FIX)
        env = env_of(cfg)
        sv = sim_verifier(store, env, cfg)
        lv = V.LeanVerifier(synthetic_toolchain(), LIMITS, store,
                            store.grant_hidden("lean_verifier"), self.root / "verify")
        lenv = lv.env_fingerprint()
        a = artifact(store, "tr_affine_01", env=env,
                     fingerprint=store.task("tr_affine_02").theorem_fingerprint)
        trap = [S.Step(action_id="native_decide_close", binding={})]
        ref = artifact(store, "tr_affine_01", env=env)
        c = artifact(store, "tr_affine_01", env=env, text=ref.tactic_text + "\naxiom cheat : False")
        d = artifact(store, "tr_affine_01", env=env_of(cfg, "0.1.0-alt"))
        certs = {"a": sim_verify(sv, a), "b": sim_verify(sv, artifact(store, "tr_frob_01", trap,
                                                                      env=env)),
                 "c": sim_verify(sv, c), "d": sim_verify(sv, d)}
        self.assertEqual({k: v.reason_code for k, v in certs.items()},
                         {"a": "wrong_goal", "b": "forbidden_axiom",
                          "c": "artifact_inconsistent", "d": "env_mismatch"})
        self.assertTrue(all(v.kernel_verdict != "accept" for v in certs.values()))
        self.assertEqual(lv.precheck(artifact(store, "tr_frob_01", trap, env=lenv),
                                     store.spec("tr_frob_01")), "forbidden_token")
        lc = artifact(store, "tr_affine_01", env=lenv, text=ref.tactic_text + "\naxiom cheat : False")
        self.assertEqual(lv.precheck(lc, store.spec("tr_affine_01")), "forbidden_token")

    def test_T13_visibility(self):
        menu = D.FakeMenu()
        trs = []
        for tid, st, src, feats in (("syn_affine_01", D.INV_STATEMENT, "src_a",
                                     ("has_iterate", "has_mod")),
                                    ("syn_piles_01", D.PILES_STATEMENT, "src_b",
                                     ("has_iterate", "has_int", "has_prod"))):
            trs.append(P.Trace(S.stable_id("cert", tid), tid, "train", src,
                               D.steps_for(st, ("inv_intro", "inv_step", "inv_conclude"), menu),
                               feats, D.view(task_id=tid, statement=st, features=feats), 0))
        cand = P.MacroProposer(menu, D.config(), D.ENV, binder=D.fake_binder).propose(
            trs, now_ns=0)[0]
        jobs = [P.GateJob(cand.candidate_id, "syn_affine_01", "train", (), "src_a"),
                P.GateJob(cand.candidate_id, "syn_piles_01", "train", (), "src_b"),
                P.GateJob(cand.candidate_id, "syn_walk_01", "dev", (), None)]
        dec = P.MacroGate(D.config()).decide(cand, [(j, D.gate_cert(j.task_id)) for j in jobs])
        macro = P.publish(cand, dec, index_version=1, persist_ns=100, visible_ns=120,
                          env_fingerprint=D.ENV).to_dict()
        rd = E.RunDir(self.root / "t13").ensure()
        log, lib, fbs = E.EventLog(rd, "run-syn"), E.open_store(rd, "library"), \
            E.open_store(rd, "feedback")
        try:
            idx = E.EvidenceIndex(log, lib, seq_id="seq_00")
            idx.commit(seq_id="seq_00", task_id=None, evidence_id=macro["certificate_id"],
                       evidence_kind="macro", artifact_hash="a" * 64, evidence_label="sim_check",
                       commit_ns=100, subject_id=macro["macro_id"])
            idx.publish(seq_id="seq_00", added_ids=(macro["macro_id"],), visible_ns=120)
            s110, s120 = idx.snapshot(110), idx.snapshot(120)
            self.assertEqual((s110.index_version, s110.macro_ids), (0, ()))
            self.assertEqual(s120.macro_ids, (macro["macro_id"],))
            r = RT.make_router("A3", menu, D.config("0"), 11, binder=D.fake_binder)
            r.reset_sequence("seq_00")
            v = D.view(task_id="syn_ho_field", statement=D.FIELD_STATEMENT,
                       features=("has_iterate", "has_prod", "has_zmod"))
            c110 = D.ctx(v, now=110, lib=s110, macros=[macro])
            ch110 = r.choose(c110)
            self.assertNotIn(macro["macro_id"], ch110.menu)
            self.assertEqual(D.to_decision(ch110, c110, "A3", r.policy_version).library_version, 0)
            ch120 = r.choose(D.ctx(v, now=120, lib=s120, macros=[macro]))
            self.assertEqual(ch120.chosen, macro["macro_id"])
            led = E.FeedbackLedger(log, fbs)
            d0 = D.make_decision("syn_affine_01", "inv_intro", bucket="b:11000", arm="A3")
            witness = D.make_feedback([d0], reward=1, writeback=False, effective=100)
            led.record(witness)
            self.assertEqual(led.available("router:A3", 10 ** 9, seq_id="seq_00"), [])
            digest = r.state_digest()
            r.observe(witness, [d0], decision_ns=200)
            self.assertEqual(r.state_digest(), digest)
        finally:
            for o in (log, lib, fbs):
                o.close()

    def test_T14_index_delay(self):
        tasks = {"t1": {"graph": linear_graph([("a", 80 * MS)])},
                 "t2": {"graph": linear_graph([("a", 1 * MS)])}}
        arrivals = [("seq_00", "t1", 0, 100 * MS), ("seq_00", "t2", 105 * MS, 300 * MS)]
        scn = Scenario(tasks, [action("a", 0)], arrivals, mini_config())
        res = self.run_scn(scn, "A1")
        outs = {o.task_id: o for o in M.task_outcomes(res.run_dir, catalog=syn_catalog(tasks))}
        o = outs["t1"]
        self.assertEqual((o.outcome, o.y, o.c_ns), ("timely_checked", 1, 90 * MS))
        self.assertEqual(o.index_visible_ns, 110 * MS)
        self.assertEqual(o.costs["index_delay_ns"], 20 * MS)
        self.assertEqual(M.label_at(o, 100 * MS), "timely")
        rep = M.index_visibility([o])
        self.assertEqual((rep["total_delay_ns"], rep["timely_tasks_visible_after_deadline"]),
                         (20 * MS, 1))
        dec = [d for d in load_run(res.run_dir)["decisions"]
               if d["task_id"] == "t2" and d["attempt_id"]]
        self.assertEqual((dec[0]["decision_ns"], dec[0]["library_version"]), (105 * MS, 0))

    def test_T15_cold_path(self):
        costs = json.loads(CONFIG.read_text(encoding="utf-8"))["costs"]
        cc = CostConfig.from_config(dict(costs, macro_cold_ns=30 * MS, macro_hot_ns=0))
        step = T.ActionSpec(action_id="s", kind="close", slots=(), lean_template="s",
                            prior_rank={"*": 1}, est_cost_ns=1 * MS, est_cost_per_card2_ns=0,
                            forbidden=False, axioms=())
        cm = CostModel(cc, {"s": step})
        self.assertEqual(cm.estimate_dependency(1 * MS, cold_ns=30 * MS, hot_ns=0,
                                                dep_loaded=False), 31 * MS)
        self.assertEqual(cm.estimate_dependency(1 * MS, cold_ns=30 * MS, hot_ns=0,
                                                dep_loaded=True), 1 * MS)
        cache = ColdHotCache(PhysicalLayout.ON_DEMAND)
        self.assertEqual(cache.load("mac-x", cold_ns=30 * MS, hot_ns=0), (30 * MS, "cold"))
        self.assertEqual(cache.load("mac-x", cold_ns=30 * MS, hot_ns=0), (0, "hot"))
        tasks = {"t1": {"graph": linear_graph([("a", 10 * MS)])},
                 "t2": {"graph": linear_graph([("a", 10 * MS)])}}
        scn = Scenario(tasks, [action("a", 0)],
                       [("seq_00", "t1", 0, 100 * MS), ("seq_00", "t2", 200 * MS, 300 * MS)],
                       mini_config(costs={"env_cold_ns": 30 * MS}))
        rep = M.cold_hot_costs(self.run_scn(scn).run_dir)
        self.assertEqual((rep["totals"]["cold_loads"], rep["totals"]["cold_ns"]), (1, 30 * MS))
        self.assertEqual(rep["attempts_with_cold_path"], 1)
        self.assertEqual(rep["label"], "simulated")

    def test_T16_one_shot_extraction(self):
        macro = {"macro_id": "mac-syn", "visible_ns": 100, "certificate_id": "cert-adm",
                 "origin_trace_ids": ["cert-o1", "cert-o2"]}
        lib = [{"record_type": "macro", "key": "seq_00:macro:mac-syn", "seq_id": "seq_00",
                "record": macro}]
        origins = [{"certificate_id": cid, "seq_id": "seq_00", "task_id": tid,
                    "subject": "task_proof", "kernel_verdict": "accept", "used_macro_id": None}
                   for cid, tid in (("cert-o1", "syn_tr_a1"), ("cert-o2", "syn_tr_b1"))]
        cat = {"syn_tr_a1": {"split": "train", "source_group": "src_a"},
               "syn_tr_b1": {"split": "train", "source_group": "src_b"},
               "syn_tr_a2": {"split": "train", "source_group": "src_a"},
               "syn_diag_a": {"split": "diag_same_source", "source_group": "src_a"},
               "syn_ho_c": {"split": "heldout", "source_group": "src_c"}}

        def write(name, uses, decisions):
            rd = self.root / name
            rd.mkdir()
            certs = origins + [{"certificate_id": f"cert-{t}", "seq_id": "seq_00",
                                "task_id": t, "subject": "task_proof",
                                "kernel_verdict": "accept", "used_macro_id": "mac-syn"}
                               for t in uses]
            for fname, recs in (("library.jsonl", lib), ("decisions.jsonl", decisions),
                                ("certificates.jsonl", certs)):
                with open(rd / fname, "w", encoding="utf-8", newline="\n") as fh:
                    fh.writelines(S.canonical_json(r) + "\n" for r in recs)
            return rd

        def dec(i, task, used):
            return {"decision_id": f"dec-{i}", "seq_id": "seq_00", "task_id": task,
                    "decision_ns": 200 + i, "used_macro_id": used}
        # (1) published, never used: a one-off extraction
        rd = write("t16", [], [dec(1, "syn_t2", None)])
        self.assertEqual(M.cross_task_learning_flag(rd, catalog=cat), "not_reportable")
        st = M.macro_stats(rd, catalog=cat)
        self.assertEqual((st["published"], st["invocation_decisions"]), (1, 0))
        # (2) negative: only a diag variant and a same-source train task use it
        same = ["syn_diag_a", "syn_tr_a2"]
        rd2 = write("t16-same-source", same, [dec(i, t, "mac-syn") for i, t in enumerate(same)])
        st2 = M.macro_stats(rd2, catalog=cat)
        self.assertEqual(st2["accepted_invocations"], 2)
        self.assertEqual(st2["accepted_invocations_by_kind"]["same_source"], 2)
        self.assertEqual(st2["cross_task_learning"], "not_reportable")
        self.assertEqual(M.cross_task_learning_flag(rd2, catalog=cat), "not_reportable")
        # (3) control: a held-out task from a new source group makes it reportable
        rd3 = write("t16-heldout", same + ["syn_ho_c"],
                    [dec(i, t, "mac-syn") for i, t in enumerate(same + ["syn_ho_c"])])
        self.assertEqual(M.cross_task_learning_flag(rd3, catalog=cat), "reportable_simulated")
        # Real fixtures: the binder resolves no held-out invariant family, so no
        # held-out task can instantiate a macro. The A3 run's accepted uses are
        # same-source or in-split reuse only and the flag stays not_reportable;
        # control (3) above shows that a cross-task use would set it.
        st_real = M.macro_stats(real_run("A3").run_dir, catalog=catalog())
        self.assertGreater(st_real["accepted_invocations"], 0)
        self.assertEqual(st_real["accepted_invocations_by_kind"]["cross_task"], 0)
        self.assertEqual(st_real["cross_task_learning"], "not_reportable")
        self.assertEqual(M.cross_task_learning_flag(real_run("A3").run_dir), "not_reportable")

    def test_T17_fixed_policy_reproduces(self):
        def arm(name, wins):
            out = []
            for s in range(4):
                for g in range(4):
                    for k in range(3):
                        i = s * 100 + g * 10 + k
                        oc = "timely_checked" if (s + g + k) % 3 != 0 or wins(s, g, k) \
                            else "late_checked"
                        out.append(syn_outcome(name, i, oc, seq=f"seq_{s:02d}",
                                               src=f"src_{g}", fam=f"fam_{g}"))
            return out
        a0 = arm("A0", lambda s, g, k: False)
        a1 = arm("A1", lambda s, g, k: False)
        a2 = arm("A2", lambda s, g, k: False)            # identical outcomes to A1
        p10 = M.paired(a1, a0, split="heldout", n_boot=200, seed=37)
        p21 = M.paired(a2, a1, split="heldout", n_boot=200, seed=37)
        self.assertEqual((p21.gains, p21.losses), (0, 0))
        self.assertEqual(M.learner_gain_flag(p10, p21), "not_reported")
        summ = M.summary_from_outcomes({"A0": a0, "A1": a1, "A2": a2}, n_boot=200, seed=37)
        self.assertEqual(summ["flags"]["learner_gain"], "not_reported")
        better = arm("A2", lambda s, g, k: True)         # control: A2 wins every A1 failure
        p21b = M.paired(better, a1, split="heldout", n_boot=200, seed=37)
        self.assertEqual(M.learner_gain_flag(p10, p21b), "reportable_simulated")

    def test_T18_infeasible(self):
        g = T.GoalGraph({
            "task_id": "syn_t18", "start": "g0", "inapplicable_cost_ns": 1 * MS,
            "states": {"g0": {"kind": "open"}, "g1": {"kind": "open_step"},
                       "gc": {"kind": "closed"}},
            "edges": [
                {"from": "g0", "action_id": "a", "match": {}, "to": "g1", "cost_ns": 60 * MS},
                {"from": "g1", "action_id": "b", "match": {}, "to": "gc", "cost_ns": 50 * MS},
                {"from": "g0", "action_id": "trap", "match": {}, "to": "gc", "cost_ns": MS,
                 "checker_rejects": True}]})
        self.assertEqual(M.min_delivery_ns(g, verify_base_ns=10 * MS, verify_per_step_ns=0),
                         120 * MS)
        self.assertEqual(M.infeasible_tasks({"syn_t18": g}, deadline_ns=100 * MS,
                                            verify_base_ns=10 * MS, verify_per_step_ns=0),
                         ["syn_t18"])
        tasks = {"t_inf": {"graph": linear_graph([("a", 110 * MS)])},
                 "t_ok": {"graph": linear_graph([("a", 10 * MS)])}}
        scn = Scenario(tasks, [action("a", 0)],
                       [("seq_00", "t_inf", 0, 100 * MS), ("seq_00", "t_ok", 300 * MS, 400 * MS)],
                       mini_config())
        outs = M.task_outcomes(self.run_scn(scn).run_dir, catalog=syn_catalog(tasks))
        count, arrived, _rate = M.itt_rate(outs)
        self.assertEqual((count, arrived), (1, 2))        # the infeasible task stays counted
        params = set(inspect.signature(V.SimVerifier.__init__).parameters)
        self.assertEqual(params, {"self", "store", "access", "env_fingerprint", "menu",
                                  "verify_base_ns", "verify_per_step_ns"})
        flat = json.dumps(stage1_config()).lower()
        self.assertNotIn("relax", flat)
        from rsi import cli
        self.assertNotIn("relax", cli.build_parser().format_help().lower())


# ======================================================================== contract acceptance
class ContractAcceptance(unittest.TestCase):

    def test_AC1_fixed_seed_reproduction(self):
        """run_pair with fixed seeds and the fake clock: identical decision/event
        hashes (host metadata excluded) for A0-A3 and both seed sets."""
        for seed_set in ("fixed", "alt"):
            for arm in S.IMPLEMENTED_ARMS:
                a, b = real_run(arm, seed_set, 0), real_run(arm, seed_set, 1)
                self.assertNotEqual(a.run_dir, b.run_dir)
                self.assertEqual(R.pair_mismatches(a, b), [], (arm, seed_set))
                self.assertEqual(a.hashes["events"], b.hashes["events"])
                self.assertEqual(a.hashes["decisions"], b.hashes["decisions"])
                self.assertIsNone(R.first_difference(a.run_dir, b.run_dir))
        host0 = json.loads((real_run("A0").run_dir / "host.json").read_text(encoding="utf-8"))
        self.assertIn("real_elapsed_ns", host0)       # host facts live outside every hash

    def test_AC2_verifier_rejects(self):
        cfg = stage1_config()
        store = T.FixtureStore(FIX)
        env = env_of(cfg)
        sv = sim_verifier(store, env, cfg)
        trap = [S.Step(action_id="native_decide_close", binding={})]
        cases = {
            "wrong_goal": artifact(store, "tr_affine_01", env=env,
                                   fingerprint=store.task("tr_affine_02").theorem_fingerprint),
            "missing_proof": artifact(store, "tr_ring_01", [], env=env),
            "env_mismatch": artifact(store, "tr_affine_01", env=env_of(cfg, "0.1.0-alt")),
            "forbidden_axiom": artifact(store, "tr_frob_01", trap, env=env),
        }
        for want, art in cases.items():
            cert = sim_verify(sv, art)
            self.assertEqual((cert.kernel_verdict, cert.reason_code), ("reject", want))
            self.assertEqual((cert.evidence_label, cert.simulated), ("sim_check", True))
        lv = V.LeanVerifier(synthetic_toolchain(), LIMITS, store,
                            store.grant_hidden("lean_verifier"), tmp_root() / "verify")
        lenv = lv.env_fingerprint()
        spec = store.spec("tr_frob_01")
        self.assertEqual(lv.precheck(artifact(store, "tr_frob_01", env=lenv,
                                              fingerprint=store.task("tr_frob_02")
                                              .theorem_fingerprint), spec), "wrong_goal")
        self.assertEqual(lv.precheck(artifact(store, "tr_frob_01", [], env=lenv), spec),
                         "missing_proof")
        self.assertEqual(lv.precheck(artifact(store, "tr_frob_01", env=env), spec),
                         "env_mismatch")
        sorry = {"severity": "information",
                 "data": "'RsiLean.Check.rsi_check_target' depends on axioms: [sorryAx]"}
        _ok, axioms, _d = lv.parse_messages(lean_run_result([sorry]))
        self.assertIn("sorryAx", axioms)
        self.assertEqual(lv._judge(lean_run_result([sorry]))[:2], ("reject", "forbidden_axiom"))

    def test_AC3_duplicate_ack_replay(self):
        src = real_run("A2").run_dir
        run_dir = tmp_root() / "ac3" / src.name
        shutil.copytree(src, run_dir)

        def counts():
            ev = jl(run_dir / "events.jsonl")
            consumed = [e for e in ev if e["type"] == "feedback_consumed"]
            return (len(jl(run_dir / "feedback.jsonl")), len(consumed),
                    Counter(e["payload"]["consumer"] for e in consumed),
                    (run_dir / "feedback.jsonl").read_bytes(),
                    (run_dir / "events.jsonl").read_bytes())
        before = counts()
        self.assertGreater(before[1], 0)
        res = R.resume(run_dir, repo_root=REPO)
        self.assertEqual(counts(), before)
        self.assertEqual(res.hashes, real_run("A2").hashes)

    def test_AC4_heldout_isolation(self):
        cat = catalog()
        for arm in ("A2", "A3"):
            run_dir = real_run(arm).run_dir
            ev = jl(run_dir / "events.jsonl")
            consumed = [e for e in ev if e["type"] == "feedback_consumed"]
            self.assertTrue(consumed)
            self.assertEqual({cat[e["task_id"]]["split"] for e in consumed}, {"train"}, arm)
            rep = json.loads((run_dir / R.SIM_REPORT_FILE).read_text(encoding="utf-8"))
            for seq in rep["sequences"]:
                self.assertEqual(seq["boundary_state_digest"], seq["end_state_digest"], arm)
        run_dir = real_run("A3").run_dir
        certs = {(c["seq_id"], c["certificate_id"]): c for c in jl(run_dir / "certificates.jsonl")}
        lib = jl(run_dir / "library.jsonl")
        cands = [r for r in lib if r["record_type"] == "candidate"]
        self.assertTrue(cands)
        for r in cands:
            for tid in r["record"]["parent_trace_ids"]:
                c = certs[(r["seq_id"], tid)]
                self.assertEqual((c["subject"], c["kernel_verdict"]), ("task_proof", "accept"))
                self.assertEqual(cat[c["task_id"]]["split"], "train")
        gates = [e for e in jl(run_dir / "events.jsonl") if e["type"] == "validation_started"
                 and e["payload"]["subject"] == "macro_gate"]
        self.assertTrue(gates)
        self.assertTrue({cat[e["payload"]["gate_task_id"]]["split"] for e in gates}
                        <= {"train", "dev"})

    def test_AC5_macro_use_tied_to_evidence(self):
        run_dir = real_run("A3").run_dir
        cat = catalog()
        certs = {}
        for c in jl(run_dir / "certificates.jsonl"):
            certs.setdefault((c["seq_id"], c["certificate_id"]), c)
        macros = {(r["seq_id"], r["record"]["macro_id"]): r["record"]
                  for r in jl(run_dir / "library.jsonl") if r["record_type"] == "macro"}
        attempts = {a["attempt_id"]: a for a in jl(run_dir / "attempts.jsonl")}
        used = [d for d in jl(run_dir / "decisions.jsonl") if d["used_macro_id"]]
        self.assertTrue(used)
        accepted = 0
        for d in used:
            m = macros[(d["seq_id"], d["used_macro_id"])]
            self.assertLessEqual(m["visible_ns"], d["decision_ns"])
            self.assertEqual(d["macro_certificate_id"], m["certificate_id"])
            adm = certs[(d["seq_id"], m["certificate_id"])]
            self.assertEqual(adm["kernel_verdict"], "accept")
            self.assertLessEqual(adm["checked_ns"], d["decision_ns"])
            # the verifier's aggregate of its own accepted gate checks
            self.assertEqual((adm["subject"], adm["task_id"]), ("macro_gate", None))
            self.assertEqual(adm["diagnostic"]["kind"], "aggregate_of_gate_checks")
            gate_deps = [g for g in adm["dependency_ids"] if g not in m["origin_trace_ids"]]
            self.assertTrue(gate_deps)
            for g in gate_deps:
                gc = certs[(d["seq_id"], g)]
                self.assertEqual((gc["subject"], gc["kernel_verdict"], gc["evidence_label"]),
                                 ("macro_gate", "accept", adm["evidence_label"]))
                self.assertIn(cat[gc["task_id"]]["split"], ("train", "dev"))
            for o in m["origin_trace_ids"]:
                oc = certs[(d["seq_id"], o)]
                self.assertEqual(oc["kernel_verdict"], "accept")
                self.assertEqual(cat[oc["task_id"]]["split"], "train")
            att = attempts[d["attempt_id"]]
            if att["certificate_id"] is None:
                continue
            tc = certs[(d["seq_id"], att["certificate_id"])]
            self.assertEqual((tc["used_macro_id"], tc["macro_certificate_id"]),
                             (d["used_macro_id"], m["certificate_id"]))
            self.assertEqual(tuple(tc["origin_trace_ids"]), tuple(m["origin_trace_ids"]))
            self.assertIn(m["certificate_id"], tc["dependency_ids"])
            accepted += tc["kernel_verdict"] == "accept"
        self.assertGreater(accepted, 0)                    # positive control


# ======================================================================== real-run checks
class RealRunChecks(unittest.TestCase):
    """Real-fixture runs (simulated): answer reuse and outcome labels."""

    def test_train_answer_copied_onto_diag_variant_is_rejected(self):
        # Every accepted train artifact is copied onto every diag variant of its
        # variant group. A copy whose bindings are not all re-derived from the
        # diag task's own statement is a copied answer and is rejected. A copy
        # that is exactly the binder's derivation on the diag task (a generic
        # tactic such as decide with the target's own N) is not an answer, so
        # the answer-reuse rule must not fire on it.
        run_dir = real_run("A0").run_dir
        cat = catalog()
        cfg = stage1_config()
        store = T.FixtureStore(FIX)
        menu = store.actions()
        env = env_of(cfg)
        sv = sim_verifier(store, env, cfg)
        arts = {a["artifact_hash"]: a for a in jl(run_dir / "artifacts.jsonl")}
        checked = Counter()
        for seq in json.loads(CONFIG.read_text(encoding="utf-8"))["sequences"]["ids"]:
            # the answer-reuse map of this sequence, rebuilt from the run's records in
            # the order the simulator fills it (first accepted text wins)
            accepted, train_answers = {}, {}
            for c in jl(run_dir / "certificates.jsonl"):
                if c["seq_id"] != seq or c["subject"] != "task_proof" \
                        or c["kernel_verdict"] != "accept":
                    continue
                art = arts[c["artifact_hash"]]
                accepted.setdefault(S.sha256_text(art["tactic_text"]),
                                    (c["theorem_fingerprint"], c["certificate_id"]))
                if cat[c["task_id"]]["split"] == "train":
                    train_answers.setdefault(c["task_id"], art)
            for diag in sorted(t for t, r in cat.items() if r["split"] == "diag_same_source"):
                group = cat[diag]["same_source_of"]
                view = store.view_of(diag)
                for tid in sorted(t for t in train_answers if cat[t]["variant_group"] == group):
                    art = train_answers[tid]
                    copied = S.Artifact(task_id=diag,
                                        theorem_fingerprint=store.task(diag).theorem_fingerprint,
                                        env_fingerprint=env, steps=tuple(art["steps"]),
                                        tactic_text=art["tactic_text"], used_macro_id=None)
                    self.assertTrue(T.check_answer_reuse(copied, accepted), (seq, tid, diag))
                    cert = sv.verify(copied, task_id=diag, library=EMPTY, macros={}, seed=23,
                                     attempt_no=1, checked_ns=1_000, accepted=accepted)
                    derived = all(T.resolve_binding(menu.get(s["action_id"]), view) == s["binding"]
                                  for s in art["steps"])
                    if derived:
                        # the target's own derivation: only generic tactics get here
                        self.assertFalse(any(menu.get(s["action_id"]).template_slots()
                                             for s in art["steps"]), (seq, tid, diag))
                        self.assertNotEqual(cert.reason_code, "answer_reuse", (seq, tid, diag))
                        checked["target_derived"] += 1
                        continue
                    self.assertEqual(cert.kernel_verdict, "reject", (seq, tid, diag))
                    self.assertIn(cert.reason_code, ("answer_reuse", "inapplicable_step"))
                    checked["copied_answer"] += 1
        self.assertGreater(checked["copied_answer"], 0)
        self.assertGreater(checked["target_derived"], 0)

    def test_outcome_labels_follow_the_checker_verdict(self):
        seen = Counter()
        for arm in S.IMPLEMENTED_ARMS:
            for e in jl(real_run(arm).run_dir / "events.jsonl"):
                if e["type"] != "task_closed":
                    continue
                p = e["payload"]
                if p["outcome"] in ("timely_checked", "late_checked", "kernel_reject",
                                    "infra_error"):
                    self.assertEqual(p["evidence_label"], "sim_check", (arm, e["task_id"]))
                else:
                    self.assertIsNone(p["evidence_label"], (arm, e["task_id"]))
                seen[p["outcome"]] += 1
        self.assertGreater(seen["kernel_reject"] + seen["inapplicable"], 0)
        outs = M.task_outcomes(real_run("A2").run_dir, catalog=catalog())
        self.assertNotIn("sim_attempt", {o.evidence_label for o in outs})


# ======================================================================== contrast fixtures
CONTRAST_FILE = FIX / "expected" / "contrast_fixtures.json"
CONTROL_SPLITS = ("train", "dev")


def control_outcomes(run_dir, cat):
    """(seq_id, task_id) -> outcome label for train/dev tasks only. Every other
    task_closed event is skipped before its payload is read, so no held-out or
    diag outcome is computed."""
    out = {}
    for e in jl(run_dir / "events.jsonl"):
        if e["type"] != "task_closed" or cat.get(e["task_id"], {}).get("split") \
                not in CONTROL_SPLITS:
            continue
        key = (e["seq_id"], e["task_id"])
        assert key not in out, key
        out[key] = e["payload"]["outcome"]
    return out


def contrast_rows(by_arm, cat, seq_ids):
    """The selection rule of fixtures/expected/contrast_fixtures.json: positive
    for x - y if x is timely and y is not in >= 3 of the 4 sequences; negative
    if the two outcome labels agree in all 4; otherwise neither."""
    rows = []
    for x, y in M.CONTRASTS:
        ox, oy = by_arm[x], by_arm[y]
        for t in sorted({t for (_, t) in ox} | {t for (_, t) in oy}):
            a = [ox[(s, t)] for s in seq_ids]
            b = [oy[(s, t)] for s in seq_ids]
            pos = sum(1 for i, j in zip(a, b) if i == "timely_checked" and j != "timely_checked")
            agree = sum(1 for i, j in zip(a, b) if i == j)
            kind = "positive" if pos >= 3 else "negative" if agree == len(seq_ids) else "neither"
            rows.append({"contrast": f"{x}-{y}", "task_id": t, "split": cat[t]["split"],
                         "family_id": cat[t]["family_id"], "kind": kind,
                         "sequences_positive": pos, "sequences_agree": agree,
                         "outcomes": {x: a, y: b}})
    return rows


class ContrastFixtures(unittest.TestCase):
    """fixtures/expected/contrast_fixtures.json: pipeline controls (simulated),
    re-derived from fresh real-fixture runs of seed set fixed."""

    def setUp(self):
        self.data = json.loads(CONTRAST_FILE.read_text(encoding="utf-8"))

    def test_header_and_scope(self):
        d = self.data
        self.assertEqual((d["label"], d["kind"], d["seed_set"], d["repeat_index"]),
                         ("simulated", "pipeline_controls", "fixed", 0))
        self.assertEqual(d["splits_used"], list(CONTROL_SPLITS))
        self.assertEqual(d["fixtures_digest"], MF.fixtures_digest(FIX))
        man = json.loads((real_run("A0").run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(d["config_digest"], man["config_digest"])
        self.assertEqual(d["rule"]["sequences"], man["sequence_ids"])
        self.assertEqual(d["rule"]["contrasts"], [f"{x}-{y}" for x, y in M.CONTRASTS])
        declared = [s["setting"] for s in d["declared_settings"]]
        self.assertEqual(declared, [t["setting"] for t in d["trials"]])
        self.assertIn(d["setting_used"], declared)
        cat = catalog()
        for r in d["rows"]:
            self.assertIn(cat[r["task_id"]]["split"], CONTROL_SPLITS, r["task_id"])

    def test_rows_rederived_from_fresh_runs(self):
        cat = catalog()
        by_arm = {a: control_outcomes(real_run(a).run_dir, cat) for a in S.IMPLEMENTED_ARMS}
        rows = contrast_rows(by_arm, cat, self.data["rule"]["sequences"])
        self.assertEqual(rows, self.data["rows"])

    def test_directions_and_recorded_gap(self):
        d = self.data
        missing = []
        for x, y in M.CONTRASTS:
            c = f"{x}-{y}"
            mine = [r for r in d["rows"] if r["contrast"] == c]
            for r in mine:
                pairs = list(zip(r["outcomes"][x], r["outcomes"][y]))
                if r["kind"] == "positive":
                    self.assertGreaterEqual(sum(1 for a, b in pairs if a == "timely_checked"
                                                and b != "timely_checked"), 3, r)
                elif r["kind"] == "negative":
                    self.assertTrue(all(a == b for a, b in pairs), r)
            for kind in ("positive", "negative"):
                if not any(r["kind"] == kind for r in mine):
                    missing.append({"contrast": c, "missing": kind})
        self.assertEqual(d["gap"], missing)
        self.assertEqual(d["status"], "gap" if missing else "complete")
        used = next(t for t in d["trials"] if t["setting"] == d["setting_used"])
        self.assertEqual(used["every_row_ok"], not missing)
        if missing:      # no declared setting passed: the fixtures keep the baseline
            self.assertEqual(d["setting_used"], "S0")
            self.assertFalse(any(t["every_row_ok"] for t in d["trials"]))


class TightConfig(unittest.TestCase):
    """configs/stage1_tight.json: stage1.json with a short late grace and a cancel
    policy that fires after the grace horizon (so that both timed_out, at the
    horizon, and cancelled, for checks still pending, can occur)."""

    def test_differs_only_in_grace_and_cancel(self):
        base = json.loads(CONFIG.read_text(encoding="utf-8"))
        tight = json.loads((REPO / "configs" / "stage1_tight.json").read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in tight.items() if k != "budget"},
                         {k: v for k, v in base.items() if k != "budget"})
        changed = {k for k in base["budget"] if base["budget"][k] != tight["budget"].get(k)}
        self.assertEqual(changed, {"late_grace_ns", "cancel_after_ns"})
        self.assertEqual(set(tight["budget"]), set(base["budget"]))
        b = tight["budget"]
        self.assertLess(b["late_grace_ns"], base["budget"]["late_grace_ns"])
        # a cancel at or before the grace horizon would stop every running attempt first
        self.assertGreater(b["cancel_after_ns"], b["deadline_ns"] + b["late_grace_ns"])
        self.assertNotEqual(MF.config_digest(MF.load_config(REPO / "configs" /
                                                             "stage1_tight.json")),
                            MF.config_digest(stage1_config()))


# ======================================================================== summary
class SummaryAcceptance(unittest.TestCase):

    def test_summarize_real_runs(self):
        dirs = [real_run(a).run_dir for a in S.IMPLEMENTED_ARMS]
        out = tmp_root() / "summary"
        summ = M.summarize(dirs, out, repo_root=REPO)
        md = (out / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(md.split("\n")[0], S.SIMULATED_BANNER)
        self.assertEqual(M.lint_summary_text(md), [])
        raw = (out / "summary.json").read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf") or b"\r" in raw)
        data = json.loads(raw.decode("utf-8"), parse_float=lambda s: self.fail("float " + s))
        self.assertEqual((data["label"], data["evidence_family"]), ("simulated", "simulated"))
        self.assertEqual(data["not_claimed"][:4], list(M.DISALLOWED_CLAIMS))
        prim = [c for c in data["contrasts"] if c["primary"]]
        self.assertEqual(len(prim), 1)
        self.assertEqual((prim[0]["contrast"], prim[0]["split"]), ("A3-A2", "heldout"))
        self.assertEqual(prim[0]["n_pairs"], 24)       # 6 held-out tasks x 4 sequences
        # diag_same_source is never pooled: no contrast or interval on it or on
        # all arrivals; the pooled row is train + heldout.
        self.assertEqual({c["split"] for c in data["contrasts"]},
                         {"heldout", "train", "independent_arrivals"})
        self.assertEqual(sum(1 for c in data["contrasts"]
                             if c["split"] == "independent_arrivals"), 3)
        self.assertNotIn("all_arrivals", data["splits"])
        self.assertEqual(data["pooling"]["never_pooled"], ["diag_same_source"])
        for arm in S.IMPLEMENTED_ARMS:
            self.assertEqual(set(data["required_metrics"][arm]), set(S.REQUIRED_METRICS))
            arrived = data["required_metrics"][arm]["all_arrived"]["value"]
            self.assertEqual(arrived["all_arrivals"], 120)             # every arrival counted
            self.assertEqual((arrived["train"], arrived["heldout"], arrived["diag_same_source"]),
                             (44, 24, 52))
            self.assertEqual(arrived["independent_arrivals"], arrived["train"] + arrived["heldout"])
            self.assertEqual(arrived["all_arrivals"],
                             arrived["independent_arrivals"] + arrived["diag_same_source"])
            sp = data["splits"]
            self.assertEqual(sp["independent_arrivals"][arm]["all_arrived"],
                             arrived["independent_arrivals"])
            for k, n in sp["independent_arrivals"][arm]["counts"].items():
                self.assertEqual(n, sp["train"][arm]["counts"][k] + sp["heldout"][arm]["counts"][k])
            # late_checked is its own timeout-negatives column (train + heldout)
            tn = data["timeout_negatives"]["by_arm"][arm]
            self.assertEqual(tn["late_checked"],
                             sp["independent_arrivals"][arm]["counts"]["late_checked"])
            for k in M.TIMEOUT_KINDS:
                self.assertEqual(tn[k], sp["independent_arrivals"][arm]["counts"][k])
            self.assertIn(arm, data["cold_hot"])
        self.assertIn("deadline miss, checked late: Y_t = 0, correctness positive", md)
        self.assertIn("all independent arrivals (train + heldout", md)
        self.assertNotIn("never pooled with heldout", md)
        # diag and held-out tasks share the eval-phase queues: said once, in prose
        self.assertEqual(md.count(M.SHARED_QUEUE_NOTE), 1)
        self.assertNotIn(M.SHARED_QUEUE_NOTE, raw.decode("utf-8"))
        self.assertIn("learner_gain", data["flags"])
        # no held-out task can instantiate a macro on these fixtures (see T16)
        self.assertEqual(data["flags"]["cross_task_learning"], "not_reportable")
        # Paired gains/losses add up over families and over pairs.
        for c in data["contrasts"]:
            self.assertEqual(c["gains"] + c["losses"] + c["ties_success"] + c["ties_fail"],
                             c["n_pairs"])
            self.assertEqual(sum(f["gains"] for f in c["by_family"].values()), c["gains"])
        # Summaries of the two repeats agree on everything except run directory names.
        again = M.summarize([real_run(a, "fixed", 1).run_dir for a in S.IMPLEMENTED_ARMS],
                            tmp_root() / "summary-r1", repo_root=REPO)
        strip = lambda s: {k: v for k, v in s.items() if k != "runs"}
        self.assertEqual(json.loads(json.dumps(strip(again), default=str)),
                         json.loads(json.dumps(strip(summ), default=str)))
        self.assertEqual([r["hashes"] for r in again["runs"]], [r["hashes"] for r in summ["runs"]])

    def test_summarize_refuses_unpaired_or_duplicate_runs(self):
        with self.assertRaises(M.MetricsError):
            M.summarize([real_run("A0").run_dir, real_run("A0", "fixed", 1).run_dir],
                        tmp_root() / "dup", repo_root=REPO)
        with self.assertRaises(M.MetricsError):
            M.summarize([real_run("A0").run_dir, real_run("A1", "alt").run_dir],
                        tmp_root() / "unpaired", repo_root=REPO)

    def test_replay_invariants_on_real_runs(self):
        for arm in S.IMPLEMENTED_ARMS:
            rep = R.replay_log(real_run(arm).run_dir, repo_root=REPO)
            self.assertTrue(rep["ok"], (arm, rep["violations"][:3]))
            self.assertTrue(rep["hashes_match"])
            self.assertEqual(rep["arrivals"], 120)


class _ArrivalsWithoutDiag:
    """rsi.manifest with ``load_arrivals`` filtered: every diag_same_source
    arrival is removed in memory, so the arrival manifest on disk, and every
    digest of the run manifest, stay as committed."""

    def __init__(self, diag_ids):
        self._diag = frozenset(diag_ids)

    def __getattr__(self, name):
        return getattr(MF, name)

    def load_arrivals(self, path):
        return {seq: [a for a in arrivals if a.task_id not in self._diag]
                for seq, arrivals in MF.load_arrivals(path).items()}


class DiagRemovalCounterfactual(unittest.TestCase):
    """diag_same_source and held-out tasks share the eval-phase queues
    (metrics.SHARED_QUEUE_NOTE). Every arm is run again with every
    diag_same_source arrival removed from the frozen arrival manifest (in
    memory; nothing on disk changes), and its held-out outcomes are compared
    with those of the committed arrivals. With configs/stage1.json, with each
    seed set, exactly one held-out outcome changes: A0's ho_det_02 in seq_02
    (late_checked becomes timely_checked). With configs/stage1_tight.json and
    seed set fixed, the seed set of its documented runs, none changes.
    Simulated outcomes (fake clock, stage-1 checker)."""

    CHANGED = {"A0": {("seq_02", "ho_det_02"): ("late_checked", "timely_checked")}}

    def test_removing_diag_arrivals_changes_only_the_documented_outcome(self):
        cat = catalog()
        diag = sorted(t for t, row in cat.items() if row["split"] == "diag_same_source")
        self.assertEqual(len(diag), 13)
        base = R.SimDeps.default()
        without = R.SimDeps(manifest=_ArrivalsWithoutDiag(diag), events=base.events,
                            theorem=base.theorem, verifier=base.verifier, router=base.router,
                            proposer=base.proposer)
        tight = REPO / "configs" / "stage1_tight.json"

        def outcomes(run_dir):
            return {(o.seq_id, o.task_id, o.split): o.outcome
                    for o in M.task_outcomes(run_dir, catalog=cat)}

        for config, seed_sets, changed in ((CONFIG, ("fixed", "alt"), self.CHANGED),
                                           (tight, ("fixed",), {})):
            for seed_set in seed_sets:
                for arm in S.IMPLEMENTED_ARMS:
                    key = (config.name, seed_set, arm)
                    if config == CONFIG:
                        ref = real_run(arm, seed_set)
                    else:
                        ref = R.run_arm(config, arm, runs_root=tmp_root() / "cf-tight",
                                        repo_root=REPO, seed_set=seed_set)
                    run = R.run_arm(config, arm, runs_root=tmp_root() / "cf-without-diag",
                                    repo_root=REPO, seed_set=seed_set, deps=without)
                    with_diag, without_diag = outcomes(ref.run_dir), outcomes(run.run_dir)
                    splits = Counter(split for _seq, _tid, split in without_diag)
                    self.assertEqual(splits, Counter({"train": 44, "heldout": 24}), key)
                    self.assertEqual(Counter(split for _seq, _tid, split in with_diag),
                                     Counter({"train": 44, "heldout": 24,
                                              "diag_same_source": 52}), key)
                    diff = {(seq, tid): (with_diag[(seq, tid, split)],
                                         without_diag[(seq, tid, split)])
                            for seq, tid, split in with_diag
                            if split == "heldout"
                            and with_diag[(seq, tid, split)] != without_diag[(seq, tid, split)]}
                    self.assertEqual(diff, changed.get(arm, {}), key)


if __name__ == "__main__":
    unittest.main()
