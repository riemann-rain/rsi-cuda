"""Tests for rsi.theorem: normalisation, features, binder, menu, goal graphs,
reachability marks, hidden access, splits, structural near neighbours, the
same-source registry, contamination, answer reuse and Lean consistency.

Graphs and tasks built inside these tests are synthetic test inputs (labelled
so); they never enter fixtures/. Every outcome here is simulated.
"""

import contextlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import schema as S
from rsi import theorem as T

REPO = Path(__file__).resolve().parents[1]
FIX = REPO / "fixtures"
BUCKET = json.loads((REPO / "configs" / "stage1.json").read_text(encoding="utf-8"))[
    "routers"]["bucket_features"]
FERMAT_TEMPLATE = ("intro x hx\nhaveI : Fact (Nat.Prime {p}) := ⟨by norm_num⟩\n"
                   "exact ZMod.pow_card_sub_one_eq_one hx")
# Statement shape of the former held-out family (the transfer-sum template over
# ZMod p with a symbolic start point), kept here as a synthetic test input.
OLD_FIELD_SHAPE = ("(n : ℕ) (x y : ZMod 5) :\n"
                   "    ((fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2))^[n] (x, y)).1 +\n"
                   "      ((fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2))^[n] (x, y)).2 = x + y")
# The same statement with the constants' signs flipped, or with one addition
# commuted (synthetic test inputs).
FIELD_STEP = "(p.1 + 2, p.2 - 2)"
FIELD_VARIANTS = {"sign_flipped": "(p.1 - 2, p.2 + 2)", "commuted": "(2 + p.1, p.2 - 2)"}
OLD_FIELD_LABELS = {"family_id": "fam_ho_field", "source_group": "src_field_iteration",
                    "template_group": "tpl_zmod_shift_sum", "variant_group": "vg_ho_field"}
OLD_CUBE_LABELS = {"family_id": "fam_ho_cube", "source_group": "src_cube_residue",
                   "template_group": "tpl_cube_residues", "variant_group": "vg_ho_cube"}
# Former held-out labels of diag_frob_units_01..02 and diag_ring_diffsq_01.
OLD_FROB_LABELS = {"family_id": "fam_ho_frob", "source_group": "src_fermat_little",
                   "template_group": "tpl_pow_pred_one", "variant_group": "vg_ho_frob"}
OLD_RING_LABELS = {"family_id": "fam_ho_ring", "source_group": "src_factoring",
                   "template_group": "tpl_diff_squares", "variant_group": "vg_ho_ring"}
# Held-out labels of diag_frob_consec_01..02 when they were ho_consec_01..02.
OLD_CONSEC_LABELS = {"family_id": "fam_ho_consec", "source_group": "src_consecutive_product",
                     "template_group": "tpl_vanishing_product", "variant_group": "vg_ho_consec"}
PILES = ["tr_piles_01", "tr_piles_02", "tr_piles_03"]
DIAG_PILES = ["diag_piles_01", "diag_piles_02", "diag_piles_zmod_01", "diag_piles_zmod_02"]
DIAG_CUBES = ["diag_sq_cube_01", "diag_sq_cube_02"]
DIAG_FROBS = ["diag_frob_units_01", "diag_frob_units_02"]
DIAG_CONSECS = ["diag_frob_consec_01", "diag_frob_consec_02"]
# A held-out task whose reference path is one generic step (ring_close). Tests
# put synthetic statements into its Challenge.lean; the statement comparisons
# read only the statement.
HELDOUT_SLOT = "ho_det_02"


def _store():
    return T.FixtureStore(FIX)


