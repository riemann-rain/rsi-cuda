"""Unit tests for rsi.router (arms A0-A3 and the A4 extension point).

Covers exact probabilities, tie-breaks, exclusions, the safe fallback, seeded
per-decision randomness, the A1 history rule, A2 updates (credit only for
applied steps) and the frozen eval phase, A3 macro admission into the menu,
and four diagnostic cases: marginal
greedy failing on a two-step combination, an off-policy estimate refused for
lack of support, a fixed rule reading the same history reproducing the
self-updating arm, and agreement of the private seed/bucket helpers with the
shared modules. Every task, trace and outcome here is synthetic."""

import unittest
from fractions import Fraction

from rsi import proposer as P
from rsi import router as R
from rsi.schema import STOP_ACTION, SchemaError, Step, VisibilityViolation, stable_id
from tests.d_fakes import (
    BUCKET_FEATURES, ENV, FIELD_STATEMENT, INV_STATEMENT, PILES_STATEMENT, FakeCost, FakeMenu,
    config, ctx, fake_binder, gate_cert, make_decision, make_feedback, snapshot, spec,
    steps_for, to_decision, view,
)

MENU = FakeMenu()
INV_FEATS = ("has_iterate", "has_mod")
FIELD_FEATS = ("has_iterate", "has_prod", "has_zmod")


def mk(arm, epsilon="1/10", seed=11, menu=MENU):
    r = R.make_router(arm, menu, config(epsilon), seed, binder=fake_binder)
    r.reset_sequence("seq_00")
    return r


def bucket(feats):
    return R.bucket_key(feats, BUCKET_FEATURES)


class Factory(unittest.TestCase):
    def test_arms_and_versions(self):
        for arm in ("A0", "A1", "A2", "A3"):
            r = mk(arm)
            self.assertEqual(r.arm, arm)
            self.assertEqual(r.policy_version, R.ROUTER_POLICY_VERSIONS[arm])
        self.assertIsInstance(mk("A3"), R.OnlineFixedMenuRouter)

    def test_reserved_arms_raise(self):
        for arm in ("A4", "B0", "B1", "M0", "M1"):
            with self.assertRaises(NotImplementedError):
                R.make_router(arm, MENU, config(), 1, binder=fake_binder)
        with self.assertRaises(NotImplementedError):
            R.MaskedMacroRouter(MENU, config(), 1)
        with self.assertRaises(ValueError):
            R.make_router("A9", MENU, config(), 1)

    def test_online_eval_feedback_is_a_later_layer(self):
        cfg = config()
        cfg["routers"]["A2"]["eval_feedback"] = "online"
        with self.assertRaises(NotImplementedError):
            R.make_router("A2", MENU, cfg, 1, binder=fake_binder)


class EligibleMenu(unittest.TestCase):
    def test_exclusions_and_prior_order(self):
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        c = ctx(v, tried=[("open", "ring_close")], cost=FakeCost(MENU), budget=7_000_000)
        menu, excl = mk("A1").eligible(c)
        self.assertEqual(excl["decide_close"], "unresolvable")
        self.assertEqual(excl["frob_close"], "unresolvable")
        self.assertEqual(excl["ring_close"], "tried_failed")
        self.assertEqual(excl["inv_intro"], "over_budget")
        self.assertEqual(menu, ("norm_num_close", "native_decide_close", "inv_conclude"))
        # A0 ignores the live budget; the forbidden trap stays eligible for all arms
        menu0, excl0 = mk("A0").eligible(c)
        self.assertNotIn("over_budget", excl0.values())
        self.assertEqual(menu0[0], "norm_num_close")
        self.assertIn("native_decide_close", menu0)

    def test_stop_reasons(self):
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        all_ids = MENU.ids("open")
        c = ctx(v, tried=[("open", a) for a in all_ids])
        for arm in ("A0", "A1", "A2", "A3"):
            ch = mk(arm).choose(c)
            self.assertEqual((ch.chosen, ch.reason_code), (STOP_ACTION, "no_eligible"))
            to_decision(ch, c, arm, "p")
        tight = ctx(v, cost=FakeCost(MENU), budget=1)
        for arm in ("A1", "A2", "A3"):
            ch = mk(arm).choose(tight)
            self.assertEqual((ch.chosen, ch.reason_code), (STOP_ACTION, "safe_fallback_stop"))
            self.assertEqual(ch.probabilities, {STOP_ACTION: Fraction(1)})
            self.assertEqual(ch.steps, ())
        self.assertNotEqual(mk("A0").choose(tight).chosen, STOP_ACTION)

    def test_decide_cost_depends_on_card(self):
        small = view(statement="N=4", features=("has_zmod",))
        big = view(statement="N=13", features=("has_zmod",))
        cost = FakeCost(MENU)
        self.assertNotIn("decide_close", mk("A1").eligible(ctx(small, cost=cost,
                                                               budget=80_000_000))[1])
        self.assertEqual(mk("A1").eligible(ctx(big, cost=cost, budget=80_000_000))[1]
                         .get("decide_close"), "over_budget")


