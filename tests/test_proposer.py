"""Unit tests for rsi.proposer: fragment search, slot normalisation, rejection
rules, train-only inputs, the train/dev gate, publication and the macro-use
summary (cross-task versus same-source and in-split reuse). All tasks and
traces here are synthetic; nothing is a project result."""

import json
import unittest

from rsi import proposer as P
from rsi.schema import Candidate, SchemaError, Step, VisibilityViolation, stable_id
from tests.d_fakes import (
    ENV, FIELD_STATEMENT, INV_STATEMENT, PILES_STATEMENT, FakeMenu, config, fake_binder,
    gate_cert, spec, steps_for, view,
)

MENU = FakeMenu()
INV3 = ("inv_intro", "inv_step", "inv_conclude")


def trace(tid, statement, actions, *, source, features=("has_iterate",), split="train",
          phase="train", visible=0, menu=MENU):
    v = view(task_id=tid, statement=statement, features=features, phase=phase)
    return P.Trace(trace_id=stable_id("cert", tid), task_id=tid, split=split,
                   source_group=source, steps=steps_for(statement, actions, menu),
                   features=tuple(sorted(features)), view=v, visible_ns=visible)


def affine_and_piles():
    return [
        trace("syn_affine_01", INV_STATEMENT, INV3, source="src_a",
              features=("has_iterate", "has_mod")),
        trace("syn_piles_01", PILES_STATEMENT, INV3, source="src_b",
              features=("has_iterate", "has_int", "has_prod")),
    ]


def proposer(menu=MENU):
    return P.MacroProposer(menu, config(), ENV, binder=fake_binder)


class NormaliseAndFragments(unittest.TestCase):
    def test_normalise_replaces_every_value_by_its_slot(self):
        tr = affine_and_piles()[0]
        norm = P.normalize_trace(tr)
        self.assertEqual([a for a, _ in norm], list(INV3))
        for _a, binding in norm:
            for k, v in binding:
                self.assertEqual(v, "?" + k)
        self.assertEqual(dict(norm[1][1]), {"tac": "?tac", "unfold": "?unfold"})

    def test_fragments_need_two_sources_and_are_ordered(self):
        frags = P.find_fragments(affine_and_piles())
        self.assertEqual([len(f.pattern) for f in frags], [3, 2, 2])
        self.assertEqual(tuple(a for a, _ in frags[0].pattern), INV3)
        self.assertEqual(frags[0].source_groups, ("src_a", "src_b"))
        self.assertEqual(frags[0].slots, ("Q", "T", "f", "q", "tac", "unfold", "x"))
        self.assertLess(frags[1].pattern, frags[2].pattern)

    def test_one_source_gives_no_fragment(self):
        same = [trace("syn_affine_01", INV_STATEMENT, INV3, source="src_a"),
                trace("syn_affine_02", INV_STATEMENT, INV3, source="src_a")]
        self.assertEqual(P.find_fragments(same), [])

    def test_repeated_window_in_one_trace_counts_once(self):
        acts = ("inv_intro", "inv_step", "inv_intro", "inv_step")
        trs = [trace("t1", INV_STATEMENT, acts, source="s1"),
               trace("t2", PILES_STATEMENT, ("inv_intro", "inv_step"), source="s2")]
        frag = [f for f in P.find_fragments(trs, min_len=2, max_len=2)
                if tuple(a for a, _ in f.pattern) == ("inv_intro", "inv_step")][0]
        self.assertEqual(frag.trace_ids, tuple(sorted(t.trace_id for t in trs)))


