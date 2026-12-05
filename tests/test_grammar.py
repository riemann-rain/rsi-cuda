"""rsi.grammar: the visible grammar of the fixed menu, the plan space of the
fixtures and rule first_error_step/0.2.0."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from rsi import grammar as G
from rsi import verifier as V
from rsi.schema import SchemaError, Step
from rsi.theorem import FixtureStore, resolve_binding

REPO = Path(__file__).resolve().parents[1]
CONFIG = json.loads((REPO / "configs" / "stage3.json").read_text(encoding="utf-8"))
# Plans per task under the grammar and the binder (trap plans included).
PLANS_PER_TASK = {
    "dev_sq_01": 8, "dev_sq_02": 8, "dev_walk_01": 13, "dev_walk_02": 13, "diag_affine_01": 13,
    "diag_affine_02": 13, "diag_frob_consec_01": 8, "diag_frob_consec_02": 8,
    "diag_frob_units_01": 8, "diag_frob_units_02": 8, "diag_piles_01": 13, "diag_piles_02": 13,
    "diag_piles_zmod_01": 17, "diag_piles_zmod_02": 17, "diag_ring_diffsq_01": 6,
    "diag_sq_cube_01": 8, "diag_sq_cube_02": 8, "ho_det_01": 6, "ho_det_02": 6, "ho_norm_01": 6,
    "ho_norm_02": 6, "ho_orbit_01": 6, "ho_orbit_02": 6, "tr_affine_01": 13, "tr_affine_02": 13,
    "tr_affine_03": 13, "tr_frob_01": 8, "tr_frob_02": 8, "tr_frob_03": 8, "tr_piles_01": 13,
    "tr_piles_02": 13, "tr_piles_03": 13, "tr_ring_01": 6, "tr_ring_02": 6}
# The five measured errors at the nested `by` of frob_close: (task, line, column, data).
NESTED_BY_SHAPES = (
    ("dev_sq_01", 8, 33, "unsolved goals\nx : ZMod 4\n⊢ False"),
    ("dev_sq_02", 8, 33, "unsolved goals\nx : ZMod 8\n⊢ False"),
    ("diag_frob_consec_01", 8, 33, "unsolved goals\nx : ZMod 6\n⊢ False"),
    ("diag_frob_consec_02", 8, 34, "unsolved goals\nx : ZMod 24\n⊢ False"),
    ("diag_sq_cube_01", 8, 33, "unsolved goals\nx : ZMod 9\n⊢ False"),
)


def err(line, column, data="error"):
    return {"severity": "error", "pos": {"line": line, "column": column}, "data": data}


class Grammar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st = FixtureStore(REPO / "fixtures")
        cls.menu = cls.st.actions()
        cls.g = G.grammar_from_config(CONFIG["grammar"])

    def steps(self, task_id, actions):
        view = self.st.view_of(task_id)
        return [Step(action_id=a, binding=resolve_binding(self.menu.get(a), view)) for a in actions]

    def text(self, task_id, steps):
        return V.check_file_text(self.st.spec(task_id), self.menu.render_steps(steps))

    def test_state_after_follows_grammar(self):
        s = self.steps("tr_affine_01", ["inv_intro", "inv_step", "inv_conclude"])
        self.assertEqual(G.state_after(self.menu, self.g, []), "open")
        self.assertEqual(G.state_after(self.menu, self.g, s[:1]), "open_inv")
        self.assertEqual(G.state_after(self.menu, self.g, s[:2]), "open_step")
        self.assertEqual(G.state_after(self.menu, self.g, s), "closed")
        self.assertEqual(G.state_after(self.menu, self.g, self.steps("tr_ring_01", ["ring_close"])),
                         "closed")
        for bad in (s[1:2], s[:1] + s[:1], self.steps("tr_ring_01", ["ring_close"]) + s[:1]):
            with self.assertRaises(SchemaError):
                G.state_after(self.menu, self.g, bad)
        self.assertTrue(G.is_terminal(self.menu, self.g, s[2]))
        self.assertFalse(G.is_terminal(self.menu, self.g, s[0]))
        self.assertEqual([G.remaining_decisions(self.menu, self.g, x) for x in s], [3, 2, 1])
        self.assertEqual(len(G.grammar_digest(self.g)), 64)
        with self.assertRaises(SchemaError):
            G.grammar_from_config(dict(CONFIG["grammar"], version="menu-grammar/9"))

    def test_only_step_kind_at_open_inv(self):
        view = self.st.view_of("tr_affine_01")
        options, excluded = G.point_options(self.menu, self.g, view, "open_inv")
        self.assertEqual([o.action_id for o in options], ["inv_step"])
        self.assertEqual(set(excluded.values()), {"grammar"})
        self.assertEqual(set(excluded) | {"inv_step"}, set(self.menu.ids("open_inv")))
        ring, ex = G.point_options(self.menu, self.g, self.st.view_of("tr_ring_01"), "open")
        self.assertEqual([o.action_id for o in ring],
                         [a for a in self.menu.ids("open") if a not in ex])
        self.assertEqual(ex["inv_step"], "grammar")
        self.assertEqual(ex["inv_intro"], "unresolvable")

    def test_plan_space_counts(self):
        total = trap = 0
        files = set()
        per = {}
        for t in self.st.tasks():
            plans = G.enumerate_plans(self.menu, self.g, self.st.view_of(t.task_id))
            per[t.task_id] = len(plans)
            for p in plans:
                total += 1
                if p[-1].action_id == "native_decide_close":
                    trap += 1
                    continue
                files.add(hashlib.sha256(self.text(t.task_id, p).encode("utf-8")).hexdigest())
        self.assertEqual((total, trap, len(files)), (332, 48, 284))
        self.assertEqual(per, PLANS_PER_TASK)

    def test_request_set_ignores_tried_failed(self):
        view = self.st.view_of("tr_ring_01")
        before = G.point_options(self.menu, self.g, view, "open")
        options = before[0]
        kept, ex = G.engine_exclusions(self.menu, self.g, view, "open", [], options,
                                       frozenset({("open", "induction_simp")}))
        self.assertEqual(G.point_options(self.menu, self.g, view, "open"), before)
        self.assertEqual(ex, {"induction_simp": "tried_failed"})
        self.assertEqual([k.action_id for k in kept],
                         [o.action_id for o in options if o.action_id != "induction_simp"])

    def test_dead_end_exclusion(self):
        view = self.st.view_of("tr_affine_01")
        options = G.point_options(self.menu, self.g, view, "open")[0]
        kept, ex = G.engine_exclusions(self.menu, self.g, view, "open", [], options,
                                       frozenset({("open_inv", "inv_step")}))
        self.assertEqual(ex, {"inv_intro": "dead_end"})
        self.assertNotIn("inv_intro", [k.action_id for k in kept])
        closers = frozenset(("open_step", o.action_id) for o in
                            G.point_options(self.menu, self.g, view, "open_step")[0])
        _kept, ex2 = G.engine_exclusions(self.menu, self.g, view, "open", [], options, closers)
        self.assertEqual(ex2, {"inv_intro": "dead_end"})
        _kept, ex3 = G.engine_exclusions(self.menu, self.g, view, "open", [], options, frozenset())
        self.assertEqual(ex3, {})

    def test_line_map_multi_line_statement(self):
        one = next(t.task_id for t in self.st.tasks()
                   if "\n" not in self.st.spec(t.task_id).statement_text
                   and not self.st.spec(t.task_id).decl_prefix.strip())
        multi = next(t.task_id for t in self.st.tasks()
                     if self.st.spec(t.task_id).statement_text.count("\n") == 2
                     and not self.st.spec(t.task_id).decl_prefix.strip())
        maps = {}
        for tid in (one, multi):
            s = self.steps(tid, ["ring_close"])
            text = self.text(tid, s)
            maps[tid] = G.line_map(text, self.menu, s)
            lines = text.split("\n")
            lo, hi = maps[tid].steps[0]
            self.assertEqual(lines[lo - 1], "  ring")
            self.assertEqual(lines[maps[tid].theorem_by[0] - 1][maps[tid].theorem_by[1]:], "by")
        self.assertEqual(maps[multi].steps[0][0] - maps[one].steps[0][0], 2)
        self.assertEqual(maps[multi].theorem_by[0] - maps[one].theorem_by[0], 2)
        with self.assertRaises(SchemaError):
            G.line_map(self.text(one, self.steps(one, ["simp_close"])), self.menu,
                       self.steps(one, ["ring_close"]))

    def test_failing_step_single_step(self):
        s = self.steps("tr_ring_01", ["omega_close"])
        lm = G.line_map(self.text("tr_ring_01", s), self.menu, s)
        line = lm.steps[0][0]
        self.assertEqual(G.failing_step(lm, [err(line, 2, "omega could not prove the goal")]),
                         G.Blame(step=0, kind="in_step", line=line, column=2))
        self.assertEqual(G.failing_step(lm, []), G.Blame(None, "none", None, None))
        self.assertEqual(G.failing_step(lm, [{"severity": "warning", "pos": {"line": line,
                                                                              "column": 2}}]),
                         G.Blame(None, "none", None, None))

    def test_unsolved_theorem_by_charges_last_top_level_step(self):
        s = self.steps("tr_affine_01", ["inv_intro", "inv_step", "ring_close"])
        lm = G.line_map(self.text("tr_affine_01", s), self.menu, s)
        self.assertEqual(lm.last_top_level, 2)
        b = G.failing_step(lm, [err(*lm.theorem_by, "unsolved goals\n⊢ x")])
        self.assertEqual((b.step, b.kind), (2, "theorem_by"))
        r = self.steps("tr_ring_01", ["norm_num_close"])
        lr = G.line_map(self.text("tr_ring_01", r), self.menu, r)
        self.assertEqual(G.failing_step(lr, [err(*lr.theorem_by, "unsolved goals\n⊢ y")]).step, 0)
        intro_by = [n for n in lm.nested_by if n[0] == lm.steps[0][1]]
        self.assertEqual(len(intro_by), 1)
        self.assertEqual(intro_by[0][2], 1)       # the block's last step (inv_step)
        b2 = G.failing_step(lm, [err(intro_by[0][0], intro_by[0][1], "unsolved goals\n⊢ z")])
        self.assertEqual((b2.step, b2.kind), (1, "nested_by"))

    def test_nested_by_inside_frob_close_charged_to_frob_close(self):
        for tid, line, col, data in NESTED_BY_SHAPES:
            s = self.steps(tid, ["frob_close"])
            text = self.text(tid, s)
            lm = G.line_map(text, self.menu, s)
            self.assertEqual(text.split("\n")[line - 1][col:col + 2], "by", tid)
            msgs = [err(line, col, data), err(*lm.theorem_by, "unsolved goals\nx : ZMod 4\n⊢ False")]
            self.assertEqual(G.failing_step(lm, msgs),
                             G.Blame(step=0, kind="nested_by", line=line, column=col), tid)

    def test_in_step_error_beats_theorem_by_unsolved(self):
        s = self.steps("tr_affine_01", ["inv_intro", "inv_step", "ring_close"])
        lm = G.line_map(self.text("tr_affine_01", s), self.menu, s)
        step_line = lm.steps[1][0]
        msgs = [err(*lm.theorem_by, "unsolved goals\n⊢ a"), err(step_line, 4, "simp made no progress")]
        self.assertEqual(G.failing_step(lm, msgs), G.Blame(1, "in_step", step_line, 4))
        intro_by = next(n for n in lm.nested_by if n[0] == lm.steps[0][1])
        msgs2 = [err(intro_by[0], intro_by[1], "unsolved goals\n⊢ b"),
                 err(step_line, 4, "linarith failed")]
        self.assertEqual(G.failing_step(lm, msgs2).kind, "in_step")

    def test_error_outside_steps_is_outside(self):
        s = self.steps("tr_ring_01", ["ring_close"])
        text = self.text("tr_ring_01", s)
        lm = G.line_map(text, self.menu, s)
        b = G.failing_step(lm, [err(1, 0, "unknown package")])
        self.assertEqual((b.step, b.kind, b.line), (None, "outside", 1))
        b2 = G.failing_step(lm, [err(lm.theorem_by[0], 0, "type expected")])
        self.assertEqual(b2.kind, "outside")
        self.assertEqual(G.failing_step(lm, [{"severity": "error", "data": "x"}]).kind, "outside")

    def test_check_file_text_equals_build_check_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tc = V.LeanToolchain(lean_executable="lean", lean_sha256="0" * 64,
                                 toolchain_name="t", mathlib_rev="a" * 40,
                                 lake_manifest_sha256="b" * 64, lean_path=(tmp,),
                                 olean_digest="c" * 64, max_heartbeats=1,
                                 common_lean_sha256="d" * 64)
            lv = V.LeanVerifier(tc, V.LeanLimits(1, 1, 1), self.st,
                                self.st.grant_hidden("lean_verifier"), Path(tmp))
            for t in self.st.tasks():
                spec = self.st.spec(t.task_id)
                for sample in ("ring", "intro x\nhave h : True := by\n  trivial\n\nexact h"):
                    self.assertEqual(V.check_file_text(spec, sample),
                                     lv.build_check_file(spec, sample))


if __name__ == "__main__":
    unittest.main()