class A0A1(unittest.TestCase):
    def test_a0_prior_order_probability_one(self):
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        c = ctx(v)
        ch = mk("A0").choose(c)
        self.assertEqual(ch.chosen, "ring_close")
        self.assertEqual(ch.probabilities, {"ring_close": Fraction(1)})
        self.assertEqual(ch.reason_code, "prior_order")
        self.assertEqual(ch.visible_evidence_ids, ())
        self.assertEqual(ch.planning_ns, 0)
        to_decision(ch, c, "A0", "reset/0.1.0")

    def test_a1_counts_only_visible_verified_timely_successes(self):
        b = bucket(INV_FEATS)
        ok = [make_decision(f"syn_tr_{i}", "inv_intro", bucket=b) for i in range(2)]
        fail = [make_decision(f"syn_fx_{i}", "simp_x", bucket=b) for i in range(3)]
        hist = [make_feedback([d], reward=1, effective=100) for d in ok]
        hist += [make_feedback([d], reward=0, effective=100) for d in fail]
        future = make_decision("syn_future", "omega_x", bucket=b)
        hist.append(make_feedback([future], reward=1, effective=10_000))
        witness = make_decision("syn_wit", "norm_num_close", bucket=b)
        hist.append(make_feedback([witness], reward=1, effective=100, writeback=False))
        late = make_decision("syn_late", "ring_close", bucket=b)
        hist.append(make_feedback([late], reward=0, status="proved", timely=False, effective=100))
        decs = ok + fail + [future, witness, late]
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        c = ctx(v, now=1_000, history=hist + hist[:1], history_decisions=decs)
        r = mk("A1")
        scores, read = r.scores(c)
        self.assertEqual(scores, {"inv_intro": 2})
        self.assertEqual(sorted(read), sorted(f.event_id for f in hist[:2]))
        ch = r.choose(c)
        self.assertEqual((ch.chosen, ch.reason_code), ("inv_intro", "history_successes"))
        self.assertEqual(set(ch.visible_evidence_ids), set(read))
        # another bucket or state kind: the rule falls back to prior order
        other = ctx(view(statement=FIELD_STATEMENT, features=FIELD_FEATS), now=1_000,
                    history=hist, history_decisions=decs)
        self.assertEqual(r.choose(other).reason_code, "prior_order")
        digest = r.state_digest()
        self.assertFalse(r.observe(hist[0], ok[:1], decision_ns=1_000))
        self.assertEqual(r.state_digest(), digest)

    def test_a1_tie_break_prior_then_id(self):
        b = bucket(INV_FEATS)
        d1 = make_decision("syn_1", "norm_num_close", bucket=b)
        d2 = make_decision("syn_2", "ring_close", bucket=b)
        hist = [make_feedback([d1], reward=1), make_feedback([d2], reward=1)]
        c = ctx(view(statement=INV_STATEMENT, features=INV_FEATS), now=5_000, history=hist,
                history_decisions=[d1, d2])
        self.assertEqual(mk("A1").choose(c).chosen, "ring_close")


