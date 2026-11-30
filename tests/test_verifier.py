"""Unit tests for rsi.verifier: lexical trust check, SimVerifier (label
sim_check, simulated), macro admission certificates and the pure parts of the
pinned LeanVerifier.

Without a toolchain, the LeanVerifier is tested on precheck (fixed-menu
binding and lexical second layer), check-file text, argv, message parsing
(hand-written synthetic message samples), process-limit values, the on-disk
environment check (synthetic temporary .olean trees), the lean_path check and
the toolchain-missing path. Where verify() would launch Lean, _run_lean is
replaced by a stub that returns synthetic messages.

One test starts Lean (LeanVerifierLiveTests). It needs a pinned toolchain
record: the file named by the environment variable RSI_LEAN_TOOLCHAIN_FILE,
which may lie anywhere on disk, or else configs/lean_toolchain.local.json.
With neither, it is skipped and no test starts a subprocess. A record named
by the variable must be usable: if it cannot be read, is refused, or names an
executable or a lean_path that cannot be used, the test fails, and the failure
names the reason, not the file.
"""

import dataclasses
import gc
import json
import os
import shutil
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

from rsi import manifest as MF
from rsi import schema as S
from rsi import theorem as T
from rsi import verifier as V
from rsi.events import IndexSnapshot

REPO = Path(__file__).resolve().parents[1]
FIX = REPO / "fixtures"
COMMON_LEAN = FIX / "lean" / "RsiLean" / "Common.lean"
ENV1 = S.sha256_hex({"kind": "simulated", "sim_semantics_version": "0.1.0"})
ENV2 = S.sha256_hex({"kind": "simulated", "sim_semantics_version": "0.1.0-alt"})
EMPTY = IndexSnapshot(index_version=0, visible_ns=0, evidence_ids=(), macro_ids=())
LOCAL_TOOLCHAIN = REPO / "configs" / "lean_toolchain.local.json"


def _sim(store=None, env=ENV1):
    store = store or T.FixtureStore(FIX)
    return V.SimVerifier(store, store.grant_hidden("sim_verifier"), env_fingerprint=env,
                         menu=store.actions(), verify_base_ns=4_000_000,
                         verify_per_step_ns=2_000_000)


def _ref_steps(store, task_id):
    return store.goal_graph(task_id, store.grant_hidden("sim_engine")).reference_path()


def _artifact(store, task_id, steps=None, *, env=ENV1, fingerprint=None, text=None,
              used_macro_id=None):
    steps = list(_ref_steps(store, task_id) if steps is None else steps)
    menu = store.actions()
    if text is None:
        text = menu.render_steps(steps) if steps else ""
    return S.Artifact(task_id=task_id,
                      theorem_fingerprint=fingerprint or store.task(task_id).theorem_fingerprint,
                      env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                      tactic_text=text, used_macro_id=used_macro_id)


def _verify(sv, art, task_id=None, **kw):
    kw.setdefault("library", EMPTY)
    kw.setdefault("macros", {})
    return sv.verify(art, task_id=task_id or art.task_id, seed=23, attempt_no=1,
                     checked_ns=1_000, **kw)


class LexicalTests(unittest.TestCase):
    CASES = [
        ("ring", None),
        ("intro y; dsimp only; omega", None),
        ("induction n <;> simp_all", None),
        ("intro x\nhaveI : Fact (Nat.Prime 5) := ⟨by norm_num⟩\nexact ZMod.pow_card x", None),
        ("have hstep : ∀ y : ℕ, (fun y : ℕ => y % 3) y = (fun y : ℕ => y % 3) y := by\n"
         "  intro y; dsimp only; omega", None),
        ("· ring", None),
        ("| zero => rfl", None),
        ("sorry", "forbidden_token"),
        ("exact sorryAx _", "forbidden_token"),
        ("native_decide", "forbidden_token"),
        ("ring\naxiom cheat : False", "forbidden_token"),
        ("decide +native", "forbidden_token"),
        ("set_option maxHeartbeats 0 in ring", "forbidden_token"),
        ("exact Lean.ofReduceBool _ _ rfl", "forbidden_token"),
        ("@[simp] theorem x : True := trivial", "forbidden_token"),
        ("#eval 1", "forbidden_token"),
        ("exact?", "not_allowlisted"),
        ("ring; exact?", "not_allowlisted"),
        ("have h : 1 = 1 := by exact?", "not_allowlisted"),
        ("aesop", "not_allowlisted"),
        ("nlinarith [sq_nonneg a]", None),
    ]
    # The second layer added for the Lean path (forbidden characters, identifier
    # prefixes, char literals, no unchecked non-letter lines, case arms, 'by').
    HARDENED = [
        ("rfl\n#synth Inhabited Nat", "forbidden_token"),
        ("exact (x /- note -/)", "forbidden_token"),
        ("/-- doc -/\nring", "forbidden_token"),
        ("exact \"s\"", "forbidden_token"),
        ("exact `foo", "forbidden_token"),
        ("exact «x»", "forbidden_token"),
        ("exact f $ x", "forbidden_token"),
        ("open Nat in ring", "forbidden_token"),
        ("exact (open Nat in foo)", "forbidden_token"),
        ("exact unsafeBaseIO", "forbidden_token"),
        ("exact Foo.unsafeCast x", "forbidden_token"),
        ("exact Foo._unsafe_rec", "forbidden_token"),
        ("run_cmd pure ()", "forbidden_token"),
        ("exact Foo.run_x", "forbidden_token"),
        ("ring simproc s (Nat.succ _) := fun _ => pure x", "forbidden_token"),
        ("ring\ndsimproc_decl d (Nat.succ _) := fun _ => pure x", "forbidden_token"),
        ("exact '('\ntheorem t : True := trivial", "forbidden_token"),
        ("ring\n= 1", "not_allowlisted"),
        ("ring\n1 + 1", "not_allowlisted"),
        ("ring\n+ rfl", "not_allowlisted"),
        ("| zero", "not_allowlisted"),
        ("| aesop", "not_allowlisted"),
        ("| theorem t : True := trivial", "forbidden_token"),     # command keyword
        ("exact (by\n  exact?)", "not_allowlisted"),
        ("exact (by(exact?))", "not_allowlisted"),
        ("exact (foo\n| a) => ring\naesop", "not_allowlisted"),
        ("exact (foo\n| a) => ring\ntheorem t : True := trivial", "forbidden_token"),
        ("exact (foo\n  bar)", None),
        ("exact (by\n  simp; ring)", None),
        ("exact h'", None),
        ("exact (f' x)", None),
        ("exact my_unsafe_lemma", None),
        ("exact rerun_lemma", None),
        ("| ⟨a, b⟩ => simp", None),
    ]

    def test_table(self):
        for text, want in self.CASES:
            self.assertEqual(V.lexical_trust_check(text), want, text)

    def test_hardened_table(self):
        for text, want in self.HARDENED:
            self.assertEqual(V.lexical_trust_check(text), want, text)

    def test_finding_names_the_problem(self):
        self.assertEqual(V.lexical_finding("rfl\n#synth Inhabited Nat"), ("forbidden_token", "token #"))
        self.assertEqual(V.lexical_finding("exact unsafeIO"),
                         ("forbidden_token", "identifier unsafeIO"))
        self.assertEqual(V.lexical_finding("exact '('"), ("forbidden_token", "char literal"))
        self.assertEqual(V.lexical_finding("ring\n= 1"), ("not_allowlisted", "head: ="))
        self.assertEqual(V.lexical_finding("| zero"), ("not_allowlisted", "case arm without =>"))
        self.assertIsNone(V.lexical_finding("ring"))
        self.assertEqual(V.lexical_finding(None)[0], "not_allowlisted")

    def test_comments_are_removed_before_brackets_are_counted(self):
        # a '(' inside a '--' comment does not turn the next line into a continuation
        self.assertEqual(V.lexical_finding("ring -- (\naesop"),
                         ("not_allowlisted", "head: aesop"))

    def test_identifier_boundaries(self):
        self.assertIsNone(V.forbidden_token_in("exact my_sorry_free_lemma"))
        self.assertEqual(V.forbidden_token_in("exact Foo.sorry"), "sorry")
        self.assertIsNone(V.lexical_trust_check("exact admitted_lemma"))
        self.assertIsNone(V.forbidden_token_in("intro x; induction n; fin_cases h"))

    def test_every_menu_template_except_trap_is_clean(self):
        """Every action of the fixed menu, rendered with the binder for every
        fixture task of every split, passes the hardened filter (the trap is
        refused). Iterates over whatever the menu and catalog contain."""
        st = T.FixtureStore(FIX)
        n = 0
        for t in st.tasks():
            view = st.view_of(t.task_id)
            for spec in st.actions().all():
                b = T.resolve_binding(spec, view)
                if b is None:
                    continue
                text = st.actions().render(S.Step(action_id=spec.action_id, binding=b))
                want = "forbidden_token" if spec.forbidden else None
                self.assertEqual(V.lexical_trust_check(text), want, (t.task_id, spec.action_id))
                n += 1
        self.assertGreater(n, len(st.tasks()))

    def test_every_reference_path_passes_the_hardened_filter(self):
        st = T.FixtureStore(FIX)
        menu = st.actions()
        for t in st.tasks():
            ref = _ref_steps(st, t.task_id)
            for text in (menu.render_steps(ref), menu.render_block(ref, base_indent=2)):
                self.assertIsNone(V.lexical_finding(text), (t.task_id, text))

    def test_every_menu_rendering_of_every_task_view_passes(self):
        """For every fixture task of every split, the menu renders each action
        whose binding resolve_binding derives from the task's view: single
        steps, every ordered pair of such steps (each step boundary and the
        indentation rule of render_steps), and the indented block form. All of
        them pass the lexical layer; the trap alone is refused. Iterates over
        whatever the catalog and the menu contain."""
        st = T.FixtureStore(FIX)
        menu = st.actions()
        n_tasks = n_pairs = 0
        for t in st.tasks():
            view = st.view_of(t.task_id)
            steps = []
            for spec in menu.all():
                b = T.resolve_binding(spec, view)
                if b is None:
                    continue
                step = S.Step(action_id=spec.action_id, binding=b)
                want = "forbidden_token" if spec.forbidden else None
                self.assertEqual(V.lexical_trust_check(menu.render(step)), want,
                                 (t.task_id, spec.action_id))
                if not spec.forbidden:
                    steps.append(step)
            self.assertTrue(steps, t.task_id)
            n_tasks += 1
            for first in steps:
                for second in steps:
                    pair = [first, second]
                    for text in (menu.render_steps(pair), menu.render_block(pair, base_indent=2)):
                        self.assertIsNone(V.lexical_finding(text),
                                          (t.task_id, first.action_id, second.action_id))
                    n_pairs += 1
        self.assertEqual(n_tasks, len(st.tasks()))
        self.assertGreater(n_pairs, n_tasks)

    # Head checks inside tactic blocks at any bracket depth ('aesop' and
    # 'exact?' stand for tactics outside the allowlist).
    STRUCTURE = [
        ("exact (by simp; aesop)", "head: aesop"),
        ("refine ⟨by simp; aesop, ?_⟩", "head: aesop"),
        ("exact (by\n  show _\n  aesop)", "head: aesop"),
        ("exact (by\n  show _; aesop)", "head: aesop"),
        ("exact (by\n  show _ <;> aesop)", "head: aesop"),
        ("simp [show 1 = 1 by aesop]", "head: aesop"),
        ("exact fun x => by\n  aesop", "head: aesop"),
        ("have h : 1 = 1 := by\n  simp\n  aesop", "head: aesop"),
        ("exact ⟨by norm_num, by aesop⟩", "head: aesop"),
        ("ring; (simp; exact?)", "head: exact?"),
        ("{ simp; aesop }", "head: aesop"),
        ("intro x <;> (induction x <;> aesop)", "head: aesop"),
        ("| ⟨a, b⟩ => simp; aesop", "head: aesop"),
        ("| ⟨a, b => simp", "case arm without =>"),
        ("· simp\n  · aesop", "head: aesop"),
        # '<|>' and case arms in the middle of a segment
        ("simp <|> aesop", "head: aesop"),
        ("(simp <|> aesop)", "head: aesop"),
        ("exact (by simp <|> aesop)", "head: aesop"),
        ("cases h with | inl h => aesop | inr h => simp", "head: aesop"),
        ("cases h with | inl h => simp | inr h => aesop", "head: aesop"),
        ("| inl h => simp | inr h => aesop", "head: aesop"),
        ("exact (by cases h with | inl h => aesop | inr h => simp)", "head: aesop"),
        ("induction n with | zero => simp | succ k ih", "case arm without =>"),
        ("rcases h with h | h", "case arm without =>"),     # every '|' at block depth is an arm
        ("exact (foo (by simp)\n  bar)", None),        # term continuation
        ("exact (h (by simp) foo\n  bar)", None),
        ("have h : 1 = 1 := by\n  simp\nexact h", None),
        ("simp [show 1 = 1 by rfl]", None),
        ("exact ⟨by norm_num, h⟩", None),
        ("exact by_cases_lemma h", None),
        ("simp <|> ring", None),
        ("induction n with | zero => simp | succ k ih => simp_all", None),
        ("rcases h with (h | h)", None),                # inside brackets: a term, not an arm
        ("exact f <| g x", None),                       # '<|', '|>' and '||' are operators
        ("exact x |>.symm", None),
        ("exact a || b", None),
    ]

    def test_heads_inside_tactic_blocks_at_any_depth(self):
        for text, want in self.STRUCTURE:
            got = V.lexical_finding(text)
            self.assertEqual(got, None if want is None else ("not_allowlisted", want), text)

    def test_command_keywords_anywhere(self):
        for kw in V.COMMAND_KEYWORDS:
            for text in (f"ring\n{kw} x", f"ring {kw} x", f"exact (foo\n  {kw} x)"):
                self.assertEqual(V.lexical_finding(text),
                                 ("forbidden_token", f"command keyword {kw}"), text)
        for text in ("exact my_def_lemma", "exact endpoint", "exact Definition", "exact h.local'"):
            self.assertIsNone(V.lexical_finding(text), text)

    def test_native_is_a_word(self):
        self.assertEqual(V.lexical_finding("decide +native"),
                         ("forbidden_token", "token decide +native"))
        for text in ("decide  +native", "decide\t+native", "decide (config := { native := true })",
                     "decide (config := {native:=true})"):
            self.assertEqual(V.lexical_finding(text), ("forbidden_token", "token native"), text)
        self.assertEqual(V.forbidden_token_in("native_decide"), "native_decide")
        self.assertIsNone(V.lexical_finding("exact nativeLemma"))

    def test_tactic_options_config_and_disch_are_words(self):
        for text in ("simp (config := { arith := true })", "omega (config := {})",
                     "decide (config := ⟨false, true, true, false⟩)"):
            self.assertEqual(V.lexical_finding(text), ("forbidden_token", "token config"), text)
        for text in ("simp (disch := foo) [h]", "field_simp (disch := aesop)"):
            self.assertEqual(V.lexical_finding(text), ("forbidden_token", "token disch"), text)
        self.assertEqual(V.lexical_finding("simp (discharger := aesop) [h]"),
                         ("forbidden_token", "token discharger"))
        for text in ("exact configuration_lemma", "exact discharged", "exact h.config'"):
            self.assertIsNone(V.lexical_finding(text), text)

    def test_says_is_a_word(self):
        # 'X says Y' runs Y, which is not at the head of a segment
        for text in ("rfl says trivial", "simp? says simp only [h]", "ring  says\n  aesop"):
            self.assertEqual(V.lexical_finding(text), ("forbidden_token", "token says"), text)
        for text in ("exact says_lemma", "exact saysSo", "exact h.says'"):
            self.assertIsNone(V.lexical_finding(text), text)