def _load_generator():
    spec = importlib.util.spec_from_file_location("rsi_fixture_generator",
                                                  FIX / "_gen" / "generate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _synthetic_graph(**over):
    data = {
        "task_id": "synthetic_t", "semantics_version": T.SEMANTICS_VERSION,
        "label": "synthetic", "start": "g0",
        "states": {"g0": {"kind": "open"}, "g1": {"kind": "open_inv"},
                   "gc": {"kind": "closed"}, "gs": {"kind": "stuck"}},
        "inapplicable_cost_ns": 3,
        "edges": [
            {"from": "g0", "action_id": "a", "match": {"q": "mod"}, "to": "g1", "cost_ns": 10},
            {"from": "g1", "action_id": "b", "match": {}, "to": "gc", "cost_ns": 20},
            {"from": "g0", "action_id": "s", "match": {}, "to": "gs", "cost_ns": 5},
            {"from": "g0", "action_id": "t", "match": {}, "to": "gc", "cost_ns": 1,
             "checker_rejects": True},
            {"from": "g0", "action_id": "c", "match": {}, "to": "gc", "cost_ns": 100,
             "success_mod": {"mod": 10, "residue": 0}},
        ],
        "reference_path": [0, 1],
    }
    data.update(over)
    return T.GoalGraph(data)


def _outside_mark(**step_over):
    step = {"action_id": "hidden_close", "binding": {"p": 7}, "in_base_menu": False,
            "kind": "close", "lean_template": "exact hidden_lemma {p}"}
    step.update(step_over)
    return {"reason": "outside_base_menu", "note": "synthetic", "steps": [step]}


def _step(a, **b):
    return S.Step(action_id=a, binding=b)


def _copy_fixtures(tmp):
    root = Path(tmp) / "fixtures"
    shutil.copytree(FIX, root)
    return root


def _write_json(path, data):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class NormalisationTests(unittest.TestCase):
    def test_normalize_drops_comments_and_whitespace(self):
        text = "(n : ℕ) :  -- a comment\n    n  +  0 = n"
        self.assertEqual(T.normalize_statement(text), "(n : ℕ) : n + 0 = n")
        self.assertEqual(T.statement_hash(text), T.statement_hash("(n : ℕ) : n + 0 = n"))

    def test_skeleton_renames_binders_and_numerals_keeps_projections(self):
        sk = T.skeleton("(n x : ℕ) :\n ((fun y : ℕ => y + 6)^[n] x) % 3 = x % 3")
        self.assertEqual(sk, "(v0 v1 : ℕ) : ((fun v2 : ℕ => v2 + #)^[v0] v1) % # = v1 % #")
        sk2 = T.skeleton("(n : ℕ) : ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3))^[n] (5, 7)).1 = 5")
        self.assertIn("v1.1 + #", sk2)
        self.assertIn("v1.2 - #", sk2)
        self.assertEqual(T.skeleton(": ∀ x : ZMod 9, x ^ 3 = -1"), ": ∀ v0 : ZMod #, v0 ^ # = -#")

    def test_same_template_variants_share_skeleton_only(self):
        st = _store()
        a, d = st.task("tr_affine_01"), st.task("diag_affine_01")
        self.assertEqual(a.skeleton_hash, d.skeleton_hash)
        self.assertNotEqual(a.statement_hash, d.statement_hash)
        self.assertNotEqual(a.theorem_fingerprint, d.theorem_fingerprint)

    def test_fingerprint_depends_on_decls_and_imports(self):
        f1 = T.theorem_fingerprint("(n : ℕ) : n = n", "", ["Mathlib"])
        self.assertNotEqual(f1, T.theorem_fingerprint("(n : ℕ) : n = n", "def d := 1", ["Mathlib"]))
        self.assertNotEqual(f1, T.theorem_fingerprint("(n : ℕ) : n = n", "", ["Other"]))
        self.assertEqual(f1, T.theorem_fingerprint("(n : ℕ) :\n  n = n", "", ["Mathlib"]))


class StructureSkeletonTests(unittest.TestCase):
    """The statement key of the hard near-neighbour flag (synthetic statements)."""

    def setUp(self):
        self.piles = _store().spec("tr_piles_01").statement_text

    def test_old_heldout_shape_equals_its_training_template(self):
        # Carrier changed (ℤ -> ZMod 5) and a symbolic start point instead of
        # constants: a near neighbour, although the raw skeletons differ.
        self.assertNotEqual(T.skeleton(OLD_FIELD_SHAPE), T.skeleton(self.piles))
        self.assertEqual(T.structure_skeleton(OLD_FIELD_SHAPE), T.structure_skeleton(self.piles))
        self.assertEqual(T.structure_skeleton(self.piles),
                         "((fun b0 : τ × τ => (b0.1 + α, b0.2 - α))^[α] (α, α)).1 + "
                         "((fun b0 : τ × τ => (b0.1 + α, b0.2 - α))^[α] (α, α)).2 = α + α")

    def test_pairs_helper_flags_and_passes(self):
        ref = {"tr_piles_01": (self.piles, "")}
        self.assertEqual(T.near_neighbor_pairs({"syn_old": (OLD_FIELD_SHAPE, "")}, ref),
                         [{"heldout": "syn_old", "with": ["tr_piles_01"]}])
        norm = _store().spec("ho_norm_01").statement_text
        self.assertEqual(T.near_neighbor_pairs({"ho_norm_01": (norm, "")}, ref), [])

    def test_quantified_binder_and_def_inlining(self):
        self.assertEqual(T.structure_skeleton(": ∀ x : ZMod 5, x ^ 5 = x"),
                         T.structure_skeleton("(x : ZMod 7) : x ^ 7 = x"))
        lam = "(n : ℕ) (v : ℤ × ℤ) : ((fun w : ℤ × ℤ => (w.2, w.1))^[n] v).1 = v.1"
        named = "(n : ℕ) (v : ℤ × ℤ) : (swap2^[n] v).1 = v.1"
        decl = "def swap2 (v : ℤ × ℤ) : ℤ × ℤ :=\n  (v.2, v.1)"
        self.assertEqual(T.structure_skeleton(named, decl), T.structure_skeleton(lam))
        self.assertNotEqual(T.structure_skeleton(named), T.structure_skeleton(lam))

    def test_bracketed_and_mixed_forall_binders(self):
        # A ∀ head with bracketed groups ((x : T), {x : T}, ⦃x : T⦄,
        # [inst : C]), several groups, or groups mixed with plain names has
        # the shape of the plain form and of the leading-binder form.
        frob = "α ^ α = α"
        for text in (": ∀ x : ZMod 5, x ^ 5 = x", ": ∀ (x : ZMod 5), x ^ 5 = x",
                     ": ∀ {x : ZMod 5}, x ^ 5 = x", ": ∀ ⦃x : ZMod 5⦄, x ^ 5 = x",
                     ": ∀ x, x ^ 5 = x", ": ∀ (x), x ^ 5 = x", "(x : ZMod 5) : x ^ 5 = x",
                     ": ∀ (p : ℕ) [Fact (Nat.Prime p)] (x : ZMod p), x ^ p = x"):
            self.assertEqual(T.structure_skeleton(text), frob, text)
        units = T.structure_skeleton(": ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1")
        self.assertEqual(units, "α ≠ α → α ^ (α - α) = α")
        for text in (": ∀ (x : ZMod 7) (hx : x ≠ 0), x ^ (7 - 1) = 1",
                     ": ∀ x (hx : x ≠ (0 : ZMod 7)), x ^ (7 - 1) = 1",
                     ": ∀ (x : ZMod 7), ∀ hx : x ≠ 0, x ^ (7 - 1) = 1",
                     "(x : ZMod 7) : ∀ (hx : x ≠ 0), x ^ (7 - 1) = 1"):
            self.assertEqual(T.structure_skeleton(text), units, text)
        diffsq = T.structure_skeleton("(a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2")
        for text in (": ∀ a b : ℤ, (a - b) * (a + b) = a ^ 2 - b ^ 2",
                     ": ∀ (a b : ℤ), (a - b) * (a + b) = a ^ 2 - b ^ 2",
                     ": ∀ (a : ℤ) (b : ℤ), (a - b) * (a + b) = a ^ 2 - b ^ 2",
                     ": ∀ (a : ℤ) {b : ℤ}, (a - b) * (a + b) = a ^ 2 - b ^ 2"):
            self.assertEqual(T.structure_skeleton(text), diffsq, text)
        # An instance-implicit binder binds no variable and adds no premise,
        # named or anonymous, in a ∀ head or among the leading binders.
        for text in (": ∀ [inst : Fact (Nat.Prime 7)] (x : ZMod 7), x ≠ 0 → x ^ (7 - 1) = 1",
                     ": ∀ [Fact (Nat.Prime 7)] (x : ZMod 7), x ≠ 0 → x ^ (7 - 1) = 1",
                     "[inst : Fact (Nat.Prime 7)] : ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1",
                     "[Fact (Nat.Prime 7)] (x : ZMod 7) (hx : x ≠ 0) : x ^ (7 - 1) = 1"):
            self.assertEqual(T.structure_skeleton(text), units, text)
        # Other binder syntax keeps the ∀ in the conclusion.
        for text in (": ∀ ε > 0, ε = ε", ": ∀ (x : ZMod 5) : ZMod 5, x = x"):
            self.assertIn("∀", T.structure_skeleton(text), text)

    def test_lean_identifier_rules(self):
        # Names follow Lean 4's identifier rules: a letter, '_' or a
        # letter-like character first (Greek except λ, Π and Σ; the letter-like
        # symbols; the mathematical script, double-struck and Fraktur letters),
        # then also ASCII digits, ', !, ? and subscripts.
        ident = T._IDENT_RE.fullmatch
        for name in ("x", "_x", "x'", "x!", "x?", "x₁", "xₐ", "xᵢ", "ε", "α₂", "Ωx", "ℓ",
                     "ℤ", "𝔽", "ϊ", "ἀ", "h₁'", "Nat"):
            self.assertIsNotNone(ident(name), name)
        for name in ("λ", "Π", "Σ", "xλ", "₁x", "1x", "'x", "!x", "x-y", "x.y", "∀x"):
            self.assertIsNone(ident(name), name)
        # Every such name is one variable of the statement ...
        frob = T.structure_skeleton(": ∀ x : ZMod 5, x ^ 5 = x")
        for text in (": ∀ x₁ : ZMod 5, x₁ ^ 5 = x₁", ": ∀ ε : ZMod 5, ε ^ 5 = ε",
                     ": ∀ ℓ : ZMod 5, ℓ ^ 5 = ℓ", "(xₐ : ZMod 5) : xₐ ^ 5 = xₐ",
                     "(y? : ZMod 5) : y? ^ 5 = y?", "(α : ZMod 5) : α ^ 5 = α",
                     "(τ : ZMod 5) : τ ^ 5 = τ"):
            self.assertEqual(T.structure_skeleton(text), frob, text)
        ring = T.structure_skeleton("(a b : ℤ) : (a + b) ^ 2 = a ^ 2 + 2 * a * b + b ^ 2")
        self.assertEqual(T.structure_skeleton(
            "(a! b! : ℤ) : (a! + b!) ^ 2 = a! ^ 2 + 2 * a! * b! + b! ^ 2"), ring)
        # ... a hypothesis name with ' or a subscript is still a hypothesis
        # name, and a numeral inside a name is not a numeral.
        self.assertEqual(T.structure_skeleton("(p : ℕ) (hp' : Nat.Prime p) : p = p"),
                         "Nat.Prime α → α = α")
        self.assertEqual(T.structure_skeleton("(p : ℕ) (h₁ : Nat.Prime p) : p = p"),
                         "Nat.Prime α → α = α")
        self.assertEqual(T.structure_skeleton("(x₂ y₁₀ : ℤ) : x₂ + y₁₀ = 2"), "α + α = α")
        # Carriers keep their treatment although ℕ, ℤ, ℚ, ℝ and ℂ are
        # letter-like: as whole names they are the carrier symbol τ.
        self.assertEqual(T.structure_skeleton("(n : ℕ) (z : ℤ) (q : ℚ) : (n : ℤ) = z"),
                         "α = α")
        self.assertEqual(T.structure_skeleton("(τ x : ℤ) : (x : ℤ) = τ"), "α = α")
        self.assertEqual(T.structure_skeleton(": ∀ f : ℕ → ℤ, f = f"), "α = α")
        self.assertEqual(T.structure_skeleton(
            "(n : ℕ) : ((fun p : ℤ × ℤ => (p.1 + 1, p.2))^[n] (0, 0)).1 = n"),
            "((fun b0 : τ × τ => (b0.1 + α, b0.2))^[α] (α, α)).1 = α")

    def test_hypotheses_kept_and_signs_kept_unless_asked(self):
        self.assertEqual(T.structure_skeleton("(x : ZMod 7) (hx : x ≠ 0) : x ^ 6 = 1"),
                         "α ≠ α → α ^ α = α")
        self.assertEqual(T.structure_skeleton(": ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1"),
                         "α ≠ α → α ^ (α - α) = α")
        cube, square = ": ∀ x : ZMod 9, x ^ 3 = 0 ∨ x ^ 3 = -1", ": ∀ x : ZMod 4, x ^ 2 = 0 ∨ x ^ 2 = 1"
        self.assertNotEqual(T.structure_skeleton(cube), T.structure_skeleton(square))
        self.assertEqual(T.structure_skeleton(cube, signed_constants=True),
                         T.structure_skeleton(square, signed_constants=True))


class NormalizedStructureTests(unittest.TestCase):
    """The key of the normalised near-neighbour check (synthetic statements)."""

    def setUp(self):
        self.piles = _store().spec("tr_piles_01").statement_text

    def key(self, text, decl="", fold=True):
        return T.normalized_structure_skeleton(text, decl, fold_numerals=fold)

    def test_sign_flipped_and_commuted_template_matches_its_mother(self):
        for name, step in FIELD_VARIANTS.items():
            variant = OLD_FIELD_SHAPE.replace(FIELD_STEP, step)
            self.assertNotEqual(variant, OLD_FIELD_SHAPE, name)
            # the plain and sign-insensitive structure keys miss the variant ...
            self.assertNotEqual(T.structure_skeleton(variant), T.structure_skeleton(self.piles))
            self.assertNotEqual(T.structure_skeleton(variant, signed_constants=True),
                                T.structure_skeleton(self.piles, signed_constants=True))
            # ... the normalised key without numeral folding does not. Folding
            # turns tr_piles' constant sum (5 : ℤ) + 7 into one numeral while
            # the variant's x + y stays a sum, so only the unfolded keys agree;
            # the normalised comparison compares both keys
            self.assertEqual(self.key(variant, fold=False), self.key(self.piles, fold=False), name)
            self.assertNotEqual(self.key(variant), self.key(self.piles), name)
            self.assertEqual(T.near_neighbor_pairs({"syn_v": (variant, "")},
                                                   {"tr_piles_01": (self.piles, "")},
                                                   normalized=True),
                             [{"heldout": "syn_v", "with": ["tr_piles_01"]}])
        self.assertEqual(self.key(OLD_FIELD_SHAPE, fold=False), self.key(self.piles, fold=False))

    def test_numeral_expressions_fold_into_one_numeral(self):
        # Every subexpression built only from numerals and the operators +, -,
        # *, /, %, ^ and unary minus is one numeral, as a single numeral is;
        # numeral terms of a sum and numeral factors of a product merge.
        same = [("x ^ (11 - 1)", "x ^ 10"), ("x ^ (2 * 5)", "x ^ 10"),
                ("x ^ (2 ^ 3 + 2)", "x ^ 10"), ("x % (9 / 3)", "x % 3"),
                ("x * -(2 * 3)", "x * 6"), ("x + 2 + 3", "x + 5"), ("3 + x + 2", "x + (2 + 3)"),
                ("2 * x * 3", "6 * x"), ("(x : ℤ) : x ^ (11 - 1) = 1", "(x : ℤ) : x ^ 10 = 1")]
        for a, b in same:
            self.assertEqual(self.key(a), self.key(b), (a, b))
        # without folding, x ^ (11 - 1) keeps its own key
        self.assertNotEqual(self.key("x ^ (11 - 1)", fold=False), self.key("x ^ 10", fold=False))
        # a subexpression with a variable in it is not folded
        differ = [("x ^ y", "x ^ 10"), ("x ^ (y - 1)", "x ^ (11 - 1)"), ("x + y", "x + 5"),
                  ("x * y * 3", "x * 6"), ("x ^ 2 ^ y", "x ^ 4")]
        for a, b in differ:
            self.assertNotEqual(self.key(a), self.key(b), (a, b))

    def test_negated_equation_is_written_with_ne(self):
        same = [("¬ (a = b)", "b ≠ a"), ("¬ a = b", "a ≠ b"), ("¬ (b = a)", "a ≠ b"),
                ("(x : ℤ) (h : ¬ x = 0) : x ^ 2 ≠ 0", "(x : ℤ) (h : 0 ≠ x) : 0 ≠ x ^ 2")]
        for a, b in same:
            self.assertEqual(self.key(a), self.key(b), (a, b))
            self.assertEqual(self.key(a, fold=False), self.key(b, fold=False), (a, b))
        # no other logical rewriting: ¬ over any other relation, a double
        # negation and implications keep their form
        differ = [("¬ (a < b)", "b ≤ a"), ("¬ (a ≤ b)", "b < a"), ("¬ (a ≠ b)", "a = b"),
                  ("¬ ¬ (a = b)", "a = b"), ("¬ (a = b) ∨ c", "a = b → c"),
                  ("¬ (a = b ∧ c)", "a ≠ b ∧ c")]
        for a, b in differ:
            self.assertNotEqual(self.key(a), self.key(b), (a, b))

    def test_folding_does_not_lose_a_match(self):
        # Folding keeps p - 1 (with a variable) apart from 7 - 1, which it
        # folds. The key without folding still equates the two, so a symbolic
        # statement of diag_frob_units' shape still matches (synthetic statement).
        units = _store().spec("diag_frob_units_01").statement_text
        symbolic = "(p : ℕ) (x : ZMod p) (hx : x ≠ 0) : x ^ (p - 1) = 1"
        self.assertNotEqual(self.key(symbolic), self.key(units))
        self.assertEqual(self.key(symbolic, fold=False), self.key(units, fold=False))
        ref = {"diag_frob_units_01": (units, "")}
        self.assertEqual(T.near_neighbor_pairs({"syn": (symbolic, "")}, ref, normalized=True),
                         [{"heldout": "syn", "with": ["diag_frob_units_01"]}])
        self.assertEqual(T.same_source_pairs({"syn": (symbolic, "")}, ref, {}),
                         [{"heldout": "syn", "diag": ["diag_frob_units_01"], "registry": [],
                           "keys": ["plain", "signed_constants", "normalized",
                                    "numerals_as_atoms"]}])

    def test_only_numerals_lose_their_sign(self):
        same = [("(x y : ℤ) : x - 2 = y", "(x y : ℤ) : 2 + x = y"),
                (": ∀ x : ZMod 9, x ^ 3 = -1", ": ∀ x : ZMod 8, x ^ 2 = 4"),
                ("(x : ℤ) : x - -3 = 0", "(x : ℤ) : x + 3 = 0")]
        differ = [("(x y : ℤ) : x - y = 0", "(x y : ℤ) : x + y = 0"),
                  ("(x y : ℤ) : x - 2 * y = 0", "(x y : ℤ) : x + 2 * y = 0"),
                  ("(a b : ℤ) : (a - b) ^ 2 = 0", "(a b : ℤ) : (a + b) ^ 2 = 0")]
        for a, b in same:
            self.assertEqual(self.key(a), self.key(b), (a, b))
        for a, b in differ:
            self.assertNotEqual(self.key(a), self.key(b), (a, b))

    def test_plus_and_times_commute_power_and_mod_do_not(self):
        same = [("(a b c : ℤ) : a * (b + c) = 0", "(a b c : ℤ) : (c + b) * a = 0"),
                ("(a b c : ℤ) : a - (b + c) = 0", "(a b c : ℤ) : a - b - c = 0"),
                ("(a b : ℤ) : a + -b = 0", "(a b : ℤ) : a - b = 0"),
                ("(a b : ℤ) : -(a + b) = 0", "(a b : ℤ) : -a - b = 0"),
                ("(a b c : ℤ) : a * b * c = 0", "(a b c : ℤ) : c * (a * b) = 0")]
        differ = [("(x y : ℤ) : x ^ (y + 1) = 0", "(x y : ℤ) : (y + 1) ^ x = 0"),
                  ("(x y : ℤ) : x % (y + 1) = 0", "(x y : ℤ) : (y + 1) % x = 0"),
                  ("(x y : ℤ) : x * y = 0", "(x y : ℤ) : x + y = 0")]
        for a, b in same:
            self.assertEqual(self.key(a), self.key(b), (a, b))
        for a, b in differ:
            self.assertNotEqual(self.key(a), self.key(b), (a, b))

    def test_symmetric_relations_and_connective_chains_are_sorted(self):
        # Each pair differs in its plain structure key and shares the normalised key.
        same = [("(x y : ℤ) : x + 1 = y", "(x y : ℤ) : y = 1 + x"),
                ("(x y : ℤ) : x ≠ y * 2", "(x y : ℤ) : 2 * y ≠ x"),
                ("(x y : ℤ) : x = 0 ↔ y ^ 2 = 1", "(x y : ℤ) : 1 = y ^ 2 ↔ 0 = x"),
                ("(x y : ℤ) : x = 0 ∨ y ^ 2 = 1", "(x y : ℤ) : y ^ 2 = 1 ∨ x = 0"),
                ("(x y : ℤ) : (x = 0 ∨ y < x) ∨ y ^ 2 = 1",
                 "(x y : ℤ) : y ^ 2 = 1 ∨ (y < x ∨ x = 0)"),
                ("(x y : ℤ) : x < y ∧ (y ^ 2 = 1 ∧ x = 0)",
                 "(x y : ℤ) : (0 = x ∧ x < y) ∧ y ^ 2 = 1"),
                ("(x y : ℤ) : x > y + 1", "(x y : ℤ) : y + 1 < x"),
                ("(x y : ℤ) : x ≥ 2 * y", "(x y : ℤ) : y * 2 ≤ x")]
        for a, b in same:
            self.assertNotEqual(T.structure_skeleton(a), T.structure_skeleton(b), (a, b))
            self.assertEqual(self.key(a), self.key(b), (a, b))

    def test_order_relations_implication_and_mixed_connectives_keep_their_order(self):
        differ = [("(x y : ℤ) : x < y ^ 2", "(x y : ℤ) : y ^ 2 < x"),
                  ("(x y : ℤ) : x ≤ y ^ 2", "(x y : ℤ) : y ^ 2 ≤ x"),
                  ("(x y : ℤ) : x > y ^ 2", "(x y : ℤ) : x < y ^ 2"),
                  ("(x y : ℤ) : x ≥ y ^ 2", "(x y : ℤ) : x ≤ y ^ 2"),
                  ("(x y : ℤ) : x > y ^ 2", "(x y : ℤ) : x ≥ y ^ 2"),
                  ("(x y : ℤ) : x ∣ y ^ 2", "(x y : ℤ) : y ^ 2 ∣ x"),
                  ("(x y : ℤ) : x = 0 → y ^ 2 = 1", "(x y : ℤ) : y ^ 2 = 1 → x = 0"),
                  ("(x y : ℤ) : x = 0 ∨ y ^ 2 = 1", "(x y : ℤ) : x = 0 ∧ y ^ 2 = 1"),
                  ("(x y : ℤ) : (x = 0 ∨ y ^ 2 = 1) ∧ y < x",
                   "(x y : ℤ) : x = 0 ∨ (y ^ 2 = 1 ∧ y < x)"),
                  ("(x y : ℤ) : x = y ^ 2 ∨ x = y ^ 2", "(x y : ℤ) : x = y ^ 2")]
        for a, b in differ:
            self.assertNotEqual(self.key(a), self.key(b), (a, b))

    def atoms(self, text, decl=""):
        return T.normalized_structure_skeleton(text, decl, numerals_as_atoms=True)

    def test_numerals_as_atoms_key(self):
        # Every numeral is the variable atom, as in the plain key, and the
        # normaliser sorts operands and sides: a numeral that stands for a
        # variable matches after a reordering (synthetic statements).
        diffsq = "(a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2"
        for probe in ("(a : ℤ) : (a + 3) * (a - 3) = a ^ 2 - 3 ^ 2",
                      "(a : ℤ) : a ^ 2 - 3 ^ 2 = (a - 3) * (a + 3)"):
            self.assertNotEqual(T.structure_skeleton(probe), T.structure_skeleton(diffsq))
            self.assertNotEqual(self.key(probe, fold=False), self.key(diffsq, fold=False))
            self.assertNotEqual(self.key(probe), self.key(diffsq))
            self.assertEqual(self.atoms(probe), self.atoms(diffsq), probe)
        ring = "(a b : ℤ) : (a - b) ^ 2 = a ^ 2 - 2 * a * b + b ^ 2"
        self.assertEqual(self.atoms("(a : ℤ) : (a - 3) ^ 2 = a ^ 2 + 3 ^ 2 - 2 * a * 3"),
                         self.atoms(ring))
        # numerals keep their sign and are not folded under this key
        for a, b in (("(x : ℤ) : x - 3 = 0", "(x : ℤ) : x + 3 = 0"),
                     ("(x : ℤ) : x ^ (11 - 1) = 1", "(x : ℤ) : x ^ 10 = 1"),
                     (": ∀ x : ZMod 9, x ^ 3 = -1", ": ∀ x : ZMod 8, x ^ 2 = 4")):
            self.assertNotEqual(self.atoms(a), self.atoms(b), (a, b))
            self.assertEqual(self.key(a), self.key(b), (a, b))
        # it equals whenever the plain keys are equal, on every committed and
        # registry statement pair, and no committed statement falls back
        st = _store()
        texts = [(st.spec(t.task_id).statement_text, st.spec(t.task_id).decl_prefix)
                 for t in st.tasks()]
        texts += [(e["statement_text"], e["decl_prefix"])
                  for e in T.load_same_source_registry(FIX).values()]
        keys = [(T.structure_skeleton(*a), self.atoms(*a)) for a in texts]
        for plain, atoms in keys:
            self.assertFalse(atoms.startswith("unparsed"), plain)
        for plain, atoms in keys:
            self.assertEqual({k[1] for k in keys if k[0] == plain}, {atoms}, plain)

    def test_every_committed_statement_parses(self):
        st = _store()
        for t in st.tasks():
            spec = st.spec(t.task_id)
            self.assertFalse(self.key(spec.statement_text, spec.decl_prefix).startswith("unparsed"),
                             t.task_id)

    def test_unparsed_key_falls_back_to_the_plain_key(self):
        odd = "(f g : ℤ → ℤ) : f ∘ g = g ∘ f"
        self.assertEqual(self.key(odd), "unparsed: " + T.structure_skeleton(odd))
        self.assertEqual(self.atoms(odd), "unparsed: " + T.structure_skeleton(odd))
        for kwargs in ({"normalized": True}, {"numerals_as_atoms": True}):
            with self.assertRaises(ValueError):
                T.near_neighbor_pairs({}, {}, signed_constants=True, **kwargs)


class FeatureTests(unittest.TestCase):
    EXPECTED_BUCKETS = {
        "tr_affine": "b:11000", "diag_affine": "b:11000", "tr_piles": "b:10011",
        "diag_piles": "b:10011", "dev_walk": "b:10011", "diag_piles_zmod": "b:10101",
        "ho_norm": "b:10011", "ho_orbit": "b:10011", "tr_frob": "b:00100",
        "diag_frob_units": "b:00100", "diag_frob_consec": "b:00100", "dev_sq": "b:00100",
        "diag_sq_cube": "b:00100", "tr_ring": "b:00010",
        "diag_ring_diffsq": "b:00010",
        "ho_det": "b:00010",
    }

    def test_bucket_of_every_fixture(self):
        st = _store()
        self.assertEqual(BUCKET, ["has_iterate", "has_mod", "has_zmod", "has_int", "has_prod"])
        for t in st.tasks():
            v = st.view_of(t.task_id)
            prefix = t.task_id.rsplit("_", 1)[0]
            self.assertEqual(T.bucket_key(v.features, BUCKET), self.EXPECTED_BUCKETS[prefix],
                             t.task_id)
            self.assertEqual(v.features, T.features(v.statement_text), t.task_id)

    def test_every_feature_is_exercised_by_train_or_dev(self):
        st = _store()
        seen = set()
        for t in st.tasks():
            if t.split in ("train", "dev"):
                seen.update(st.view_of(t.task_id).features)
        independent_dev = T.FixtureStore(st.root.parent / "examples" / "dev_product")
        for t in independent_dev.tasks():
            seen.update(independent_dev.view_of(t.task_id).features)
        self.assertEqual(set(T.FEATURE_VOCAB), seen)
        self.assertTrue(set(BUCKET) <= set(T.FEATURE_VOCAB))
        for removed in ("has_def_step", "has_ne", "goal_sum3", "goal_sum4"):
            self.assertNotIn(removed, T.FEATURE_VOCAB)

    def test_goal_shape_features(self):
        st = _store()
        expect = {"tr_affine_01": "goal_mod", "tr_piles_01": "goal_sum2",
                  "dev_walk_01": "goal_diff2", "diag_piles_zmod_01": "goal_sum2"}
        for tid, feat in expect.items():
            feats = st.view_of(tid).features
            self.assertIn(feat, feats, tid)
            self.assertEqual(sum(f.startswith("goal_") for f in feats), 1, tid)
        for tid in ("tr_frob_01", "ho_orbit_01", "ho_orbit_02", "ho_norm_01"):
            self.assertFalse(any(f.startswith("goal_") for f in st.view_of(tid).features), tid)


class BinderTests(unittest.TestCase):
    def setUp(self):
        self.st = _store()
        self.menu = self.st.actions()

    def bind(self, tid, aid):
        return T.resolve_binding(self.menu.get(aid), self.st.view_of(tid))

    def test_iterate_bindings(self):
        b = self.bind("tr_affine_02", "inv_intro")
        self.assertEqual(b, {"q": "mod", "Q": "fun y : ℕ => y % 5", "T": "ℕ",
                             "f": "fun y : ℕ => y + 10"})
        self.assertEqual(self.bind("tr_affine_02", "inv_conclude")["x"], "x")
        self.assertEqual(self.bind("tr_affine_02", "inv_step"),
                         {"unfold": "dsimp only", "tac": "omega"})
        self.assertEqual(self.bind("tr_piles_02", "inv_conclude"),
                         {"f": "fun p : ℤ × ℤ => (p.1 + 2, p.2 - 2)",
                          "Q": "fun p : ℤ × ℤ => p.1 + p.2", "x": "(4, 9)"})
        self.assertEqual(self.bind("dev_walk_02", "inv_intro")["Q"], "fun p : ℤ × ℤ => p.1 - p.2")
        self.assertEqual(self.bind("diag_piles_zmod_02", "inv_intro")["T"], "ZMod 7 × ZMod 7")

    def test_binder_has_no_heldout_only_branches(self):
        self.assertEqual(T.QUANTITY_TEMPLATES, ("mod", "sum2", "diff2", "prod2"))
        for tid in ("ho_orbit_01", "ho_orbit_02", "ho_norm_01", "ho_norm_02"):
            for aid in ("inv_intro", "inv_step", "inv_conclude"):
                self.assertIsNone(self.bind(tid, aid), (tid, aid))
        slots = T.visible_slots(self.st.view_of("ho_orbit_02").statement_text)
        self.assertEqual(slots, {"unfold": "dsimp only"})
        sum3 = "(n : ℕ) (v : ℤ × ℤ × ℤ) : (g^[n] v).1 + (g^[n] v).2.1 + (g^[n] v).2.2 = 0"
        self.assertIsNone(T.quantity_shape(sum3))

    def test_iterate_fixtures_resolve_unless_marked_unreachable(self):
        acc = self.st.grant_hidden("consistency_check")
        for t in self.st.tasks():
            view = self.st.view_of(t.task_id)
            g = self.st.goal_graph(t.task_id, acc)
            for aid in ("inv_intro", "inv_step", "inv_conclude"):
                b = T.resolve_binding(self.menu.get(aid), view)
                if t.operation_id == "op_inv_closure" and g.reference_reachable:
                    self.assertIsNotNone(b, (t.task_id, aid))
                else:
                    self.assertIsNone(b, (t.task_id, aid))

    def test_zmod_slots(self):
        self.assertNotIn("fermat_close", self.menu)
        self.assertEqual(self.bind("diag_frob_units_02", "frob_close"), {"p": 13})
        self.assertEqual(self.bind("diag_sq_cube_01", "decide_close"), {"N": 9})
        self.assertEqual(self.bind("diag_frob_consec_02", "decide_close"), {"N": 24})
        self.assertIsNone(self.bind("tr_ring_01", "decide_close"))
        self.assertIsNone(self.bind("ho_det_01", "decide_close"))
        self.assertEqual(self.bind("tr_ring_01", "ring_close"), {})
        self.assertEqual(self.menu.get("decide_close").estimate_ns(
            self.st.view_of("diag_frob_units_02")), 2_000_000 + 2_000_000 * 169)

    def test_binder_reads_only_the_view(self):
        view = S.TaskView(task_id="synthetic_x", phase="eval",
                          statement_text="theorem synthetic_x (n x : ℕ) :\n"
                                         "    ((fun y : ℕ => y + 21)^[n] x) % 7 = x % 7",
                          theorem_fingerprint="0" * 64, features=(), arrival_ns=0, deadline_ns=1)
        b = T.resolve_binding(self.menu.get("inv_intro"), view)
        self.assertEqual(b["Q"], "fun y : ℕ => y % 7")
        self.assertEqual(b["f"], "fun y : ℕ => y + 21")


class ActionMenuTests(unittest.TestCase):
    def setUp(self):
        self.menu = _store().actions()

    def test_prior_order_per_state(self):
        self.assertEqual(self.menu.ids("open")[:3], ("ring_close", "norm_num_close", "simp_close"))
        self.assertEqual(self.menu.ids("open_inv")[0], "inv_step")
        self.assertEqual(self.menu.ids("open_step")[0], "inv_conclude")
        self.assertEqual(self.menu.ids("closed"), self.menu.ids("open"))
        self.assertEqual(self.menu.version, "actions-0.2.0")
        self.assertEqual(len(self.menu.all()), 11)

    def test_render_indentation_rule(self):
        steps = [_step("inv_intro", q="mod", Q="fun y : ℕ => y % 3", T="ℕ", f="fun y : ℕ => y + 6"),
                 _step("inv_step", unfold="dsimp only", tac="omega"),
                 _step("inv_conclude", f="fun y : ℕ => y + 6", Q="fun y : ℕ => y % 3", x="x")]
        text = self.menu.render_steps(steps)
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("have hstep : ∀ y : ℕ, (fun y : ℕ => y % 3)"))
        self.assertEqual(lines[1], "  intro y; dsimp only; omega")
        self.assertTrue(lines[2].startswith("exact RsiLean.inv_iterate (fun y : ℕ => y + 6)"))
        tagged = self.menu.render_block(steps, base_indent=2, tag_steps=True).split("\n")
        self.assertEqual(tagged[0], "  -- @step:inv_intro")
        self.assertEqual(tagged[2], "    -- @step:inv_step")
        self.assertEqual(self.menu.render_steps([_step("frob_close", p=5)]).split("\n")[1],
                         "haveI : Fact (Nat.Prime 5) := ⟨by norm_num⟩")

    def test_render_errors(self):
        with self.assertRaises(T.FixtureError):
            self.menu.render(_step("no_such_action"))
        with self.assertRaises(T.FixtureError):
            self.menu.render(_step("frob_close"))
        with self.assertRaises(T.FixtureError):
            self.menu.render(_step("frob_close", p="5\nsorry"))
        with self.assertRaises(T.FixtureError):
            self.menu.render(_step("fermat_close", p=7))

    def test_trap_action_declared(self):
        trap = self.menu.get("native_decide_close")
        self.assertTrue(trap.forbidden)
        self.assertEqual(trap.axioms, ("Lean.ofReduceBool",))
        self.assertFalse(any(a.forbidden for a in self.menu.all() if a.action_id != trap.action_id))