class A2(unittest.TestCase):
    def test_exact_probabilities_and_logging(self):
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        c = ctx(v, cost=FakeCost(MENU))
        r = mk("A2")
        ch = r.choose(c)
        n = len(ch.menu)
        self.assertEqual(sum(ch.probabilities.values()), 1)
        self.assertEqual(set(ch.probabilities), set(ch.menu))
        self.assertEqual(ch.probabilities["ring_close"], Fraction(9, 10) + Fraction(1, 10 * n))
        for a in ch.menu[1:]:
            self.assertEqual(ch.probabilities[a], Fraction(1, 10 * n))
        self.assertEqual(ch.planning_ns, 300_000)
        d = to_decision(ch, c, "A2", r.policy_version)
        self.assertEqual(d.excluded, ch.excluded)
        self.assertTrue(all("/" in p for p in d.probabilities.values()))

    def test_randomness_is_per_decision(self):
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        r1, r2 = mk("A2", epsilon="1"), mk("A2", epsilon="1")
        seq = [ctx(v, attempt_no=a, step=s) for a in range(1, 6) for s in range(3)]
        first = [r1.choose(c).chosen for c in seq]
        for c in reversed(seq):                # different draw history, same answers
            r2.choose(c)
        self.assertEqual([r2.choose(c).chosen for c in seq], first)
        self.assertGreater(len(set(first)), 1)
        other_seed = R.make_router("A2", MENU, config("1"), 12, binder=fake_binder)
        other_seed.reset_sequence("seq_00")
        self.assertNotEqual([other_seed.choose(c).chosen for c in seq], first)

    def test_sample_exact_covers_distribution(self):
        import random
        probs = {"a": Fraction(1, 3), "b": Fraction(1, 6), "c": Fraction(1, 2)}
        counts = {"a": 0, "b": 0, "c": 0}
        for i in range(600):
            counts[R.sample_exact(["a", "b", "c"], probs, random.Random(i))] += 1
        self.assertTrue(all(v > 0 for v in counts.values()))
        with self.assertRaises(SchemaError):
            R.sample_exact(["a"], {"a": Fraction(1, 2)}, random.Random(0))

    def test_updates_censoring_dedup_and_visibility(self):
        b = bucket(INV_FEATS)
        r = mk("A2", epsilon="0")
        d_pos = [make_decision("syn_t", "inv_intro", bucket=b, step=0),
                 make_decision("syn_t", "inv_step", bucket=b, state="open_inv", step=1)]
        fb = make_feedback(d_pos, reward=1, effective=50)
        self.assertTrue(r.observe(fb, d_pos, decision_ns=60))
        self.assertFalse(r.observe(fb, d_pos, decision_ns=70))          # exactly once
        opt = R._Option("inv_intro", (), 0)
        self.assertEqual(r.posterior(b, "open", opt), (2, 1))
        self.assertEqual(r.posterior(b, "open_inv", R._Option("inv_step", (), 0)), (2, 1))
        d_neg = [make_decision("syn_u", "inv_intro", bucket=b)]
        self.assertTrue(r.observe(make_feedback(d_neg, reward=0), d_neg, decision_ns=5_000))
        self.assertEqual(r.posterior(b, "open", opt), (2, 2))
        digest = r.state_digest()
        d_cen = [make_decision("syn_v", "inv_intro", bucket=b)]
        self.assertFalse(r.observe(make_feedback(d_cen, reward=None), d_cen, decision_ns=5_000))
        self.assertFalse(r.observe(make_feedback(d_cen, reward=1, writeback=False, tag="w"),
                                   d_cen, decision_ns=5_000))
        self.assertEqual(r.state_digest(), digest)
        d_early = [make_decision("syn_w", "inv_intro", bucket=b)]
        with self.assertRaises(VisibilityViolation):
            r.observe(make_feedback(d_early, reward=1, effective=900), d_early, decision_ns=899)
        with self.assertRaises(ValueError):
            r.observe(make_feedback(d_early, reward=1, effective=1, tag="x"), d_neg,
                      decision_ns=10)

    def test_credit_only_applied_steps(self):
        b = bucket(INV_FEATS)
        r = mk("A2", epsilon="0")
        fail = make_decision("syn_c", "ring_close", bucket=b, step=0)        # tried, not applied
        ok = [make_decision("syn_c", "inv_intro", bucket=b, step=1),
              make_decision("syn_c", "inv_step", bucket=b, state="open_inv", step=2)]
        fb = make_feedback([fail] + ok, reward=1, effective=50)
        self.assertTrue(r.observe(fb, [fail] + ok, decision_ns=60,
                                  applied_decision_ids=[d.decision_id for d in ok]))
        self.assertEqual(r.posterior(b, "open", R._Option("ring_close", (), 0)), (1, 2))
        self.assertEqual(r.posterior(b, "open", R._Option("inv_intro", (), 0)), (2, 1))
        self.assertEqual(r.posterior(b, "open_inv", R._Option("inv_step", (), 0)), (2, 1))
        # the exploit choice follows the credited step, not the failed closer
        ch = r.choose(ctx(view(statement=INV_STATEMENT, features=INV_FEATS), now=1_000))
        self.assertEqual((ch.chosen, ch.reason_code), ("inv_intro", "exploit"))
        # a rejected attempt: every decision counts as a failure, applied or not
        rej = [make_decision("syn_r", "inv_intro", bucket=b)]
        r.observe(make_feedback(rej, reward=0), rej, decision_ns=5_000,
                  applied_decision_ids=[rej[0].decision_id])
        self.assertEqual(r.posterior(b, "open", R._Option("inv_intro", (), 0)), (2, 2))
        # applied ids must be named by the feedback
        other = [make_decision("syn_o", "inv_intro", bucket=b)]
        with self.assertRaises(ValueError):
            r.observe(make_feedback(other, reward=1), other, decision_ns=5_000,
                      applied_decision_ids=[fail.decision_id])

    def test_macro_decision_credited_only_when_applied(self):
        r = mk("A3", epsilon="0")
        mid = "mac-syn"
        macro = {"macro_id": mid, "certificate_id": "cert-syn",
                 "gate_summary": {"train_pass": 2, "dev_pass": 1}}
        d = [make_decision("syn_m", mid, bucket="b:11000", used_macro_id=mid,
                           macro_certificate_id="cert-syn"),
             make_decision("syn_m", "ring_close", bucket="b:11000", step=1)]
        r.observe(make_feedback(d, reward=1), d, decision_ns=10_000,
                  applied_decision_ids=[d[1].decision_id])
        opt = R._Option(mid, (), 0, macro)
        self.assertEqual(r.posterior("b:00000", "open", opt), (4, 2))   # failed macro: beta + 1
        self.assertEqual(r.posterior("b:11000", "open", R._Option("ring_close", (), 0)),
                         (2, 1))

    def test_learned_choice_and_reset(self):
        b = bucket(INV_FEATS)
        r = mk("A2", epsilon="0")
        for i in range(3):
            d = [make_decision(f"syn_{i}", "inv_intro", bucket=b)]
            r.observe(make_feedback(d, reward=1), d, decision_ns=10_000)
        c = ctx(view(statement=INV_STATEMENT, features=INV_FEATS), now=10_000)
        ch = r.choose(c)
        self.assertEqual((ch.chosen, ch.reason_code), ("inv_intro", "exploit"))
        self.assertTrue(ch.visible_evidence_ids)
        r.reset_sequence("seq_01")
        self.assertEqual(r.choose(ctx(c.view, seq="seq_01", now=10_000)).chosen, "ring_close")
        with self.assertRaises(ValueError):
            r.choose(c)                                   # context of another sequence

    def test_eval_phase_freezes_state(self):
        b = bucket(INV_FEATS)
        for arm in ("A2", "A3"):
            r = mk(arm)
            d = [make_decision("syn_tr", "inv_intro", bucket=b)]
            r.observe(make_feedback(d, reward=1), d, decision_ns=10_000)
            boundary = r.state_digest()
            ev = view(task_id="syn_ho", statement=FIELD_STATEMENT, features=FIELD_FEATS,
                      phase="eval")
            r.choose(ctx(ev, now=20_000))
            self.assertTrue(r.frozen)
            d2 = [make_decision("syn_tr2", "inv_intro", bucket=b)]
            self.assertFalse(r.observe(make_feedback(d2, reward=1), d2, decision_ns=30_000))
            self.assertEqual(r.state_digest(), boundary)


