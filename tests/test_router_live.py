"""The 0.2.0 live routers of rsi.router (stage fixed_library_online) and the
unchanged 0.1.0 classes."""

import hashlib
import json
import random
import unittest
from fractions import Fraction
from pathlib import Path

from rsi import router as R
from rsi.grammar import grammar_from_config, point_options
from rsi.schema import STOP_ACTION, Decision, Feedback
from rsi.theorem import FixtureStore

REPO = Path(__file__).resolve().parents[1]
CONFIG = json.loads((REPO / "configs" / "stage3.json").read_text(encoding="utf-8"))
MARKER = "# " + "-" * 64 + " stage fixed_library_online (0.2.0)"
# SHA-256 of rsi/router.py up to MARKER: the 0.1.0 classes as published.
STAGE1_ROUTER_SHA256 = "c0925a1bbe2f34c11ca21708d8af4363d351647aec62cff63f21d1658dc61059"
RING_W = ("induction_simp", "native_decide_close", "norm_num_close", "simp_close", "ring_close",
          "omega_close")


def decision(did, chosen, bucket, state="open", task="tr_ring_01", attempt="att-1"):
    return Decision(decision_id=did, run_id="run-1", seq_id="seq_00", task_id=task,
                    attempt_id=attempt, step_index=0, arm="A2", policy_version="x",
                    library_version=0, bucket=bucket, state_kind=state, menu=(chosen,),
                    excluded={}, probabilities={chosen: "1/1"}, chosen=chosen, binding={},
                    reason_code="exploit", used_macro_id=None, macro_certificate_id=None,
                    visible_evidence_ids=(), budget_remaining_ns=1, decision_ns=1, deadline_ns=1,
                    planning_ns=0)