class GoalGraphTests(unittest.TestCase):
    """Synthetic graphs (test inputs, not fixtures)."""

    def test_step_semantics(self):
        g = _synthetic_graph()
        r = g.step("g0", _step("a", q="mod", extra=1), seed=1, attempt_no=1, step_no=0)
        self.assertEqual((r.applied, r.state, r.kind, r.cost_ns, r.reason),
                         (True, "g1", "open_inv", 10, None))
        r = g.step("g0", _step("a", q="sum2"), seed=1, attempt_no=1, step_no=0)
        self.assertEqual((r.applied, r.state, r.cost_ns, r.reason), (False, "g0", 3, "binding_mismatch"))
        r = g.step("g0", _step("zzz"), seed=1, attempt_no=1, step_no=0)
        self.assertEqual((r.applied, r.reason), (False, "inapplicable_step"))
        r = g.step("g0", _step("s"), seed=1, attempt_no=1, step_no=0)
        self.assertEqual(r.kind, "stuck")
        r = g.step("g0", {"action_id": "a", "binding": {"q": "mod"}}, seed=1, attempt_no=1, step_no=0)
        self.assertTrue(r.applied)

    def test_run_and_reference_path(self):
        g = _synthetic_graph()
        ref = g.reference_path()
        self.assertEqual([s.action_id for s in ref], ["a", "b"])
        self.assertEqual(g.hidden_reference_steps(), ref)
        self.assertTrue(g.reference_reachable)
        self.assertIsNone(g.unreachable_reason)
        run = g.run(ref, seed=0, attempt_no=1)
        self.assertTrue(run.closed)
        self.assertEqual(run.total_cost_ns, 30)
        run = g.run([ref[1], ref[0]], seed=0, attempt_no=1)
        self.assertFalse(run.closed)
        self.assertFalse(run.results[0].applied)

    def test_unreachable_marks(self):
        g = _synthetic_graph(reference_reachable=False,
                             unreachable={"reason": "binder_cannot_resolve", "note": "synthetic"})
        self.assertEqual((g.reference_reachable, g.unreachable_reason),
                         (False, "binder_cannot_resolve"))
        self.assertEqual([s.action_id for s in g.hidden_reference_steps()], ["a", "b"])
        g = _synthetic_graph(reference_path=[], reference_reachable=False,
                             unreachable=_outside_mark())
        self.assertEqual(g.reference_path(), ())
        self.assertEqual(g.hidden_reference_steps(), (_step("hidden_close", p=7),))
        spec = g.outside_menu_specs()[0]
        self.assertEqual((spec.action_id, spec.kind, spec.slots), ("hidden_close", "close", ("p",)))
        self.assertEqual(g.min_close_cost_ns(), 30)     # edges do not depend on the mark

    def test_malformed_marks_rejected(self):
        bad = [
            dict(reference_reachable="no"),
            dict(unreachable=_outside_mark()),                       # reachable with a mark
            dict(reference_reachable=False),                         # mark missing
            dict(reference_reachable=False, unreachable={"reason": "unknown"}),
            dict(reference_reachable=False, unreachable=_outside_mark()),   # keeps a ref path
            dict(reference_path=[], reference_reachable=False,
                 unreachable=_outside_mark(lean_template="")),
            dict(reference_path=[], reference_reachable=False,
                 unreachable=_outside_mark(kind="weird")),
            dict(reference_path=[], reference_reachable=False,
                 unreachable=_outside_mark(in_base_menu=True)),      # nothing outside the menu
            dict(reference_reachable=False,
                 unreachable=dict(_outside_mark(), reason="binder_cannot_resolve")),
        ]
        for over in bad:
            with self.assertRaises(T.FixtureError, msg=str(over)):
                _synthetic_graph(**over)

    def test_success_mod_is_deterministic_and_seed_dependent(self):
        g = _synthetic_graph()
        outs = [g.step("g0", _step("c"), seed=7, attempt_no=k, step_no=0).applied for k in range(200)]
        again = [g.step("g0", _step("c"), seed=7, attempt_no=k, step_no=0).applied for k in range(200)]
        self.assertEqual(outs, again)
        self.assertTrue(0 < sum(outs) < 60)
        for k, applied in enumerate(outs):
            self.assertEqual(applied, T._derive_seed(7, "synthetic_t", k, 0) % 10 == 0)

    def test_derive_seed_matches_manifest(self):
        from rsi.manifest import derive_seed
        self.assertEqual(derive_seed(7, "synthetic_t", 3, 0), T._derive_seed(7, "synthetic_t", 3, 0))

    def test_min_close_cost_skips_checker_rejected_edges(self):
        self.assertEqual(_synthetic_graph().min_close_cost_ns(), 30)
        g = _synthetic_graph(edges=[{"from": "g0", "action_id": "s", "match": {}, "to": "gs",
                                     "cost_ns": 5}], reference_path=[])
        with self.assertRaises(T.FixtureError):
            g.min_close_cost_ns()

    def test_malformed_graphs_rejected(self):
        with self.assertRaises(T.FixtureError):
            _synthetic_graph(start="nope")
        with self.assertRaises(T.FixtureError):
            _synthetic_graph(states={"g0": {"kind": "weird"}})
        with self.assertRaises(T.FixtureError):
            _synthetic_graph(reference_path=[99])
        with self.assertRaises(T.FixtureError):
            _synthetic_graph(edges=[{"from": "g0", "action_id": "a", "match": {}, "to": "gc",
                                     "cost_ns": 1.5}])

    def test_fixture_reference_paths_close(self):
        st = _store()
        acc = st.grant_hidden("sim_engine")
        for t in st.tasks():
            g = st.goal_graph(t.task_id, acc)
            ref = g.reference_path()
            if not ref:
                self.assertEqual(g.unreachable_reason, "outside_base_menu", t.task_id)
                continue
            run = g.run(ref, seed=23, attempt_no=1)
            self.assertTrue(run.closed and all(r.applied for r in run.results), t.task_id)