class A3(unittest.TestCase):
    def setUp(self):
        trs = []
        for tid, st, src, feats in (("syn_affine_01", INV_STATEMENT, "src_a", INV_FEATS),
                                    ("syn_piles_01", PILES_STATEMENT, "src_b",
                                     ("has_iterate", "has_int", "has_prod"))):
            trs.append(P.Trace(stable_id("cert", tid), tid, "train", src,
                               steps_for(st, ("inv_intro", "inv_step", "inv_conclude"), MENU),
                               feats, view(task_id=tid, statement=st, features=feats), 0))
        pr = P.MacroProposer(MENU, config(), ENV, binder=fake_binder)
        self.cand = pr.propose(trs, now_ns=0)[0]
        jobs = [P.GateJob(self.cand.candidate_id, "syn_affine_01", "train", (), "src_a"),
                P.GateJob(self.cand.candidate_id, "syn_piles_01", "train", (), "src_b"),
                P.GateJob(self.cand.candidate_id, "syn_walk_01", "dev", (), None)]
        dec = P.MacroGate(config()).decide(self.cand, [(j, gate_cert(j.task_id)) for j in jobs])
        self.macro = P.publish(self.cand, dec, index_version=1, persist_ns=100, visible_ns=120,
                               env_fingerprint=ENV).to_dict()
        self.lib = snapshot(1, (self.macro["macro_id"],), 120)
        self.field = view(task_id="syn_ho_field", statement=FIELD_STATEMENT, features=FIELD_FEATS,
                          phase="train")

    def test_macro_enters_menu_only_when_visible(self):
        r = mk("A3", epsilon="0")
        before = ctx(self.field, now=110, lib=snapshot(0), macros=[self.macro])
        ch = r.choose(before)
        self.assertNotIn(self.macro["macro_id"], ch.menu)
        self.assertEqual(ch.excluded[self.macro["macro_id"]], "macro_not_usable")
        self.assertNotIn(self.macro["macro_id"], ch.visible_evidence_ids)
        self.assertEqual(ch.planning_ns, 300_000)
        after = ctx(self.field, now=120, lib=self.lib, macros=[self.macro])
        ch2 = r.choose(after)
        self.assertEqual(ch2.chosen, self.macro["macro_id"])
        self.assertEqual(ch2.reason_code, "macro_exploit")
        self.assertEqual(ch2.used_macro_id, self.macro["macro_id"])
        self.assertEqual(ch2.macro_certificate_id, self.macro["certificate_id"])
        self.assertEqual([s.action_id for s in ch2.steps],
                         ["inv_intro", "inv_step", "inv_conclude"])
        self.assertTrue(all(s.macro_id == self.macro["macro_id"] for s in ch2.steps))
        self.assertIn(self.macro["certificate_id"], ch2.visible_evidence_ids)
        self.assertEqual(ch2.planning_ns, 300_000 + 200_000)
        self.assertEqual(ch2.menu[0], self.macro["macro_id"])
        d = to_decision(ch2, after, "A3", r.policy_version)
        self.assertEqual(d.binding["x"], "(x, y)")

    def test_macro_prior_from_gate_counts(self):
        r = mk("A3")
        opt = R._Option(self.macro["macro_id"], (), 0, self.macro)
        self.assertEqual(r.posterior("b:any", "open", opt), (1 + 2 + 1, 1))
        self.assertEqual(r.posterior("b:other", "open_inv", opt), (4, 1))

    def test_precondition_and_state_and_budget_filters(self):
        r = mk("A3", epsilon="0")
        cube = view(task_id="syn_cube", statement="N=9", features=("has_zmod",))
        ch = r.choose(ctx(cube, now=200, lib=self.lib, macros=[self.macro]))
        self.assertEqual(ch.excluded[self.macro["macro_id"]], "precondition_failed")
        mid = r.choose(ctx(self.field, state="open_inv", now=200, lib=self.lib,
                           macros=[self.macro]))
        self.assertEqual(mid.excluded[self.macro["macro_id"]], "macro_not_usable")
        cost = FakeCost(MENU, cold_ns=30_000_000, hot_ns=0)
        local = 8_000_000 + 8_000_000 + 6_000_000
        cold = ctx(self.field, now=200, lib=self.lib, macros=[self.macro], cost=cost,
                   budget=local + 1_000_000)
        self.assertEqual(r.choose(cold).excluded[self.macro["macro_id"]], "over_budget")
        hot = ctx(self.field, now=200, lib=self.lib, macros=[self.macro], cost=cost,
                  budget=local + 1_000_000, loaded=[self.macro["macro_id"]])
        self.assertEqual(r.choose(hot).chosen, self.macro["macro_id"])

    def test_macro_feedback_updates_shared_posterior(self):
        r = mk("A3", epsilon="0")
        mid = self.macro["macro_id"]
        d = [make_decision("syn_tr", mid, bucket="b:11000", used_macro_id=mid,
                           macro_certificate_id=self.macro["certificate_id"])]
        r.observe(make_feedback(d, reward=0), d, decision_ns=10_000)
        opt = R._Option(mid, (), 0, self.macro)
        self.assertEqual(r.posterior("b:00000", "open", opt), (4, 2))


