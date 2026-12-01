"""Tests for the committed fixture tree: the generator reproduces it byte for
byte, the split design holds (labels and statement structure), held-out and
diag references stay hidden, the reachability marks match the menu and the
binder, and every file is UTF-8 without BOM with LF line endings.

These tests check structure and never start Lean: whether Lean accepts the
Lean files is the job of the Lean workflow (.github/workflows/lean.yml). The
catalog field lean_check and the lean_check line of every Lean file say which
checks of that workflow cover a task; LeanCheckTests compares them with what
the workflow's helper sends and does not send.
"""

import importlib.util
import json
import math
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from rsi import schema as S
from rsi import theorem as T
from tests import test_lean_fixture_check as LFC

REPO = Path(__file__).resolve().parents[1]
FIX = REPO / "fixtures"
GENERATED_DIRS = ("tasks", "hidden", "sim", "lean")
# Eval-phase tasks whose hidden reference path no arm can reproduce, with the reason.
UNREACHABLE = {
    "ho_norm_01": "binder_cannot_resolve", "ho_norm_02": "binder_cannot_resolve",
    "ho_orbit_01": "binder_cannot_resolve", "ho_orbit_02": "binder_cannot_resolve",
    "diag_frob_units_01": "outside_base_menu", "diag_frob_units_02": "outside_base_menu",
}
# diag tasks that are their mother's template with new constants or carrier
# (equal structure keys), and diag tasks that are same-source variants in
# mathematical substance (moved out of held-out; statement shapes differ).
TEMPLATE_VARIANTS = ("diag_affine_01", "diag_affine_02", "diag_piles_01", "diag_piles_02",
                     "diag_piles_zmod_01", "diag_piles_zmod_02")
SUBSTANCE_VARIANTS = {
    "diag_sq_cube_01": ("fam_dev_sq", "src_residue_table", "tpl_square_residues", "vg_dev_sq"),
    "diag_sq_cube_02": ("fam_dev_sq", "src_residue_table", "tpl_square_residues", "vg_dev_sq"),
    "diag_frob_units_01": ("fam_tr_frob", "src_zmod_power", "tpl_pow_card", "vg_tr_frob"),
    "diag_frob_units_02": ("fam_tr_frob", "src_zmod_power", "tpl_pow_card", "vg_tr_frob"),
    "diag_frob_consec_01": ("fam_tr_frob", "src_zmod_power", "tpl_pow_card", "vg_tr_frob"),
    "diag_frob_consec_02": ("fam_tr_frob", "src_zmod_power", "tpl_pow_card", "vg_tr_frob"),
    "diag_ring_diffsq_01": ("fam_tr_ring", "src_textbook_identity", "tpl_binomial_square",
                            "vg_tr_ring"),
}
# Labels of the former held-out control family fam_ho_consec, whose two tasks
# are listed as diag_frob_consec_01..02; no task carries them.
FORMER_CONSEC_LABELS = {"family_id": "fam_ho_consec", "source_group": "src_consecutive_product",
                        "template_group": "tpl_vanishing_product", "variant_group": "vg_ho_consec"}
# The held-out control family: a label set no train or dev task has, the one
# generic base action that closes it, and its tasks.
CONTROL_FAMILIES = {
    "ho_det": ("fam_ho_det", "src_matrix_determinant", "tpl_determinant_identity", "vg_ho_det",
               "ring_close", ("ho_det_01", "ho_det_02")),
}