# Free-text payloads that pass a naive lexical filter.
PAYLOADS = {
    "guard_unsafe_base_io": "rfl\n#guard unsafeBaseIO (pure true)",
    "guard_escaped_io_process": ("rfl\n#guard unsafeBaseIO ((«IO».Process.output {cmd := \"x\"})"
                                 ".toBaseIO >>= fun _ => pure true)"),
    "block_comment_hides_run_meta": "rfl /- ( -/\nrun_meta logInfo \"x\"",
    "string_bracket_hides_run_elab": "simp [show \"(\" = \"(\" from rfl]\nrun_elab pure ()",
    "exact_unsafe_io": "exact unsafeIO",
    "synth_command": "rfl\n#synth Inhabited Nat",
}
# Payloads that put a tactic into a 'by' block inside brackets, ask for native
# evaluation with other spacing or syntax, run elaborator or network code,
# start a command on a line inside an unclosed bracket, hide a tactic behind
# '<|>', in a case arm or after 'says' (which runs the tactic after it), or
# set a tactic option ('config', 'disch', 'discharger'): payload -> (reason,
# detail).
BLOCK_PAYLOADS = {
    "exact by_elab do pure (default)": ("forbidden_token", "token by_elab"),
    "exact (by simp; polyrith)": ("forbidden_token", "token polyrith"),
    "refine ⟨by simp; polyrith, ?_⟩": ("forbidden_token", "token polyrith"),
    "exact (by\n  show _\n  polyrith)": ("forbidden_token", "token polyrith"),
    "exact (by\n  show _; polyrith)": ("forbidden_token", "token polyrith"),
    "exact (by\n  show _\n  exact?)": ("not_allowlisted", "head: exact?"),
    "decide  +native": ("forbidden_token", "token native"),
    "decide (config := { native := true })": ("forbidden_token", "token native"),
    "exact (foo\ninitialize bar : Unit ← pure ())": ("forbidden_token",
                                                    "command keyword initialize"),
    "simp <|> aesop": ("not_allowlisted", "head: aesop"),
    "cases h with | inl h => aesop | inr h => simp": ("not_allowlisted", "head: aesop"),
    "decide (config := ⟨false, true, true, false⟩)": ("forbidden_token", "token config"),
    "simp (disch := foo) [h]": ("forbidden_token", "token disch"),
    "simp (discharger := foo) [h]": ("forbidden_token", "token discharger"),
    "rfl says trivial": ("forbidden_token", "token says"),
    "simp says exact?": ("forbidden_token", "token says"),
    "ring says aesop": ("forbidden_token", "token says"),
}


class LeanPayloadTests(unittest.TestCase):
    """Each payload, carried by a valid step list of tr_ring_01, is refused by
    the lexical filter and by LeanVerifier.precheck; with the filter switched
    off, the fixed-menu binding alone still refuses it."""

    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lv = V.LeanVerifier(_toolchain(), LIMITS, self.st, self.st.grant_hidden("lean_verifier"),
                                 Path(self.tmp.name) / "verify")
        self.env = self.lv.env_fingerprint()
        self.spec = self.st.spec("tr_ring_01")
        self.steps = list(_ref_steps(self.st, "tr_ring_01"))

    def _assert_rejected(self, key):
        text = PAYLOADS[key]
        self.assertEqual(V.lexical_trust_check(text), "forbidden_token", key)
        art = _artifact(self.st, "tr_ring_01", self.steps, env=self.env, text=text)
        reason, diag = self.lv.precheck_detail(art, self.spec)
        self.assertEqual(reason, "forbidden_token", key)
        self.assertIn("lexical", diag)
        with mock.patch.object(V, "lexical_finding", return_value=None):
            self.assertEqual(self.lv.precheck(art, self.spec), "artifact_inconsistent", key)

    def test_payload_guard_unsafe_base_io(self):
        self._assert_rejected("guard_unsafe_base_io")

    def test_payload_guard_escaped_io_process(self):
        self._assert_rejected("guard_escaped_io_process")

    def test_payload_block_comment_hides_run_meta(self):
        self._assert_rejected("block_comment_hides_run_meta")

    def test_payload_string_bracket_hides_run_elab(self):
        self._assert_rejected("string_bracket_hides_run_elab")

    def test_payload_exact_unsafe_io(self):
        self._assert_rejected("exact_unsafe_io")

    def test_payload_synth_command(self):
        self._assert_rejected("synth_command")

    def test_block_payloads(self):
        for text, (reason, detail) in BLOCK_PAYLOADS.items():
            with self.subTest(text):
                self.assertEqual(V.lexical_finding(text), (reason, detail))
                art = _artifact(self.st, "tr_ring_01", self.steps, env=self.env, text=text)
                self.assertEqual(self.lv.precheck_detail(art, self.spec),
                                 (reason, {"lexical": detail}))
                with mock.patch.object(V, "lexical_finding", return_value=None):
                    self.assertEqual(self.lv.precheck_detail(art, self.spec),
                                     ("artifact_inconsistent",
                                      {"menu_binding": "text_is_not_the_menu_rendering"}))
                with mock.patch.object(V.subprocess, "Popen",
                                       side_effect=AssertionError("no process")):
                    cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=0)
                self.assertNotEqual(cert.kernel_verdict, "accept")

    def test_free_text_on_a_valid_step_list(self):
        for text in ("simp", "norm_num", "rfl", "ring\nring"):
            self.assertIsNone(V.lexical_trust_check(text), text)
            art = _artifact(self.st, "tr_ring_01", self.steps, env=self.env, text=text)
            self.assertEqual(self.lv.precheck_detail(art, self.spec),
                             ("artifact_inconsistent",
                              {"menu_binding": "text_is_not_the_menu_rendering"}), text)
            with mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
                cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=0)
            self.assertNotEqual(cert.kernel_verdict, "accept")