class SeededHelpersAgree(unittest.TestCase):
    def test_derive_seed_matches_manifest(self):
        from rsi import manifest
        self.assertEqual(R.derive_seed(11, "seq_00", "t", 1, 0),
                         manifest.derive_seed(11, "seq_00", "t", 1, 0))

    def test_bucket_key_matches_theorem(self):
        from rsi import theorem
        self.assertEqual(R.bucket_key(INV_FEATS, BUCKET_FEATURES),
                         theorem.bucket_key(INV_FEATS, BUCKET_FEATURES))
        self.assertEqual(R.bucket_key(INV_FEATS, BUCKET_FEATURES), "b:11000")


# ---------------------------------------------------------------- diagnostic cases
T06_SEED = 6
T06_ACTIONS = (spec("syn_c", ranks={"open": 1, "open_step": 3}),
               spec("syn_a", kind="intro", slots=("q",), ranks={"open": 2, "open_step": 2}),
               spec("syn_b", kind="conclude", slots=("x",), ranks={"open": 3, "open_step": 1}))
T06_MENU = FakeMenu(T06_ACTIONS)


def t06_step(state, step, task_id, attempt_no, step_no):
    """Synthetic two-step graph: a opens 'mid', b closes only from 'mid', c closes
    from the start only when derive_seed(seed, task, attempt, step) % 10 == 0."""
    if state == "open" and step.action_id == "syn_a":
        return "mid"
    if state == "mid" and step.action_id == "syn_b":
        return "closed"
    if state == "open" and step.action_id == "syn_c":
        if R.derive_seed(T06_SEED, task_id, attempt_no, step_no) % 10 == 0:
            return "closed"
    return state