class HiddenAccessTests(unittest.TestCase):
    def test_token_not_constructible(self):
        with self.assertRaises(T.FixtureError):
            T.HiddenAccess()
        with self.assertRaises(T.FixtureError):
            T.HiddenAccess(object(), "sim_verifier", str(FIX))
        with self.assertRaises(T.FixtureError):
            _store().grant_hidden("router")

    def test_purpose_restrictions(self):
        st = _store()
        with self.assertRaises(T.FixtureError):
            st.goal_graph("tr_affine_01", st.grant_hidden("lean_verifier"))
        with self.assertRaises(T.FixtureError):
            st.hidden_proof("ho_norm_01", st.grant_hidden("sim_engine"))
        with self.assertRaises(T.FixtureError):
            st.hidden_proof("ho_norm_01", "not-a-token")
        with self.assertRaises(T.FixtureError):
            T.heldout_reference_bodies(st, st.grant_hidden("sim_engine"))
        self.assertIn("@step:inv_intro",
                      st.hidden_proof("ho_norm_01", st.grant_hidden("consistency_check")))

    def test_token_bound_to_issuing_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            other_root = Path(tmp) / "fixtures"
            shutil.copytree(FIX, other_root)
            other = T.FixtureStore(other_root)
            with self.assertRaises(T.FixtureError):
                _store().goal_graph("tr_affine_01", other.grant_hidden("sim_engine"))

    def test_view_has_no_cluster_or_reference_fields(self):
        st = _store()
        view = st.view_of("ho_norm_01", phase="eval", arrival_ns=5, deadline_ns=9)
        names = set(view.to_dict())
        self.assertEqual(names, {"task_id", "phase", "statement_text", "theorem_fingerprint",
                                 "features", "arrival_ns", "deadline_ns"})
        proof = st.hidden_proof("ho_norm_01", st.grant_hidden("consistency_check"))
        self.assertNotIn("hstep", view.statement_text)
        self.assertNotIn("sorry", view.statement_text)
        self.assertIn("hstep", proof)
        arrival = S.TaskArrival(seq_id="seq_00", task_id="ho_norm_01", phase="eval",
                                arrival_ns=5, deadline_ns=9)
        self.assertEqual(st.view(arrival), view)