def _load_generator():
    spec = importlib.util.spec_from_file_location("rsi_fixture_generator",
                                                  FIX / "_gen" / "generate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _shape(text):
    """Structural key of a lambda or quantity, e.g. a step map 'fun p : … => …'."""
    return T.structure_skeleton(": " + text)


class GeneratorTests(unittest.TestCase):
    def test_regeneration_is_byte_identical(self):
        gen = _load_generator()
        with tempfile.TemporaryDirectory() as tmp:
            written = gen.generate(Path(tmp))
            for rel in written:
                self.assertEqual((Path(tmp) / rel).read_bytes(), (FIX / rel).read_bytes(), rel)
        committed = sorted(p.relative_to(FIX).as_posix() for d in GENERATED_DIRS
                           for p in (FIX / d).rglob("*") if p.is_file())
        self.assertEqual(sorted(r for r in written if r.split("/")[0] in GENERATED_DIRS),
                         committed)
        self.assertIn("catalog.json", written)
        self.assertIn("actions.json", written)

    def test_generator_costs_match_stage1_config(self):
        gen = _load_generator()
        cfg = json.loads((REPO / "configs" / "stage1.json").read_text(encoding="utf-8"))
        self.assertEqual(gen.DECIDE_CARD2_NS, cfg["costs"]["decide_card2_ns"])
        self.assertEqual(gen.INAPPLICABLE_COST_NS, cfg["costs"]["inapplicable_ns"])

    def test_lakefile_builds_the_common_module(self):
        # `lake build RsiLean` must build RsiLean/Common.lean (every check file
        # imports RsiLean.Common); there is no RsiLean.lean root file.
        text = (FIX / "lean" / "lakefile.lean").read_text(encoding="utf-8")
        self.assertIn("lean_lib RsiLean where\n  roots := #[`RsiLean.Common]\n", text)
        self.assertTrue((FIX / "lean" / "RsiLean" / "Common.lean").is_file())
        self.assertFalse((FIX / "lean" / "RsiLean.lean").exists())

    def test_hidden_only_steps_are_not_base_actions(self):
        gen = _load_generator()
        actions = json.loads((FIX / "actions.json").read_text(encoding="utf-8"))
        ids = {a["action_id"] for a in actions["actions"]}
        self.assertEqual(actions["version"], "actions-0.2.0")
        self.assertNotIn("fermat_close", ids)
        self.assertEqual(set(gen._HIDDEN_ONLY_STEPS) & ids, set())

    def test_generator_refuses_a_derivable_hidden_reference(self):
        gen = _load_generator()
        menu = T.ActionMenu(gen.action_specs(), gen.ACTIONS_VERSION)
        decl, sig = gen.tpl_transfer_sum(3, 5, 7)
        view = gen._view("synthetic_t", decl, sig)
        derived = [(a, T.resolve_binding(menu.get(a), view))
                   for a in ("inv_intro", "inv_step", "inv_conclude")]
        with self.assertRaises(SystemExit):
            gen.goal_graph("synthetic_t", decl, sig, "inv_hidden", menu, derived)


class CatalogDesignTests(unittest.TestCase):
    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.tasks = self.st.tasks()
        self.acc = self.st.grant_hidden("consistency_check")

    def key(self, tid, **kw):
        spec = self.st.spec(tid)
        return T.structure_skeleton(spec.statement_text, spec.decl_prefix, **kw)

    def norm_key(self, tid, fold=True):
        spec = self.st.spec(tid)
        return T.normalized_structure_skeleton(spec.statement_text, spec.decl_prefix,
                                               fold_numerals=fold)

    def test_counts_and_families(self):
        self.assertEqual(len(self.tasks), 34)
        self.assertEqual(Counter(t.split for t in self.tasks),
                         {"train": 11, "dev": 4, "heldout": 6, "diag_same_source": 13})
        self.assertEqual(sorted(t.task_id for t in self.st.tasks("heldout")),
                         ["ho_det_01", "ho_det_02", "ho_norm_01", "ho_norm_02",
                          "ho_orbit_01", "ho_orbit_02"])
        self.assertGreaterEqual(len({t.family_id for t in self.tasks}), 3)
        self.assertEqual({t.family_id for t in self.st.tasks("heldout")},
                         {"fam_ho_norm", "fam_ho_orbit", "fam_ho_det"})
        # three held-out source groups, so three source-group clusters on held-out
        self.assertEqual({t.source_group for t in self.st.tasks("heldout")},
                         {"src_quadratic_units", "src_group_action", "src_matrix_determinant"})
        self.assertEqual({t.operation_id for t in self.tasks},
                         {"op_inv_closure", "op_frobenius", "op_finite_cases", "op_ring_normalize"})
        self.assertEqual(len({t.statement_hash for t in self.tasks}), 34)
        self.assertEqual(len({t.theorem_fingerprint for t in self.tasks}), 34)

    def test_heldout_differs_in_source_and_template(self):
        seen = {(f, getattr(t, f)) for t in self.tasks if t.split in ("train", "dev")
                for f in ("source_group", "template_group", "variant_group", "family_id")}
        for t in self.st.tasks("heldout"):
            for f in ("source_group", "template_group", "variant_group", "family_id"):
                self.assertNotIn((f, getattr(t, f)), seen, t.task_id)
        train_skel = {t.skeleton_hash for t in self.tasks if t.split in ("train", "dev")}
        self.assertFalse(train_skel & {t.skeleton_hash for t in self.st.tasks("heldout")})
        # Statement structure, not only labels: no held-out statement is a train
        # or dev template with changed carriers, constants, start point, constant
        # signs, operand order or evaluated numeral expressions (normalised keys
        # with and without numeral folding).
        trdev = [t.task_id for t in self.tasks if t.split in ("train", "dev")]
        keys = {"plain": {self.key(tid) for tid in trdev},
                "signed": {self.key(tid, signed_constants=True) for tid in trdev},
                "normalized": {self.norm_key(tid) for tid in trdev},
                "unfolded": {self.norm_key(tid, fold=False) for tid in trdev}}
        for t in self.st.tasks("heldout"):
            self.assertNotIn(self.key(t.task_id), keys["plain"], t.task_id)
            self.assertNotIn(self.key(t.task_id, signed_constants=True), keys["signed"],
                             t.task_id)
            self.assertNotIn(self.norm_key(t.task_id), keys["normalized"], t.task_id)
            self.assertNotIn(self.norm_key(t.task_id, fold=False), keys["unfolded"], t.task_id)

    def test_same_source_variants_listed_separately(self):
        diag = self.st.tasks("diag_same_source")
        self.assertEqual({t.same_source_of for t in diag},
                         {"vg_tr_affine", "vg_tr_piles", "vg_dev_sq", "vg_tr_frob", "vg_tr_ring"})
        self.assertEqual(sorted(t.task_id for t in diag),
                         sorted(TEMPLATE_VARIANTS + tuple(SUBSTANCE_VARIANTS)))
        for t in diag:
            self.assertTrue((FIX / "tasks" / "diag_same_source" / t.task_id / "Challenge.lean").is_file())
            # mothers: train or dev tasks of the named variant group
            mothers = [m for m in self.tasks if m.split in ("train", "dev")
                       and m.variant_group == t.same_source_of]
            self.assertTrue(mothers, t.task_id)
            self.assertEqual(t.variant_group, t.same_source_of)
            self.assertEqual((t.source_group, t.template_group, t.family_id, t.operation_id),
                             (mothers[0].source_group, mothers[0].template_group,
                              mothers[0].family_id, mothers[0].operation_id))
            mother_keys = {self.key(m.task_id) for m in mothers}
            if t.task_id in TEMPLATE_VARIANTS:
                # the mother's template with new constants or carrier
                self.assertIn(self.key(t.task_id), mother_keys, t.task_id)
            else:
                # a variant in substance: its labels say so, its shape does not
                self.assertNotIn(self.key(t.task_id), mother_keys, t.task_id)
        self.assertTrue(all(t.same_source_of is None for t in self.tasks
                            if t.split != "diag_same_source"))

    def test_moved_families_are_diag_not_heldout(self):
        # ho_cube, ho_frob, ho_ring and ho_consec were variants of a train or
        # dev family in mathematical substance; they are listed as diag tasks
        # with their mothers' labels and keep their statements and reference
        # paths. No task carries the labels of the former family fam_ho_consec.
        ids = {t.task_id for t in self.tasks}
        for old in ("ho_cube_01", "ho_cube_02", "ho_frob_01", "ho_frob_02", "ho_ring_01",
                    "ho_consec_01", "ho_consec_02"):
            self.assertNotIn(old, ids)
        for t in self.tasks:
            for field, value in FORMER_CONSEC_LABELS.items():
                self.assertNotEqual(getattr(t, field), value, t.task_id)
        for tid, labels in SUBSTANCE_VARIANTS.items():
            t = self.st.task(tid)
            self.assertEqual((t.split, t.family_id, t.source_group, t.template_group,
                              t.variant_group, t.same_source_of),
                             ("diag_same_source",) + labels + (labels[3],), tid)
        stmt = {tid: self.st.spec(tid).statement_text for tid in SUBSTANCE_VARIANTS}
        self.assertEqual(stmt["diag_sq_cube_01"], ": ∀ x : ZMod 9, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1")
        self.assertEqual(stmt["diag_sq_cube_02"], ": ∀ x : ZMod 7, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1")
        self.assertEqual(stmt["diag_frob_units_01"], ": ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1")
        self.assertEqual(stmt["diag_frob_units_02"], ": ∀ x : ZMod 13, x ≠ 0 → x ^ (13 - 1) = 1")
        self.assertEqual(stmt["diag_frob_consec_01"], ": ∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0")
        self.assertEqual(stmt["diag_frob_consec_02"],
                         ": ∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0")
        self.assertEqual(stmt["diag_ring_diffsq_01"], "(a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2")
        # the cube table differs from dev_sq_02's shape by one unary minus only
        self.assertEqual(self.key("diag_sq_cube_01", signed_constants=True),
                         self.key("dev_sq_02", signed_constants=True))
        self.assertEqual(self.norm_key("diag_sq_cube_02"), self.norm_key("dev_sq_02"))
        steps = {tid: [s.action_id for s in self.st.goal_graph(tid, self.acc)
                       .hidden_reference_steps()] for tid in SUBSTANCE_VARIANTS}
        self.assertEqual(steps, {"diag_sq_cube_01": ["decide_close"],
                                 "diag_sq_cube_02": ["decide_close"],
                                 "diag_frob_units_01": ["fermat_close"],
                                 "diag_frob_units_02": ["fermat_close"],
                                 "diag_frob_consec_01": ["decide_close"],
                                 "diag_frob_consec_02": ["decide_close"],
                                 "diag_ring_diffsq_01": ["ring_close"]})
        # diag_frob_consec_01..02 keep the goal graphs of the former held-out
        # tasks: the generic decide edge of every decide_close task (N = 6 and
        # N = 24) and the native_decide trap, reachable. Apart from the binding
        # and the value of the cost rule 2 ms + 1.2 ms * N^2, the edges are
        # those of dev_sq_01, the train/dev task closed by decide_close.
        gen = _load_generator()
        want = [dict(e) for e in self.st.goal_graph("dev_sq_01", self.acc).edges()]
        for e in want:
            del e["match"]
            if e["lean_basis"] == "reference":
                del e["cost_ns"]
        for tid, n, cost in (("diag_frob_consec_01", 6, 45_200_000),
                             ("diag_frob_consec_02", 24, 693_200_000)):
            g = self.st.goal_graph(tid, self.acc)
            self.assertTrue(g.reference_reachable, tid)
            self.assertEqual([(e["action_id"], dict(e["match"]), e["cost_ns"], e["lean_basis"])
                              for e in g.edges()],
                             [("decide_close", {"N": n}, cost, "reference"),
                              ("native_decide_close", {}, 3_000_000, "modeled")], tid)
            self.assertEqual(cost, gen.DECIDE_BASE_NS + gen.DECIDE_CARD2_NS * n * n, tid)
            got = [dict(e) for e in g.edges()]
            for e in got:
                del e["match"]
                if e["lean_basis"] == "reference":
                    del e["cost_ns"]
            self.assertEqual(got, want, tid)

    def test_control_families_fixed_from_structure(self):
        # ho_det: a source, a template and a variant group that no train or dev
        # task has; the hidden reference is one generic base action that a
        # train or dev reference path also uses; the goal graph follows the
        # cost rule of every task closed by that action.
        gen = _load_generator()
        trdev = [t for t in self.tasks if t.split in ("train", "dev")]
        trdev_labels = {(f, getattr(t, f)) for t in trdev
                        for f in ("family_id", "source_group", "template_group", "variant_group")}
        trdev_actions = {s.action_id for t in trdev
                         for s in self.st.goal_graph(t.task_id, self.acc).hidden_reference_steps()}
        templates = {"ring_close": self.st.goal_graph("tr_ring_01", self.acc)}
        self.assertEqual({t.family_id for t in self.st.tasks("heldout")
                          if t.family_id not in ("fam_ho_norm", "fam_ho_orbit")},
                         {fam for fam, *_ in CONTROL_FAMILIES.values()})
        for prefix, (fam, src, tpl, vg, action, ids) in CONTROL_FAMILIES.items():
            tasks = [t for t in self.tasks if t.task_id.startswith(prefix + "_")]
            self.assertEqual(sorted(t.task_id for t in tasks), list(ids), prefix)
            for t in tasks:
                self.assertEqual((t.split, t.family_id, t.source_group, t.template_group,
                                  t.variant_group), ("heldout", fam, src, tpl, vg))
                for f in ("family_id", "source_group", "template_group", "variant_group"):
                    self.assertNotIn((f, getattr(t, f)), trdev_labels, t.task_id)
                g = self.st.goal_graph(t.task_id, self.acc)
                self.assertTrue(g.reference_reachable, t.task_id)
                self.assertEqual([s.action_id for s in g.reference_path()], [action])
                self.assertIn(action, trdev_actions)
                # same edges as the train/dev task closed by this action, apart
                # from the binding and the cost rule's value
                want = [dict(e) for e in templates[action].edges()]
                got = [dict(e) for e in g.edges()]
                for e in want + got:
                    del e["match"]
                    if e["lean_basis"] == "reference":
                        del e["cost_ns"]
                self.assertEqual(got, want, t.task_id)
                ref = g.edges()[0]
                self.assertEqual((ref["match"], ref["cost_ns"]), ({}, gen.RING_NS))
        stmt = {tid: self.st.spec(tid).statement_text for tid in ("ho_det_01", "ho_det_02")}
        self.assertEqual(T.normalize_statement(stmt["ho_det_01"]),
                         "(a b c d e f g h : ℤ) : (a * d - b * c) * (e * h - f * g) = "
                         "(a * e + b * g) * (c * f + d * h) - (a * f + b * h) * (c * e + d * g)")
        self.assertEqual(stmt["ho_det_02"],
                         "(k a b c d : ℤ) : (k * a) * (k * d) - (k * b) * (k * c) = "
                         "k ^ 2 * (a * d - b * c)")

    def test_zmod_transfer_variants_are_diag_not_heldout(self):
        # The transfer-sum template over ZMod p with a symbolic start point is a
        # near neighbour of the token-pile mothers: listed as diag, never held-out.
        self.assertFalse([t.task_id for t in self.tasks if t.task_id.startswith("ho_field")])
        for tid in ("diag_piles_zmod_01", "diag_piles_zmod_02"):
            t = self.st.task(tid)
            self.assertEqual((t.split, t.family_id, t.source_group, t.template_group,
                              t.variant_group, t.same_source_of),
                             ("diag_same_source", "fam_tr_piles", "src_token_piles",
                              "tpl_transfer_sum", "vg_tr_piles", "vg_tr_piles"))
            self.assertNotEqual(t.skeleton_hash, self.st.task("tr_piles_01").skeleton_hash)
            self.assertEqual(self.key(tid), self.key("tr_piles_01"))

    def test_new_heldout_family_uses_an_unseen_map_and_invariant(self):
        trdev = [t.task_id for t in self.tasks if t.split in ("train", "dev")
                 and t.operation_id == "op_inv_closure"]

        def map_and_quantity(tid):
            g = self.st.goal_graph(tid, self.acc)
            b = g.hidden_reference_steps()[0].binding
            return _shape(b["f"]), _shape(b["Q"])

        seen_maps = {map_and_quantity(tid)[0] for tid in trdev}
        seen_quantities = {map_and_quantity(tid)[1] for tid in trdev}
        for tid in ("ho_norm_01", "ho_norm_02"):
            t = self.st.task(tid)
            self.assertEqual((t.family_id, t.source_group, t.template_group, t.operation_id),
                             ("fam_ho_norm", "src_quadratic_units", "tpl_unit_norm_form",
                              "op_inv_closure"))
            f_shape, q_shape = map_and_quantity(tid)
            self.assertNotIn(f_shape, seen_maps, tid)
            self.assertNotIn(q_shape, seen_quantities, tid)
            self.assertIsNone(T.quantity_shape(self.st.spec(tid).statement_text), tid)
        self.assertEqual(sum(t.source_group == "src_quadratic_units" for t in self.tasks), 2)

    def test_references_hidden_and_challenges_have_only_the_hole(self):
        for t in self.tasks:
            self.assertTrue(t.references_hidden)
            chal = (FIX / "tasks" / t.split / t.task_id / "Challenge.lean").read_text(encoding="utf-8")
            self.assertNotIn("@step", chal)
            self.assertEqual(chal.count("sorry"), 1)
            self.assertTrue((FIX / "hidden" / t.task_id / "Solution.lean").is_file())
        for split_dir in (FIX / "tasks").iterdir():
            for p in split_dir.rglob("*"):
                self.assertNotEqual(p.name, "Solution.lean", p)

    def test_graph_edges_marked_and_labelled(self):
        for t in self.tasks:
            data = json.loads((FIX / "sim" / f"{t.task_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(data["label"], "simulated")
            self.assertEqual(data["semantics_version"], T.SEMANTICS_VERSION)
            self.assertIsInstance(data["reference_reachable"], bool, t.task_id)
            self.assertEqual("unreachable" in data, not data["reference_reachable"], t.task_id)
            for i, e in enumerate(data["edges"]):
                self.assertIn(e["lean_basis"], ("reference", "modeled"))
                self.assertEqual(e["lean_basis"] == "reference", i in data["reference_path"],
                                 (t.task_id, i))
                self.assertIn(e["action_id"], self.st.actions(), (t.task_id, i))
            g = self.st.goal_graph(t.task_id, self.acc)
            self.assertGreater(g.min_close_cost_ns(), 0)

    def test_reachability_marks(self):
        menu = self.st.actions()
        marked = {}
        for t in self.tasks:
            g = self.st.goal_graph(t.task_id, self.acc)
            if not g.reference_reachable:
                marked[t.task_id] = g.unreachable_reason
                self.assertIn(t.split, ("heldout", "diag_same_source"), t.task_id)
        self.assertEqual(marked, UNREACHABLE)
        for t in self.tasks:
            g = self.st.goal_graph(t.task_id, self.acc)
            view = self.st.view_of(t.task_id)
            steps = g.hidden_reference_steps()
            self.assertTrue(steps, t.task_id)
            derived = [T.resolve_binding(menu.get(s.action_id), view)
                       if s.action_id in menu else None for s in steps]
            if g.reference_reachable:
                # every step is a base action whose binding the binder derives exactly
                self.assertEqual(derived, [dict(s.binding) for s in steps], t.task_id)
                run = g.run(list(g.reference_path()), seed=23, attempt_no=1)
                self.assertTrue(run.closed and all(r.applied for r in run.results), t.task_id)
            elif g.unreachable_reason == "outside_base_menu":
                self.assertEqual(g.reference_path(), (), t.task_id)
                self.assertEqual([s.action_id for s in steps], ["fermat_close"])
                self.assertNotIn("fermat_close", menu)
            else:
                self.assertTrue(all(s.action_id in menu for s in steps), t.task_id)
                self.assertIn(None, derived, t.task_id)
                # the checker still accepts the hidden reference path
                run = g.run(list(g.reference_path()), seed=23, attempt_no=1)
                self.assertTrue(run.closed and all(r.applied for r in run.results), t.task_id)

    def test_unreachable_bodies_are_not_reproducible_from_the_menu(self):
        menu = self.st.actions()
        for tid in UNREACHABLE:
            body = T.solution_body(self.st.hidden_proof(tid, self.acc))
            self.assertEqual(T.menu_renderings_equal_to(menu, self.st.view_of(tid), body), [],
                             tid)
            for a in menu.all():
                b = T.resolve_binding(a, self.st.view_of(tid))
                if b is not None:
                    rendered = menu.render_steps([T.Step(action_id=a.action_id, binding=b)])
                    self.assertNotEqual(T.normalize_statement(rendered), body, (tid, a.action_id))

    def test_contrast_mechanism_costs(self):
        def decide_cost(tid):
            g = self.st.goal_graph(tid, self.acc)
            return next(e["cost_ns"] for e in g.edges() if e["action_id"] == "decide_close")

        self.assertEqual(decide_cost("diag_frob_units_02"), 204_800_000)   # past the 80 ms deadline
        self.assertEqual(decide_cost("tr_frob_01"), 32_000_000)
        self.assertEqual(decide_cost("diag_sq_cube_01"), 99_200_000)    # never timely
        # vanishing products closed by decide: 2 ms + 1.2 ms * N^2 (N = 6 for
        # diag_frob_consec_01, N = 24 for diag_frob_consec_02); the second is
        # past the grace horizon (80 ms + 200 ms)
        self.assertEqual(decide_cost("diag_frob_consec_01"), 45_200_000)
        self.assertEqual(decide_cost("diag_frob_consec_02"), 693_200_000)
        self.assertGreater(self.st.goal_graph("diag_frob_consec_02", self.acc).min_close_cost_ns(),
                           280_000_000)
        # diag_frob_units closes only through the generic decide edge (modeled cost).
        self.assertEqual(self.st.goal_graph("diag_frob_units_01", self.acc).min_close_cost_ns(),
                         60_800_000)
        self.assertEqual(self.st.goal_graph("diag_piles_zmod_01", self.acc).min_close_cost_ns(),
                         22_000_000)
        self.assertEqual(self.st.goal_graph("ho_det_01", self.acc).min_close_cost_ns(), 5_000_000)


class DocumentedRelationsTests(unittest.TestCase):
    """Integer arithmetic behind the relations between families that
    fixtures/README.md states. No Lean is involved; each polynomial identity is
    checked at more points than its degree, which proves it."""

    def setUp(self):
        gen = _load_generator()
        self.args = {row[0]: row[9] for row in gen.TASKS}   # task_id -> builder arguments
        self.st = T.FixtureStore(FIX)

    def text(self, tid):
        return self.st.spec(tid).statement_text

    def test_zmod6_vanishing_product_restates_tr_frob(self):
        # diag_frob_consec_01: with y = x + 1, x * (x + 1) * (x + 2) = y ^ 3 - y,
        # and x -> x + 1 permutes ZMod 6, so the statement says y ^ 3 = y on
        # ZMod 6: y ^ p = y for p = 2 and for p = 3, combined.
        self.assertEqual(self.args["diag_frob_consec_01"], (6, 3))
        for x in range(-10, 11):
            self.assertEqual(x * (x + 1) * (x + 2), (x + 1) ** 3 - (x + 1))
        self.assertEqual(sorted((x + 1) % 6 for x in range(6)), list(range(6)))
        for p in (2, 3, 6):
            self.assertTrue(all((y ** 3 - y) % p == 0 for y in range(p)), p)
        for p in (2, 3):
            self.assertTrue(all((y ** p - y) % p == 0 for y in range(p)), p)

    def test_zmod24_vanishing_product_says_units_square_to_one(self):
        # diag_frob_consec_02 (formerly ho_consec_02):
        # x (x + 1) (x + 2) (x + 3) + 1 = (x ^ 2 + 3 x + 1) ^ 2, and
        # x -> x ^ 2 + 3 x + 1 maps ZMod 24 onto exactly its 8 units, so the
        # statement says that every unit of ZMod 24 squares to 1.
        gen = _load_generator()
        self.assertEqual(self.args["diag_frob_consec_02"], (24, 4))
        self.assertEqual(self.text("diag_frob_consec_02"),
                         ": ∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0")
        for x in range(-10, 11):
            self.assertEqual(x * (x + 1) * (x + 2) * (x + 3) + 1, (x * x + 3 * x + 1) ** 2)
        units = {u for u in range(24) if math.gcd(u, 24) == 1}
        self.assertEqual(units, {1, 5, 7, 11, 13, 17, 19, 23})
        self.assertEqual({(x * x + 3 * x + 1) % 24 for x in range(24)}, units)
        self.assertTrue(all(u * u % 24 == 1 for u in units))
        self.assertTrue(all(x * (x + 1) * (x + 2) * (x + 3) % 24 == 0 for x in range(24)))
        # The factor (x + 1) ^ 3 - (x + 1) = x (x + 1) (x + 2): the product
        # has diag_frob_consec_01's product as a factor (the two statements
        # are over different rings, ZMod 24 and ZMod 6).
        for x in range(-10, 11):
            self.assertEqual(x * (x + 1) * (x + 2) * (x + 3), ((x + 1) ** 3 - (x + 1)) * (x + 3))
        self.assertIn("x * (x + 1) * (x + 2) = 0", self.text("diag_frob_consec_01"))
        # Chinese remainder theorem: ZMod 24 is ZMod 3 x ZMod 8, a unit is a pair of
        # units, and it squares to 1 exactly when both halves do.
        self.assertEqual((math.gcd(3, 8), 3 * 8), (1, 24))
        for u in range(24):
            self.assertEqual(u in units, u % 3 != 0 and u % 2 == 1, u)
            self.assertEqual(u * u % 24 == 1, u * u % 3 == 1 and u * u % 8 == 1, u)
        # The mod-3 half is Fermat's little theorem for 3 in its units form:
        # diag_frob_units' template at p = 3.
        self.assertEqual(gen.tpl_pow_pred_one(7), ("", self.text("diag_frob_units_01")))
        self.assertEqual(gen.tpl_pow_pred_one(3), ("", ": ∀ x : ZMod 3, x ≠ 0 → x ^ (3 - 1) = 1"))
        self.assertTrue(all(x ** (3 - 1) % 3 == 1 for x in range(1, 3)))
        # The mod-8 half is the odd rows of dev_sq_02's table: the squares in
        # ZMod 8 are 0, 1 and 4, every odd square is 1, and the units of ZMod 8
        # are the odd residues.
        self.assertEqual(self.args["dev_sq_02"], (8, (0, 1, 4)))
        self.assertIn("x ^ 2 = 0 ∨ x ^ 2 = 1 ∨ x ^ 2 = 4", self.text("dev_sq_02"))
        self.assertEqual({x * x % 8 for x in range(8)}, {0, 1, 4})
        self.assertEqual({x for x in range(8) if math.gcd(x, 8) == 1}, {1, 3, 5, 7})
        self.assertTrue(all(x * x % 8 == 1 for x in range(1, 8, 2)))

    def test_zmod7_cube_residues_restate_tr_frob(self):
        # diag_sq_cube_02: in the field ZMod 7, x ^ 3 ∈ {0, 1, -1} for every x
        # is equivalent to x ^ 7 = x, because x (x ^ 3 - 1) (x ^ 3 + 1) =
        # x ^ 7 - x and a field has no zero divisors: diag_sq_cube_02 is also
        # tr_frob_02 factored.
        self.assertEqual((self.args["diag_sq_cube_02"], self.args["tr_frob_02"]), ((7,), (7,)))
        self.assertEqual(self.text("diag_sq_cube_02"),
                         ": ∀ x : ZMod 7, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1")
        self.assertEqual(self.text("tr_frob_02"), ": ∀ x : ZMod 7, x ^ 7 = x")
        for x in range(-10, 11):          # 21 points for a polynomial of degree 7
            self.assertEqual(x * (x ** 3 - 1) * (x ** 3 + 1), x ** 7 - x)
        # ZMod 7 has no zero divisors, so at every x the product vanishes
        # exactly when a factor does, and the two statements agree there
        self.assertTrue(all((a * b % 7 == 0) == (a == 0 or b == 0)
                            for a in range(7) for b in range(7)))
        for x in range(7):
            cube = x ** 3 % 7
            self.assertEqual(cube in (0, 1, 7 - 1), (x ** 7 - x) % 7 == 0, x)
            self.assertEqual(x * (x ** 3 - 1) * (x ** 3 + 1) % 7 == 0,
                             x == 0 or cube == 1 or cube == 7 - 1, x)
            self.assertIn(cube, (0, 1, 7 - 1))        # -1 is 6 in ZMod 7
            self.assertEqual(x ** 7 % 7, x)

    def test_norm_step_multiplies_by_a_unit_of_norm_one(self):
        # ho_norm: (x, y) stands for x + y√d. One step is multiplication by
        # a + b√d, whose norm a ^ 2 - d b ^ 2 is 1, and the norm
        # N(x + y√d) = x ^ 2 - d y ^ 2 is multiplicative: a + b√d lies in the
        # kernel of the multiplicative norm, as the steps of tr_affine, tr_piles
        # and dev_walk translate by an element of the kernel of a linear invariant.
        def times(u, v, d):
            return (u[0] * v[0] + d * u[1] * v[1], u[0] * v[1] + u[1] * v[0])

        def norm(u, d):
            return u[0] * u[0] - d * u[1] * u[1]

        for tid in ("ho_norm_01", "ho_norm_02"):
            d, a, b = self.args[tid]
            self.assertIn(f"({a} * p.1 + {d * b} * p.2, {b} * p.1 + {a} * p.2)", self.text(tid))
            self.assertEqual(norm((a, b), d), 1, tid)
            self.assertEqual(times((a, b), (a, -b), d), (1, 0), tid)    # a unit: a - b√d
            for x in range(-4, 5):
                for y in range(-4, 5):
                    step = (a * x + d * b * y, b * x + a * y)
                    self.assertEqual(times((a, b), (x, y), d), step)
                    for s in range(-2, 3):
                        for t in range(-2, 3):
                            self.assertEqual(norm(times((s, t), (x, y), d), d),
                                             norm((s, t), d) * norm((x, y), d))
                    self.assertEqual(norm(step, d), norm((x, y), d))

    def test_norm_form_invariance_is_determinant_multiplicativity(self):
        # ho_norm: the pair (x, y) stands for the matrix [[x, d y], [y, x]], of
        # determinant x ^ 2 - d y ^ 2, and one step multiplies it by
        # [[a, d b], [b, a]], of determinant a ^ 2 - d b ^ 2 = 1. The invariance
        # is det(A) det(B) = det(AB), which ho_det_01 states for 2 x 2 matrices.
        def mat(x, y, d):
            return ((x, d * y), (y, x))

        def mul(m, n):
            return tuple(tuple(sum(m[i][k] * n[k][j] for k in range(2)) for j in range(2))
                         for i in range(2))

        def det(m):
            return m[0][0] * m[1][1] - m[0][1] * m[1][0]

        for tid in ("ho_norm_01", "ho_norm_02"):
            d, a, b = self.args[tid]
            self.assertIn(f"({a} * p.1 + {d * b} * p.2, {b} * p.1 + {a} * p.2)", self.text(tid))
            self.assertIn(f"x ^ 2 - {d} * y ^ 2", self.text(tid))
            self.assertEqual(det(mat(a, b, d)), 1, tid)
            for x in range(-4, 5):
                for y in range(-4, 5):
                    step = (a * x + d * b * y, b * x + a * y)
                    self.assertEqual(mul(mat(a, b, d), mat(x, y, d)), mat(step[0], step[1], d))
                    self.assertEqual(det(mat(x, y, d)), x * x - d * y * y)
                    self.assertEqual(det(mat(step[0], step[1], d)), det(mat(x, y, d)))

    def test_invariant_families_translate_by_a_kernel_element(self):
        # tr_affine adds c with m | c, tr_piles adds (k, -k) and dev_walk adds
        # (s, s): each step is a translation by an element of the kernel of the
        # conserved linear quantity (y % m, p.1 + p.2, p.1 - p.2). dev_walk is
        # tr_piles conjugated by the sign change (p1, p2) -> (p1, -p2).
        for tid in ("tr_affine_01", "tr_affine_02", "tr_affine_03"):
            m, c = self.args[tid]
            self.assertIn(f"(fun y : ℕ => y + {c})", self.text(tid))
            self.assertEqual(c % m, 0, tid)
        for tid in ("tr_piles_01", "tr_piles_02", "tr_piles_03"):
            k = self.args[tid][0]
            self.assertIn(f"(p.1 + {k}, p.2 - {k}))^[n]", self.text(tid))
            self.assertIn(").1 +\n", self.text(tid))

        def flip(p):
            return (p[0], -p[1])

        for tid in ("dev_walk_01", "dev_walk_02"):
            s = self.args[tid][0]
            self.assertIn(f"(p.1 + {s}, p.2 + {s}))^[n]", self.text(tid))
            self.assertIn(").1 -\n", self.text(tid))
            for p in [(x, y) for x in range(-3, 4) for y in range(-3, 4)]:
                walked = (flip(p)[0] + s, flip(p)[1] + s)
                self.assertEqual(flip(walked), (p[0] + s, p[1] - s))         # a tr_piles step
                self.assertEqual(flip(p)[0] - flip(p)[1], p[0] + p[1])       # its quantity


class LeanCheckTests(LFC.SyntheticProject):
    """The catalog field lean_check and the lean_check line of every Lean
    file, against what the Lean workflow does with each task. The helper's
    check step runs here on a synthetic Lake project with the launch replaced
    by a stub (LFC.SyntheticProject: no process starts); the workflow's
    direct-compile step is read as text."""

    def setUp(self):
        super().setUp()
        self.tasks = T.FixtureStore(FIX).tasks()
        self.by_value = {v: sorted(t.task_id for t in self.tasks if t.lean_check == v)
                         for v in S.LEAN_CHECKS}

    def test_allowed_values(self):
        self.assertEqual(S.LEAN_CHECKS, ("verifier_and_direct", "direct_only"))
        self.assertEqual({v: len(ids) for v, ids in self.by_value.items()},
                         {"verifier_and_direct": 28, "direct_only": 6})
        self.assertEqual(sum(len(ids) for ids in self.by_value.values()), len(self.tasks))
        # train and dev references are always reachable, so always sent
        self.assertTrue(all(t.lean_check == "verifier_and_direct" for t in self.tasks
                            if t.split in ("train", "dev")))
        # the field names checks, not a state: a status word is no value of it
        row = json.loads((FIX / "catalog.json").read_text(encoding="utf-8"))[0]
        S.Task.from_dict(row)
        for bad in ("checked", "unchecked", "none", "lake_build", "", None):
            with self.assertRaises(S.SchemaError):
                S.Task.from_dict({**row, "lean_check": bad})
        with self.assertRaises(S.SchemaError):
            S.Task.from_dict({k: v for k, v in row.items() if k != "lean_check"})

    def test_catalog_values_equal_what_the_helper_sends_and_does_not_send(self):
        code, out, err, launched = self.check("--only", ",".join(t.task_id for t in self.tasks))
        self.assertEqual((code, err), (LFC.H.EXIT_OK, ""), out)
        rep = self.report()
        sent = [r for r in rep["rows"] if r["case"] == "reference"]
        not_sent = {r["task_id"]: r["reason"] for r in rep["not_sent"]}
        self.assertEqual(self.by_value["verifier_and_direct"], sorted(r["task_id"] for r in sent))
        self.assertEqual(self.by_value["direct_only"], sorted(not_sent))
        # every reference that is sent passes the fixed-menu precheck and
        # reaches the launch (here the stub) twice; a task that is not sent
        # reaches it never
        self.assertEqual(launched, 2 * len(sent))
        for r in sent:
            self.assertEqual((r["verdict"], r["evidence_label"], r["recheck_label"]),
                             ("accept", "lean_kernel", "lean_recheck"), r["task_id"])
        # the reason codes stay in the goal graphs; the catalog does not repeat them
        self.assertEqual(not_sent, UNREACHABLE)
        for row in json.loads((FIX / "catalog.json").read_text(encoding="utf-8")):
            self.assertFalse(set(T.UNREACHABLE_REASONS) & {v for v in row.values()
                                                           if isinstance(v, str)}, row["task_id"])

    def test_no_task_view_carries_the_field(self):
        # The values follow the hidden reachability mark of the goal graphs,
        # so routers and proposers, which see a TaskView only, must not get
        # them: neither the field, nor a value, nor a reason code.
        store = T.FixtureStore(FIX)
        for t in self.tasks:
            view = json.dumps(store.view_of(t.task_id).to_dict(), ensure_ascii=False)
            for word in ("lean_check",) + S.LEAN_CHECKS + T.UNREACHABLE_REASONS:
                self.assertNotIn(word, view, (t.task_id, word))

    def test_every_task_has_a_hidden_reference_for_the_direct_step(self):
        # Both values include the direct compile: the workflow's direct step
        # takes every fixtures/hidden/<task>/Solution.lean, and the catalog
        # lists exactly those tasks.
        ids = sorted(t.task_id for t in self.tasks)
        self.assertEqual(sorted(p.parent.name for p in (FIX / "hidden").glob("*/Solution.lean")),
                         ids)
        self.assertEqual(sorted(p.name for p in (FIX / "hidden").iterdir()), ids)
        workflow = (REPO / ".github" / "workflows" / "lean.yml").read_text(encoding="utf-8")
        self.assertIn('find "$GITHUB_WORKSPACE/fixtures/hidden" -mindepth 2 -maxdepth 2 '
                      '-name Solution.lean -print0', workflow)
        self.assertIn('lake env lean "$1"', workflow)

    def test_lean_check_lines_follow_the_catalog(self):
        gen = _load_generator()

        def first_line(path):
            return path.read_text(encoding="utf-8").split("\n", 1)[0]

        challenge = f"{T.LEAN_CHECK_PREFIX} {gen.CHALLENGE_CHECK[0]} ({gen.CHALLENGE_CHECK[1]})"
        for t in self.tasks:
            self.assertEqual(first_line(FIX / "hidden" / t.task_id / "Solution.lean"),
                             f"{T.LEAN_CHECK_PREFIX} {t.lean_check} "
                             f"({gen.SOLUTION_NOTE[t.lean_check]})", t.task_id)
            # one line for every challenge: it does not show the task's value
            self.assertEqual(first_line(FIX / "tasks" / t.split / t.task_id / "Challenge.lean"),
                             challenge, t.task_id)
        self.assertNotIn(gen.CHALLENGE_CHECK[0], S.LEAN_CHECKS)
        for name in ("RsiLean/Common.lean", "lakefile.lean"):
            self.assertTrue(first_line(FIX / "lean" / name)
                            .startswith(T.LEAN_CHECK_PREFIX + " lake_build ("), name)
        # a lean_check line names a mechanism; it states no outcome of a run
        for p in sorted(FIX.rglob("*.lean")):
            self.assertNotRegex(first_line(p), r"(?i)\b(?:un)?(?:checked|verified)\b|\bpassed\b",
                                p)


class FileHygieneTests(unittest.TestCase):
    def test_utf8_lf_no_bom(self):
        for p in sorted(FIX.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.name == ".gitkeep":
                continue
            data = p.read_bytes()
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"), p)
            self.assertNotIn(b"\r", data, p)
            self.assertTrue(data.endswith(b"\n"), p)
            data.decode("utf-8")

    def test_lean_files_start_with_the_lean_check_line(self):
        files = sorted(FIX.rglob("*.lean"))
        self.assertGreaterEqual(len(files), 34 * 2 + 2)
        for p in files:
            self.assertTrue(p.read_text(encoding="utf-8").startswith(T.LEAN_CHECK_PREFIX + " "), p)

    def test_no_local_paths_in_fixtures(self):
        for p in sorted(FIX.rglob("*")):
            if p.is_file() and p.suffix in (".json", ".lean", ".md", ".py"):
                text = p.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"[A-Za-z]:[\\/]", p)
                self.assertNotIn("/home/", text, p)
                self.assertNotIn("/Users/", text, p)


if __name__ == "__main__":
    unittest.main()