def t06_run(steps, task_id, attempt_no):
    state = "open"
    for i, s in enumerate(steps):
        state = t06_step(state, s, task_id, attempt_no, i)
    return state == "closed"


class MarginalGreedyFailsOnCombination(unittest.TestCase):
    """T06 shape: single-step recall ranks c first, but only the combination
    [a, b] (or one macro decision over it) delivers."""

    def test_report_lists_recall_and_combination_separately(self):
        task, feats = "syn_t06", ("has_iterate",)
        statement = "q=Q0;x=X0"
        v = view(task_id=task, statement=statement, features=feats)
        b = bucket(feats)
        one = {a: [Step(a, fake_binder(T06_MENU.get(a), v) or {})] for a in ("syn_a", "syn_b",
                                                                           "syn_c")}
        recall = {a: Fraction(sum(t06_run(one[a], task, n) for n in range(1, 21)), 20)
                  for a in one}
        self.assertEqual(recall["syn_a"], 0)
        self.assertEqual(recall["syn_b"], 0)
        self.assertLessEqual(recall["syn_c"], Fraction(3, 20))
        self.assertGreater(recall["syn_c"], 0)
        # train an epsilon-0 A2 (greedy by marginal reward) on the single-step outcomes
        greedy = mk("A2", epsilon="0", menu=T06_MENU)
        for a in one:
            for n in range(1, 21):
                d = [make_decision(f"syn_s_{a}", a, bucket=b, attempt_no=n)]
                rew = int(t06_run(one[a], task, n))
                greedy.observe(make_feedback(d, reward=rew), d, decision_ns=10 ** 6)
        delivered = 0
        for n in range(1, 21):                          # one decision per attempt
            ch = greedy.choose(ctx(v, attempt_no=n, now=10 ** 6))
            self.assertEqual(ch.chosen, "syn_c")
            delivered += t06_run(ch.steps, task, n)
        greedy_rate = Fraction(delivered, 20)
        self.assertLessEqual(greedy_rate, Fraction(3, 20))
        combo = [Step("syn_a", {"q": "Q0"}), Step("syn_b", {"x": "X0"})]
        combo_rate = Fraction(sum(t06_run(combo, task, n) for n in range(1, 21)), 20)
        self.assertEqual(combo_rate, 1)
        # a macro over [a, b] from two training sources closes in one decision
        trs = [P.Trace(stable_id("cert", t), t, "train", src,
                       tuple(combo), feats, view(task_id=t, statement=statement, features=feats), 0)
               for t, src in (("syn_t06_tr1", "src_1"), ("syn_t06_tr2", "src_2"))]
        pr = P.MacroProposer(T06_MENU, config(), ENV, binder=fake_binder)
        cand = pr.propose(trs, now_ns=0)[0]
        jobs = [P.GateJob(cand.candidate_id, t.task_id, "train", (), t.source_group) for t in trs]
        jobs.append(P.GateJob(cand.candidate_id, "syn_t06_dev", "dev", (), None))
        gd = P.MacroGate(config()).decide(cand, [(j, gate_cert(j.task_id)) for j in jobs])
        macro = P.publish(cand, gd, index_version=1, persist_ns=0, visible_ns=0,
                          env_fingerprint=ENV).to_dict()
        a3 = mk("A3", epsilon="0", menu=T06_MENU)
        for a in one:
            for n in range(1, 21):
                d = [make_decision(f"syn_s_{a}", a, bucket=b, attempt_no=n)]
                a3.observe(make_feedback(d, reward=int(t06_run(one[a], task, n))), d,
                           decision_ns=10 ** 6)
        lib = snapshot(1, (macro["macro_id"],), 0)
        macro_hits = 0
        for n in range(1, 21):
            ch = a3.choose(ctx(v, attempt_no=n, now=10 ** 6, lib=lib, macros=[macro]))
            self.assertEqual(ch.used_macro_id, macro["macro_id"])
            macro_hits += t06_run(ch.steps, task, n)
        report = {"single_step_recall": recall, "greedy_by_marginal": greedy_rate,
                  "combination_tests": {"[syn_a, syn_b]": combo_rate,
                                        "macro_one_decision": Fraction(macro_hits, 20)}}
        self.assertEqual(report["combination_tests"]["macro_one_decision"], 1)
        self.assertNotIn("[syn_a, syn_b]", report["single_step_recall"])