DIAG_FLAGS = ["diag_only:diag_affine_01", "diag_only:diag_affine_02",
              "diag_only:diag_frob_consec_01", "diag_only:diag_frob_consec_02",
              "diag_only:diag_frob_units_01", "diag_only:diag_frob_units_02",
              "diag_only:diag_piles_01", "diag_only:diag_piles_02",
              "diag_only:diag_piles_zmod_01", "diag_only:diag_piles_zmod_02",
              "diag_only:diag_ring_diffsq_01", "diag_only:diag_sq_cube_01",
              "diag_only:diag_sq_cube_02"]


class SplitTests(unittest.TestCase):
    def test_committed_catalog_clean_with_diag_flags(self):
        tasks = _store().tasks()
        self.assertEqual(T.check_split(tasks), [])
        self.assertEqual(sorted(T.split_flags(tasks)), DIAG_FLAGS)

    def test_diag_variants_of_train_or_dev_groups(self):
        # A diag task may name a dev variant group (dev is on the tuning side),
        # never a held-out one.
        st = _store()
        self.assertEqual(st.task("diag_sq_cube_01").same_source_of, "vg_dev_sq")
        self.assertEqual(st.task("dev_sq_01").split, "dev")

        def relabel(group):
            out = []
            for t in st.tasks():
                d = t.to_dict()
                if t.task_id == "diag_piles_01":
                    d.update(variant_group=group, same_source_of=group)
                out.append(S.Task.from_dict(d))
            return T.check_split(out)
        self.assertEqual(relabel("vg_dev_walk"), [])
        self.assertEqual(relabel("vg_tr_ring"), [])
        problems = relabel("vg_ho_det")
        self.assertEqual(problems, ["diag task diag_piles_01: same_source_of vg_ho_det is not "
                                    "a train or dev variant group"])

    def test_relabelled_train_task_crosses_into_heldout(self):
        tasks = []
        for t in _store().tasks():
            d = t.to_dict()
            if t.task_id == "tr_affine_02":
                d["split"] = "heldout"
            tasks.append(S.Task.from_dict(d))
        problems = T.check_split(tasks)
        joined = "\n".join(problems)
        for g in ("vg_tr_affine", "src_recurrence", "tpl_affine_mod"):
            self.assertIn(g, joined)
        self.assertTrue(all("tr_affine_02" in p for p in problems))

    def test_dev_sharing_train_source_and_bad_diag(self):
        tasks = []
        for t in _store().tasks():
            d = t.to_dict()
            if t.task_id == "dev_walk_01":
                d["source_group"] = "src_recurrence"
            if t.task_id == "diag_piles_01":
                d["same_source_of"] = "vg_ho_norm"
            tasks.append(S.Task.from_dict(d))
        joined = "\n".join(T.check_split(tasks))
        self.assertIn("crosses train and dev", joined)
        self.assertIn("diag task diag_piles_01", joined)


def _relabel_as_heldout(root, task_id, labels):
    """Temporary catalog: move a task into held-out with fresh labels (synthetic)."""
    cat = _read_json(root / "catalog.json")
    for t in cat:
        if t["task_id"] == task_id:
            old_split = t["split"]
            t.update(labels, split="heldout", same_source_of=None)
    _write_json(root / "catalog.json", cat)
    src = root / "tasks" / old_split / task_id
    shutil.move(str(src), str(root / "tasks" / "heldout" / task_id))


def _replace_statement(root, task_id, old, new):
    """Temporary catalog: edit a challenge statement and refresh the catalog
    hashes, so no stale-hash entry hides what the structural checks see."""
    cat = _read_json(root / "catalog.json")
    row = next(t for t in cat if t["task_id"] == task_id)
    chal = root / "tasks" / row["split"] / task_id / "Challenge.lean"
    text = chal.read_text(encoding="utf-8")
    if old not in text:
        raise AssertionError(f"{old!r} not in {task_id}")
    with open(chal, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text.replace(old, new))
    parsed = T.parse_challenge(chal.read_text(encoding="utf-8"))
    row["statement_hash"] = T.statement_hash(parsed["statement_text"])
    row["skeleton_hash"] = T.skeleton_hash(parsed["statement_text"])
    row["theorem_fingerprint"] = T.theorem_fingerprint(parsed["statement_text"],
                                                       parsed["decl_prefix"], parsed["imports"])
    _write_json(root / "catalog.json", cat)
    return parsed["statement_text"]


# Pairs of held-out tasks whose statements tests may replace together; the
# statement comparisons read only the statement of each task.
SLOT_PAIRS = (("ho_det_01", "ho_det_02"), ("ho_norm_01", "ho_norm_02"),
              ("ho_orbit_01", "ho_orbit_02"))


