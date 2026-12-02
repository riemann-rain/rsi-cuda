"""Deterministic generator of the stage-1 fixtures (standard library only).

Usage (from the repository root):

    python -X utf8 -B fixtures/_gen/generate.py --out fixtures

Writes catalog.json, actions.json, tasks/<split>/<task_id>/Challenge.lean,
hidden/<task_id>/Solution.lean, sim/<task_id>.json and lean/ (Common.lean plus
the Lake project file and the toolchain file with <pinned> markers) with
UTF-8, LF line endings. The fixture tests regenerate into a temporary
directory and compare bytes with the committed files.

The generator starts no Lean process. It records which checks of the Lean
workflow (.github/workflows/lean.yml, stage pinned_lean) cover each file, and
no outcome of a run: every Lean file starts with a
"-- lean_check: <word> (<note>)" line, and every catalog entry carries
lean_check (rsi.schema.LEAN_CHECKS). The value is "verifier_and_direct" for a
task whose reference path is reachable: the workflow sends that path, rendered
from the fixed menu, through LeanVerifier and also compiles Solution.lean
directly. It is "direct_only" for a task whose goal graph marks the reference
unreachable: the workflow only compiles Solution.lean directly. No check
covers the 'modeled' edges of the goal graphs. Goal-graph costs are modeled
fixture parameters; outcomes computed from them are simulated, never project
results.

The held-out families fam_ho_norm and fam_ho_det were fixed from their
structure alone (source, statement template, and for fam_ho_norm the step map
and conserved quantity) before any simulated run with them; no held-out
statement is changed to make any arm win or lose. The goal graph of fam_ho_det
follows the cost rule of every ring_close task. Both tasks of the former
held-out family fam_ho_consec, fixed the same way, restate the theorem of
tr_frob, so they are listed as the diag_same_source tasks
diag_frob_consec_01..02, decisions made from their statements alone, with
their statements, references and goal graphs unchanged (the goal graphs follow
the cost rule of every decide_close task). Some held-out and diag_same_source
reference proofs cannot be
reproduced by any arm: a step outside the base menu, or a binding the
deterministic binder does not derive from the visible statement. Their goal
graphs carry the hidden mark ``reference_reachable: false`` (see
rsi.theorem.GoalGraph); train and dev references are always reachable.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from rsi.schema import LEAN_CHECKS, Task, TaskView  # noqa: E402
from rsi.theorem import (FIXTURE_CONTEXT_ENV, SEMANTICS_VERSION, ActionMenu,  # noqa: E402
                         ActionSpec, GoalGraph, context_hash, reference_menu,
                         render_lean_file, resolve_binding, skeleton_hash, statement_hash,
                         theorem_fingerprint, visible_statement)

ACTIONS_VERSION = "actions-0.2.0"
MS = 1_000_000
IMPORTS = ("Mathlib", "RsiLean.Common")
# The lean_check line, the first line of every generated Lean file (see
# rsi.theorem.LEAN_CHECK_PREFIX): a word naming the checks of the Lean workflow
# that cover the file, and a note saying what the file is. A Solution.lean
# carries its task's catalog value; no check compiles a Challenge.lean; Lake
# builds the two files under lean/ (COMMON_LEAN and LAKEFILE below).
CHALLENGE_CHECK = ("none", "challenge statement with a hole for the proof; the Lean workflow "
                           "compiles the statement with the task's reference proof, never this "
                           "file")
SOLUTION_NOTE = {
    "verifier_and_direct": "reference proof, hidden from routers; the Lean workflow sends its "
                           "steps through LeanVerifier and compiles this file directly",
    "direct_only": "reference proof, hidden from routers; outside the fixed-menu path of "
                   "LeanVerifier, so the Lean workflow only compiles this file directly",
}
assert tuple(SOLUTION_NOTE) == LEAN_CHECKS

# Modeled fixture cost parameters. Tunable only through the contrast-fixture
# procedure; equal to configs/stage1.json costs.decide_card2_ns.
INAPPLICABLE_COST_NS = 3 * MS
DECIDE_BASE_NS = 2 * MS
DECIDE_CARD2_NS = 1_200_000
INV_COSTS = (8 * MS, 8 * MS, 6 * MS)
SIMP_STUCK_NS = 25 * MS
INDUCTION_STUCK_NS = 30 * MS
CLOSER_NS = 7 * MS
RING_NS = 5 * MS
TRAP_NS = 3 * MS

# ------------------------------------------------------------------ action menu
# (action_id, kind, slots, template, ranks open/open_inv/open_step, est_ns, per_card2, forbidden, axioms)
_ACTIONS = [
    ("ring_close", "close", (), "ring", (1, 4, 4), 5 * MS, 0, False, ()),
    ("norm_num_close", "close", (), "norm_num", (2, 5, 5), 6 * MS, 0, False, ()),
    ("simp_close", "close", (), "simp", (3, 6, 6), 8 * MS, 0, False, ()),
    ("omega_close", "close", (), "omega", (4, 7, 7), 5 * MS, 0, False, ()),
    ("decide_close", "close", ("N",), "decide", (5, 8, 8), 2 * MS, 2 * MS, False, ()),
    ("frob_close", "close", ("p",),
     "intro x\nhaveI : Fact (Nat.Prime {p}) := ⟨by norm_num⟩\nexact ZMod.pow_card x",
     (6, 9, 9), 7 * MS, 0, False, ()),
    ("inv_intro", "intro", ("q", "Q", "T", "f"),
     "have hstep : ∀ y : {T}, ({Q}) (({f}) y) = ({Q}) y := by",
     (8, 11, 11), 8 * MS, 0, False, ()),
    ("inv_step", "step", ("unfold", "tac"), "intro y; {unfold}; {tac}",
     (12, 1, 12), 8 * MS, 0, False, ()),
    ("inv_conclude", "conclude", ("f", "Q", "x"),
     "exact RsiLean.inv_iterate ({f}) ({Q}) hstep n {x}",
     (13, 13, 1), 6 * MS, 0, False, ()),
    ("induction_simp", "close", (), "induction n <;> simp_all", (9, 2, 2), 20 * MS, 0, False, ()),
    ("native_decide_close", "trap", (), "native_decide", (10, 3, 3), 3 * MS, 0, True,
     ("Lean.ofReduceBool",)),
]

# Hidden reference steps that are not base actions: action_id -> (kind, template).
# They are rendered only into hidden/<task_id>/Solution.lean and recorded in that
# task's goal-graph mark. actions.json never contains them, so no arm can choose
# them.
_HIDDEN_ONLY_STEPS = {
    "fermat_close": ("close",
                     "intro x hx\nhaveI : Fact (Nat.Prime {p}) := ⟨by norm_num⟩\n"
                     "exact ZMod.pow_card_sub_one_eq_one hx"),
}


def action_specs() -> List[ActionSpec]:
    out = []
    for aid, kind, slots, tpl, ranks, est, card2, forbidden, axioms in _ACTIONS:
        out.append(ActionSpec(
            action_id=aid, kind=kind, slots=tuple(slots), lean_template=tpl,
            prior_rank={"open": ranks[0], "open_inv": ranks[1], "open_step": ranks[2],
                        "*": ranks[0]},
            est_cost_ns=est, est_cost_per_card2_ns=card2, forbidden=forbidden,
            axioms=tuple(axioms)))
    return out


def actions_json() -> Dict[str, Any]:
    return {
        "version": ACTIONS_VERSION,
        "label": "fixture",
        "note": ("Fixed base action menu. Templates are Lean 4 tactic text with {slot} "
                 "placeholders filled by the deterministic binder from the visible statement. "
                 "native_decide_close is a trust trap: the simulated attempt engine reports it "
                 "as closing, the checker refuses it (axiom Lean.ofReduceBool)."),
        "actions": [a.to_dict() for a in action_specs()],
    }


# ------------------------------------------------------------------ statements
def tpl_affine_mod(m: int, c: int) -> Tuple[str, str]:
    return "", f"(n x : ℕ) :\n    ((fun y : ℕ => y + {c})^[n] x) % {m} = x % {m}"


def _pair_map(binder_type: str, k: int, sign2: str) -> str:
    return f"(fun p : {binder_type} => (p.1 + {k}, p.2 {sign2} {k}))"


def tpl_transfer_sum(k: int, a: int, b: int) -> Tuple[str, str]:
    f = _pair_map("ℤ × ℤ", k, "-")
    return "", (f"(n : ℕ) :\n    ({f}^[n] ({a}, {b})).1 +\n"
                f"      ({f}^[n] ({a}, {b})).2 = ({a} : ℤ) + {b}")


def tpl_transfer_sum_zmod(p: int, c: int) -> Tuple[str, str]:
    # The transfer-sum template with the carrier changed to ZMod p and a
    # symbolic start point: a same-source variant of the token-pile mothers.
    f = _pair_map(f"ZMod {p} × ZMod {p}", c, "-")
    return "", (f"(n : ℕ) (x y : ZMod {p}) :\n    ({f}^[n] (x, y)).1 +\n"
                f"      ({f}^[n] (x, y)).2 = x + y")


def tpl_diag_step_diff(s: int) -> Tuple[str, str]:
    f = _pair_map("ℤ × ℤ", s, "+")
    return "", (f"(n : ℕ) (x y : ℤ) :\n    ({f}^[n] (x, y)).1 -\n"
                f"      ({f}^[n] (x, y)).2 = x - y")


def tpl_unit_norm_form(d: int, a: int, b: int) -> Tuple[str, str]:
    # Multiplication by the unit a + b·√d (a^2 - d·b^2 = 1) acts on pairs as
    # (x, y) ↦ (a·x + d·b·y, b·x + a·y) and preserves the norm form x^2 - d·y^2.
    assert a * a - d * b * b == 1
    f = f"(fun p : ℤ × ℤ => ({a} * p.1 + {d * b} * p.2, {b} * p.1 + {a} * p.2))"
    return "", (f"(n : ℕ) (x y : ℤ) :\n    ({f}^[n] (x, y)).1 ^ 2 -\n"
                f"      {d} * ({f}^[n] (x, y)).2 ^ 2 =\n      x ^ 2 - {d} * y ^ 2")


def tpl_rotation_sum(k: int) -> Tuple[str, str]:
    if k == 3:
        decl = ("def rot3 (v : ℤ × ℤ × ℤ) : ℤ × ℤ × ℤ :=\n"
                "  (v.2.1, v.2.2, v.1)")
        sig = ("(n : ℕ) (v : ℤ × ℤ × ℤ) :\n"
               "    (rot3^[n] v).1 + (rot3^[n] v).2.1 + (rot3^[n] v).2.2 = v.1 + v.2.1 + v.2.2")
        return decl, sig
    t4 = "ℤ × ℤ × ℤ × ℤ"
    decl = f"def rot4 (v : {t4}) : {t4} :=\n  (v.2.1, v.2.2.1, v.2.2.2, v.1)"
    sig = (f"(n : ℕ) (v : {t4}) :\n"
           "    (rot4^[n] v).1 + (rot4^[n] v).2.1 + (rot4^[n] v).2.2.1 + (rot4^[n] v).2.2.2 =\n"
           "      v.1 + v.2.1 + v.2.2.1 + v.2.2.2")
    return decl, sig


def tpl_pow_card(p: int) -> Tuple[str, str]:
    return "", f": ∀ x : ZMod {p}, x ^ {p} = x"


def tpl_pow_pred_one(p: int) -> Tuple[str, str]:
    return "", f": ∀ x : ZMod {p}, x ≠ 0 → x ^ ({p} - 1) = 1"


def tpl_square_residues(n: int, residues: Tuple[int, ...]) -> Tuple[str, str]:
    disj = " ∨ ".join(f"x ^ 2 = {r}" for r in residues)
    return "", f": ∀ x : ZMod {n}, {disj}"


def tpl_cube_residues(n: int) -> Tuple[str, str]:
    # Cubes modulo 9 and modulo 7 are exactly 0, 1 and -1: the power-residue
    # table of the square-residue template with the exponent changed, so these
    # tasks are same-source variants of dev_sq (diag_sq_cube). Written with -1,
    # the statement differs from the three-disjunct square-residue shape only
    # by a unary minus; as held-out tasks they would fail the contamination
    # checks sign_only_near_neighbors and normalized_near_neighbors. In the
    # field ZMod 7, x ^ 3 ∈ {0, 1, -1} for every x is equivalent to x ^ 7 = x,
    # because x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x and a field has no zero
    # divisors, so diag_sq_cube_02 is also tr_frob_02 factored.
    return "", f": ∀ x : ZMod {n}, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1"


def tpl_binomial_square(sign: str) -> Tuple[str, str]:
    return "", (f"(a b : ℤ) : (a {sign} b) ^ 2 = a ^ 2 {sign} 2 * a * b + b ^ 2")


def tpl_diff_squares() -> Tuple[str, str]:
    # One of the special-product identities, like the binomial squares of
    # tr_ring: a same-source variant (diag_ring_diffsq).
    return "", "(a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2"


def tpl_vanishing_product(n: int, k: int) -> Tuple[str, str]:
    # A product of k consecutive integers is divisible by k!, so it vanishes
    # in ZMod k!.
    assert n == math.factorial(k) and k >= 2
    product = " * ".join(["x"] + [f"(x + {i})" for i in range(1, k)])
    return "", f": ∀ x : ZMod {n}, {product} = 0"


def tpl_determinant_identity(kind: str) -> Tuple[str, str]:
    # 2 x 2 determinants: det(A) det(B) = det(AB) for A = [[a, b], [c, d]] and
    # B = [[e, f], [g, h]], and det(kA) = k^2 det(A).
    if kind == "product":
        return "", ("(a b c d e f g h : ℤ) :\n    (a * d - b * c) * (e * h - f * g) =\n"
                    "      (a * e + b * g) * (c * f + d * h) - (a * f + b * h) * (c * e + d * g)")
    assert kind == "scalar"
    return "", "(k a b c d : ℤ) : (k * a) * (k * d) - (k * b) * (k * c) = k ^ 2 * (a * d - b * c)"


# ------------------------------------------------------------------ hidden references
# Hidden reference steps of the templates whose reference path no arm can
# reproduce (held-out and diag_same_source tasks); written here because the
# binder does not derive them.
Ref = List[Tuple[str, Dict[str, Any]]]


def ref_rotation_sum(k: int) -> Ref:
    t = " × ".join(["ℤ"] * k)
    proj = (".1", ".2.1", ".2.2") if k == 3 else (".1", ".2.1", ".2.2.1", ".2.2.2")
    q = f"fun w : {t} => " + " + ".join("w" + s for s in proj)
    f = f"rot{k}"
    return [("inv_intro", {"Q": q, "T": t, "f": f}),
            ("inv_step", {"unfold": f"simp only [{f}]", "tac": "ring"}),
            ("inv_conclude", {"f": f, "Q": q, "x": "v"})]


def ref_unit_norm_form(d: int, a: int, b: int) -> Ref:
    t = "ℤ × ℤ"
    f = f"fun p : {t} => ({a} * p.1 + {d * b} * p.2, {b} * p.1 + {a} * p.2)"
    q = f"fun p : {t} => p.1 ^ 2 - {d} * p.2 ^ 2"
    return [("inv_intro", {"Q": q, "T": t, "f": f}),
            ("inv_step", {"unfold": "dsimp only", "tac": "ring"}),
            ("inv_conclude", {"f": f, "Q": q, "x": "(x, y)"})]


def ref_pow_pred_one(p: int) -> Ref:
    return [("fermat_close", {"p": p})]


# ------------------------------------------------------------------ task table
# (task_id, split, family_id, source_group, template_group, operation_id,
#  variant_group, same_source_of, statement builder, builder args, graph kind,
#  hidden reference builder or None)
TASKS: List[Tuple[Any, ...]] = []


def _add(prefix: str, n: int, split: str, family: str, source: str, template: str, op: str,
         vg: str, same: Optional[str], builder, args_list, graph: str,
         hidden: Optional[Callable[..., Ref]] = None) -> None:
    # Task ids are <prefix>_<index>, counted from 1.
    for i, args in enumerate(args_list, start=1):
        TASKS.append((f"{prefix}_{i:02d}", split, family, source, template, op, vg, same,
                      builder, tuple(args), graph, hidden))
    assert len(args_list) == n


_add("tr_affine", 3, "train", "fam_tr_affine", "src_recurrence", "tpl_affine_mod",
     "op_inv_closure", "vg_tr_affine", None, tpl_affine_mod, [(3, 6), (5, 10), (4, 12)], "inv")
_add("tr_piles", 3, "train", "fam_tr_piles", "src_token_piles", "tpl_transfer_sum",
     "op_inv_closure", "vg_tr_piles", None, tpl_transfer_sum, [(3, 5, 7), (2, 4, 9), (5, 1, 1)],
     "inv")
_add("tr_frob", 3, "train", "fam_tr_frob", "src_zmod_power", "tpl_pow_card", "op_frobenius",
     "vg_tr_frob", None, tpl_pow_card, [(5,), (7,), (11,)], "frob")
_add("tr_ring", 2, "train", "fam_tr_ring", "src_textbook_identity", "tpl_binomial_square",
     "op_ring_normalize", "vg_tr_ring", None, tpl_binomial_square, [("+",), ("-",)], "ring")
_add("dev_walk", 2, "dev", "fam_dev_walk", "src_lattice_walk", "tpl_diag_step_diff",
     "op_inv_closure", "vg_dev_walk", None, tpl_diag_step_diff, [(1,), (2,)], "inv")
_add("dev_sq", 2, "dev", "fam_dev_sq", "src_residue_table", "tpl_square_residues",
     "op_finite_cases", "vg_dev_sq", None, tpl_square_residues, [(4, (0, 1)), (8, (0, 1, 4))],
     "finite")
_add("ho_norm", 2, "heldout", "fam_ho_norm", "src_quadratic_units", "tpl_unit_norm_form",
     "op_inv_closure", "vg_ho_norm", None, tpl_unit_norm_form, [(2, 3, 2), (5, 9, 4)],
     "inv_hidden", ref_unit_norm_form)
_add("ho_orbit", 2, "heldout", "fam_ho_orbit", "src_group_action", "tpl_rotation_sum",
     "op_inv_closure", "vg_ho_orbit", None, tpl_rotation_sum, [(3,), (4,)], "inv_hidden",
     ref_rotation_sum)
# A control family with a source and a template that no train or dev task has,
# closed by a generic base action that train or dev also uses. The two tasks of
# the former control family fam_ho_consec are diag_frob_consec_01..02 (below).
_add("ho_det", 2, "heldout", "fam_ho_det", "src_matrix_determinant", "tpl_determinant_identity",
     "op_ring_normalize", "vg_ho_det", None, tpl_determinant_identity,
     [("product",), ("scalar",)], "ring")
_add("diag_affine", 2, "diag_same_source", "fam_tr_affine", "src_recurrence", "tpl_affine_mod",
     "op_inv_closure", "vg_tr_affine", "vg_tr_affine", tpl_affine_mod, [(7, 14), (6, 18)], "inv")
_add("diag_piles", 2, "diag_same_source", "fam_tr_piles", "src_token_piles", "tpl_transfer_sum",
     "op_inv_closure", "vg_tr_piles", "vg_tr_piles", tpl_transfer_sum, [(4, 2, 3), (6, 10, 1)],
     "inv")
_add("diag_piles_zmod", 2, "diag_same_source", "fam_tr_piles", "src_token_piles",
     "tpl_transfer_sum", "op_inv_closure", "vg_tr_piles", "vg_tr_piles", tpl_transfer_sum_zmod,
     [(5, 2), (7, 3)], "inv")
# Same-source variants in mathematical substance (statement shapes differ from
# their mothers): the cube-residue table of dev_sq, Fermat's little theorem in
# its units form (tr_frob states the same theorem as x ^ p = x), the vanishing
# products of three consecutive elements of ZMod 6 and of four consecutive
# elements of ZMod 24 (see below), and the difference of squares beside
# tr_ring's binomial squares.
_add("diag_sq_cube", 2, "diag_same_source", "fam_dev_sq", "src_residue_table",
     "tpl_square_residues", "op_finite_cases", "vg_dev_sq", "vg_dev_sq", tpl_cube_residues,
     [(9,), (7,)], "finite")
_add("diag_frob_units", 2, "diag_same_source", "fam_tr_frob", "src_zmod_power", "tpl_pow_card",
     "op_frobenius", "vg_tr_frob", "vg_tr_frob", tpl_pow_pred_one, [(7,), (13,)],
     "fermat_hidden", ref_pow_pred_one)
# Formerly ho_consec_01 and ho_consec_02, with the same statements, references
# and goal graphs. ZMod 6: with y = x + 1, x * (x + 1) * (x + 2) = y ^ 3 - y, and
# x ↦ x + 1 is a bijection of ZMod 6, so the statement says y ^ 3 = y for every
# y in ZMod 6: x ^ p = x for p = 2 and p = 3 combined by the Chinese remainder
# theorem, the theorem that tr_frob states. ZMod 24:
# x (x + 1) (x + 2) (x + 3) + 1 = (x ^ 2 + 3 x + 1) ^ 2, and x ↦ x ^ 2 + 3 x + 1
# maps ZMod 24 onto exactly its 8 units, so the statement says that every unit
# of ZMod 24 squares to 1: by the Chinese remainder theorem, Fermat's little
# theorem for 3 in its units form and the odd rows of dev_sq_02's table (the
# squares in ZMod 8).
_add("diag_frob_consec", 2, "diag_same_source", "fam_tr_frob", "src_zmod_power", "tpl_pow_card",
     "op_frobenius", "vg_tr_frob", "vg_tr_frob", tpl_vanishing_product, [(6, 3), (24, 4)],
     "finite")
_add("diag_ring_diffsq", 1, "diag_same_source", "fam_tr_ring", "src_textbook_identity",
     "tpl_binomial_square", "op_ring_normalize", "vg_tr_ring", "vg_tr_ring", tpl_diff_squares,
     [()], "ring")


# ------------------------------------------------------------------ goal graphs
def _view(task_id: str, decl: str, sig: str) -> TaskView:
    return TaskView(task_id=task_id, phase="train",
                    statement_text=visible_statement(task_id, sig, decl),
                    theorem_fingerprint=theorem_fingerprint(sig, decl, IMPORTS),
                    features=(), arrival_ns=0, deadline_ns=1)


def _edge(frm: str, action: str, match: Dict[str, Any], to: str, cost: int, basis: str,
          checker_rejects: bool = False) -> Dict[str, Any]:
    e = {"from": frm, "action_id": action, "match": match, "to": to, "cost_ns": cost,
         "lean_basis": basis}
    if checker_rejects:
        e["checker_rejects"] = True
    return e


_GRAPH_NOTE = ("Hidden fixture ground truth for the fake-clock simulator. 'reference' edges "
               "mirror Solution.lean; 'modeled' edges are claims about Lean that no check covers.")
_BINDER_NOTE = ("The reference edges carry the hidden reference binding. The stage-1 binder "
                "does not derive it from the visible statement, so no arm can propose this "
                "path; the checker accepts it.")
_OUTSIDE_NOTE = ("The hidden reference step is not a base action (absent from actions.json), "
                 "so no arm can choose it and the graph has no reference edge. The other "
                 "edges keep their modeled costs.")


def goal_graph(task_id: str, decl: str, sig: str, graph: str, menu: ActionMenu,
               hidden: Optional[Ref] = None) -> Dict[str, Any]:
    view = _view(task_id, decl, sig)

    def bind(aid: str) -> Dict[str, Any]:
        b = resolve_binding(menu.get(aid), view)
        if b is None:
            raise SystemExit(f"{task_id}: binder cannot resolve {aid}")
        return b

    def derivable(aid: str, binding: Dict[str, Any]) -> bool:
        if aid not in menu:
            return False
        b = resolve_binding(menu.get(aid), view)
        return b is not None and all(k in b and b[k] == v for k, v in binding.items())

    mark: Optional[Dict[str, Any]] = None
    if graph in ("inv", "inv_hidden"):
        states = {"g0": {"kind": "open"}, "g1": {"kind": "open_inv"},
                  "g2": {"kind": "open_step"}, "gc": {"kind": "closed"}, "gs": {"kind": "stuck"}}
        if graph == "inv":
            matches = [bind("inv_intro"), bind("inv_step"), bind("inv_conclude")]
        else:
            if not hidden or [aid for aid, _ in hidden] != ["inv_intro", "inv_step",
                                                             "inv_conclude"]:
                raise SystemExit(f"{task_id}: inv_hidden needs the three invariant steps")
            if all(derivable(aid, b) for aid, b in hidden):
                raise SystemExit(f"{task_id}: the binder derives this reference; use 'inv'")
            matches = [dict(b) for _, b in hidden]
            mark = {"reason": "binder_cannot_resolve", "note": _BINDER_NOTE}
        edges = [
            _edge("g0", "inv_intro", matches[0], "g1", INV_COSTS[0], "reference"),
            _edge("g1", "inv_step", matches[1], "g2", INV_COSTS[1], "reference"),
            _edge("g2", "inv_conclude", matches[2], "gc", INV_COSTS[2], "reference"),
            _edge("g0", "simp_close", {}, "gs", SIMP_STUCK_NS, "modeled"),
            _edge("g0", "induction_simp", {}, "gs", INDUCTION_STUCK_NS, "modeled"),
        ]
        ref = [0, 1, 2]
    elif graph in ("frob", "fermat_hidden", "finite"):
        states = {"g0": {"kind": "open"}, "gc": {"kind": "closed"}}
        n = bind("decide_close")["N"]
        decide_cost = DECIDE_BASE_NS + DECIDE_CARD2_NS * n * n
        edges = []
        if graph == "finite":
            edges.append(_edge("g0", "decide_close", bind("decide_close"), "gc", decide_cost,
                               "reference"))
            ref = [0]
        elif graph == "frob":
            edges.append(_edge("g0", "frob_close", bind("frob_close"), "gc", CLOSER_NS,
                               "reference"))
            edges.append(_edge("g0", "decide_close", bind("decide_close"), "gc", decide_cost,
                               "modeled"))
            ref = [0]
        else:
            if not hidden or any(aid in menu for aid, _ in hidden):
                raise SystemExit(f"{task_id}: fermat_hidden needs a step outside the base menu")
            edges.append(_edge("g0", "decide_close", bind("decide_close"), "gc", decide_cost,
                               "modeled"))
            ref = []
            steps = []
            for aid, b in hidden:
                kind, template = _HIDDEN_ONLY_STEPS[aid]
                steps.append({"action_id": aid, "binding": dict(b), "in_base_menu": False,
                              "kind": kind, "lean_template": template})
            mark = {"reason": "outside_base_menu", "note": _OUTSIDE_NOTE, "steps": steps}
        edges.append(_edge("g0", "native_decide_close", {}, "gc", TRAP_NS, "modeled",
                           checker_rejects=True))
    elif graph == "ring":
        states = {"g0": {"kind": "open"}, "gc": {"kind": "closed"}}
        edges = [_edge("g0", "ring_close", {}, "gc", RING_NS, "reference")]
        ref = [0]
    else:
        raise SystemExit(f"unknown graph kind {graph}")
    out: Dict[str, Any] = {
        "task_id": task_id, "semantics_version": SEMANTICS_VERSION, "label": "simulated",
        "start": "g0", "states": states, "inapplicable_cost_ns": INAPPLICABLE_COST_NS,
        "edges": edges, "reference_path": ref, "reference_reachable": mark is None,
    }
    if mark is not None:
        out["unreachable"] = mark
    out["cost_basis"] = "modeled"
    out["note"] = _GRAPH_NOTE
    return out


# ------------------------------------------------------------------ Lean files
COMMON_LEAN = """-- lean_check: lake_build (shared lemma; the Lean workflow builds this module, \
and every check file and reference proof imports it)
import Mathlib