class OfflineEstimateNeedsSupport(unittest.TestCase):
    """T11 logging side: an A2 log never gave the new macro any probability, so
    an off-policy value for a policy that uses it is refused."""

    def setUp(self):
        r = mk("A2")
        v = view(statement=INV_STATEMENT, features=INV_FEATS)
        self.logged = []
        for n in range(1, 6):
            c = ctx(v, attempt_no=n)
            d = to_decision(r.choose(c), c, "A2", r.policy_version).to_dict()
            self.logged.append(d)

    def test_macro_target_has_no_support(self):
        def target(rec):
            return {"mac-x": Fraction(1)}
        gaps = R.support_gaps(self.logged, target)
        self.assertEqual(len(gaps), len(self.logged))
        self.assertTrue(all(a == "mac-x" for _d, a in gaps))
        from rsi import metrics
        try:
            with self.assertRaises(metrics.NotIdentifiable):
                metrics.offline_value(self.logged, target)
        except NotImplementedError:
            pass                                   # estimator not available

    def test_target_on_logged_actions_is_supported(self):
        def target(rec):
            return {rec["menu"][0]: Fraction(1, 2), rec["menu"][1]: Fraction(1, 2)}
        self.assertEqual(R.support_gaps(self.logged, target), [])

    def test_greedy_log_without_exploration_has_no_support_off_its_choice(self):
        r = mk("A1")
        c = ctx(view(statement=INV_STATEMENT, features=INV_FEATS))
        rec = to_decision(r.choose(c), c, "A1", r.policy_version).to_dict()
        self.assertEqual(R.support_gaps([rec], lambda _r: {"norm_num_close": Fraction(1)}),
                         [(rec["decision_id"], "norm_num_close")])