class SimVerifierTests(unittest.TestCase):
    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.sv = _sim(self.st)

    def test_accepts_every_reference_path_with_checker_label(self):
        checked = 0
        for t in self.st.tasks():
            graph = self.st.goal_graph(t.task_id, self.st.grant_hidden("sim_engine"))
            if graph.unreachable_reason == "outside_base_menu":
                # hidden reference outside the base menu: the graph has no reference edges
                self.assertEqual(graph.reference_path(), (), t.task_id)
                continue
            checked += 1
            cert = _verify(self.sv, _artifact(self.st, t.task_id))
            self.assertEqual(cert.kernel_verdict, "accept", t.task_id)
            self.assertEqual((cert.evidence_label, cert.recheck_label, cert.simulated),
                             ("sim_check", "sim_recheck", True))
            self.assertTrue(cert.verifier_version.startswith("sim-check/"))
            self.assertEqual(cert.diagnostic["recheck"], "agrees")
            self.assertNotEqual(cert.evidence_label, "sim_attempt")
            self.assertEqual(S.assert_single_evidence_family([cert.evidence_label,
                                                              cert.recheck_label]), "simulated")
        self.assertGreater(checked, 0)

    def test_certificate_is_deterministic_and_shared_for_identical_artifacts(self):
        art = _artifact(self.st, "tr_affine_01")
        c1, c2 = _verify(self.sv, art), _verify(_sim(), art)
        self.assertEqual(c1.to_dict(), c2.to_dict())
        self.assertEqual(c1.certificate_id,
                         S.stable_id("cert", "sim_check", "task_proof", art.artifact_hash(),
                                     art.theorem_fingerprint, ENV1))
        self.assertEqual(c1.service_ns, 4_000_000 + 3 * 2_000_000)
        gate = _verify(self.sv, art, subject="macro_gate")
        self.assertEqual(gate.subject, "macro_gate")
        self.assertNotEqual(gate.certificate_id, c1.certificate_id)

    def test_t01_environment_change(self):
        art = _artifact(self.st, "tr_affine_01", env=ENV1)
        c1 = _verify(self.sv, art)
        self.assertEqual(c1.kernel_verdict, "accept")
        sv2 = _sim(env=ENV2)
        old = _verify(sv2, art)
        self.assertEqual((old.kernel_verdict, old.reason_code), ("reject", "env_mismatch"))
        self.assertFalse(c1.is_valid_in(ENV2))
        self.assertTrue(c1.is_valid_in(ENV1))
        c2 = _verify(sv2, _artifact(self.st, "tr_affine_01", env=ENV2))
        self.assertEqual(c2.kernel_verdict, "accept")
        self.assertNotEqual(c1.certificate_id, c2.certificate_id)

    def test_t12_trust_gate(self):
        # (a) a valid proof of tr_affine_01 presented with tr_affine_02's fingerprint
        art = _artifact(self.st, "tr_affine_01",
                        fingerprint=self.st.task("tr_affine_02").theorem_fingerprint)
        self.assertEqual(_verify(self.sv, art).reason_code, "wrong_goal")
        # (b) the native_decide trap on tr_frob_01: the engine says closed, the checker refuses
        trap = [S.Step(action_id="native_decide_close", binding={})]
        graph = self.st.goal_graph("tr_frob_01", self.st.grant_hidden("sim_engine"))
        self.assertTrue(graph.run(trap, seed=23, attempt_no=1).closed)
        cert = _verify(self.sv, _artifact(self.st, "tr_frob_01", trap))
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("reject", "forbidden_axiom"))
        # (c) reference steps, but the text carries an extra axiom line
        ref = _artifact(self.st, "tr_affine_01")
        bad = _artifact(self.st, "tr_affine_01", text=ref.tactic_text + "\naxiom cheat : False")
        self.assertEqual(_verify(self.sv, bad).reason_code, "artifact_inconsistent")
        # (d) correct statement, wrong environment
        self.assertEqual(_verify(self.sv, _artifact(self.st, "tr_affine_01", env=ENV2)).reason_code,
                         "env_mismatch")
        for c in (cert, _verify(self.sv, bad)):
            self.assertNotEqual(c.kernel_verdict, "accept")
            self.assertIsNone(c.recheck_label)

    def test_missing_proof_wrong_task_and_partial_paths(self):
        empty = _artifact(self.st, "tr_ring_01", steps=[])
        self.assertEqual(_verify(self.sv, empty).reason_code, "missing_proof")
        blank = _artifact(self.st, "tr_ring_01", text="  \n")
        self.assertEqual(_verify(self.sv, blank).reason_code, "missing_proof")
        art = _artifact(self.st, "tr_ring_01")
        self.assertEqual(_verify(self.sv, art, task_id="tr_ring_02").reason_code, "wrong_goal")
        unknown = S.Artifact.from_dict(dict(art.to_dict(), task_id="no_such_task"))
        self.assertEqual(_verify(self.sv, unknown).reason_code, "wrong_goal")
        ref = list(_ref_steps(self.st, "ho_orbit_01"))
        self.assertEqual(_verify(self.sv, _artifact(self.st, "ho_orbit_01", ref[:2])).reason_code,
                         "does_not_close")
        cert = _verify(self.sv, _artifact(self.st, "ho_orbit_01", [ref[1]] + ref))
        self.assertEqual(cert.reason_code, "inapplicable_step")
        stuck = [S.Step(action_id="simp_close", binding={})]
        self.assertEqual(_verify(self.sv, _artifact(self.st, "ho_orbit_01", stuck)).reason_code,
                         "does_not_close")
        foreign = [S.Step(action_id="no_such_action", binding={})]
        self.assertEqual(_verify(self.sv, _artifact(self.st, "tr_ring_01", foreign, text="ring"))
                         .reason_code, "not_allowlisted")

    def test_copied_answer_does_not_transfer(self):
        # tr_affine_01's concrete steps presented for diag_affine_01 (a same-source variant)
        steps = _ref_steps(self.st, "tr_affine_01")
        art = _artifact(self.st, "diag_affine_01", steps)
        cert = _verify(self.sv, art)
        self.assertEqual(cert.reason_code, "inapplicable_step")
        self.assertEqual(cert.diagnostic["step_reason"], "binding_mismatch")
        accepted_art = _artifact(self.st, "tr_affine_01")
        accepted = {S.sha256_text(accepted_art.tactic_text):
                    (accepted_art.theorem_fingerprint, "cert-x")}
        self.assertEqual(_verify(self.sv, art, accepted=accepted).reason_code, "answer_reuse")
        # a generic tactic re-derived from the target is not an answer
        ring = _artifact(self.st, "ho_det_01")
        tr_ring = _artifact(self.st, "tr_ring_01")
        acc2 = {S.sha256_text(tr_ring.tactic_text): (tr_ring.theorem_fingerprint, "cert-y")}
        self.assertEqual(_verify(self.sv, ring, accepted=acc2).kernel_verdict, "accept")

    def _macro(self, env=ENV1, index_version=1):
        slots = ("Q", "T", "f", "q", "tac", "unfold", "x")
        transform = (
            {"action_id": "inv_intro", "binding": {"q": "?q", "Q": "?Q", "T": "?T", "f": "?f"},
             "macro_id": None, "macro_step_index": None},
            {"action_id": "inv_step", "binding": {"unfold": "?unfold", "tac": "?tac"},
             "macro_id": None, "macro_step_index": None},
            {"action_id": "inv_conclude", "binding": {"f": "?f", "Q": "?Q", "x": "?x"},
             "macro_id": None, "macro_step_index": None},
        )
        rec = S.PublishedMacro(
            macro_id="mac-synthetic", candidate_id="cand-synthetic",
            certificate_id="cert-macro-synthetic", evidence_ids=("cert-a", "cert-b"),
            origin_trace_ids=("cert-a", "cert-b"),
            source_groups=("src_recurrence", "src_token_piles"),
            entry={"required_features": ["has_iterate"]}, transform=transform,
            exit={"state_kind": "closed"}, contract={"verifier_label": "sim_check"},
            scope={"env_fingerprint": env}, slots=slots, index_version=index_version,
            persist_ns=10, visible_ns=30, revoked_version=None, last_verified_ns=10,
            env_fingerprint=env, gate_summary={"train_pass": 4})
        rec.validate()
        return rec.to_dict()

    def _macro_steps(self, task_id, macro_id="mac-synthetic"):
        out = []
        for k, s in enumerate(_ref_steps(self.st, task_id)):
            out.append(S.Step(action_id=s.action_id, binding=dict(s.binding),
                              macro_id=macro_id, macro_step_index=k))
        return out

    def test_macro_use_linked_to_admission_evidence(self):
        mac = self._macro()
        lib = IndexSnapshot(index_version=1, visible_ns=30, evidence_ids=("cert-macro-synthetic",),
                            macro_ids=("mac-synthetic",))
        steps = self._macro_steps("diag_piles_zmod_01")
        art = _artifact(self.st, "diag_piles_zmod_01", steps, used_macro_id="mac-synthetic")
        cert = _verify(self.sv, art, library=lib, macros={"mac-synthetic": mac})
        self.assertEqual(cert.kernel_verdict, "accept")
        self.assertEqual(cert.used_macro_id, "mac-synthetic")
        self.assertEqual(cert.macro_certificate_id, "cert-macro-synthetic")
        self.assertEqual(cert.origin_trace_ids, ("cert-a", "cert-b"))
        self.assertIn("cert-macro-synthetic", cert.dependency_ids)
        # not visible in the decision's snapshot
        self.assertEqual(_verify(self.sv, art, library=EMPTY, macros={"mac-synthetic": mac})
                         .reason_code, "macro_not_visible")
        # admitted in another environment
        other = self._macro(env=ENV2)
        self.assertEqual(_verify(self.sv, art, library=lib, macros={"mac-synthetic": other})
                         .reason_code, "macro_not_visible")
        # inconsistent slot assignment across the macro's steps
        bad = list(steps)
        b2 = dict(bad[2].binding, f="fun p : ZMod 5 × ZMod 5 => (p.1 + 3, p.2 - 3)")
        bad[2] = S.Step(action_id="inv_conclude", binding=b2, macro_id="mac-synthetic",
                        macro_step_index=2)
        art_bad = _artifact(self.st, "diag_piles_zmod_01", bad, used_macro_id="mac-synthetic")
        self.assertEqual(_verify(self.sv, art_bad, library=lib, macros={"mac-synthetic": mac})
                         .reason_code, "macro_mismatch")
        # macro steps without used_macro_id
        art_nouse = _artifact(self.st, "diag_piles_zmod_01", steps)
        self.assertEqual(_verify(self.sv, art_nouse, library=lib, macros={"mac-synthetic": mac})
                         .reason_code, "macro_mismatch")
        # truncated macro run
        art_short = _artifact(self.st, "diag_piles_zmod_01", steps[:2],
                              used_macro_id="mac-synthetic")
        self.assertEqual(_verify(self.sv, art_short, library=lib, macros={"mac-synthetic": mac})
                         .reason_code, "macro_mismatch")

    def test_recheck_disagreement_is_infra_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixtures"
            shutil.copytree(FIX, root)
            path = root / "sim" / "tr_ring_01.json"
            g = json.loads(path.read_text(encoding="utf-8"))
            g["edges"][0]["to"] = "g0"  # the re-checker's ground truth no longer closes
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(g, indent=2, ensure_ascii=False) + "\n")
            tampered = T.FixtureStore(root)

            class Split(V.SimVerifier):
                def fresh(self):
                    return _sim(tampered)

            sv = Split(self.st, self.st.grant_hidden("sim_verifier"), env_fingerprint=ENV1,
                       menu=self.st.actions(), verify_base_ns=1, verify_per_step_ns=1)
            cert = _verify(sv, _artifact(self.st, "tr_ring_01"))
            self.assertEqual((cert.kernel_verdict, cert.reason_code),
                             ("infra_error", V.RECHECK_REASON))
            self.assertEqual(cert.diagnostic["recheck"], "disagrees")

    def test_constructor_guards(self):
        with self.assertRaises(V.VerificationError):
            V.SimVerifier(self.st, self.st.grant_hidden("sim_engine"), env_fingerprint=ENV1,
                          menu=self.st.actions(), verify_base_ns=1, verify_per_step_ns=1)
        with self.assertRaises(V.VerificationError):
            V.SimVerifier(self.st, self.st.grant_hidden("sim_verifier"), env_fingerprint="x",
                          menu=self.st.actions(), verify_base_ns=1, verify_per_step_ns=1)
        other_menu = T.ActionMenu(list(self.st.actions().all())[:3], "actions-0.1.0")
        with self.assertRaises(V.VerificationError):
            V.SimVerifier(self.st, self.st.grant_hidden("sim_verifier"), env_fingerprint=ENV1,
                          menu=other_menu, verify_base_ns=1, verify_per_step_ns=1)

    def test_labels_cannot_be_mixed_or_forged(self):
        with self.assertRaises(S.SchemaError):
            S.assert_single_evidence_family(["sim_check", "lean_kernel"])
        cert = _verify(self.sv, _artifact(self.st, "tr_ring_01")).to_dict()
        for over in ({"evidence_label": "sim_attempt"}, {"simulated": False},
                     {"evidence_label": "lean_kernel"}, {"recheck_label": "lean_recheck"}):
            with self.assertRaises(S.SchemaError):
                S.Certificate.from_dict(dict(cert, **over))