def feedback(eid, dids, status, timely, effective_ns=10, writeback=True, task="tr_ring_01"):
    reward = R.judged_reward(status, timely)
    return Feedback(event_id=eid, run_id="run-1", seq_id="seq_00", task_id=task,
                    attempt_id="att-1", decision_ids=tuple(dids), evidence_id=None,
                    stage="validation", status=status, evidence_label="lean_session",
                    generated_ns=1, checked_ns=effective_ns, effective_ns=effective_ns,
                    service_ns=1, wait_ns=0, censor_cap_ns=0, timely=timely, reward=reward,
                    writeback=writeback)


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st = FixtureStore(REPO / "fixtures")
        cls.menu = cls.st.actions()
        cls.g = grammar_from_config(CONFIG["grammar"])

    def ctx(self, task="tr_ring_01", *, phase="train", state="open", options=None, excluded=None,
            w=RING_W, est=0, queue=0, remaining=10 ** 12, rows=(), decisions=(), blamed=None,
            now=100, step_index=0, attempt_no=0):
        view = self.st.view_of(task, phase=phase)
        opts = point_options(self.menu, self.g, view, state)[0] if options is None else options
        excluded = dict(excluded or {})
        opts = tuple(o for o in opts if o.action_id not in excluded)
        return R.LiveDecisionContext(
            run_id="run-1", seq_id="seq_00", view=view, attempt_id="att-1",
            attempt_no=attempt_no, step_index=step_index, state_kind=state, prefix=(), now_ns=now,
            deadline_ns=50, budget_remaining_ns=remaining, options=opts, engine_excluded=excluded,
            w_rank={a: i for i, a in enumerate(w)}, w_means={a: "-1/1" for a in w},
            estimates_ns={o.action_id: est for o in opts}, queue_wait_ns=queue,
            feedback=tuple(rows), feedback_decisions=tuple(decisions), blamed=dict(blamed or {}),
            phase=phase)

    def router(self, arm, **kw):
        r = R.make_live_router(arm, self.menu, CONFIG, 11, **kw)
        r.reset_sequence("seq_00")
        return r

    def bucket(self, task="tr_ring_01"):
        return R.bucket_key(self.st.view_of(task).features, CONFIG["routers"]["bucket_features"])

    def test_stage1_classes_unchanged(self):
        src = Path(R.__file__).read_text(encoding="utf-8")
        head = src[:src.index(MARKER)].rstrip("\n") + "\n"
        self.assertEqual(hashlib.sha256(head.encode("utf-8")).hexdigest(), STAGE1_ROUTER_SHA256)
        self.assertEqual(R.ROUTER_POLICY_VERSIONS, {"A0": "reset/0.1.0", "A1": "fixed-live/0.1.0",
                                                    "A2": "online-fixed-menu/0.1.0",
                                                    "A3": "grow-library/0.1.0"})
        for arm, cls in (("A0", R.ResetRouter), ("A1", R.FixedLiveRouter),
                         ("A2", R.OnlineFixedMenuRouter), ("A3", R.GrowLibraryRouter)):
            self.assertIs(type(R.make_router(arm, self.menu, {"routers": {}}, 1)), cls)

    def test_A0v2_takes_w_top_eligible(self):
        r = self.router("A0")
        c = r.choose(self.ctx())
        self.assertEqual((c.chosen, c.probability_strings(), c.reason_code),
                         ("induction_simp", {"induction_simp": "1/1"}, "w_order"))
        c2 = r.choose(self.ctx(excluded={"induction_simp": "tried_failed",
                                         "native_decide_close": "tried_failed"}))
        self.assertEqual(c2.chosen, "norm_num_close")
        self.assertEqual(c2.excluded["induction_simp"], "tried_failed")
        self.assertEqual(r.policy_version, "reset/0.2.0")

    def test_A0v2_ignores_history_budget_and_queue(self):
        b = self.bucket()
        rows = [feedback("fb-1", ["d-1"], "proved", True)]
        c = self.router("A0").choose(self.ctx(rows=rows, decisions=[decision("d-1", "ring_close", b)],
                                              est=10 ** 9, queue=10 ** 9, remaining=1))
        self.assertEqual((c.chosen, c.visible_evidence_ids), ("induction_simp", ()))
        self.assertNotIn("over_budget", c.excluded.values())
        self.assertFalse(self.router("A0").observe(rows[0], [], decision_ns=100,
                                                   blamed_decision_id=None))

    def test_A1v2_counts_only_timely_accepts(self):
        b = self.bucket()
        ds = [decision(f"d-{k}", "ring_close", b) for k in range(4)]
        rows = [feedback("fb-late", ["d-0"], "proved", False),
                feedback("fb-rej", ["d-1"], "kernel_reject", None),
                feedback("fb-cens", ["d-2"], "timed_out", None),
                feedback("fb-future", ["d-3"], "proved", True, effective_ns=101)]
        r = self.router("A1")
        c = r.choose(self.ctx(rows=rows, decisions=ds))
        self.assertEqual((c.chosen, c.reason_code), ("induction_simp", "w_order"))
        rows.append(feedback("fb-ok", ["d-3"], "proved", True, effective_ns=90))
        c2 = r.choose(self.ctx(rows=rows, decisions=ds))
        self.assertEqual((c2.chosen, c2.reason_code), ("ring_close", "history_successes"))
        self.assertEqual(c2.visible_evidence_ids, ("fb-ok",))
        late = self.router("A1", variant=R.CONTROL_VARIANTS["A1_late_success"][1])
        self.assertEqual(late.choose(self.ctx(rows=rows[:1], decisions=ds)).chosen, "ring_close")

    def test_A1v2_ties_by_w_rank_then_prior_then_id(self):
        b = self.bucket()
        ds = [decision("d-1", "ring_close", b), decision("d-2", "simp_close", b)]
        rows = [feedback("fb-1", ["d-1"], "proved", True), feedback("fb-2", ["d-2"], "proved", True)]
        r = self.router("A1")
        self.assertEqual(r.choose(self.ctx(rows=rows, decisions=ds)).chosen, "simp_close")
        self.assertEqual(r.choose(self.ctx(rows=rows, decisions=ds, w=())).chosen, "ring_close")
        self.assertEqual(r.choose(self.ctx(rows=rows, decisions=ds,
                                           w=("ring_close", "simp_close"))).chosen, "ring_close")

    def test_A1_A2_contexts_identical(self):
        b = self.bucket()
        ctx = self.ctx(rows=[feedback("fb-1", ["d-1"], "proved", True)],
                       decisions=[decision("d-1", "ring_close", b)], est=5, queue=5, remaining=9)
        self.assertFalse(any("arm" in f for f in R.LiveDecisionContext.__dataclass_fields__))
        c1 = self.router("A1").choose(ctx)
        c2 = self.router("A2").choose(ctx)
        self.assertEqual((c1.menu, c1.excluded), (c2.menu, c2.excluded))
        self.assertEqual(set(c1.excluded.values()), {"over_budget"})

    def test_judged_reward_table(self):
        jr = R.judged_reward
        self.assertEqual(jr("proved", True), 1)
        self.assertIsNone(jr("proved", False))
        self.assertEqual(jr("kernel_reject", None), 0)
        self.assertEqual(jr("kernel_reject", False), 0)
        for status in ("timed_out", "inapplicable", "cancelled", "infra_error", "pending",
                       "not_attempted"):
            self.assertIsNone(jr(status, None), status)
            self.assertIsNone(jr(status, True), status)
        self.assertEqual((jr("proved", False, 0), jr("proved", False, 1)), (0, 1))
        r = self.router("A2", variant=R.LiveVariant(late=0, name="late0"))
        self.assertEqual(r.reward_for("proved", False), 0)
        self.assertEqual(self.router("A2").reward_for("proved", False), None)

    def test_A2v2_credit_blamed_step_only(self):
        b = self.bucket("tr_affine_01")
        ds = [decision("d-1", "inv_intro", b, "open", "tr_affine_01"),
              decision("d-2", "inv_step", b, "open_inv", "tr_affine_01"),
              decision("d-3", "ring_close", b, "open_step", "tr_affine_01")]
        r = self.router("A2")
        ok = feedback("fb-1", ["d-1", "d-2", "d-3"], "proved", True, task="tr_affine_01")
        self.assertTrue(r.observe(ok, ds, decision_ns=100, blamed_decision_id=None))
        self.assertEqual([r.posterior(b, d.state_kind, d.chosen) for d in ds], [(2, 1)] * 3)
        rej = feedback("fb-2", ["d-1", "d-2", "d-3"], "kernel_reject", None, task="tr_affine_01")
        self.assertTrue(r.observe(rej, ds, decision_ns=100, blamed_decision_id="d-3"))
        self.assertEqual([r.posterior(b, d.state_kind, d.chosen) for d in ds],
                         [(2, 1), (2, 1), (2, 2)])
        self.assertFalse(r.observe(rej, ds, decision_ns=100, blamed_decision_id="d-3"))
        late = feedback("fb-3", ["d-1"], "proved", False, task="tr_affine_01")
        self.assertFalse(r.observe(late, ds[:1], decision_ns=100, blamed_decision_id=None))
        allr = self.router("A2", variant=R.LiveVariant(credit="all_decisions", name="all"))
        allr.observe(rej, ds, decision_ns=100, blamed_decision_id="d-3")
        self.assertEqual([allr.posterior(b, d.state_kind, d.chosen) for d in ds], [(1, 2)] * 3)
        none = self.router("A2")
        self.assertFalse(none.observe(rej, ds, decision_ns=100, blamed_decision_id=None))

    def test_A2v2_greedy_after_freeze(self):
        b = self.bucket()
        r = self.router("A2")
        r.observe(feedback("fb-1", ["d-1"], "proved", True), [decision("d-1", "ring_close", b)],
                  decision_ns=100, blamed_decision_id=None)
        c = r.choose(self.ctx(phase="eval"))
        self.assertTrue(r.frozen)
        self.assertEqual((c.chosen, c.probabilities["ring_close"], c.reason_code),
                         ("ring_close", Fraction(1), "exploit"))
        self.assertEqual(sum(c.probabilities.values()), 1)
        self.assertFalse(r.observe(feedback("fb-2", ["d-2"], "kernel_reject", None),
                                   [decision("d-2", "ring_close", b)], decision_ns=100,
                                   blamed_decision_id="d-2"))
        eps = self.router("A2", variant=R.LiveVariant(epsilon_eval="1/10", name="e"))
        self.assertEqual(eps.choose(self.ctx(phase="eval")).probabilities["ring_close"],
                         Fraction(1, 60))

    def test_A2v2_exact_probabilities_and_label_seeded_draw(self):
        r = self.router("A2")
        c = r.choose(self.ctx())
        self.assertEqual(sum(c.probabilities.values()), Fraction(1))
        self.assertTrue(all(isinstance(p, Fraction) for p in c.probabilities.values()))
        self.assertEqual(c.probabilities["induction_simp"], Fraction(9, 10) + Fraction(1, 60))
        for k in range(40):
            a = self.router("A2").choose(self.ctx(step_index=k, now=100))
            b = self.router("A2").choose(self.ctx(step_index=k, now=10 ** 9))
            self.assertEqual(a.chosen, b.chosen)
        draws = {self.router("A2").choose(self.ctx(step_index=k)).chosen for k in range(60)}
        self.assertGreater(len(draws), 1)

    def test_budget_filter_estimate_plus_queue_vs_grace_horizon(self):
        r = self.router("A1")
        c = r.choose(self.ctx(est=6, queue=4, remaining=10))
        self.assertNotIn("over_budget", c.excluded.values())
        c2 = r.choose(self.ctx(est=6, queue=5, remaining=10))
        self.assertEqual((c2.chosen, c2.reason_code), (STOP_ACTION, "safe_fallback_stop"))
        c3 = r.choose(self.ctx(options=()))
        self.assertEqual(c3.reason_code, "no_eligible")
        a0 = self.router("A0").choose(self.ctx(est=6, queue=5, remaining=10))
        self.assertNotEqual(a0.chosen, STOP_ACTION)

    def test_variants_construct_and_are_named(self):
        variants = R.a2_variants()
        self.assertEqual(len(variants), 12)
        self.assertEqual(len({v.name for v in variants}), 12)
        self.assertEqual([v.name for v in variants].count("declared"), 1)
        stage1 = [v for v in variants if (v.late, v.credit, v.epsilon_eval)
                  == (0, "all_decisions", "1/10")]
        self.assertEqual(len(stage1), 1)
        for v in variants:
            self.assertEqual(self.router("A2", variant=v).variant, v)
        static = {"open": RING_W}
        for name, (arm, v) in R.CONTROL_VARIANTS.items():
            kw = {"static_order": static} if v.order == "static" else {}
            self.assertEqual(self.router(arm, variant=v, **kw).variant.name, name)
        with self.assertRaises(ValueError):
            self.router("A0", variant=R.LiveVariant(order="static", name="s"))
        prior = self.router("A0", variant=R.CONTROL_VARIANTS["A0_prior"][1]).choose(self.ctx())
        self.assertEqual((prior.chosen, prior.reason_code), ("ring_close", "prior_order"))

    def test_fixed_history_r3_reproduces_A2_greedy(self):
        rng = random.Random(20261204)
        feats = CONFIG["routers"]["bucket_features"]
        for trial in range(60):
            task = rng.choice(["tr_ring_01", "tr_affine_01", "tr_frob_01"])
            b = self.bucket(task)
            opts = point_options(self.menu, self.g, self.st.view_of(task), "open")[0]
            ids = [o.action_id for o in opts]
            r = self.router("A2")
            rows, ds, blamed = [], [], {}
            for k in range(rng.randrange(0, 9)):
                did = f"d-{trial}-{k}"
                ds.append(decision(did, rng.choice(ids), b, "open", task))
                status, timely = rng.choice([("proved", True), ("proved", False),
                                             ("kernel_reject", None), ("timed_out", None)])
                fb = feedback(f"fb-{trial}-{k}", [did], status, timely, effective_ns=10 + k,
                              task=task)
                blame = did if status == "kernel_reject" and rng.random() < 0.8 else None
                blamed[fb.event_id] = blame
                rows.append(fb)
                r.observe(fb, [ds[-1]], decision_ns=100, blamed_decision_id=blame)
            w = tuple(rng.sample(ids, len(ids)))
            ctx = self.ctx(task, rows=rows, decisions=ds, blamed=blamed, w=w)
            greedy = r.distribution(ctx, list(ctx.options))[0].action_id
            self.assertEqual(R.fixed_history_choice("r3_r2_w_ties", ctx, feats, self.menu),
                             greedy, trial)
            for rule in R.FIXED_HISTORY_RULES:
                self.assertIn(R.fixed_history_choice(rule, ctx, feats, self.menu), ids)

    def test_A3_A4_not_implemented_in_live_factory(self):
        for arm in ("A3", "A4", "B0", "B1", "M0", "M1"):
            with self.assertRaises(NotImplementedError):
                R.make_live_router(arm, self.menu, CONFIG, 11)
        with self.assertRaises(ValueError):
            R.make_live_router("A9", self.menu, CONFIG, 11)
        self.assertEqual({a: type(self.router(a)).__name__ for a in ("A0", "A1", "A2")},
                         {"A0": "ResetRouterV2", "A1": "FixedLiveRouterV2",
                          "A2": "OnlineFixedMenuRouterV2"})


if __name__ == "__main__":
    unittest.main()