class ProposeRules(unittest.TestCase):
    def test_expected_candidate_from_two_training_sources(self):
        trs = affine_and_piles()
        cands = proposer().propose(trs, now_ns=500, index_version=0)
        self.assertEqual(len(cands), 1)
        c = cands[0]
        c.validate()
        self.assertEqual(tuple(s["action_id"] for s in c.transform), INV3)
        self.assertEqual(c.entry["required_features"], ["has_iterate"])
        self.assertEqual(c.entry["start_state_kind"], "open")
        self.assertEqual(c.exit, {"state_kind": "closed"})
        self.assertEqual(c.contract["verifier_label"], "sim_check")
        self.assertTrue(c.contract["must_close"])
        self.assertEqual(c.scope["min_index_version"], 1)
        self.assertEqual(c.source_groups, ("src_a", "src_b"))
        self.assertEqual(c.parent_trace_ids, tuple(sorted(t.trace_id for t in trs)))
        self.assertEqual(c.created_ns, 500)
        self.assertEqual(c.est_cost_ns, 8_000_000 + 8_000_000 + 6_000_000)
        self.assertEqual(c.candidate_id, stable_id("cand", P.find_fragments(trs)[0].pattern))
        # the sub-window [inv_step, inv_conclude] has the same support: subsumed
        codes = dict(proposer_codes(trs))
        self.assertIn("subsumed", codes.values())
        self.assertIn("not_closing", codes.values())

    def test_template_holds_no_concrete_training_answer(self):
        trs = affine_and_piles()
        c = proposer().propose(trs, now_ns=0)[0]
        text = json.dumps(c.to_dict(), ensure_ascii=False)
        concrete = {v for tr in trs for st in tr.steps for v in st.binding.values()}
        stored = {v for st in c.transform for v in st["binding"].values()}
        self.assertTrue(all(P.is_slot(v) for v in stored))
        self.assertFalse(concrete & stored)
        for value in concrete:
            if len(value) > 3:                 # proof terms, tactics, step maps
                self.assertNotIn(value, text)

    def test_one_off_extraction_from_one_source_is_not_a_candidate(self):
        same = [trace("syn_affine_01", INV_STATEMENT, INV3, source="src_a"),
                trace("syn_affine_02", INV_STATEMENT, INV3, source="src_a"),
                trace("syn_affine_03", INV_STATEMENT, INV3, source="src_a")]
        self.assertEqual(proposer().propose(same, now_ns=0), [])
        self.assertEqual(proposer().propose(same[:1], now_ns=0), [])
        with self.assertRaises(ValueError):
            P.MacroProposer(MENU, {"proposer": {"min_sources": 1}}, ENV, binder=fake_binder)

    def test_known_candidate_is_not_proposed_again(self):
        trs = affine_and_piles()
        first = proposer().propose(trs, now_ns=0)
        again = proposer().propose(trs, now_ns=10, known=[first[0].candidate_id])
        self.assertEqual(again, [])

    def test_forbidden_single_action_and_slotless_fragments_rejected(self):
        menu = FakeMenu(list(MENU._a.values()) + [
            spec("simp_close", ranks={"open": 3}), spec("omega_close", ranks={"open": 4})])
        pr = P.MacroProposer(menu, config(), ENV, binder=fake_binder)
        trap = [trace(f"t{i}", INV_STATEMENT, ("inv_intro", "native_decide_close"),
                      source=f"s{i}", menu=menu) for i in (1, 2)]
        self.assertEqual(pr.propose(trap, now_ns=0), [])
        self.assertIn("forbidden_action", dict(pr.last_rejections).values())
        rep = [trace(f"r{i}", INV_STATEMENT, ("inv_step", "inv_step"), source=f"s{i}",
                     menu=menu) for i in (1, 2)]
        self.assertEqual(pr.propose(rep, now_ns=0), [])
        self.assertIn("single_action", dict(pr.last_rejections).values())
        slotless = [trace(f"n{i}", INV_STATEMENT, ("simp_close", "omega_close"),
                          source=f"s{i}", menu=menu) for i in (1, 2)]
        self.assertEqual(pr.propose(slotless, now_ns=0), [])
        self.assertIn("no_slot", dict(pr.last_rejections).values())

    def test_heldout_dev_or_eval_traces_are_refused(self):
        trs = affine_and_piles()
        for bad in (dict(split="heldout"), dict(split="dev"), dict(split="diag_same_source"),
                    dict(phase="eval")):
            leak = trace("syn_ho_01", FIELD_STATEMENT, INV3, source="src_c", **bad)
            with self.assertRaises(P.HeldoutLeak):
                proposer().propose(trs + [leak], now_ns=0)
            with self.assertRaises(P.HeldoutLeak):
                P.find_fragments(trs + [leak])

    def test_trace_not_yet_visible_is_refused(self):
        trs = affine_and_piles()
        late = trace("syn_affine_09", INV_STATEMENT, INV3, source="src_a", visible=1_000)
        with self.assertRaises(VisibilityViolation):
            proposer().propose(trs + [late], now_ns=999)