def _toolchain(exe="/nonexistent/lean", sha="0" * 64, **over):
    d = dict(lean_executable=exe, lean_sha256=sha, toolchain_name="leanprover/lean4:vSYNTHETIC",
             mathlib_rev="a" * 40, lake_manifest_sha256="b" * 64,
             lean_path=("/synthetic/lib/lean",), olean_digest="c" * 64, max_heartbeats=200000,
             common_lean_sha256="d" * 64)
    d.update(over)
    return V.LeanToolchain(**d)


LIMITS = V.LeanLimits(timeout_ns=60_000_000_000, memory_bytes=4 << 30, output_bytes=1 << 20)
GATE_SUMMARY = {"train_pass": 2, "train_fail": 0, "dev_pass": 1, "dev_fail": 0, "dev_reject": 0}


def _candidate(label="sim_check", env=ENV1, contract=None):
    transform = (
        {"action_id": "inv_intro", "binding": {"q": "?q", "Q": "?Q", "T": "?T", "f": "?f"},
         "macro_id": None, "macro_step_index": None},
        {"action_id": "inv_step", "binding": {"unfold": "?unfold", "tac": "?tac"},
         "macro_id": None, "macro_step_index": None},
        {"action_id": "inv_conclude", "binding": {"f": "?f", "Q": "?Q", "x": "?x"},
         "macro_id": None, "macro_step_index": None},
    )
    cand = S.Candidate(
        candidate_id="cand-synthetic", kind="macro", parent_trace_ids=("cert-a", "cert-b"),
        source_groups=("src_recurrence", "src_token_piles"),
        entry={"required_features": ["has_iterate"]}, transform=transform,
        exit={"state_kind": "closed"},
        contract=({"verifier_label": label, "must_close": True} if contract is None
                  else contract),
        scope={"env_fingerprint": env}, slots=("Q", "T", "f", "q", "tac", "unfold", "x"),
        rule_version="synthetic-rule/0", dependency_ids=("cert-a", "cert-b"), est_cost_ns=1,
        created_ns=0, status="proposed")
    cand.validate()
    return cand


class AdmissionCertificateTests(unittest.TestCase):
    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.sv = _sim(self.st)
        self.gates = [_verify(self.sv, _artifact(self.st, tid), subject="macro_gate")
                      for tid in ("tr_affine_01", "tr_piles_01")]
        for g in self.gates:
            self.assertEqual(g.kernel_verdict, "accept")

    def test_accepted_aggregate_of_gate_checks(self):
        cand = _candidate()
        cert = self.sv.admission_certificate(cand, self.gates, gate_summary=GATE_SUMMARY,
                                             checked_ns=123)
        ahash = S.sha256_hex([dict(s) for s in cand.transform])
        self.assertEqual(cert.certificate_id,
                         S.stable_id("cert", "sim_check", "macro_gate", ahash, None, ENV1))
        self.assertEqual((cert.subject, cert.task_id, cert.theorem_fingerprint),
                         ("macro_gate", None, None))
        self.assertEqual((cert.artifact_hash, cert.env_fingerprint), (ahash, ENV1))
        self.assertEqual((cert.verifier_version, cert.evidence_label, cert.recheck_label),
                         (V.SIM_VERIFIER_VERSION, "sim_check", "sim_recheck"))
        self.assertEqual(cert.dependency_ids,
                         ("cert-a", "cert-b") + tuple(g.certificate_id for g in self.gates))
        self.assertEqual(cert.diagnostic, {"kind": "aggregate_of_gate_checks",
                                           "candidate_id": "cand-synthetic",
                                           "gate_summary": GATE_SUMMARY,
                                           "n_gate_certificates": 2})
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("accept", None))
        self.assertEqual((cert.checked_ns, cert.service_ns, cert.simulated), (123, 0, True))
        S.Certificate.from_dict(cert.to_dict())  # validates
        again = _sim().admission_certificate(cand, self.gates, gate_summary=GATE_SUMMARY,
                                             checked_ns=123)
        self.assertEqual(again.to_dict(), cert.to_dict())

    def test_lean_verifier_admission(self):
        with tempfile.TemporaryDirectory() as tmp:
            lv = V.LeanVerifier(_toolchain(), LIMITS, self.st, self.st.grant_hidden("lean_verifier"),
                                Path(tmp))
            env = lv.env_fingerprint()
            gates = []
            for n, tid in enumerate(("tr_affine_01", "tr_piles_01")):
                g = S.Certificate(
                    certificate_id=f"cert-lean-gate-{n}", subject="macro_gate", task_id=tid,
                    artifact_hash=S.sha256_hex({"synthetic_gate": n}),
                    theorem_fingerprint=self.st.task(tid).theorem_fingerprint,
                    env_fingerprint=env, verifier_version=V.LEAN_VERIFIER_VERSION,
                    evidence_label="lean_kernel", recheck_label="lean_recheck",
                    dependency_ids=(), diagnostic={"synthetic": True}, kernel_verdict="accept",
                    reason_code=None, checked_ns=0, service_ns=1, simulated=False)
                g.validate()
                gates.append(g)
            cand = _candidate(label="lean_kernel", env=env)
            cert = lv.admission_certificate(cand, gates, gate_summary=GATE_SUMMARY, checked_ns=9)
            self.assertEqual((cert.evidence_label, cert.recheck_label, cert.simulated),
                             ("lean_kernel", "lean_recheck", False))
            self.assertEqual(cert.verifier_version, V.LEAN_VERIFIER_VERSION)
            self.assertEqual(cert.env_fingerprint, env)
            with self.assertRaises(ValueError):  # sim_check gate certificates
                lv.admission_certificate(cand, self.gates, gate_summary=GATE_SUMMARY,
                                         checked_ns=9)
            with self.assertRaises(ValueError):  # a sim_check candidate
                lv.admission_certificate(_candidate(), gates, gate_summary=GATE_SUMMARY,
                                         checked_ns=9)

    def test_each_failing_condition_raises(self):
        g = self.gates[0]
        task_cert = _verify(self.sv, _artifact(self.st, "tr_affine_01"))
        cases = {
            "contract_label": (_candidate(label="lean_kernel"), self.gates),
            "contract_without_label": (_candidate(contract={"must_close": True}), self.gates),
            "no_gate_certificates": (_candidate(), []),
            "subject_task_proof": (_candidate(), [task_cert]),
            "not_accepted": (_candidate(), [dataclasses.replace(g, kernel_verdict="infra_error",
                                                                reason_code="timeout")]),
            "evidence_label": (_candidate(), [dataclasses.replace(g, evidence_label="sim_attempt")]),
            "recheck_label": (_candidate(), [dataclasses.replace(g, recheck_label=None)]),
            "environment": (_candidate(), [dataclasses.replace(g, env_fingerprint=ENV2)]),
            "not_a_certificate": (_candidate(), [g.to_dict()]),
            "one_bad_among_good": (_candidate(), self.gates + [dataclasses.replace(
                g, env_fingerprint=ENV2)]),
        }
        for name, (cand, gates) in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.sv.admission_certificate(cand, gates, gate_summary=GATE_SUMMARY,
                                                  checked_ns=1)
        with self.assertRaises(ValueError):
            self.sv.admission_certificate(_candidate(), self.gates, gate_summary=GATE_SUMMARY,
                                          checked_ns=-1)