class FixedRuleReproducesOnlineArm(unittest.TestCase):
    """T17 shape: with the same visible history, the frozen A1 rule picks what
    the self-updating A2 exploits, so equal outcomes give no learner gain."""

    def test_same_history_same_choices(self):
        b = bucket(INV_FEATS)
        decs, hist = [], []
        for i in range(4):
            ds = [make_decision(f"syn_h{i}", "inv_intro", bucket=b, step=0),
                  make_decision(f"syn_h{i}", "inv_step", bucket=b, state="open_inv", step=1),
                  make_decision(f"syn_h{i}", "inv_conclude", bucket=b, state="open_step", step=2)]
            decs += ds
            hist.append(make_feedback(ds, reward=1, effective=100 + i))
        a1, a2, a2e = mk("A1"), mk("A2", epsilon="0"), mk("A2", epsilon="1/10")
        for fb in hist:
            ds = [d for d in decs if d.decision_id in fb.decision_ids]
            a2.observe(fb, ds, decision_ns=1_000)
            a2e.observe(fb, ds, decision_ns=1_000)
        contexts = []
        for k, (st, feats) in enumerate(((INV_STATEMENT, INV_FEATS),
                                         (PILES_STATEMENT, ("has_iterate", "has_int", "has_prod")),
                                         (FIELD_STATEMENT, FIELD_FEATS))):
            for state in ("open", "open_inv", "open_step"):
                for n in range(1, 4):
                    contexts.append(ctx(view(task_id=f"syn_q{k}", statement=st, features=feats),
                                        state=state, attempt_no=n, now=1_000, history=hist,
                                        history_decisions=decs))
        exploit_seen = 0
        for c in contexts:
            fixed, online = a1.choose(c), a2.choose(c)
            self.assertEqual(fixed.chosen, online.chosen)
            noisy = a2e.choose(c)
            if noisy.reason_code == "exploit":
                exploit_seen += 1
                self.assertEqual(noisy.chosen, fixed.chosen)
        self.assertGreater(exploit_seen, 0)
        self.assertEqual(a1.choose(contexts[0]).reason_code, "history_successes")


if __name__ == "__main__":
    unittest.main()