def proposer_codes(trs):
    pr = proposer()
    pr.propose(trs, now_ns=0)
    return pr.last_rejections


class PreconditionInstantiate(unittest.TestCase):
    def setUp(self):
        self.pr = proposer()
        self.cand = self.pr.propose(affine_and_piles(), now_ns=0)[0]

    def test_precondition_needs_features_and_resolvable_slots(self):
        ok = view(task_id="syn_field", statement=FIELD_STATEMENT,
                  features=("has_iterate", "has_zmod", "has_prod"))
        self.assertTrue(self.pr.precondition(self.cand.to_dict(), ok))
        no_feat = view(task_id="syn_field", statement=FIELD_STATEMENT, features=("has_zmod",))
        self.assertFalse(self.pr.precondition(self.cand.to_dict(), no_feat))
        no_slot = view(task_id="syn_cube", statement="N=9", features=("has_iterate",))
        self.assertFalse(self.pr.precondition(self.cand.to_dict(), no_slot))
        self.assertIsNone(self.pr.instantiate(self.cand.to_dict(), no_slot))

    def test_candidate_instantiates_plain_steps_macro_carries_ids(self):
        v = view(task_id="syn_field", statement=FIELD_STATEMENT, features=("has_iterate",))
        plain = self.pr.instantiate(self.cand.to_dict(), v)
        self.assertEqual([s.action_id for s in plain], list(INV3))
        self.assertTrue(all(s.macro_id is None for s in plain))
        self.assertEqual(plain[2].binding["x"], "(x, y)")
        m = dict(self.cand.to_dict(), macro_id="mac-test")
        tagged = self.pr.instantiate(m, v)
        self.assertEqual([(s.macro_id, s.macro_step_index) for s in tagged],
                         [("mac-test", 0), ("mac-test", 1), ("mac-test", 2)])

    def test_constant_in_template_refused(self):
        d = self.cand.to_dict()
        d["transform"] = [dict(d["transform"][0], binding={"q": "mod"})] + d["transform"][1:]
        v = view(statement=FIELD_STATEMENT, features=("has_iterate",))
        self.assertIsNone(self.pr.instantiate(d, v))