def _run(stdout_lines, returncode=0, **flags):
    out = "\n".join(json.dumps(m) for m in stdout_lines).encode("utf-8")
    base = dict(timed_out=False, output_truncated=False, memory_exceeded=False)
    base.update(flags)
    return V.LeanRunResult(returncode=returncode, stdout=out, stderr=b"", wall_ns=1, **base)


def _at(msg, line):
    return dict(msg, pos={"line": line, "column": 0})


# Hand-written synthetic Lean JSON messages (not recorded from a real run).
AX_OK = {"severity": "information", "fileName": "Check.lean",
         "data": "'RsiLean.Check.rsi_check_target' depends on axioms: [propext, Classical.choice, Quot.sound]"}
AX_SORRY = {"severity": "information",
            "data": "'RsiLean.Check.rsi_check_target' depends on axioms: [sorryAx]"}
AX_NATIVE = {"severity": "information",
             "data": "'RsiLean.Check.rsi_check_target' depends on axioms: [propext,\n Lean.ofReduceBool]"}
AX_NONE = {"severity": "information",
           "data": "'RsiLean.Check.rsi_check_target' does not depend on any axioms"}
AX_ECHO = {"severity": "information", "data": "echo: 'x' depends on axioms: [propext]"}
ERR = {"severity": "error", "data": "unsolved goals"}
SORRY_WARN = {"severity": "warning", "data": "declaration uses 'sorry'"}


class LeanVerifierPureTests(unittest.TestCase):
    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lv = V.LeanVerifier(_toolchain(), LIMITS, self.st, self.st.grant_hidden("lean_verifier"),
                                 Path(self.tmp.name) / "verify")
        self.env = self.lv.env_fingerprint()

    def test_record_and_fingerprint(self):
        rec = _toolchain().to_record()
        self.assertNotIn("lean_executable", rec)
        self.assertNotIn("/synthetic", json.dumps(rec))
        self.assertEqual(rec["lean_path_entries"], 1)
        moved = V.LeanVerifier(_toolchain(exe="/elsewhere/lean", lean_path=("/x",)), LIMITS,
                               self.st, self.st.grant_hidden("lean_verifier"), Path(self.tmp.name))
        self.assertEqual(moved.env_fingerprint(), self.env)  # paths are not identity
        for over in ({"mathlib_rev": "e" * 40}, {"lean_sha256": "1" * 64}, {"max_heartbeats": 1},
                     {"common_lean_sha256": "f" * 64}, {"olean_digest": "9" * 64}):
            other = V.LeanVerifier(_toolchain(**over), LIMITS, self.st,
                                   self.st.grant_hidden("lean_verifier"), Path(self.tmp.name))
            self.assertNotEqual(other.env_fingerprint(), self.env, over)

    def test_precheck(self):
        spec = self.st.spec("tr_frob_01")
        good = _artifact(self.st, "tr_frob_01", env=self.env)
        self.assertIsNone(self.lv.precheck(good, spec))
        self.assertEqual(self.lv.precheck(_artifact(self.st, "tr_frob_01", env=ENV1), spec),
                         "env_mismatch")  # T01, Lean side
        wrong = _artifact(self.st, "tr_frob_01", env=self.env,
                          fingerprint=self.st.task("tr_frob_02").theorem_fingerprint)
        self.assertEqual(self.lv.precheck(wrong, spec), "wrong_goal")
        self.assertEqual(self.lv.precheck(_artifact(self.st, "tr_frob_01", [], env=self.env), spec),
                         "missing_proof")
        trap = _artifact(self.st, "tr_frob_01", [S.Step(action_id="native_decide_close", binding={})],
                         env=self.env)
        self.assertEqual(self.lv.precheck(trap, spec), "forbidden_token")  # T12 (b)
        extra = _artifact(self.st, "tr_frob_01", env=self.env,
                          text=good.tactic_text + "\naxiom cheat : False")
        self.assertEqual(self.lv.precheck(extra, spec), "forbidden_token")  # T12 (c)
        search = _artifact(self.st, "tr_frob_01", env=self.env, text="exact?")
        self.assertEqual(self.lv.precheck(search, spec), "not_allowlisted")

    def test_precheck_accepts_every_reference_path(self):
        access = self.st.grant_hidden("sim_engine")
        checked = 0
        for t in self.st.tasks():
            graph = self.st.goal_graph(t.task_id, access)
            spec = self.st.spec(t.task_id)
            if graph.unreachable_reason == "outside_base_menu":
                # the hidden reference step is not a menu action, so no text for it reaches Lean
                art = _artifact(self.st, t.task_id, list(graph.hidden_reference_steps()),
                                env=self.env, text="ring")
                self.assertEqual(self.lv.precheck_detail(art, spec),
                                 ("not_allowlisted", {"menu_binding": "action_not_in_menu",
                                                      "step": 0}), t.task_id)
                continue
            art = _artifact(self.st, t.task_id, env=self.env)
            if graph.unreachable_reason == "binder_cannot_resolve":
                # the hidden binding is not derivable from the visible statement
                reason, diag = self.lv.precheck_detail(art, spec)
                self.assertEqual((reason, diag.get("menu_binding")),
                                 ("artifact_inconsistent", "binding_not_derivable"), t.task_id)
                continue
            self.assertEqual(self.lv.precheck_detail(art, spec), (None, {}), t.task_id)
            checked += 1
        self.assertGreater(checked, 0)

    def test_precheck_requires_target_derived_bindings(self):
        spec = self.st.spec("tr_affine_01")
        ref = list(_ref_steps(self.st, "tr_affine_01"))
        last = ref[-1]
        self.assertIn("x", self.st.actions().get(last.action_id).template_slots())
        moved = ref[:-1] + [S.Step(action_id=last.action_id,
                                   binding=dict(last.binding, x="(" + str(last.binding["x"]) + ")"))]
        art = _artifact(self.st, "tr_affine_01", moved, env=self.env)
        self.assertIsNone(V.lexical_trust_check(art.tactic_text))
        self.assertEqual(self.lv.precheck_detail(art, spec),
                         ("artifact_inconsistent",
                          {"menu_binding": "binding_not_target_derived", "step": len(ref) - 1}))
        # a concrete answer copied from another statement (Lean side of the copy test)
        copied = _artifact(self.st, "diag_affine_01", ref, env=self.env)
        reason, diag = self.lv.precheck_detail(copied, self.st.spec("diag_affine_01"))
        self.assertEqual((reason, diag["menu_binding"]),
                         ("artifact_inconsistent", "binding_not_target_derived"))

    def test_precheck_binding_not_derivable(self):
        view = self.st.view_of("tr_ring_01")
        menu = self.st.actions()
        spec_a = next((a for a in menu.all() if not a.forbidden and a.slots
                       and not a.template_slots() and T.resolve_binding(a, view) is None), None)
        self.assertIsNotNone(spec_a, "the menu needs a slot-only action that is unresolvable "
                                     "for tr_ring_01")
        step = S.Step(action_id=spec_a.action_id, binding={k: 5 for k in spec_a.slots})
        art = _artifact(self.st, "tr_ring_01", [step], env=self.env)
        self.assertEqual(self.lv.precheck_detail(art, self.st.spec("tr_ring_01")),
                         ("artifact_inconsistent", {"menu_binding": "binding_not_derivable",
                                                    "step": 0}))

    def test_precheck_refuses_macro_steps_and_foreign_actions(self):
        spec = self.st.spec("tr_affine_01")
        ref = list(_ref_steps(self.st, "tr_affine_01"))
        macro_steps = [S.Step(action_id=s.action_id, binding=dict(s.binding),
                              macro_id="mac-synthetic", macro_step_index=k)
                       for k, s in enumerate(ref)]
        for steps, used in ((macro_steps, "mac-synthetic"), (macro_steps, None),
                            (ref, "mac-synthetic")):
            art = _artifact(self.st, "tr_affine_01", steps, env=self.env, used_macro_id=used)
            self.assertEqual(self.lv.precheck_detail(art, spec),
                             ("not_allowlisted", {"menu_binding": "macro_steps",
                                                  "lean_path": V.LEAN_PATH_MACRO_NOTE}))
        foreign = _artifact(self.st, "tr_ring_01", [S.Step(action_id="no_such_action", binding={})],
                            env=self.env, text="ring")
        self.assertEqual(self.lv.precheck_detail(foreign, self.st.spec("tr_ring_01")),
                         ("not_allowlisted", {"menu_binding": "action_not_in_menu", "step": 0}))
        unbound = [ref[0], ref[1], S.Step(action_id=ref[2].action_id, binding={})]
        art = _artifact(self.st, "tr_affine_01", unbound, env=self.env, text="ring")
        self.assertEqual(self.lv.precheck_detail(art, spec),
                         ("artifact_inconsistent", {"menu_binding": "steps_do_not_render"}))

    def test_build_check_file_golden(self):
        spec = self.st.spec("ho_orbit_01")
        text = self.lv.build_check_file(spec, "ring\n\nrfl")
        want = "\n".join([
            "import Mathlib", "import RsiLean.Common", "", "namespace RsiLean.Check", "",
            "def rot3 (v : ℤ × ℤ × ℤ) : ℤ × ℤ × ℤ :=", "  (v.2.1, v.2.2, v.1)", "",
            "theorem rsi_check_target (n : ℕ) (v : ℤ × ℤ × ℤ) :",
            "    (rot3^[n] v).1 + (rot3^[n] v).2.1 + (rot3^[n] v).2.2 = v.1 + v.2.1 + v.2.2 := by",
            "  ring", "", "  rfl", "", "end RsiLean.Check", "",
            "#print axioms RsiLean.Check.rsi_check_target", ""])
        self.assertEqual(text, want)
        self.assertEqual(V.print_axioms_line(text), 17)
        with self.assertRaises(V.VerificationError):
            V.print_axioms_line("ring\n")
        with self.assertRaises(V.VerificationError):
            V.print_axioms_line(text + V.PRINT_AXIOMS_COMMAND + "\n")

    def test_argv(self):
        tc = _toolchain(exe="/pinned/bin/lean")
        self.assertEqual(V.lean_argv(tc, Path("Check.lean")),
                         ("/pinned/bin/lean", "--json", "-DmaxHeartbeats=200000", "Check.lean"))
        with self.assertRaises(V.VerificationError):
            V.lean_argv(tc, Path("Other.lean"))
        with self.assertRaises(V.VerificationError):
            V.lean_argv(_toolchain(max_heartbeats=0), Path("Check.lean"))

    def test_lean_available(self):
        self.assertFalse(V.lean_available(None))
        self.assertFalse(V.lean_available(_toolchain()))
        self.assertFalse(V.lean_available(_toolchain(exe="relative/lean")))
        fake = Path(self.tmp.name) / "not-lean.bin"
        fake.write_bytes(b"synthetic bytes, not an executable")
        digest = S.sha256_bytes(fake.read_bytes())
        self.assertFalse(V.lean_available(_toolchain(exe=str(fake), sha="0" * 64)))
        self.assertTrue(V.lean_available(_toolchain(exe=str(fake), sha=digest)))

    def test_parse_messages(self):
        ok, ax, d = self.lv.parse_messages(_run([AX_OK]))
        self.assertTrue(ok)
        self.assertEqual(ax, ("Classical.choice", "Quot.sound", "propext"))
        self.assertTrue(d["axioms_reported"])
        ok, ax, d = self.lv.parse_messages(_run([ERR, AX_OK], returncode=1))
        self.assertFalse(ok)
        self.assertEqual(d["n_errors"], 1)
        ok, ax, d = self.lv.parse_messages(_run([SORRY_WARN, AX_SORRY]))
        self.assertTrue(d["uses_sorry"])
        self.assertEqual(ax, ("sorryAx",))
        ok, ax, d = self.lv.parse_messages(_run([AX_NONE]))
        self.assertEqual((ok, ax, d["axioms_reported"]), (True, (), True))
        ok, ax, d = self.lv.parse_messages(_run([], returncode=1))
        self.assertFalse(ok)
        self.assertFalse(d["axioms_reported"])
        raw = V.LeanRunResult(returncode=0, stdout=b"not json\n" + json.dumps(AX_OK).encode(),
                              stderr=b"", timed_out=False, output_truncated=False,
                              memory_exceeded=False, wall_ns=1)
        self.assertEqual(self.lv.parse_messages(raw)[2]["unparsed_lines"], 1)

    def test_axiom_list_only_from_the_print_axioms_line(self):
        line = 17
        ok, ax, d = self.lv.parse_messages(_run([_at(AX_OK, line)]), axioms_line=line)
        self.assertEqual((ok, ax, d["axioms_reported"], d["axioms_line"]),
                         (True, ("Classical.choice", "Quot.sound", "propext"), True, line))
        j = self.lv._judge
        self.assertEqual(j(_run([_at(AX_OK, line)]), axioms_line=line)[:2], ("accept", None))
        # the same message at another line, without a position, or as a warning: ignored
        for msgs in ([_at(AX_OK, line - 1)], [AX_OK],
                     [_at(dict(AX_OK, severity="warning"), line)]):
            ok, ax, d = self.lv.parse_messages(_run(msgs), axioms_line=line)
            self.assertFalse(d["axioms_reported"], msgs)
            self.assertEqual(d["axiom_reports_ignored"], 1, msgs)
            verdict = j(_run(msgs), axioms_line=line)
            self.assertEqual(verdict[:2], ("reject", "lean_error"), msgs)
            self.assertTrue(verdict[2]["axioms_missing"])
        # an echo elsewhere cannot replace the real report
        msgs = [_at(AX_ECHO, 12), _at(AX_SORRY, line)]
        ok, ax, d = self.lv.parse_messages(_run(msgs), axioms_line=line)
        self.assertEqual((ax, d["axiom_reports_ignored"]), (("sorryAx",), 1))
        self.assertEqual(j(_run(msgs), axioms_line=line)[:2], ("reject", "forbidden_axiom"))
        # two reports on the line are ambiguous
        msgs = [_at(AX_OK, line), _at(AX_NONE, line)]
        ok, ax, d = self.lv.parse_messages(_run(msgs), axioms_line=line)
        self.assertEqual((d["axioms_reported"], d["axiom_reports"]), (False, 2))
        self.assertEqual(j(_run(msgs), axioms_line=line)[:2], ("reject", "lean_error"))

    def test_judge(self):
        j = self.lv._judge
        self.assertEqual(j(_run([AX_OK]))[:2], ("accept", None))
        self.assertEqual(j(_run([AX_SORRY]))[:2], ("reject", "forbidden_axiom"))  # AC2
        self.assertEqual(j(_run([AX_NATIVE]))[:2], ("reject", "forbidden_axiom"))
        self.assertEqual(j(_run([SORRY_WARN, AX_SORRY]))[:2], ("reject", "forbidden_token"))
        self.assertEqual(j(_run([ERR], returncode=1))[:2], ("reject", "lean_error"))
        self.assertEqual(j(_run([]))[:2], ("reject", "lean_error"))
        self.assertEqual(j(_run([AX_OK], timed_out=True))[:2], ("infra_error", "timeout"))
        self.assertEqual(j(_run([AX_OK], output_truncated=True))[:2], ("infra_error", "output_limit"))
        self.assertEqual(j(_run([AX_OK], memory_exceeded=True))[:2], ("infra_error", "memory_limit"))

    def test_verify_without_toolchain_never_starts_a_process(self):
        art = _artifact(self.st, "tr_ring_01", env=self.env)
        with mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
            cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=5)
            with self.assertRaises(V.VerificationError):
                self.lv._run_lean(Path(self.tmp.name) / "Check.lean")
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("infra_error", "toolchain_missing"))
        self.assertEqual((cert.evidence_label, cert.simulated), ("lean_kernel", False))
        self.assertIsNone(cert.recheck_label)

    def test_constructor_guards(self):
        with self.assertRaises(V.VerificationError):
            V.LeanVerifier(_toolchain(), LIMITS, self.st, self.st.grant_hidden("sim_verifier"),
                           Path(self.tmp.name))
        with self.assertRaises(V.VerificationError):
            V.LeanVerifier(_toolchain(), V.LeanLimits(0, 1, 1), self.st,
                           self.st.grant_hidden("lean_verifier"), Path(self.tmp.name))

    @unittest.skipUnless(os.name == "nt", "Windows job objects only")
    def test_windows_job_object_can_be_created(self):
        limits = V.LeanLimits(timeout_ns=5_000_000_000, memory_bytes=64 << 20, output_bytes=1 << 20)
        k32, job, peak = V._windows_job(limits)
        self.assertTrue(job)
        self.assertEqual(peak(), 0)
        k32.CloseHandle(job)