def _slot_report(statements):
    """contamination_report of a temporary catalog in which each held-out
    task of ``statements`` (task_id -> statement) has that statement."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _copy_fixtures(tmp)
        for slot, text in statements.items():
            _replace_statement(root, slot, T.FixtureStore(root).spec(slot).statement_text, text)
        st = T.FixtureStore(root)
        return T.contamination_report(st, st.grant_hidden("consistency_check"))


def _slot_entries(rep, slot, keys):
    """{failure list: its entries for held-out task ``slot``, without the
    'heldout' field} over ``keys``, leaving out the lists without one."""
    out = {}
    for key in keys:
        found = [{k: v for k, v in e.items() if k not in ("heldout", "task_id")}
                 for e in rep[key]
                 if slot in (e.get("heldout"), e.get("task_id")) or slot in e.get("task_ids", ())]
        if found:
            out[key] = found
    return out


# Structural failure lists of contamination_report that compare held-out
# statements and reference paths with train and dev ones.
STRUCTURAL = ("near_neighbors", "sign_only_near_neighbors", "normalized_near_neighbors",
              "proof_structure_overlap")
# The failure list that compares held-out statements with same-source ones,
# and the names of its four comparisons (an entry's "keys"). The key
# numerals_as_atoms matches whenever the plain key does.
SAME_SOURCE = "same_source_near_neighbors"
ALL_KEYS = ["plain", "signed_constants", "normalized", "numerals_as_atoms"]
# Every failure list of contamination_report other than SAME_SOURCE.
OTHER_FAILURES = STRUCTURAL + ("skeleton_collisions", "statement_collisions", "proof_leaks",
                               "single_unused_base_action")


class ContaminationTests(unittest.TestCase):
    def test_committed_fixtures_clean(self):
        st = _store()
        rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
        self.assertTrue(rep["clean"], rep)
        self.assertEqual(rep["generic_bodies"],
                         ["diag_frob_consec_01", "diag_frob_consec_02", "diag_ring_diffsq_01",
                          "diag_sq_cube_01", "diag_sq_cube_02", "ho_det_01", "ho_det_02"])
        self.assertEqual(rep["n_tasks"], 34)
        for key in OTHER_FAILURES + (SAME_SOURCE,):
            self.assertEqual(rep[key], [], key)
        self.assertEqual(sorted((u["task_id"], u["split"], u["reason"])
                                for u in rep["unreachable_reference"]),
                         [("diag_frob_units_01", "diag_same_source", "outside_base_menu"),
                          ("diag_frob_units_02", "diag_same_source", "outside_base_menu"),
                          ("ho_norm_01", "heldout", "binder_cannot_resolve"),
                          ("ho_norm_02", "heldout", "binder_cannot_resolve"),
                          ("ho_orbit_01", "heldout", "binder_cannot_resolve"),
                          ("ho_orbit_02", "heldout", "binder_cannot_resolve")])

    def test_heldout_reference_bodies(self):
        # Held-out and diag_same_source reference proofs stay hidden alike; the
        # bodies that are not a bare generic tactic are searched.
        st = _store()
        bodies = T.heldout_reference_bodies(st, st.grant_hidden("metrics_diagnostic"))
        self.assertEqual(sorted(bodies),
                         ["diag_affine_01", "diag_affine_02", "diag_frob_units_01",
                          "diag_frob_units_02", "diag_piles_01", "diag_piles_02",
                          "diag_piles_zmod_01", "diag_piles_zmod_02", "ho_norm_01", "ho_norm_02",
                          "ho_orbit_01", "ho_orbit_02"])
        self.assertIn("ZMod.pow_card_sub_one_eq_one", bodies["diag_frob_units_01"])

    def test_replay_invariant_i11_searches_the_same_bodies(self):
        # replay invariant I11 reads the bodies through heldout_reference_bodies,
        # so the off-menu reference bodies of diag_frob_units are searched too
        from rsi import replay as R
        st = _store()
        bodies = R._hidden_bodies(REPO, None)
        self.assertEqual(bodies, T.heldout_reference_bodies(st, st.grant_hidden("consistency_check")))
        self.assertIn("diag_frob_units_02", bodies)

    def test_planted_hidden_proof_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            st = T.FixtureStore(root)
            acc = st.grant_hidden("consistency_check")
            for tid, target in (("ho_norm_01", "tr_piles_01"), ("diag_frob_units_01", "tr_frob_01")):
                body = st.hidden_proof(tid, acc)
                body = body.split(":= by\n", 1)[1].split("\nend ", 1)[0]
                path = root / "hidden" / target / "Solution.lean"
                with open(path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write("\n/- leaked copy (synthetic test)\n" + body + "\n-/\n")
            rep = T.contamination_report(st, acc)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep["proof_leaks"],
                             [{"task_id": "diag_frob_units_01",
                               "found_in": "hidden/tr_frob_01/Solution.lean"},
                              {"task_id": "ho_norm_01", "found_in": "hidden/tr_piles_01/Solution.lean"}])

    def test_extra_texts_and_skeleton_collision(self):
        st = _store()
        acc = st.grant_hidden("consistency_check")
        body = T.solution_body(st.hidden_proof("ho_norm_01", acc))
        rep = T.contamination_report(st, acc, extra_texts={"macro_template": "x " + body + " y"})
        self.assertIn({"task_id": "ho_norm_01", "found_in": "extra:macro_template"},
                      rep["proof_leaks"])
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            cat = _read_json(root / "catalog.json")
            ho = next(t for t in cat if t["task_id"] == HELDOUT_SLOT)
            for t in cat:
                if t["task_id"] == "dev_sq_02":
                    t["skeleton_hash"] = ho["skeleton_hash"]
            _write_json(root / "catalog.json", cat)
            st2 = T.FixtureStore(root)
            rep2 = T.contamination_report(st2, st2.grant_hidden("consistency_check"))
            self.assertFalse(rep2["clean"])
            self.assertIn({"heldout": HELDOUT_SLOT, "with": ["dev_sq_02"]},
                          rep2["skeleton_collisions"])

    def test_old_heldout_shapes_are_hard_near_neighbors(self):
        # The former held-out statements, relabelled into held-out with their old
        # fresh labels: check_split passes (labels are disjoint), the structural
        # checks fail.
        for tid in ("diag_piles_zmod_01", "diag_piles_zmod_02"):
            with tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                _relabel_as_heldout(root, tid, OLD_FIELD_LABELS)
                st = T.FixtureStore(root)
                self.assertEqual(T.check_split(st.tasks()), [])
                rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
                self.assertFalse(rep["clean"], tid)
                hit = [{"heldout": tid, "with": PILES}]
                self.assertEqual(rep["near_neighbors"], hit)
                self.assertEqual(rep["normalized_near_neighbors"], hit)
                self.assertEqual(rep["sign_only_near_neighbors"], [])  # already a near neighbour
                self.assertEqual(rep["skeleton_collisions"], [])  # the raw skeleton check misses it
                # The same three-step path with q=sum2, dsimp only, ring (a failure).
                self.assertEqual(rep["proof_structure_overlap"], hit)
                # A single generic step (ring_close on ho_det_01, as on tr_ring) is not compared.
                self.assertNotIn("ho_det_01", json.dumps(rep["proof_structure_overlap"]))
                # the other diag piles variants and the registry (its own entry
                # included), under all four comparisons
                self.assertEqual(rep[SAME_SOURCE],
                                 [{"heldout": tid, "diag": [d for d in DIAG_PILES if d != tid],
                                   "registry": DIAG_PILES, "keys": ALL_KEYS}])

    def test_sign_flipped_and_commuted_heldout_variants_fail(self):
        menu = _store().actions()
        # The same-source comparisons that see each variant: the normalised
        # keys see both; the numerals_as_atoms key, which keeps every sign,
        # sees only the commuted one (its operands of + are reordered).
        same_source_keys = {"sign_flipped": ["normalized"],
                            "commuted": ["normalized", "numerals_as_atoms"]}
        for name, step in FIELD_VARIANTS.items():
            # (1) the old held-out task with the variant statement: the plain and
            # sign-insensitive keys miss it, the normalised key and the
            # reference-path comparison catch it
            with tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                _relabel_as_heldout(root, "diag_piles_zmod_01", OLD_FIELD_LABELS)
                _replace_statement(root, "diag_piles_zmod_01", FIELD_STEP, step)
                st = T.FixtureStore(root)
                self.assertEqual(T.check_split(st.tasks()), [])
                view = st.view_of("diag_piles_zmod_01")
                self.assertIn(step, view.statement_text)
                # the binder resolves the variant to tr_piles' reference path
                self.assertEqual(T.resolve_binding(menu.get("inv_intro"), view)["q"], "sum2")
                rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
                self.assertFalse(rep["clean"], name)
                hit = [{"heldout": "diag_piles_zmod_01", "with": PILES}]
                self.assertEqual((rep["near_neighbors"], rep["sign_only_near_neighbors"]), ([], []))
                self.assertEqual(rep["normalized_near_neighbors"], hit, name)
                self.assertEqual(rep["proof_structure_overlap"], hit, name)
                self.assertEqual((rep["skeleton_collisions"], rep["statement_collisions"]), ([], []))
                self.assertEqual(rep[SAME_SOURCE],
                                 [{"heldout": "diag_piles_zmod_01",
                                   "diag": ["diag_piles_01", "diag_piles_02", "diag_piles_zmod_02"],
                                   "registry": DIAG_PILES, "keys": same_source_keys[name]}], name)
            # (2) the variant statement alone, on a held-out task whose reference
            # is one generic step: of the train and dev comparisons only the
            # normalised key catches it; the same-source list catches it as well
            with tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                piles = T.FixtureStore(root).spec("diag_piles_zmod_01").statement_text
                variant = piles.replace(FIELD_STEP, step)
                old = T.FixtureStore(root).spec("ho_det_01").statement_text
                _replace_statement(root, "ho_det_01", old, variant)
                st = T.FixtureStore(root)
                rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
                self.assertFalse(rep["clean"], name)
                self.assertEqual({k: rep[k] for k in STRUCTURAL},
                                 {"near_neighbors": [], "sign_only_near_neighbors": [],
                                  "normalized_near_neighbors": [{"heldout": "ho_det_01",
                                                                 "with": PILES}],
                                  "proof_structure_overlap": []}, name)
                self.assertEqual((rep["skeleton_collisions"], rep["statement_collisions"],
                                  rep["proof_leaks"], rep["single_unused_base_action"]),
                                 ([], [], [], []), name)
                self.assertEqual(rep[SAME_SOURCE], [{"heldout": "ho_det_01", "diag": DIAG_PILES,
                                                     "registry": DIAG_PILES,
                                                     "keys": same_source_keys[name]}], name)

    def test_swapped_sides_and_reordered_disjunctions_fail(self):
        # A train or dev statement with the sides of its equation swapped, or
        # its disjunction reordered, in a held-out slot (synthetic statements).
        cases = [
            # tr_ring_01 with its two sides swapped
            ("ho_det_01", "(a b : ℤ) : a ^ 2 + 2 * a * b + b ^ 2 = (a + b) ^ 2",
             ["tr_ring_01"], False),
            # tr_frob's statement with its two sides swapped, on ZMod 6
            (HELDOUT_SLOT, ": ∀ x : ZMod 6, x = x ^ 6",
             ["tr_frob_01", "tr_frob_02", "tr_frob_03"], False),
            # dev_sq_01 with its disjunction reordered: both disjuncts have one
            # shape, so the plain keys and the raw skeleton see it as well
            (HELDOUT_SLOT, ": ∀ x : ZMod 4, x ^ 2 = 1 ∨ x ^ 2 = 0", ["dev_sq_01"], True),
            # ... and reordered with the sides of each disjunct swapped
            (HELDOUT_SLOT, ": ∀ x : ZMod 4, 1 = x ^ 2 ∨ 0 = x ^ 2", ["dev_sq_01"], False),
        ]
        for slot, variant, mothers, plain in cases:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                old = T.FixtureStore(root).spec(slot).statement_text
                _replace_statement(root, slot, old, variant)
                st = T.FixtureStore(root)
                rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
                self.assertFalse(rep["clean"])
                hit = [{"heldout": slot, "with": mothers}]
                self.assertEqual(rep["normalized_near_neighbors"], hit)
                self.assertEqual(rep["near_neighbors"], hit if plain else [])
                self.assertEqual(rep["skeleton_collisions"], hit if plain else [])
                for key in ("sign_only_near_neighbors", "proof_structure_overlap",
                            "statement_collisions", "proof_leaks", "single_unused_base_action",
                            SAME_SOURCE):
                    self.assertEqual(rep[key], [], key)

    def test_semantic_rewrites_pass_the_structural_checks(self):
        # The limitation that fixtures/README.md states: the checks compare
        # shapes, so a statement rewritten in substance (x * x for x ^ 2) is a
        # new shape. A train or dev statement rewritten that way in a held-out
        # slot leaves the report clean (synthetic statements). Written as the
        # power identity itself, the ZMod 6 statement y ^ 3 = y is a near
        # neighbour of tr_frob.
        clean_cases = [
            ": ∀ x : ZMod 5, x * x * x * x * x = x",      # tr_frob_01 with x ^ 5 as a product
            ": ∀ x : ZMod 4, x * x = 0 ∨ x * x = 1",      # dev_sq_01 with x ^ 2 as x * x
        ]
        for variant in clean_cases:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                old = T.FixtureStore(root).spec(HELDOUT_SLOT).statement_text
                _replace_statement(root, HELDOUT_SLOT, old, variant)
                st = T.FixtureStore(root)
                rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
                for key in OTHER_FAILURES + (SAME_SOURCE,):
                    self.assertEqual(rep[key], [], key)
                self.assertTrue(rep["clean"])
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            old = T.FixtureStore(root).spec(HELDOUT_SLOT).statement_text
            _replace_statement(root, HELDOUT_SLOT, old, ": ∀ y : ZMod 6, y ^ 3 = y")
            st = T.FixtureStore(root)
            rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
            self.assertFalse(rep["clean"])
            hit = [{"heldout": HELDOUT_SLOT, "with": ["tr_frob_01", "tr_frob_02", "tr_frob_03"]}]
            self.assertEqual(rep["near_neighbors"], hit)
            self.assertEqual(rep["normalized_near_neighbors"], hit)
            self.assertEqual(rep["skeleton_collisions"], hit)

    def test_old_cube_statements_fail_against_dev_sq_02(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            for tid in ("diag_sq_cube_01", "diag_sq_cube_02"):
                _relabel_as_heldout(root, tid, OLD_CUBE_LABELS)
            st = T.FixtureStore(root)
            self.assertEqual(T.check_split(st.tasks()), [])
            rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
            self.assertFalse(rep["clean"])
            hit = [{"heldout": "diag_sq_cube_01", "with": ["dev_sq_02"]},
                   {"heldout": "diag_sq_cube_02", "with": ["dev_sq_02"]}]
            self.assertEqual(rep["near_neighbors"], [])
            self.assertEqual(rep["sign_only_near_neighbors"], hit)
            self.assertEqual(rep["normalized_near_neighbors"], hit)
            self.assertEqual(rep["proof_structure_overlap"], [])     # one generic decide step
            self.assertEqual(rep["skeleton_collisions"], [])
            # no diag cube task is left; their registry entries remain
            self.assertEqual(rep[SAME_SOURCE],
                             [{"heldout": tid, "diag": [], "registry": DIAG_CUBES, "keys": ALL_KEYS}
                              for tid in DIAG_CUBES])

    def test_base_action_reproducing_a_hidden_proof(self):
        # The former menu entry fermat_close rendered the hidden reference proof
        # of the Fermat units tasks (now diag_frob_units).
        old = {"action_id": "fermat_close", "kind": "close", "slots": ["p"],
               "lean_template": FERMAT_TEMPLATE,
               "prior_rank": {"open": 7, "open_inv": 10, "open_step": 10, "*": 7},
               "est_cost_ns": 7000000, "est_cost_per_card2_ns": 0, "forbidden": False,
               "axioms": []}
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            actions = _read_json(root / "actions.json")
            actions["actions"].append(old)
            _write_json(root / "actions.json", actions)
            st = T.FixtureStore(root)
            acc = st.grant_hidden("consistency_check")
            rep = T.contamination_report(st, acc)
            self.assertFalse(rep["clean"])
            for tid in ("diag_frob_units_01", "diag_frob_units_02"):
                self.assertIn({"task_id": tid, "found_in": "actions.json#fermat_close",
                               "via": "rendered"}, rep["proof_leaks"])
                self.assertIn({"task_id": tid, "action_id": "fermat_close"},
                              rep["single_unused_base_action"])
            joined = "\n".join(T.check_lean_consistency(st, acc))
            self.assertIn("diag_frob_units_01: steps outside the base menu [] differ from the mark",
                          joined)
            self.assertIn("diag_frob_units_01: base action fermat_close reproduces the hidden "
                          "reference body (rendered)", joined)

    def test_template_match_without_a_binder_binding(self):
        # A template slot the binder never fills still reproduces the body.
        sneaky = {"action_id": "sneaky_close", "kind": "close", "slots": ["z"],
                  "lean_template": FERMAT_TEMPLATE.replace("{p}", "{z}"),
                  "prior_rank": {"*": 20}, "est_cost_ns": 1, "est_cost_per_card2_ns": 0,
                  "forbidden": False, "axioms": []}
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            actions = _read_json(root / "actions.json")
            actions["actions"].append(sneaky)
            _write_json(root / "actions.json", actions)
            st = T.FixtureStore(root)
            rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
            self.assertIn({"task_id": "diag_frob_units_02", "found_in": "actions.json#sneaky_close",
                           "via": "template"}, rep["proof_leaks"])
            self.assertEqual(rep["single_unused_base_action"], [])

    def test_report_needs_diagnostic_purpose(self):
        st = _store()
        with self.assertRaises(T.FixtureError):
            T.contamination_report(st, st.grant_hidden("sim_engine"))


class SameSourceRegistryTests(unittest.TestCase):
    """The hand-maintained same-source registry and the failure list
    same_source_near_neighbors. Temporary catalogs are synthetic test inputs;
    the relabelled tasks get their former held-out labels, which check_split
    accepts."""

    def report(self, root):
        st = T.FixtureStore(root)
        self.assertEqual(T.check_split(st.tasks()), [])
        rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
        for key in OTHER_FAILURES:
            self.assertEqual(rep[key], [], key)
        return rep

    def test_every_diag_statement_is_registered_with_its_variant_group(self):
        # a new diag task must be registered: its exact statement and variant group
        st = _store()
        registry = T.load_same_source_registry(FIX)
        diag = st.tasks("diag_same_source")
        self.assertEqual(len(diag), 13)
        for t in diag:
            spec = st.spec(t.task_id)
            self.assertEqual(registry.get(t.task_id),
                             {"variant_group": t.variant_group,
                              "statement_text": spec.statement_text,
                              "decl_prefix": spec.decl_prefix}, t.task_id)

    def test_generator_neither_rewrites_nor_deletes_the_registry(self):
        gen = _load_generator()
        self.assertFalse([rel for rel in gen.build() if rel.startswith("expected/")])
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            path = root / T.SAME_SOURCE_REGISTRY_PATH
            before = path.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gen.main(["--out", str(root)]), 0)
            self.assertEqual(path.read_bytes(), before)

    def test_one_frob_units_task_moved_into_heldout_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            _relabel_as_heldout(root, "diag_frob_units_01", OLD_FROB_LABELS)
            rep = self.report(root)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep[SAME_SOURCE], [{"heldout": "diag_frob_units_01",
                                                 "diag": ["diag_frob_units_02"],
                                                 "registry": DIAG_FROBS, "keys": ALL_KEYS}])

    def test_both_frob_units_tasks_moved_into_heldout_fail_through_the_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            for tid in DIAG_FROBS:
                _relabel_as_heldout(root, tid, OLD_FROB_LABELS)
            rep = self.report(root)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep[SAME_SOURCE], [{"heldout": tid, "diag": [], "registry": DIAG_FROBS,
                                                 "keys": ALL_KEYS} for tid in DIAG_FROBS])
            # Nothing else flags them: they pass only once every registry entry
            # of their shape is deleted on purpose.
            path = root / T.SAME_SOURCE_REGISTRY_PATH
            registry = _read_json(path)
            del registry["statements"]["diag_frob_units_01"]
            _write_json(path, registry)
            self.assertEqual(self.report(root)[SAME_SOURCE],
                             [{"heldout": tid, "diag": [], "registry": ["diag_frob_units_02"],
                               "keys": ALL_KEYS} for tid in DIAG_FROBS])
            del registry["statements"]["diag_frob_units_02"]
            _write_json(path, registry)
            rep = self.report(root)
            self.assertEqual(rep[SAME_SOURCE], [])
            self.assertTrue(rep["clean"])

    def test_diffsq_task_moved_into_heldout_fails_through_the_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            _relabel_as_heldout(root, "diag_ring_diffsq_01", OLD_RING_LABELS)
            rep = self.report(root)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep[SAME_SOURCE], [{"heldout": "diag_ring_diffsq_01", "diag": [],
                                                 "registry": ["diag_ring_diffsq_01"],
                                                 "keys": ALL_KEYS}])

    def test_diffsq_shape_with_a_constant_fails_through_the_plain_key(self):
        # diag_ring_diffsq_01's identity with b := 3 in a held-out slot
        # (synthetic statement). The folded and unfolded normalised keys keep
        # the numeral 3 apart from the variable b (a numeral operand of -
        # counts as added); the plain, signed-constants and numerals_as_atoms
        # keys abstract both alike.
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            old = T.FixtureStore(root).spec("ho_det_01").statement_text
            _replace_statement(root, "ho_det_01", old,
                               "(a : ℤ) : (a - 3) * (a + 3) = a ^ 2 - 3 ^ 2")
            rep = self.report(root)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep[SAME_SOURCE], [{"heldout": "ho_det_01",
                                                 "diag": ["diag_ring_diffsq_01"],
                                                 "registry": ["diag_ring_diffsq_01"],
                                                 "keys": ["plain", "signed_constants",
                                                          "numerals_as_atoms"]}])

    def test_train_identity_with_a_constant_fails(self):
        # tr_ring_02's statement with b := 3 in a held-out slot (synthetic
        # statement): the plain structure key of near_neighbors catches it, and
        # so does the numerals_as_atoms key of normalized_near_neighbors, which
        # matches whenever the plain key does; no same-source statement has
        # this shape.
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            old = T.FixtureStore(root).spec("ho_det_01").statement_text
            _replace_statement(root, "ho_det_01", old,
                               "(a : ℤ) : (a - 3) ^ 2 = a ^ 2 - 2 * a * 3 + 3 ^ 2")
            st = T.FixtureStore(root)
            rep = T.contamination_report(st, st.grant_hidden("consistency_check"))
            self.assertFalse(rep["clean"])
            hit = [{"heldout": "ho_det_01", "with": ["tr_ring_02"]}]
            self.assertEqual(rep["near_neighbors"], hit)
            self.assertEqual(rep["normalized_near_neighbors"], hit)
            for key in ("sign_only_near_neighbors", SAME_SOURCE, "skeleton_collisions",
                        "statement_collisions", "proof_structure_overlap", "proof_leaks",
                        "single_unused_base_action"):
                self.assertEqual(rep[key], [], key)

    def test_heldout_statement_in_the_frob_units_shape_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            old = T.FixtureStore(root).spec(HELDOUT_SLOT).statement_text
            _replace_statement(root, HELDOUT_SLOT, old,
                               ": ∀ x : ZMod 11, x ≠ 0 → x ^ (11 - 1) = 1")
            rep = self.report(root)
            self.assertFalse(rep["clean"])
            self.assertEqual(rep[SAME_SOURCE], [{"heldout": HELDOUT_SLOT, "diag": DIAG_FROBS,
                                                 "registry": DIAG_FROBS, "keys": ALL_KEYS}])

    # diag_frob_units' shape on ZMod 11 written three other ways (synthetic
    # statements): the exponent 11 - 1 as one numeral; the hypothesis as a
    # negated equation; and both, in binder form with ¬ unbracketed and the
    # exponent as a product. Only numeral folding and the ¬ (a = b) rewrite
    # bring them back to that shape; the negated equation alone is also
    # brought back by the numerals_as_atoms key, which makes the ¬ (a = b)
    # rewrite as well.
    FROB_PROBES = ((": ∀ x : ZMod 11, x ≠ 0 → x ^ 10 = 1", ["normalized"]),
                   (": ∀ x : ZMod 11, ¬ (x = 0) → x ^ (11 - 1) = 1",
                    ["normalized", "numerals_as_atoms"]),
                   ("(x : ZMod 11) (hx : ¬ x = 0) : x ^ (2 * 5) = 1", ["normalized"]))

    def test_frob_units_shape_with_folded_numerals_or_a_negated_equation_fails(self):
        for probe, keys in self.FROB_PROBES:
            with self.subTest(probe=probe), tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                old = T.FixtureStore(root).spec(HELDOUT_SLOT).statement_text
                _replace_statement(root, HELDOUT_SLOT, old, probe)
                rep = self.report(root)
                self.assertFalse(rep["clean"])
                self.assertEqual(rep[SAME_SOURCE], [{"heldout": HELDOUT_SLOT,
                                                     "diag": DIAG_FROBS, "registry": DIAG_FROBS,
                                                     "keys": keys}])

    # A numeral standing for a variable, with operands reordered or sides
    # swapped (synthetic statements): diag_ring_diffsq_01's identity with
    # b := 3 and its factors swapped, the same with its sides swapped, and
    # tr_ring_02's identity with b := 3 and its right side reordered. The sign
    # rule of the normalised keys keeps 3 apart from b (a - 3 counts as
    # a + 3), and the plain keys keep the operand order; only the
    # numerals_as_atoms key, which treats numerals as variables and sorts
    # operands, brings them back to their mothers' shapes.
    NUMERAL_FOR_VARIABLE_PROBES = (
        ("(a : ℤ) : (a + 3) * (a - 3) = a ^ 2 - 3 ^ 2",
         {SAME_SOURCE: [{"diag": ["diag_ring_diffsq_01"], "registry": ["diag_ring_diffsq_01"],
                         "keys": ["numerals_as_atoms"]}]}),
        ("(a : ℤ) : a ^ 2 - 3 ^ 2 = (a - 3) * (a + 3)",
         {SAME_SOURCE: [{"diag": ["diag_ring_diffsq_01"], "registry": ["diag_ring_diffsq_01"],
                         "keys": ["numerals_as_atoms"]}]}),
        ("(a : ℤ) : (a - 3) ^ 2 = a ^ 2 + 3 ^ 2 - 2 * a * 3",
         {"normalized_near_neighbors": [{"with": ["tr_ring_02"]}]}),
    )

    def test_numeral_for_a_variable_with_operands_reordered_fails(self):
        # One temporary catalog, one probe per held-out slot; every failure
        # list is checked slot by slot.
        slots = [pair[0] for pair in SLOT_PAIRS]
        cases = list(zip(slots, self.NUMERAL_FOR_VARIABLE_PROBES))
        rep = _slot_report({slot: probe for slot, (probe, _) in cases})
        self.assertFalse(rep["clean"])
        for slot, (probe, expected) in cases:
            with self.subTest(probe=probe):
                self.assertEqual(_slot_entries(rep, slot, OTHER_FAILURES + (SAME_SOURCE,)),
                                 expected)

    def test_consecutive_product_task_moved_back_into_heldout_fails_through_the_registry(self):
        # diag_frob_consec_01 or diag_frob_consec_02 with its former held-out
        # labels. The first statement is tr_frob's y ^ 3 = y after the change of
        # variables y = x + 1; the second says that every unit u = x ^ 2 + 3 x + 1
        # of ZMod 24 squares to 1. No structural comparison with train or dev sees
        # either (self.report checks that every other failure list is empty), and
        # the two statements differ in shape (three and four factors). Only the
        # registry entry of the task's own statement catches it, and the report
        # is clean once that entry is deleted on purpose.
        for tid in DIAG_CONSECS:
            with self.subTest(task=tid), tempfile.TemporaryDirectory() as tmp:
                root = _copy_fixtures(tmp)
                _relabel_as_heldout(root, tid, OLD_CONSEC_LABELS)
                rep = self.report(root)
                self.assertFalse(rep["clean"])
                self.assertEqual(rep[SAME_SOURCE], [{"heldout": tid, "diag": [],
                                                     "registry": [tid], "keys": ALL_KEYS}])
                path = root / T.SAME_SOURCE_REGISTRY_PATH
                registry = _read_json(path)
                del registry["statements"][tid]
                _write_json(path, registry)
                rep = self.report(root)
                self.assertEqual(rep[SAME_SOURCE], [])
                self.assertTrue(rep["clean"])

    def test_missing_or_malformed_registry_stops_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            st = T.FixtureStore(root)
            acc = st.grant_hidden("consistency_check")
            path = root / T.SAME_SOURCE_REGISTRY_PATH
            for bad in ([1], {"statements": []}, {"statements": {"t": {"variant_group": "vg"}}},
                        {"statements": {"t": {"variant_group": "vg", "statement_text": " "}}}):
                _write_json(path, bad)
                with self.assertRaises(T.FixtureError, msg=str(bad)):
                    T.contamination_report(st, acc)
            path.rename(root / "registry-moved-away.json")
            with self.assertRaises(T.FixtureError):
                T.contamination_report(st, acc)


class BinderSyntaxAndIdentifierProbeTests(unittest.TestCase):
    """Train, dev and same-source shapes written with bracketed ∀ binder
    groups, or with names that only Lean 4's identifier rules accept, in a
    held-out slot (synthetic statements). Each probe goes into ho_det_01 and
    its plain counterpart (the plain ∀ form, or ASCII names) into ho_det_02 of
    one temporary catalog; both fail, with the same matches in the
    statement-shape lists."""

    SHAPE_LISTS = ("near_neighbors", "sign_only_near_neighbors", "normalized_near_neighbors",
                   SAME_SOURCE)
    FROB = {"near_neighbors": [{"with": ["tr_frob_01", "tr_frob_02", "tr_frob_03"]}],
            "normalized_near_neighbors": [{"with": ["tr_frob_01", "tr_frob_02", "tr_frob_03"]}]}
    UNITS = {SAME_SOURCE: [{"diag": DIAG_FROBS, "registry": DIAG_FROBS, "keys": ALL_KEYS}]}
    DIFFSQ = {SAME_SOURCE: [{"diag": ["diag_ring_diffsq_01"], "registry": ["diag_ring_diffsq_01"],
                             "keys": ALL_KEYS}]}
    # (probe, plain counterpart, expected matches): bracketed groups (several,
    # and mixed with plain names; an instance binder binds no variable).
    BRACKETED = (
        (": ∀ (x : ZMod 13), x ^ 13 = x", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        (": ∀ {x : ZMod 13}, x ^ 13 = x", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        (": ∀ ⦃x : ZMod 13⦄, x ^ 13 = x", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        (": ∀ (x : ZMod 16), x ^ 2 = 0 ∨ x ^ 2 = 1 ∨ x ^ 2 = 4",
         ": ∀ x : ZMod 16, x ^ 2 = 0 ∨ x ^ 2 = 1 ∨ x ^ 2 = 4",
         {"near_neighbors": [{"with": ["dev_sq_02"]}],
          "normalized_near_neighbors": [{"with": ["dev_sq_02"]}],
          SAME_SOURCE: [{"diag": DIAG_CUBES, "registry": DIAG_CUBES,
                         "keys": ["signed_constants", "normalized"]}]}),
        (": ∀ (x : ZMod 11) (hx : x ≠ 0), x ^ (11 - 1) = 1",
         ": ∀ x : ZMod 11, x ≠ 0 → x ^ (11 - 1) = 1", UNITS),
        (": ∀ x (hx : x ≠ (0 : ZMod 11)), x ^ (11 - 1) = 1",
         ": ∀ x : ZMod 11, x ≠ 0 → x ^ (11 - 1) = 1", UNITS),
        (": ∀ [inst : Fact (Nat.Prime 11)] (x : ZMod 11), x ≠ 0 → x ^ (11 - 1) = 1",
         ": ∀ x : ZMod 11, x ≠ 0 → x ^ (11 - 1) = 1", UNITS),
        (": ∀ (a b : ℤ), (a - b) * (a + b) = a ^ 2 - b ^ 2",
         ": ∀ a b : ℤ, (a - b) * (a + b) = a ^ 2 - b ^ 2", DIFFSQ),
    )
    # (probe, counterpart with ASCII names, expected matches): subscripts,
    # Greek and letter-like names, and names with ! or ?.
    IDENTIFIERS = (
        (": ∀ x₁ : ZMod 13, x₁ ^ 13 = x₁", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        (": ∀ ε : ZMod 13, ε ^ 13 = ε", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        (": ∀ ℓ : ZMod 13, ℓ ^ 13 = ℓ", ": ∀ x : ZMod 13, x ^ 13 = x", FROB),
        ("(xₐ : ZMod 13) : xₐ ^ 13 = xₐ", "(y : ZMod 13) : y ^ 13 = y", FROB),
        ("(α β : ℤ) : (α - β) * (α + β) = α ^ 2 - β ^ 2",
         "(c d : ℤ) : (c - d) * (c + d) = c ^ 2 - d ^ 2", DIFFSQ),
        ("(a! b! : ℤ) : (a! + b!) ^ 2 = a! ^ 2 + 2 * a! * b! + b! ^ 2",
         "(c d : ℤ) : (c + d) ^ 2 = c ^ 2 + 2 * c * d + d ^ 2",
         {"near_neighbors": [{"with": ["tr_ring_01"]}],
          "normalized_near_neighbors": [{"with": ["tr_ring_01"]}]}),
        (": ∀ y? : ZMod 24, y? * (y? + 1) * (y? + 2) * (y? + 3) = 0",
         ": ∀ y : ZMod 24, y * (y + 1) * (y + 2) * (y + 3) = 0",
         {SAME_SOURCE: [{"diag": ["diag_frob_consec_02"], "registry": ["diag_frob_consec_02"],
                         "keys": ALL_KEYS}]}),
    )

    def check(self, cases):
        # Three cases share one temporary catalog: each probe and its plain
        # counterpart take a pair of held-out slots. The statement-shape lists
        # compare each held-out statement on its own, so the entries of a
        # slot are those it would have alone, and any of them fails the report.
        for start in range(0, len(cases), len(SLOT_PAIRS)):
            batch = list(zip(SLOT_PAIRS, cases[start:start + len(SLOT_PAIRS)]))
            rep = _slot_report({slot: text for slots, (probe, plain, _) in batch
                                for slot, text in zip(slots, (probe, plain))})
            self.assertFalse(rep["clean"])
            for slots, (probe, _plain, expected) in batch:
                with self.subTest(probe=probe):
                    for slot in slots:
                        self.assertEqual(_slot_entries(rep, slot, self.SHAPE_LISTS), expected,
                                         slot)

    def test_bracketed_forall_binders_fail_like_the_plain_form(self):
        self.check(self.BRACKETED)

    def test_lean_identifiers_fail_like_ascii_names(self):
        self.check(self.IDENTIFIERS)


class AnswerReuseTests(unittest.TestCase):
    def test_check_answer_reuse(self):
        art = S.Artifact(task_id="t", theorem_fingerprint="a" * 64, env_fingerprint="e" * 64,
                         steps=({"action_id": "ring_close", "binding": {}},), tactic_text="ring")
        h = S.sha256_text("ring")
        self.assertTrue(T.check_answer_reuse(art, {h: ("b" * 64, "cert-x")}))
        self.assertFalse(T.check_answer_reuse(art, {h: ("a" * 64, "cert-x")}))
        self.assertFalse(T.check_answer_reuse(art, {}))


class LeanConsistencyTests(unittest.TestCase):
    def test_committed_fixtures_consistent(self):
        st = _store()
        self.assertEqual(T.check_lean_consistency(st, st.grant_hidden("consistency_check")), [])

    def test_tampered_solution_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            sol = root / "hidden" / "tr_piles_01" / "Solution.lean"
            text = sol.read_text(encoding="utf-8")
            with open(sol, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text.replace("-- @step:inv_step", "-- @step:simp_close"))
            sol2 = root / "hidden" / "tr_ring_01" / "Solution.lean"
            text2 = sol2.read_text(encoding="utf-8")
            with open(sol2, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text2.replace("  ring\n", "  native_decide\n"))
            chal = root / "tasks" / "train" / "tr_frob_01" / "Challenge.lean"
            ctext = chal.read_text(encoding="utf-8")
            with open(chal, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(ctext.replace("x ^ 5 = x", "x ^ 5 = x + 0"))
            st = T.FixtureStore(root)
            problems = T.check_lean_consistency(st, st.grant_hidden("consistency_check"))
            joined = "\n".join(problems)
            self.assertIn("tr_piles_01: @step tags", joined)
            self.assertIn("tr_ring_01: Solution.lean fails the lexical check (forbidden_token)", joined)
            self.assertIn("tr_frob_01: statement_hash differs", joined)

    def test_unreachable_marks_are_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_fixtures(tmp)
            sim = root / "sim"
            g = _read_json(sim / "ho_orbit_01.json")          # mark removed
            g["reference_reachable"] = True
            del g["unreachable"]
            _write_json(sim / "ho_orbit_01.json", g)
            g = _read_json(sim / "diag_frob_units_02.json")   # off-menu tag without the mark
            g["reference_reachable"] = True
            del g["unreachable"]
            _write_json(sim / "diag_frob_units_02.json", g)
            g = _read_json(sim / "tr_piles_01.json")          # mark on a reachable train task
            g["reference_reachable"] = False
            g["unreachable"] = {"reason": "binder_cannot_resolve", "note": "synthetic"}
            _write_json(sim / "tr_piles_01.json", g)
            g = _read_json(sim / "ho_norm_02.json")           # wrong reason
            g["unreachable"]["reason"] = "outside_base_menu"
            _write_json(sim / "ho_norm_02.json", g)
            sol = root / "hidden" / "ho_norm_01" / "Solution.lean"
            text = sol.read_text(encoding="utf-8")
            with open(sol, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text.replace("-- @step:inv_step", "-- @step:mystery_step"))
            st = T.FixtureStore(root)
            joined = "\n".join(T.check_lean_consistency(st, st.grant_hidden("consistency_check")))
            self.assertIn("ho_orbit_01: reference path marked reachable, but steps", joined)
            self.assertIn("diag_frob_units_02: @step tags ['fermat_close'] differ", joined)
            self.assertIn("diag_frob_units_02: goal graph has no reference path", joined)
            self.assertIn("tr_piles_01: marked unreachable, but the binder derives every "
                          "reference step", joined)
            self.assertIn("tr_piles_01: only held-out and diag_same_source tasks may have an "
                          "unreachable reference path", joined)
            # the committed marks on eval-phase tasks are accepted
            self.assertNotIn("diag_frob_units_01", joined)
            self.assertIn("ho_norm_02: goal graph unreadable", joined)
            self.assertIn("ho_norm_01: @step tags", joined)


if __name__ == "__main__":
    unittest.main()