class Gate(unittest.TestCase):
    def setUp(self):
        self.pr = proposer()
        self.cand = self.pr.propose(affine_and_piles(), now_ns=0)[0]
        self.gate = P.MacroGate(config())
        self.train = [(view(task_id="syn_affine_01", statement=INV_STATEMENT,
                            features=("has_iterate", "has_mod")), "src_a"),
                      (view(task_id="syn_piles_01", statement=PILES_STATEMENT,
                            features=("has_iterate", "has_int")), "src_b"),
                      (view(task_id="syn_frob_01", statement="p=5", features=("has_zmod",)),
                       "src_c")]
        self.dev = [view(task_id="syn_walk_01", statement=PILES_STATEMENT,
                         features=("has_iterate", "has_int"))]

    def jobs(self):
        return self.gate.plan_jobs(self.cand, self.train, self.dev, self.pr)

    def test_plan_jobs_only_where_entry_holds(self):
        jobs = self.jobs()
        self.assertEqual([(j.task_id, j.split, j.source_group) for j in jobs],
                         [("syn_affine_01", "train", "src_a"), ("syn_piles_01", "train", "src_b"),
                          ("syn_walk_01", "dev", None)])
        self.assertTrue(all(s.macro_id is None for j in jobs for s in j.steps))

    def test_plan_jobs_refuses_eval_phase_views(self):
        ho = view(task_id="syn_ho_01", statement=FIELD_STATEMENT, features=("has_iterate",),
                  phase="eval")
        with self.assertRaises(P.HeldoutLeak):
            self.gate.plan_jobs(self.cand, self.train, self.dev + [ho], self.pr)
        with self.assertRaises(P.HeldoutLeak):
            self.gate.plan_jobs(self.cand, self.train + [(ho, "src_x")], self.dev, self.pr)

    def test_admission_rules(self):
        jobs = self.jobs()
        all_ok = [(j, gate_cert(j.task_id)) for j in jobs]
        d = self.gate.decide(self.cand, all_ok)
        self.assertTrue(d.admitted)
        self.assertEqual(d.reason_code, "admitted")
        self.assertEqual(d.summary, {"train_pass": 2, "train_fail": 0, "dev_pass": 1,
                                     "dev_fail": 0, "dev_reject": 0})
        one_src = [(jobs[0], gate_cert(jobs[0].task_id)),
                   (P.GateJob(jobs[0].candidate_id, "syn_affine_02", "train", jobs[0].steps,
                              "src_a"), gate_cert("syn_affine_02")),
                   (jobs[2], gate_cert(jobs[2].task_id))]
        self.assertEqual(self.gate.decide(self.cand, one_src).reason_code,
                         "train_sources_below_min")
        dev_rej = all_ok[:2] + [(jobs[2], gate_cert(jobs[2].task_id, "reject"))]
        d2 = self.gate.decide(self.cand, dev_rej)
        self.assertFalse(d2.admitted)
        self.assertEqual(d2.summary["dev_reject"], 1)
        self.assertEqual(self.gate.decide(self.cand, all_ok[:2]).reason_code, "dev_pass_below_min")
        tr_fail = [(jobs[0], gate_cert(jobs[0].task_id)),
                   (jobs[1], gate_cert(jobs[1].task_id, "reject")), all_ok[2]]
        self.assertEqual(self.gate.decide(self.cand, tr_fail).reason_code, "train_pass_below_min")

    def test_decide_refuses_heldout_jobs(self):
        bad = P.GateJob(self.cand.candidate_id, "syn_ho_01", "heldout", (), None)
        with self.assertRaises(P.HeldoutLeak):
            self.gate.decide(self.cand, [(bad, gate_cert("syn_ho_01"))])

    def test_publish_and_admission_certificate_id(self):
        jobs = self.jobs()
        d = self.gate.decide(self.cand, [(j, gate_cert(j.task_id)) for j in jobs])
        # The admission certificate itself is built only by the verifier; the
        # proposer keeps the id helper and has no second implementation.
        self.assertFalse(hasattr(P, "admission_certificate"))
        want = stable_id("cert", "sim_check", "macro_gate", P.admission_artifact_hash(self.cand),
                         None, ENV)
        self.assertEqual(P.admission_certificate_id(self.cand, ENV), want)
        m = P.publish(self.cand, d, index_version=1, persist_ns=900, visible_ns=920,
                      env_fingerprint=ENV)
        m.validate()
        self.assertEqual(m.macro_id, stable_id("mac", self.cand.candidate_id, ENV))
        self.assertEqual(m.certificate_id, want)
        self.assertIn(want, m.evidence_ids)
        self.assertEqual(m.origin_trace_ids, self.cand.parent_trace_ids)
        self.assertEqual(m.gate_summary["train_pass"], 2)
        self.assertTrue(m.usable_at(920, ENV, 1))
        self.assertFalse(m.usable_at(919, ENV, 1))
        rejected = self.gate.decide(self.cand, [(j, gate_cert(j.task_id, "reject")) for j in jobs])
        with self.assertRaises(ValueError):
            P.publish(self.cand, rejected, index_version=1, persist_ns=0, visible_ns=0,
                      env_fingerprint=ENV)