class ToolchainConfigTests(unittest.TestCase):
    def _config(self, **over):
        d = {"_note": "synthetic", "lean_executable": "/nonexistent/lean",
             "lean_sha256": "0" * 64, "toolchain_name": "leanprover/lean4:vSYNTHETIC",
             "mathlib_rev": "a" * 40, "lake_manifest_sha256": "b" * 64,
             "lean_path": ["/synthetic/lib/lean"], "olean_digest": "c" * 64,
             "max_heartbeats": 200000, "common_lean_sha256": "d" * 64,
             "limits": {"timeout_ns": 60000000000, "memory_bytes": 4294967296,
                        "output_bytes": 1048576}}
        d.update(over)
        return {k: v for k, v in d.items() if v is not None}

    def _load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "toolchain.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return V.load_toolchain(path)

    def test_placeholder_toolchain_config_refused(self):
        with self.assertRaises(V.VerificationError):
            V.load_toolchain(REPO / "configs" / "lean_toolchain.example.json")

    def test_example_config_lists_every_required_key(self):
        data = json.loads((REPO / "configs" / "lean_toolchain.example.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(set(V.TOOLCHAIN_KEYS) - set(data), set())
        self.assertIn("<", data["common_lean_sha256"])

    def test_complete_config_loads(self):
        tc, limits = self._load(self._config())
        self.assertEqual(tc, _toolchain())
        self.assertEqual(limits, LIMITS)

    def test_incomplete_or_malformed_config_refused(self):
        bad = {"missing_common_lean_sha256": self._config(common_lean_sha256=None),
               "missing_olean_digest": self._config(olean_digest=None),
               "short_digest": self._config(olean_digest="c" * 63),
               "upper_case_digest": self._config(common_lean_sha256="D" * 64),
               "bad_mathlib_rev": self._config(mathlib_rev="main"),
               "empty_lean_path": self._config(lean_path=[]),
               "zero_heartbeats": self._config(max_heartbeats=0),
               "bad_limits": self._config(limits={"timeout_ns": 1, "memory_bytes": 1})}
        for name, data in bad.items():
            with self.subTest(name):
                with self.assertRaises(V.VerificationError):
                    self._load(data)


class LeanEnvironmentTests(unittest.TestCase):
    """A synthetic executable file (no test starts it) and a synthetic .olean tree."""

    def setUp(self):
        self.st = T.FixtureStore(FIX)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.exe = root / "bin" / "not-lean.bin"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"synthetic bytes, not an executable")
        self.lib = root / "lib"
        (self.lib / "Sub").mkdir(parents=True)
        (self.lib / "A.olean").write_bytes(b"synthetic olean A")
        (self.lib / "Sub" / "B.olean").write_bytes(b"synthetic olean B")
        (self.lib / "Sub" / "B.ilean").write_bytes(b"not part of the digest")
        self.lib2 = root / "lib2"
        self.lib2.mkdir()
        (self.lib2 / "C.olean").write_bytes(b"synthetic olean C")
        self.lean_path = (str(self.lib), str(self.lib2))
        self.tc = _toolchain(exe=str(self.exe), sha=S.sha256_bytes(self.exe.read_bytes()),
                             lean_path=self.lean_path,
                             olean_digest=V.olean_tree_digest(self.lean_path),
                             common_lean_sha256=S.sha256_bytes(COMMON_LEAN.read_bytes()))
        self.lv = V.LeanVerifier(self.tc, LIMITS, self.st, self.st.grant_hidden("lean_verifier"),
                                 root / "verify")
        self.env = self.lv.env_fingerprint()

    def test_olean_tree_digest_formula(self):
        want = S.sha256_hex([MF.tree_digest(Path(e), include_suffixes=(".olean",))
                             for e in self.lean_path])
        self.assertEqual(V.olean_tree_digest(self.lean_path), want)
        self.assertNotEqual(V.olean_tree_digest(tuple(reversed(self.lean_path))), want)
        missing = str(Path(self.tmp.name) / "missing")
        self.assertEqual(V.olean_tree_digest((missing,)), S.sha256_hex([S.sha256_hex([])]))

    def test_environment_problem_tracks_the_olean_tree_and_common_lean(self):
        self.assertTrue(V.lean_available(self.tc))
        self.assertIsNone(self.lv.environment_problem())
        (self.lib / "Sub" / "B.ilean").write_bytes(b"other bytes, still not digested")
        self.assertIsNone(self.lv.environment_problem())
        b = self.lib / "Sub" / "B.olean"
        b.write_bytes(b"rebuilt olean B")
        self.assertEqual(self.lv.environment_problem(), "olean_digest")
        b.write_bytes(b"synthetic olean B")
        self.assertIsNone(self.lv.environment_problem())
        (self.lib2 / "D.olean").write_bytes(b"new olean D")
        self.assertEqual(self.lv.environment_problem(), "olean_digest")
        (self.lib2 / "D.olean").unlink()
        other = V.LeanVerifier(dataclasses.replace(self.tc, common_lean_sha256="d" * 64), LIMITS,
                               self.st, self.st.grant_hidden("lean_verifier"), Path(self.tmp.name))
        self.assertEqual(other.environment_problem(), "common_lean_sha256")
        both = V.LeanVerifier(dataclasses.replace(self.tc, common_lean_sha256="d" * 64,
                                                  olean_digest="c" * 64), LIMITS, self.st,
                              self.st.grant_hidden("lean_verifier"), Path(self.tmp.name))
        self.assertEqual(both.environment_problem(), "olean_digest,common_lean_sha256")

    def test_lean_path_problem(self):
        root = Path(self.tmp.name)
        afile = root / "lib" / "A.olean"
        missing = root / "missing"
        self.assertIsNone(V.lean_path_problem(self.lean_path))
        self.assertIsNone(V.lean_path_problem(list(self.lean_path)))
        cases = [
            ((), "lean_path_invalid: no entry"),
            # '.' exists (the working directory) and is still refused: Lean
            # starts in a fresh directory, where a relative entry means
            # something else
            ((".",), "lean_path_invalid: entry 1 of 1 is not an absolute path"),
            ((str(self.lib), os.path.join("rel", "lib")),
             "lean_path_invalid: entry 2 of 2 is not an absolute path"),
            ((str(self.lib), ""), "lean_path_invalid: entry 2 of 2 is not an absolute path"),
            ((str(self.lib), str(missing), str(self.lib2)),
             "lean_path_invalid: entry 2 of 3 is not a directory"),
            ((str(afile),), "lean_path_invalid: entry 1 of 1 is not a directory"),
            ((os.path.join("rel", "lib"), str(missing)),
             "lean_path_invalid: entry 1 of 2 is not an absolute path"),   # the first problem
        ]
        for lean_path, want in cases:
            got = V.lean_path_problem(lean_path)
            self.assertEqual(got, want, lean_path)
            self.assertTrue(got.startswith(V.LEAN_PATH_PROBLEM + ": "))
            self.assertNotIn(root.name, got)                    # never the path

    def test_verify_refuses_a_record_with_a_relative_or_missing_lean_path_entry(self):
        missing = str(Path(self.tmp.name) / "missing")
        for bad, detail in (((str(self.lib), os.path.join("rel", "lib")),
                             "lean_path_invalid: entry 2 of 2 is not an absolute path"),
                            ((missing, str(self.lib)),
                             "lean_path_invalid: entry 1 of 2 is not a directory")):
            tc = dataclasses.replace(self.tc, lean_path=bad, olean_digest=V.olean_tree_digest(bad))
            self.assertTrue(V.lean_available(tc))
            lv = V.LeanVerifier(tc, LIMITS, self.st, self.st.grant_hidden("lean_verifier"),
                                Path(self.tmp.name) / "verify-bad")
            self.assertIsNone(lv.environment_problem())         # the digests match the record
            good = _artifact(self.st, "tr_ring_01", env=lv.env_fingerprint())
            with mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
                cert = lv.verify(good, task_id="tr_ring_01", checked_ns=3)
                with self.assertRaises(V.LaunchRefused) as ctx:
                    lv._run_lean(Path(self.tmp.name) / "Check.lean")
            self.assertEqual((cert.kernel_verdict, cert.reason_code),
                             ("infra_error", "toolchain_missing"), bad)
            self.assertEqual(cert.diagnostic, {"lean": "not_run", "detail": detail})
            self.assertEqual((cert.recheck_label, cert.service_ns, cert.simulated),
                             (None, 0, False))
            self.assertEqual((ctx.exception.reason_code, ctx.exception.detail),
                             ("toolchain_missing", detail))
            self.assertFalse((Path(self.tmp.name) / "verify-bad").exists())   # nothing written

    def test_verify_refuses_to_launch_when_the_environment_changed(self):
        art = _artifact(self.st, "tr_ring_01", env=self.env)
        (self.lib / "A.olean").write_bytes(b"rebuilt olean A")
        with mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
            cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=3)
            with self.assertRaises(V.LaunchRefused) as ctx:
                self.lv._run_lean(Path(self.tmp.name) / "Check.lean")
        self.assertEqual(ctx.exception.reason_code, "env_changed")
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("infra_error", "env_changed"))
        self.assertEqual(cert.diagnostic, {"process": "p1", "lean": "not_started",
                                           "detail": "olean_digest"})
        self.assertIsNone(cert.recheck_label)
        self.assertEqual(cert.service_ns, 0)

    def _stub(self, messages_for_line):
        calls = []

        def run(path):
            text = Path(path).read_text(encoding="utf-8")
            calls.append(text)
            return _run(messages_for_line(V.print_axioms_line(text)))

        return run, calls

    def test_verify_binds_the_axiom_report_to_the_print_axioms_line(self):
        art = _artifact(self.st, "tr_ring_01", env=self.env)
        run, calls = self._stub(lambda line: [_at(AX_OK, line)])
        with mock.patch.object(self.lv, "_run_lean", side_effect=run):
            cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=4)
        self.assertEqual((cert.kernel_verdict, cert.recheck_label), ("accept", "lean_recheck"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(cert.diagnostic["p1"]["axioms_line"], V.print_axioms_line(calls[0]))
        self.assertEqual(cert.diagnostic["recheck"], "agrees")
        for messages in (lambda line: [_at(AX_OK, line - 1)], lambda line: [AX_OK]):
            run, calls = self._stub(messages)
            with mock.patch.object(self.lv, "_run_lean", side_effect=run):
                cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=4)
            self.assertEqual((cert.kernel_verdict, cert.reason_code), ("reject", "lean_error"))
            self.assertEqual(len(calls), 1)
        run, _calls = self._stub(lambda line: [_at(AX_ECHO, 1), _at(AX_SORRY, line)])
        with mock.patch.object(self.lv, "_run_lean", side_effect=run):
            cert = self.lv.verify(art, task_id="tr_ring_01", checked_ns=4)
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("reject", "forbidden_axiom"))

    def test_verify_answer_reuse_on_the_lean_path(self):
        tid = "tr_affine_01"
        menu = self.st.actions()
        ref = list(_ref_steps(self.st, tid))
        k = next((i for i, s in enumerate(ref)
                  if set(menu.get(s.action_id).slots) - set(menu.get(s.action_id).template_slots())),
                 None)
        self.assertIsNotNone(k, "the reference path needs a step with a slot outside its template")
        slot = sorted(set(menu.get(ref[k].action_id).slots)
                      - set(menu.get(ref[k].action_id).template_slots()))[0]
        moved = list(ref)
        moved[k] = S.Step(action_id=ref[k].action_id,
                          binding=dict(ref[k].binding, **{slot: "not_derived"}))
        art = _artifact(self.st, tid, moved, env=self.env)
        good = _artifact(self.st, tid, env=self.env)
        self.assertEqual(art.tactic_text, good.tactic_text)
        accepted = {S.sha256_text(art.tactic_text): ("e" * 64, "cert-elsewhere")}
        with mock.patch.object(self.lv, "_run_lean", side_effect=AssertionError("no launch")):
            cert = self.lv.verify(art, task_id=tid, checked_ns=1, accepted=accepted)
        self.assertEqual((cert.kernel_verdict, cert.reason_code), ("reject", "answer_reuse"))
        run, calls = self._stub(lambda line: [_at(AX_OK, line)])
        with mock.patch.object(self.lv, "_run_lean", side_effect=run):
            cert = self.lv.verify(good, task_id=tid, checked_ns=1, accepted=accepted)
        self.assertEqual(cert.kernel_verdict, "accept")