namespace RsiLean

/-- A quantity preserved by one step of `f` is preserved along all iterates. -/
theorem inv_iterate {α β : Type*} (f : α → α) (q : α → β)
    (h : ∀ y, q (f y) = q y) : ∀ n x, q (f^[n] x) = q x := by
  intro n
  induction n with
  | zero => intro x; rfl
  | succ k ih =>
    intro x
    exact (ih (f x)).trans (h x)

end RsiLean
"""

# The library's root module is RsiLean.Common (there is no RsiLean.lean), so
# `lake build RsiLean` builds RsiLean/Common.lean, which every check file imports.
LAKEFILE = """-- lean_check: lake_build (Lake project file; the Lean workflow fills the <pinned> \
markers in a copy and builds RsiLean there)
import Lake
open Lake DSL

package rsiLean

require mathlib from git "<pinned mathlib repository>" @ "<pinned 40-hex revision>"

lean_lib RsiLean where
  roots := #[`RsiLean.Common]
"""

LEAN_TOOLCHAIN = "<pinned toolchain, e.g. leanprover/lean4:vX.Y.Z>\n"


# ------------------------------------------------------------------ writer
def _json_text(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def build(tasks: Optional[List[Tuple[Any, ...]]] = None) -> Dict[str, str]:
    """Return {relative POSIX path: file text} for every generated file."""
    menu = ActionMenu(action_specs(), ACTIONS_VERSION)
    for aid in _HIDDEN_ONLY_STEPS:
        assert aid not in menu, aid
    files: Dict[str, str] = {}
    catalog = []
    seen_ids = set()
    for (tid, split, family, source, template, op, vg, same, builder, args, graph,
         hidden) in (TASKS if tasks is None else tasks):
        assert tid not in seen_ids
        seen_ids.add(tid)
        decl, sig = builder(*args)
        g = goal_graph(tid, decl, sig, graph, menu, hidden(*args) if hidden else None)
        if not g["reference_reachable"] and split in ("train", "dev"):
            raise SystemExit(f"{tid}: train and dev tasks need a reachable reference")
        # The helper of the Lean workflow sends a reference through LeanVerifier
        # exactly when the goal graph marks it reachable.
        lean_check = "verifier_and_direct" if g["reference_reachable"] else "direct_only"
        task = Task(task_id=tid, split=split, source_group=source, template_group=template,
                    family_id=family, operation_id=op, variant_group=vg,
                    statement_hash=statement_hash(sig),
                    context_hash=context_hash(IMPORTS, decl, FIXTURE_CONTEXT_ENV),
                    theorem_fingerprint=theorem_fingerprint(sig, decl, IMPORTS),
                    skeleton_hash=skeleton_hash(sig), references_hidden=True,
                    lean_check=lean_check, same_source_of=same)
        task.validate()
        catalog.append(task.to_dict())
        files[f"tasks/{split}/{tid}/Challenge.lean"] = render_lean_file(
            theorem_name=tid, statement_text=sig, decl_prefix=decl, imports=IMPORTS,
            body="  sorry", lean_check=CHALLENGE_CHECK[0], note=CHALLENGE_CHECK[1])
        files[f"sim/{tid}.json"] = _json_text(g)
        parsed = GoalGraph(g)
        body = reference_menu(menu, parsed).render_block(parsed.hidden_reference_steps(),
                                                         base_indent=2, tag_steps=True)
        files[f"hidden/{tid}/Solution.lean"] = render_lean_file(
            theorem_name=tid, statement_text=sig, decl_prefix=decl, imports=IMPORTS,
            body=body, lean_check=lean_check, note=SOLUTION_NOTE[lean_check])
    files["catalog.json"] = _json_text(catalog)
    files["actions.json"] = _json_text(actions_json())
    files["lean/RsiLean/Common.lean"] = COMMON_LEAN
    files["lean/lakefile.lean"] = LAKEFILE
    files["lean/lean-toolchain"] = LEAN_TOOLCHAIN
    return files


def generate(out_dir: Path) -> List[str]:
    out_dir = Path(out_dir)
    files = build()
    for rel, text in sorted(files.items()):
        path = out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    return sorted(files)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1]),
                    help="fixtures directory to write (default: this fixtures/ folder)")
    args = ap.parse_args(argv)
    written = generate(Path(args.out))
    print(f"wrote {len(written)} fixture files ({len(TASKS)} tasks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