class SourceReasons(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["proposer"]["reason_by_source"] = {
            "src_a": "translation_kernel", "src_b": "translation_kernel",
            "src_swap": "product_symmetry"}
        self.pr = P.MacroProposer(MENU, self.cfg, ENV, binder=fake_binder)
        self.gate = P.MacroGate(self.cfg)
        self.translations = affine_and_piles()

    def decide(self, cand, traces):
        dev = view(task_id="syn_dev", statement=PILES_STATEMENT, features=("has_iterate",))
        jobs = self.gate.plan_jobs(cand, [(t.view, t.source_group) for t in traces],
                                   [dev], self.pr)
        return self.gate.decide(cand, [(j, gate_cert(j.task_id)) for j in jobs])

    def test_equivalent_train_passes_do_not_supply_two_reasons(self):
        self.assertEqual(self.pr.propose(self.translations, now_ns=0), [])
        # Supply the raw baseline candidate to exercise admission independently.
        cand, = proposer().propose(self.translations, now_ns=0)
        dec = self.decide(cand, self.translations)
        self.assertEqual(dec.reason_code, "train_sources_below_min")
        self.assertEqual(dec.summary["train_pass"], 2)
        self.assertEqual(dec.summary["independent_train_pass_sources"], 1)
        self.assertEqual(dec.summary["dev_pass"], 1)

    def test_translation_and_product_symmetry_survive_both_thresholds(self):
        # The swap preserves xy by commutativity. It fixes (0,0) and moves (1,0),
        # whereas a translation fixing (0,0) is the identity.
        swap = trace("syn_swap", "q=prod;Q=fun p => p.1 * p.2;T=Int x Int;"
                     "f=fun p => (p.2, p.1);x=(5, 7);unfold=dsimp only;tac=ring",
                     INV3, source="src_swap")
        traces = [self.translations[0], swap]
        cand, = self.pr.propose(traces, now_ns=0)
        self.assertEqual(cand.source_groups, ("src_a", "src_swap"))
        self.assertEqual(set(cand.parent_trace_ids), {t.trace_id for t in traces})
        dec = self.decide(cand, traces)
        self.assertTrue(dec.admitted)
        self.assertEqual(dec.summary["independent_train_pass_sources"], 2)

    def test_unreviewed_source_cannot_satisfy_independence(self):
        del self.cfg["proposer"]["reason_by_source"]["src_b"]
        pr = P.MacroProposer(MENU, self.cfg, ENV, binder=fake_binder)
        with self.assertRaisesRegex(ValueError, "unmapped train source"):
            pr.propose(self.translations, now_ns=0)


class MacroUseSummary(unittest.TestCase):
    """T16 input: a one-off extraction is never reported as cross-task learning."""

    def setUp(self):
        pr = proposer()
        self.cand = pr.propose(affine_and_piles(), now_ns=0)[0]
        gate = P.MacroGate(config())
        d = gate.decide(self.cand, [
            (P.GateJob(self.cand.candidate_id, "syn_affine_01", "train", (), "src_a"),
             gate_cert("syn_affine_01")),
            (P.GateJob(self.cand.candidate_id, "syn_piles_01", "train", (), "src_b"),
             gate_cert("syn_piles_01")),
            (P.GateJob(self.cand.candidate_id, "syn_walk_01", "dev", (), None),
             gate_cert("syn_walk_01"))])
        self.macro = P.publish(self.cand, d, index_version=1, persist_ns=100, visible_ns=120,
                               env_fingerprint=ENV).to_dict()
        # origin certificates (task proofs of the two origin traces) and the
        # catalog joined after the run (split, source group; synthetic)
        self.origins = [{"certificate_id": cid, "task_id": tid, "subject": "task_proof",
                         "kernel_verdict": "accept", "used_macro_id": None}
                        for cid, tid in zip(self.macro["origin_trace_ids"],
                                            ("syn_affine_01", "syn_piles_01"))]
        self.catalog = {
            "syn_affine_01": {"split": "train", "source_group": "src_a"},
            "syn_piles_01": {"split": "train", "source_group": "src_b"},
            "syn_affine_02": {"split": "train", "source_group": "src_a"},
            "syn_walk_09": {"split": "train", "source_group": "src_d"},
            "syn_diag_01": {"split": "diag_same_source", "source_group": "src_a"},
            "syn_ho_01": {"split": "heldout", "source_group": "src_c"},
            "syn_ho_02": {"split": "heldout", "source_group": "src_b"},
        }

    def use(self, task_id, verdict="accept"):
        return {"certificate_id": f"cert-use-{task_id}", "task_id": task_id,
                "subject": "task_proof", "kernel_verdict": verdict,
                "used_macro_id": self.macro["macro_id"]}

    def summary(self, uses, decisions=(), catalog="default"):
        cat = self.catalog if catalog == "default" else catalog
        return P.macro_use_summary([self.macro], list(decisions), self.origins + list(uses),
                                   catalog=cat)

    def test_published_but_never_used(self):
        s = P.macro_use_summary([self.macro], decisions=[], certificates=[], catalog=self.catalog)
        self.assertEqual(s["published"], 1)
        self.assertEqual(s["invocation_decisions"], 0)
        self.assertEqual(s["cross_task_learning"], "not_reportable")
        self.assertEqual(s["label"], "simulated")

    def test_origin_trace_certificates_do_not_count(self):
        origin = dict(self.origins[0], used_macro_id=self.macro["macro_id"])
        s = P.macro_use_summary([self.macro], [], [origin, self.origins[1]], catalog=self.catalog)
        self.assertEqual(s["accepted_by_kind"]["origin_task"], 1)
        self.assertEqual(s["cross_task_learning"], "not_reportable")

    def test_later_accepted_use_is_reportable_but_simulated(self):
        dec = {"task_id": "syn_ho_01", "used_macro_id": self.macro["macro_id"],
               "decision_ns": 200}
        early = dict(dec, decision_ns=110)
        s = self.summary([self.use("syn_ho_01")], [dec, early])
        self.assertEqual(s["invocation_decisions"], 1)
        self.assertEqual(s["accepted_by_kind"]["cross_task"], 1)
        self.assertEqual(s["cross_task_learning"], "reportable_simulated")
        s2 = self.summary([self.use("syn_ho_01", "reject")], [dec])
        self.assertEqual(s2["cross_task_learning"], "not_reportable")

    def test_same_source_and_in_split_uses_are_not_cross_task(self):
        # T16 negative: only diag and same-source train uses (plus in-split
        # reuse on another training source) never make the flag reportable.
        uses = [self.use("syn_diag_01"), self.use("syn_affine_02"), self.use("syn_walk_09")]
        s = self.summary(uses)
        self.assertEqual(s["accepted_invocations"], 3)
        self.assertEqual({k: v for k, v in s["accepted_by_kind"].items() if v},
                         {"same_source": 2, "in_split": 1})
        self.assertEqual(s["cross_task_learning"], "not_reportable")

    def test_heldout_use_from_an_origin_source_is_same_source(self):
        s = self.summary([self.use("syn_ho_02")])
        self.assertEqual(s["accepted_by_kind"]["same_source"], 1)
        self.assertEqual(s["cross_task_learning"], "not_reportable")

    def test_unresolved_origins_or_no_catalog_never_count(self):
        self.assertEqual(self.summary([self.use("syn_ho_01")], catalog=None)
                         ["cross_task_learning"], "not_reportable")
        s = P.macro_use_summary([self.macro], [], [self.use("syn_ho_01")], catalog=self.catalog)
        self.assertEqual(s["accepted_by_kind"]["unlabelled"], 1)
        self.assertEqual(s["cross_task_learning"], "not_reportable")


if __name__ == "__main__":
    unittest.main()