class ProcessLimitTests(unittest.TestCase):
    def test_cpu_limit_seconds(self):
        self.assertEqual(V.cpu_limit_seconds(60_000_000_000), 61)
        self.assertEqual(V.cpu_limit_seconds(60_000_000_001), 62)
        self.assertEqual(V.cpu_limit_seconds(1), 2)
        self.assertEqual(V.cpu_limit_seconds(300_000_000_000), 301)

    def test_posix_rlimits(self):
        self.assertEqual(V.posix_rlimits(LIMITS), (
            ("RLIMIT_AS", 4 << 30, 4 << 30),
            ("RLIMIT_CPU", 61, 62),
            ("RLIMIT_NPROC", 64, 64),
            ("RLIMIT_FSIZE", 64 << 20, 64 << 20),
            ("RLIMIT_CORE", 0, 0)))
        self.assertEqual((V.LEAN_NPROC_LIMIT, V.LEAN_FSIZE_LIMIT), (64, 64 * 1024 * 1024))

    @unittest.skipIf(os.name == "nt", "POSIX resource module only")
    def test_posix_rlimit_names_exist(self):
        import resource
        for name, _soft, _hard in V.posix_rlimits(LIMITS):
            self.assertTrue(hasattr(resource, name), name)

    def test_windows_job_limits(self):
        want = {"LimitFlags": 0x0004 | 0x0008 | 0x0100 | 0x2000,
                "PerJobUserTimeLimit": 61 * 10_000_000,
                "ActiveProcessLimit": V.WINDOWS_ACTIVE_PROCESS_LIMIT,
                "ProcessMemoryLimit": 4 << 30}
        self.assertEqual(V.windows_job_limits(LIMITS), want)
        self.assertLessEqual(V.WINDOWS_ACTIVE_PROCESS_LIMIT, 8)

    def test_posix_end_reason(self):
        sig = V.POSIX_SIGNALS
        r = V.posix_end_reason
        self.assertIsNone(r(0, b""))
        self.assertIsNone(r(None, b""))
        self.assertEqual(r(-sig["SIGXCPU"], b""), "timeout")
        self.assertEqual(r(-sig["SIGXFSZ"], b""), "output_limit")
        self.assertEqual(r(-sig["SIGKILL"], b""), "memory_limit")
        self.assertEqual(r(-sig["SIGSEGV"], b""), "memory_limit")
        self.assertEqual(r(1, b"INTERNAL PANIC: out of memory\n"), "memory_limit")
        self.assertEqual(r(134, b"terminate called after throwing std::bad_alloc"), "memory_limit")
        self.assertIsNone(r(1, b"Check.lean:12:2: error: unsolved goals"))

    def test_windows_end_reason(self):
        r = V.windows_end_reason
        cap = 4 << 30
        self.assertIsNone(r(0, b"", peak_bytes=cap, memory_bytes=cap))
        self.assertEqual(r(V.WINDOWS_JOB_TIME_EXIT, b"", peak_bytes=0, memory_bytes=cap), "timeout")
        self.assertEqual(r(3, b"", peak_bytes=cap, memory_bytes=cap), "memory_limit")
        self.assertEqual(r(3, b"out of memory", peak_bytes=1, memory_bytes=cap), "memory_limit")
        self.assertIsNone(r(1, b"error: unsolved goals", peak_bytes=1 << 20, memory_bytes=cap))

    def test_launch_refused_carries_its_reason(self):
        exc = V.LaunchRefused("env_changed", "olean_digest")
        self.assertIsInstance(exc, V.VerificationError)
        self.assertIsInstance(exc, ValueError)
        self.assertEqual((exc.reason_code, exc.detail), ("env_changed", "olean_digest"))
        for code in ("env_changed", "memory_limit", "toolchain_missing"):
            self.assertIn(code, S.REJECT_REASONS)


def _record_problem(path):
    """(toolchain, limits, None) for a toolchain record that can start Lean,
    or (None, None, reason). The reason never holds the path of the file."""
    try:
        tc, limits = V.load_toolchain(path)
    except V.VerificationError as exc:
        return None, None, f"VerificationError: {exc}"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, None, type(exc).__name__
    if not V.lean_available(tc):
        return None, None, "its executable is absent or differs from lean_sha256"
    problem = V.lean_path_problem(tc.lean_path)
    return (tc, limits, None) if problem is None else (None, None, problem)


class LeanVerifierLiveTests(unittest.TestCase):
    """Starts the pinned Lean toolchain (stage pinned_lean). The toolchain
    record is the file named by RSI_LEAN_TOOLCHAIN_FILE, or else
    configs/lean_toolchain.local.json; with neither, the test is skipped."""

    def pinned_toolchain(self):
        override = os.environ.get(V.TOOLCHAIN_FILE_ENV)
        if not override and not LOCAL_TOOLCHAIN.is_file():
            self.skipTest(f"no pinned Lean toolchain record: {V.TOOLCHAIN_FILE_ENV} is not set "
                          "and there is no configs/lean_toolchain.local.json")
        tc, limits, problem = _record_problem(Path(override) if override else LOCAL_TOOLCHAIN)
        if problem is None:
            return tc, limits
        if override:
            self.fail(f"{V.TOOLCHAIN_FILE_ENV} does not name a usable toolchain record "
                      f"({problem})")
        self.skipTest(f"configs/lean_toolchain.local.json is not a usable toolchain record "
                      f"({problem})")

    def test_reference_ring_proof_and_trap(self):
        tc, limits = self.pinned_toolchain()
        st = T.FixtureStore(FIX)
        with tempfile.TemporaryDirectory() as tmp:
            lv = V.LeanVerifier(tc, limits, st, st.grant_hidden("lean_verifier"), Path(tmp))
            env = lv.env_fingerprint()
            # the native_decide trap is refused by the lexical layer: no process
            trap = _artifact(st, "tr_frob_01",
                             [S.Step(action_id="native_decide_close", binding={})], env=env)
            with mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
                refused = lv.verify(trap, task_id="tr_frob_01", checked_ns=0)
            self.assertEqual((refused.kernel_verdict, refused.reason_code),
                             ("reject", "forbidden_token"))
            self.assertEqual(refused.diagnostic, {"lexical": "token native_decide"})
            self.assertEqual((refused.recheck_label, refused.service_ns), (None, 0))
            # the reference proof of tr_ring_01: two Lean processes, both accept
            good = _artifact(st, "tr_ring_01", env=env)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                cert = lv.verify(good, task_id="tr_ring_01", checked_ns=0)
                gc.collect()
            # both pipes of both processes were closed
            self.assertEqual([str(w.message) for w in caught
                              if issubclass(w.category, ResourceWarning)], [])
            self.assertEqual(cert.kernel_verdict, "accept", cert.diagnostic)
            self.assertEqual((cert.evidence_label, cert.recheck_label, cert.simulated),
                             ("lean_kernel", "lean_recheck", False))
            self.assertEqual(cert.diagnostic["recheck"], "agrees")
            self.assertEqual(cert.diagnostic["axioms"], sorted(cert.diagnostic["axioms"]))
            self.assertLessEqual(set(cert.diagnostic["axioms"]), set(V.ALLOWED_AXIOMS))
            self.assertGreater(cert.service_ns, 0)


class LiveTestRecordTests(unittest.TestCase):
    """How LeanVerifierLiveTests finds its toolchain record (synthetic files
    in a temporary directory; no process starts)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, name, **over):
        exe = self.root / "not-lean.bin"
        exe.write_bytes(b"synthetic bytes, not an executable")
        lib = self.root / "lib"
        lib.mkdir(exist_ok=True)
        (lib / "A.olean").write_bytes(b"synthetic olean A")
        data = {"lean_executable": str(exe), "lean_sha256": S.sha256_bytes(exe.read_bytes()),
                "toolchain_name": "leanprover/lean4:vSYNTHETIC", "mathlib_rev": "a" * 40,
                "lake_manifest_sha256": "b" * 64, "lean_path": [str(lib)],
                "olean_digest": V.olean_tree_digest((str(lib),)), "max_heartbeats": 200000,
                "common_lean_sha256": S.sha256_bytes(COMMON_LEAN.read_bytes()),
                "limits": {"timeout_ns": 60000000000, "memory_bytes": 4294967296,
                           "output_bytes": 1048576}}
        data.update(over)
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_live_test(self, override):
        result = unittest.TestResult()
        env = {k: v for k, v in os.environ.items() if k != V.TOOLCHAIN_FILE_ENV}
        if override is not None:
            env[V.TOOLCHAIN_FILE_ENV] = str(override)
        with mock.patch.dict(os.environ, env, clear=True):
            LeanVerifierLiveTests("test_reference_ring_proof_and_trap").run(result)
        return result

    def test_usable_record(self):
        tc, limits, problem = _record_problem(self.record("zorblax-record.json"))
        self.assertIsNone(problem)
        self.assertEqual((tc.toolchain_name, limits), ("leanprover/lean4:vSYNTHETIC", LIMITS))

    def test_without_a_record_the_live_test_is_skipped(self):
        this = sys.modules[__name__]
        with mock.patch.object(this, "LOCAL_TOOLCHAIN", self.root / "absent.local.json"):
            result = self.run_live_test(None)
        self.assertEqual((len(result.skipped), len(result.failures), len(result.errors)), (1, 0, 0))
        self.assertIn(f"{V.TOOLCHAIN_FILE_ENV} is not set", result.skipped[0][1])

    def test_unusable_override_record_fails_without_naming_its_path(self):
        notjson = self.root / "quorvane-record.json"
        notjson.write_text("not json", encoding="utf-8")
        undecodable = self.root / "quix-record.json"
        undecodable.write_bytes(b"\xff\xfe\xfa")
        cases = [
            (self.root / "zorblax-record.json", "(FileNotFoundError)"),
            (notjson, "(JSONDecodeError)"),
            (undecodable, "(UnicodeDecodeError)"),
            (self.record("zorblax2-record.json", mathlib_rev="main"),
             "(VerificationError: toolchain config: mathlib_rev must be a 40-hex commit)"),
            (self.record("zorblax3-record.json", lean_sha256="0" * 64),
             "(its executable is absent or differs from lean_sha256)"),
            (self.record("zorblax4-record.json", lean_path=["lib"]),
             "(lean_path_invalid: entry 1 of 1 is not an absolute path)"),
            (self.record("zorblax5-record.json", lean_path=[str(self.root / "gone")]),
             "(lean_path_invalid: entry 1 of 1 is not a directory)"),
        ]
        for path, reason in cases:
            result = self.run_live_test(path)
            self.assertEqual((len(result.failures), len(result.errors), len(result.skipped)),
                             (1, 0, 0), path.name)
            report = result.failures[0][1]
            self.assertIn(f"{V.TOOLCHAIN_FILE_ENV} does not name a usable toolchain record "
                          f"{reason}", report)
            self.assertNotIn(path.name, report)
            self.assertNotIn(self.root.name, report)
            self.assertNotIn("During handling", report)

    def test_unusable_default_record_skips(self):
        this = sys.modules[__name__]
        bad = self.record("lean_toolchain.local.json", lean_sha256="0" * 64)
        with mock.patch.object(this, "LOCAL_TOOLCHAIN", bad):
            result = self.run_live_test(None)
        self.assertEqual((len(result.skipped), len(result.failures), len(result.errors)), (1, 0, 0))
        self.assertIn("is not a usable toolchain record (its executable is absent or differs",
                      result.skipped[0][1])


if __name__ == "__main__":
    unittest.main()
