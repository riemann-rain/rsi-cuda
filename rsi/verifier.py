"""Independent verifiers: SimVerifier (stage 1, label sim_check) and the pinned
LeanVerifier (stage pinned_lean, label lean_kernel; runs of stage
fixture_fake_clock do not use it).

See docs/architecture.md, section 4 (verification gate), and SECURITY.md.

Rules shared by both verifiers:
* the target is rebuilt from the fixture (TaskSpec), never from the candidate;
  an artifact whose theorem_fingerprint differs from the task is rejected
  (wrong_goal) before any checking;
* an artifact checked under another env_fingerprint is rejected (env_mismatch);
* empty steps / empty tactic text -> missing_proof;
* the tactic text must be the fixed action menu's rendering of the artifact's
  steps (artifact_inconsistent otherwise). On the Lean path every rendered
  slot value must also equal the value the deterministic binder derives from
  the target statement, and macro steps are refused (not_allowlisted) in this
  stage, so only fixed-menu text can reach the Lean process;
* a lexical trust check on the tactic text is a second layer
  (FORBIDDEN_TOKENS, COMMAND_KEYWORDS, FORBIDDEN_IDENT_PREFIXES, char
  literals, ALLOWED_TACTICS heads in every tactic block; see lexical_finding);
* only axioms in ALLOWED_AXIOMS may remain;
* an accept requires a re-check of the final artifact by a fresh checker
  (SimVerifier: a new in-process instance; LeanVerifier: a separate process).

The only subprocesses this package may ever start are LeanVerifier._run_lean with
the fixed argv built by ``lean_argv`` and the persistent checkers of
LeanSessionChecker with the fixed argv built by ``lean_session_argv``. No shell,
no network, no model output executed as code.

Evidence labels: the SimVerifier writes ``sim_check`` (re-check ``sim_recheck``,
``simulated=True``); the LeanVerifier writes ``lean_kernel`` (re-check
``lean_recheck``, ``simulated=False``). Neither ever writes ``sim_attempt``,
which belongs to the simulator's own claims.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import queue
import re
import secrets
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .events import IndexSnapshot
from .manifest import COMMON_LEAN_PATH, tree_digest
from .grammar import failing_step, line_map
from .liveproto import CheckOutcome, CheckRequest
from .schema import (REJECT_REASONS, SIMULATED_LABELS, Artifact, Candidate, Certificate,
                     SchemaError, Step, TaskView, sha256_bytes, sha256_hex, stable_id)
from .schema import sha256_text
from .theorem import (ActionMenu, FixtureError, FixtureStore, HiddenAccess, TaskSpec,
                      check_answer_reuse, resolve_binding, theorem_fingerprint)

SIM_VERIFIER_VERSION = "sim-check/0.1.0"
# 0.2.0: fixed-menu binding in precheck, axiom report bound to the '#print
# axioms' line, on-disk environment check before every launch.
LEAN_VERIFIER_VERSION = "lean-verifier/0.2.0"

ALLOWED_AXIOMS: Tuple[str, ...] = ("propext", "Classical.choice", "Quot.sound")
FORBIDDEN_TOKENS: Tuple[str, ...] = (
    "sorry", "admit", "axiom", "native_decide", "implemented_by", "extern", "unsafe",
    "opaque", "#eval", "#exit", "run_cmd", "run_tac", "elab", "macro", "syntax",
    "set_option", "import", "open private", "attribute", "@[", "IO.", "System.",
    "Lean.Elab", "Lean.Meta", "ofReduceBool", "decide +native", "debug.",
    "sorryAx", "#print", "#check", "#reduce", "decreasing_by", "termination_by",
    # Never part of fixed-menu text: '#' begins every hash command (#guard,
    # #synth, ...), '/-' block and doc comments, '"' string literals, '`' name
    # literals and quotations, '«' '»' escaped identifiers, '$' antiquotations.
    # 'open' and 'in' would bring names into scope that the substring checks
    # above look for (for example 'IO.').
    "#", "/-", "\"", "`", "«", "»", "$", "open", "in",
    # 'native' as a word: native-code evaluation in any spelling ('decide
    # +native' with any spacing, '(config := { native := true })').
    # 'ofReduceNat': the other axiom of compiled kernel reduction.
    "native", "ofReduceNat",
    # 'by_elab' runs arbitrary elaborator code; 'polyrith' sends the goal to
    # an external service over the network; 'bv_decide' starts an external
    # SAT solver process and 'bv_check' reads a proof certificate file.
    "by_elab", "polyrith", "bv_decide", "bv_check",
    # Tactic options: '(config := …)' can switch on native evaluation, also
    # positionally ('decide (config := ⟨false, true, true, false⟩)'), and
    # '(disch := …)', also spelled '(discharger := …)', runs an arbitrary
    # tactic as a side-goal discharger.
    "config", "disch", "discharger",
    # 'X says Y' runs the tactic sequence Y written after the word (and X
    # only when the option says.verify is set); Y does not start a segment,
    # so the head check would never look at it ('rfl says aesop').
    "says",
)
# Lean command keywords. Inside the check file a command keyword ends the
# tactic block and starts a new top-level command, also in the middle of a
# line or after an unclosed bracket, so these words are refused anywhere in
# the text (on identifier boundaries). Command words that are already in
# FORBIDDEN_TOKENS (axiom, opaque, elab, macro, syntax, set_option, import,
# attribute, open, run_cmd) or covered by FORBIDDEN_IDENT_PREFIXES are not
# repeated here.
COMMAND_KEYWORDS: Tuple[str, ...] = (
    "def", "theorem", "lemma", "abbrev", "instance", "example", "structure", "class",
    "inductive", "mutual", "deriving", "noncomputable", "private", "protected", "partial",
    "nonrec", "namespace", "section", "end", "variable", "universe", "export", "scoped",
    "local", "omit", "include", "alias", "notation", "infix", "infixl", "infixr", "prefix",
    "postfix", "initialize", "builtin_initialize", "elab_rules", "macro_rules",
    "declare_syntax_cat", "add_decl_doc", "register_simp_attr", "irreducible_def",
    "library_note", "assert_not_exists",
)
# An identifier, or a component of a dotted name, that starts with one of these
# (after any leading underscores) is rejected: unsafeBaseIO, unsafeIO,
# unsafeCast, run_cmd, run_tac, run_elab, run_meta, ..., and the simproc /
# dsimproc commands, which register meta-code that a later simp call runs.
FORBIDDEN_IDENT_PREFIXES: Tuple[str, ...] = ("unsafe", "run_", "simproc", "dsimproc")
ALLOWED_TACTICS: Tuple[str, ...] = (
    "intro", "intros", "induction", "cases", "rcases", "obtain", "rw", "rewrite",
    "simp", "simp only", "simpa", "omega", "decide", "ring", "ring_nf", "norm_num",
    "exact", "apply", "refine", "have", "haveI", "show", "calc", "constructor", "use",
    "linarith", "nlinarith", "push_cast", "rfl", "subst", "interval_cases", "fin_cases",
    "change", "unfold",
    # Needed by the fixed action menu (inv_step's 'dsimp only', induction_simp's 'simp_all').
    "dsimp", "dsimp only", "simp_all",
)
# Reason code for a re-check that disagrees with the first check (schema
# REJECT_REASONS lists it; the fallback keeps older schemas loadable).
RECHECK_REASON = "recheck_disagrees" if "recheck_disagrees" in REJECT_REASONS \
    else "artifact_inconsistent"
SIM_CERT_SUBJECTS = ("task_proof", "macro_gate")
LEAN_PATH_MACRO_NOTE = "macro steps are not supported on the Lean path in this stage"


class VerificationError(SchemaError):
    """Verifier misuse (not a verdict): bad config, missing toolchain, etc."""


class LaunchRefused(VerificationError):
    """_run_lean did not start Lean. ``reason_code`` is the infra_error reason
    (toolchain_missing, env_changed or memory_limit); ``detail`` says more
    (for a record whose lean_path cannot be used, the text of
    lean_path_problem, which starts with LEAN_PATH_PROBLEM)."""

    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code
        self.detail = detail


# ---------------------------------------------------------------- lexical check
_WORD_TOKEN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _word_re(tok: str) -> "re.Pattern[str]":
    """A word token on identifier boundaries: not preceded by [A-Za-z0-9_'],
    not followed by [A-Za-z0-9_'!?]."""
    return re.compile(r"(?<![A-Za-z0-9_'])" + re.escape(tok) + r"(?![A-Za-z0-9_'!?])")


_FORBIDDEN_RES = tuple((tok, _word_re(tok)) if _WORD_TOKEN.match(tok) else (tok, None)
                       for tok in FORBIDDEN_TOKENS)
_COMMAND_RE = re.compile(r"(?<![A-Za-z0-9_'])(?:"
                         + "|".join(re.escape(k) for k in COMMAND_KEYWORDS)
                         + r")(?![A-Za-z0-9_'!?])")
_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9_'])_*(?:"
                        + "|".join(re.escape(p) for p in FORBIDDEN_IDENT_PREFIXES)
                        + r")[A-Za-z0-9_'!?]*")
# A char literal such as '(' would unbalance the bracket count; a quote that
# follows an identifier character belongs to the identifier (h', f').
_CHAR_LITERAL_RE = re.compile(r"(?<![\w'])'(?:[^'\n]|\\.[^'\n]*)'")
# 'by' as a word: by_cases, by_contra and by_elab are other identifiers.
_BY_RE = re.compile(r"(?<![A-Za-z0-9_'])by(?![A-Za-z0-9_'!?])")
_HEADS = frozenset(t.split()[0] for t in ALLOWED_TACTICS)
_OPEN = "([{⟨"
_CLOSE = ")]}⟩"
_BULLETS = "·."
# Brackets that, at the start of a tactic segment, open a nested tactic
# sequence: '(tac; tac)' and '{ tac }'.
_TACTIC_BRACKETS = "({"


def forbidden_token_in(text: str) -> Optional[str]:
    """The first FORBIDDEN_TOKENS entry found: word tokens on identifier
    boundaries, symbol tokens as substrings."""
    for tok, rx in _FORBIDDEN_RES:
        if rx is not None:
            if rx.search(text):
                return tok
        elif tok in text:
            return tok
    return None


def command_keyword_in(text: str) -> Optional[str]:
    """The first COMMAND_KEYWORDS word in the text (identifier boundaries), or None."""
    m = _COMMAND_RE.search(text)
    return m.group(0) if m else None


def _head(segment: str) -> Optional[str]:
    """First token of a segment: split at whitespace, '(', ')', ';', ',', '⟨', '⟩'
    (a ',' ends the tactic of a 'by' inside a tuple or anonymous constructor)."""
    toks = [t for t in re.split("[\\s();,⟨⟩]+", segment.strip()) if t]
    return toks[0] if toks else None


def _depths(text: str) -> List[int]:
    """Bracket depth before each character (never below 0)."""
    out: List[int] = []
    d = 0
    for ch in text:
        out.append(d)
        if ch in _OPEN:
            d += 1
        elif ch in _CLOSE:
            d = max(0, d - 1)
    return out


def _block_end(text: str, depth: Sequence[int], start: int, base: int) -> int:
    """End of a tactic block whose text starts at ``start`` at bracket depth
    ``base``: the closing bracket that leaves depth ``base``, or the end of
    the text (always the end of the text for ``base`` 0)."""
    if base > 0:
        for i in range(start, len(text)):
            if text[i] in _CLOSE and depth[i] == base:
                return i
    return len(text)


def _starts_case_arm(text: str, i: int) -> bool:
    """A '|' that is not part of the operators '<|>', '<|', '|>' or '||'."""
    return text[i] == "|" and (i == 0 or text[i - 1] not in "<|") \
        and (i + 1 >= len(text) or text[i + 1] not in ">|")


def _tactic_segments(text: str, depth: Sequence[int], start: int, end: int,
                     base: int) -> List[Tuple[int, int]]:
    """(start, end) of the segments of a tactic block: split at ';', '<;>',
    '<|>' and line breaks that lie at the block's own depth ``base``; a '|'
    at that depth that starts a case arm also ends the segment before it and
    starts a new segment with it."""
    segs: List[Tuple[int, int]] = []
    s = i = start
    while i < end:
        if depth[i] == base:
            if text.startswith("<;>", i) or text.startswith("<|>", i):
                segs.append((s, i))
                i += 3
                s = i
                continue
            if text[i] in ";\n":
                segs.append((s, i))
                s = i + 1
            elif i > s and _starts_case_arm(text, i):
                segs.append((s, i))
                s = i
        i += 1
    segs.append((s, end))
    return segs


def _segment_problem(text: str, depth: Sequence[int], start: int, end: int, base: int,
                     nested: List[Tuple[int, int]]) -> Optional[Tuple[int, str]]:
    """Check the tactic position at the start of one segment. Returns
    (position, detail) of a problem, or None; a segment that starts with a
    tactic bracket adds its contents to ``nested`` as a block one level deeper."""
    i = start
    while i < end and (text[i].isspace() or text[i] in _BULLETS):
        i += 1
    if i >= end:
        return None
    if text[i] == "|":
        for k in range(i + 1, end - 1):
            if depth[k] == base and text.startswith("=>", k):
                return _segment_problem(text, depth, k + 2, end, base, nested)
        return i, "case arm without =>"
    if text[i] in _TACTIC_BRACKETS:
        nested.append((i + 1, base + 1))
        return None
    head = _head(text[i:end])
    if head is not None and head not in _HEADS:
        return i, f"head: {head}"
    return None


def _structure_finding(text: str) -> Optional[str]:
    """Head check over every tactic block (see lexical_finding); the detail of
    the problem that starts first in the text, or None."""
    depth = _depths(text)
    blocks: List[Tuple[int, int]] = [(0, 0)]
    blocks += [(m.end(), depth[m.start()]) for m in _BY_RE.finditer(text)]
    problems: List[Tuple[int, str]] = []
    seen = set()
    while blocks:
        start, base = blocks.pop()
        if (start, base) in seen:
            continue
        seen.add((start, base))
        end = _block_end(text, depth, start, base)
        nested: List[Tuple[int, int]] = []
        for s, e in _tactic_segments(text, depth, start, end, base):
            found = _segment_problem(text, depth, s, e, base, nested)
            if found is not None:
                problems.append(found)
        blocks.extend(nested)
    return min(problems)[1] if problems else None


def lexical_finding(tactic_text: str) -> Optional[Tuple[str, str]]:
    """(reason_code, detail) of the first lexical problem, or None if clean.

    Checks, in order:

    1. a FORBIDDEN_TOKENS entry ('forbidden_token', 'token X'): word entries
       on identifier boundaries (not preceded by a letter, digit, '_' or
       quote, not followed by a letter, digit, '_', quote, '!' or '?'),
       symbol entries as substrings; the words include the tactic options
       'config', 'disch' and 'discharger', and 'says', which runs the tactic
       written after it;
    2. a COMMAND_KEYWORDS word anywhere, on the same boundaries
       ('forbidden_token', 'command keyword X');
    3. an identifier, or a component of a dotted name, that starts with a
       FORBIDDEN_IDENT_PREFIXES entry after any leading underscores
       ('forbidden_token', 'identifier X');
    4. a char literal ('forbidden_token', 'char literal');
    5. tactic heads ('not_allowlisted'). '--' comments are removed first;
       strings, block comments and char literals were refused above, so they
       cannot hide brackets. The tactic blocks are the whole text (bracket
       depth 0); every 'by' (a block at the bracket depth of the 'by' that
       ends where that bracket closes, or at the end of the text); and every
       '(' or '{' that starts a tactic segment (a block one level deeper that
       ends at its closing bracket). Each block is split into segments at
       ';', '<;>', '<|>' and line breaks that lie at the block's own depth,
       and before every '|' at that depth that is not part of '<|>', '<|',
       '|>' or '||': such a '|' starts a case arm. In each segment, after
       leading '·' or '.' bullets: a case arm '| ... =>' must have its '=>'
       at the block's depth ('case arm without =>' otherwise) and the text
       after '=>' is checked as a segment; otherwise the first token must be
       the first word of an ALLOWED_TACTICS entry ('head: X'). A line that
       starts inside a bracket that holds no open tactic block is a term
       continuation and its first token is not checked. Search tactics such
       as 'exact?' are not allowlisted (no stable proof term). Every '|' at
       a block's depth counts as a case arm, so an alternative pattern
       ('rcases h with h | h') or an absolute-value bar at that depth is
       refused ('case arm without =>'), and the text after the '=>' of a
       term-level match arm must also start with an allowlisted word.

    The detail names the first problem; for heads, the one that starts first
    in the text. This is a second layer, not a parser: on the Lean path the
    guarantee is that the text equals the fixed-menu rendering
    (LeanVerifier.precheck)."""
    if not isinstance(tactic_text, str):
        return "not_allowlisted", "tactic text is not a string"
    tok = forbidden_token_in(tactic_text)
    if tok is not None:
        return "forbidden_token", f"token {tok}"
    kw = command_keyword_in(tactic_text)
    if kw is not None:
        return "forbidden_token", f"command keyword {kw}"
    m = _PREFIX_RE.search(tactic_text)
    if m:
        return "forbidden_token", f"identifier {m.group(0)}"
    if _CHAR_LITERAL_RE.search(tactic_text):
        return "forbidden_token", "char literal"
    text = "\n".join(re.sub(r"--.*$", "", raw).rstrip() for raw in tactic_text.split("\n"))
    detail = _structure_finding(text)
    return None if detail is None else ("not_allowlisted", detail)


def lexical_trust_check(tactic_text: str) -> Optional[str]:
    """Return None if clean, else 'forbidden_token' or 'not_allowlisted'
    (the reason code of ``lexical_finding``). A second layer: on the Lean path
    the text must also be the fixed-menu rendering (LeanVerifier.precheck)."""
    found = lexical_finding(tactic_text)
    return None if found is None else found[0]


# ---------------------------------------------------------------- shared helpers
def _steps_of(artifact: Artifact) -> List[Step]:
    return [Step.from_dict(s) if isinstance(s, Mapping) else s for s in artifact.steps]


def _target_fingerprint(spec: TaskSpec) -> str:
    return theorem_fingerprint(spec.statement_text, spec.decl_prefix, spec.imports)


def _shared_precheck(artifact: Artifact, task_id: str, store: FixtureStore,
                     env_fingerprint: str) -> Tuple[Optional[str], Optional[TaskSpec]]:
    """The first checks of the verification gate (docs/architecture.md,
    section 4): unknown task / wrong_goal, env_mismatch, missing_proof."""
    if not store.has_task(task_id) or artifact.task_id != task_id:
        return "wrong_goal", None
    spec = store.spec(task_id)
    if artifact.theorem_fingerprint != _target_fingerprint(spec) \
            or artifact.theorem_fingerprint != spec.task.theorem_fingerprint:
        return "wrong_goal", spec
    if artifact.env_fingerprint != env_fingerprint:
        return "env_mismatch", spec
    if not artifact.steps or not artifact.tactic_text.strip():
        return "missing_proof", spec
    return None, spec


def _target_derived(menu: ActionMenu, view: TaskView, steps: Sequence[Step]) -> bool:
    """Every step's binding equals the binding that the deterministic binder
    (theorem.resolve_binding) derives from the target's visible statement."""
    for s in steps:
        want = resolve_binding(menu.get(s.action_id), view)
        if want is None or any(s.binding.get(k) != v for k, v in want.items()):
            return False
    return True


def _menu_binding(artifact: Artifact, menu: ActionMenu,
                  view: TaskView) -> Tuple[Optional[str], Dict[str, Any]]:
    """Lean path: bind the tactic text to the fixed action menu.

    The steps are parsed as the stage-1 checker parses them; macro steps are
    refused (not_allowlisted) because the Lean path does not check them in
    this stage; every action must be in the menu (not_allowlisted); the text
    must equal the menu rendering of the steps, and the rendering of the same
    actions with every binding re-derived from the target statement by
    theorem.resolve_binding (artifact_inconsistent otherwise). The candidate
    therefore contributes only a sequence of menu actions; every character of
    the text comes from actions.json and the fixture statement."""
    try:
        steps = _steps_of(artifact)
    except SchemaError:
        return "artifact_inconsistent", {"menu_binding": "steps_unreadable"}
    if artifact.used_macro_id is not None or any(s.macro_id is not None for s in steps):
        return "not_allowlisted", {"menu_binding": "macro_steps", "lean_path": LEAN_PATH_MACRO_NOTE}
    for i, s in enumerate(steps):
        if s.action_id not in menu:
            return "not_allowlisted", {"menu_binding": "action_not_in_menu", "step": i}
    try:
        rendered = menu.render_steps(steps)
    except FixtureError:
        return "artifact_inconsistent", {"menu_binding": "steps_do_not_render"}
    if rendered != artifact.tactic_text:
        return "artifact_inconsistent", {"menu_binding": "text_is_not_the_menu_rendering"}
    derived: List[Step] = []
    for i, s in enumerate(steps):
        want = resolve_binding(menu.get(s.action_id), view)
        if want is None:
            return "artifact_inconsistent", {"menu_binding": "binding_not_derivable", "step": i}
        d = Step(action_id=s.action_id, binding=want)
        try:
            same = menu.render(d) == menu.render(s)
        except FixtureError:
            same = False
        if not same:
            return "artifact_inconsistent", {"menu_binding": "binding_not_target_derived",
                                             "step": i}
        derived.append(d)
    if menu.render_steps(derived) != artifact.tactic_text:
        return "artifact_inconsistent", {"menu_binding": "binding_not_target_derived"}
    return None, {}


def _macro_reason(steps: Sequence[Step], artifact: Artifact, library: IndexSnapshot,
                  macros: Mapping[str, Mapping[str, Any]], env_fingerprint: str,
                  menu: ActionMenu) -> Optional[str]:
    """Step resolution: base actions in the menu; macro steps form complete,
    in-order runs of a PublishedMacro visible in ``library`` whose transform,
    instantiated with one consistent slot assignment, equals the steps."""
    used = set()
    i = 0
    while i < len(steps):
        s = steps[i]
        if s.action_id not in menu:
            return "not_allowlisted"
        if s.macro_id is None:
            i += 1
            continue
        mid = s.macro_id
        rec = macros.get(mid)
        if mid not in library.macro_ids or rec is None:
            return "macro_not_visible"
        if rec.get("env_fingerprint") != env_fingerprint:
            return "macro_not_visible"
        if int(rec.get("index_version", 1)) > library.index_version:
            return "macro_not_visible"
        revoked = rec.get("revoked_version")
        if revoked is not None and revoked <= library.index_version:
            return "macro_not_visible"
        transform = [Step.from_dict(t) if isinstance(t, Mapping) else t
                     for t in rec.get("transform", ())]
        slots = set(rec.get("slots", ()))
        if not transform or i + len(transform) > len(steps):
            return "macro_mismatch"
        assign: Dict[str, Any] = {}
        for k, tpl in enumerate(transform):
            st = steps[i + k]
            if st.macro_id != mid or st.macro_step_index != k or st.action_id != tpl.action_id:
                return "macro_mismatch"
            if set(st.binding) != set(tpl.binding):
                return "macro_mismatch"
            for key, tv in tpl.binding.items():
                val = st.binding[key]
                if isinstance(tv, str) and tv.startswith("?"):
                    slot = tv[1:]
                    if slot not in slots:
                        return "macro_mismatch"
                    if slot in assign and assign[slot] != val:
                        return "macro_mismatch"
                    assign[slot] = val
                elif val != tv:
                    return "macro_mismatch"
        used.add(mid)
        i += len(transform)
    if len(used) > 1:
        return "macro_mismatch"
    if used and artifact.used_macro_id not in used:
        return "macro_mismatch"
    if not used and artifact.used_macro_id is not None:
        return "macro_mismatch"
    return None


def _admission_certificate(candidate: Candidate, gate_certificates: Sequence[Certificate], *,
                           label: str, recheck_label: str, version: str, env: str,
                           gate_summary: Mapping[str, Any], checked_ns: int) -> Certificate:
    """A verifier's own check of a macro admission (shared by both verifiers).

    No verdict is invented here. The record exists only as the aggregate of
    accepted gate certificates that this verifier produced and re-checked in
    this environment; its diagnostic says so (kind 'aggregate_of_gate_checks')
    and it costs no verifier time (service_ns 0). Raises VerificationError (a
    ValueError) when the candidate's contract names another verifier, when
    there is no gate certificate, or when any gate certificate is not an
    accepted 'macro_gate' check with this verifier's evidence label, re-check
    label and environment fingerprint."""
    contract = candidate.contract if isinstance(candidate.contract, Mapping) else {}
    if contract.get("verifier_label") != label:
        raise VerificationError(f"candidate {candidate.candidate_id}: contract names verifier "
                                f"{contract.get('verifier_label')!r}, not {label!r}")
    certs = tuple(gate_certificates)
    if not certs:
        raise VerificationError("a macro admission needs at least one gate certificate")
    for c in certs:
        if not isinstance(c, Certificate):
            raise VerificationError("gate certificates must be schema.Certificate records")
        if c.subject != "macro_gate":
            raise VerificationError(f"{c.certificate_id}: subject {c.subject!r} is not macro_gate")
        if c.kernel_verdict != "accept":
            raise VerificationError(f"{c.certificate_id}: gate check was not accepted")
        if c.evidence_label != label:
            raise VerificationError(f"{c.certificate_id}: evidence label {c.evidence_label!r} "
                                    f"is not {label!r}")
        if c.recheck_label != recheck_label:
            raise VerificationError(f"{c.certificate_id}: re-check label {c.recheck_label!r} "
                                    f"is not {recheck_label!r}")
        if c.env_fingerprint != env:
            raise VerificationError(f"{c.certificate_id}: checked in another environment")
    ahash = sha256_hex([dict(s) for s in candidate.transform])
    cert = Certificate(
        certificate_id=stable_id("cert", label, "macro_gate", ahash, None, env),
        subject="macro_gate", task_id=None, artifact_hash=ahash, theorem_fingerprint=None,
        env_fingerprint=env, verifier_version=version, evidence_label=label,
        recheck_label=recheck_label,
        dependency_ids=tuple(candidate.parent_trace_ids) + tuple(c.certificate_id for c in certs),
        diagnostic={"kind": "aggregate_of_gate_checks", "candidate_id": candidate.candidate_id,
                    "gate_summary": dict(gate_summary), "n_gate_certificates": len(certs)},
        kernel_verdict="accept", reason_code=None, checked_ns=checked_ns, service_ns=0,
        simulated=label in SIMULATED_LABELS)
    cert.validate()
    return cert


# ---------------------------------------------------------------- SimVerifier
class SimVerifier:
    """Stage-1 independent checker (evidence label sim_check, simulated=True).

    Re-executes the artifact's steps on the task's GoalGraph loaded through its
    own HiddenAccess (purpose 'sim_verifier'), independently of the simulator's
    recorded states; checks rendering, allowlist, forbidden actions, macro
    expansion against the PublishedMacro visible in ``library``; cost of a check
    = verify_base_ns + verify_per_step_ns * len(steps) (returned, not slept).

    Check order: wrong_goal, env_mismatch, missing_proof, not_allowlisted /
    macro_not_visible / macro_mismatch (step resolution), artifact_inconsistent
    (rendering), forbidden_axiom (a step whose action introduces an axiom
    outside ALLOWED_AXIOMS, e.g. the native_decide trap), forbidden_token /
    not_allowlisted (lexical), answer_reuse, inapplicable_step / does_not_close
    (goal-graph re-execution)."""

    label = "sim_check"
    recheck_label = "sim_recheck"
    version = SIM_VERIFIER_VERSION

    def __init__(self, store: FixtureStore, access: HiddenAccess, *, env_fingerprint: str,
                 menu: ActionMenu, verify_base_ns: int, verify_per_step_ns: int) -> None:
        if not isinstance(access, HiddenAccess) or access.purpose != "sim_verifier":
            raise VerificationError("SimVerifier needs a HiddenAccess token with purpose "
                                    "'sim_verifier'")
        if not re.fullmatch(r"[0-9a-f]{64}", str(env_fingerprint)):
            raise VerificationError("env_fingerprint must be 64 lowercase hex characters")
        for name, v in (("verify_base_ns", verify_base_ns),
                        ("verify_per_step_ns", verify_per_step_ns)):
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise VerificationError(f"{name} must be a non-negative int")
        store_menu = store.actions()
        if menu.version != store_menu.version or menu.digest() != store_menu.digest():
            raise VerificationError("the verifier menu must equal the fixture store's menu")
        self._store = store
        self._access = access
        self._env = env_fingerprint
        self._menu = menu
        self._base = verify_base_ns
        self._per_step = verify_per_step_ns

    @property
    def env_fingerprint(self) -> str:
        return self._env

    def service_ns(self, artifact: Artifact) -> int:
        return self._base + self._per_step * len(artifact.steps)

    def _target_derived(self, steps: Sequence[Step], task_id: str) -> bool:
        return _target_derived(self._menu, self._store.view_of(task_id), steps)

    def check(self, artifact: Artifact, *, task_id: str, library: IndexSnapshot,
              macros: Mapping[str, Mapping[str, Any]], seed: int, attempt_no: int,
              accepted: Optional[Mapping[str, Tuple[str, str]]] = None
              ) -> Tuple[str, Optional[str], Dict[str, Any]]:
        """Pure verdict: (kernel_verdict, reason_code, diagnostic).

        ``accepted`` (optional) maps sha256(tactic_text) -> (theorem_fingerprint,
        certificate_id) of earlier accepted certificates, for the answer-reuse
        rule: an artifact whose text was accepted for another statement is
        rejected unless every binding is re-derived from this task's own
        visible statement (generic tactics such as ``ring`` are not answers)."""
        diag: Dict[str, Any] = {"n_steps": len(artifact.steps), "checker": "sim_check"}

        def reject(reason: str, **extra: Any) -> Tuple[str, Optional[str], Dict[str, Any]]:
            diag.update(extra)
            return "reject", reason, diag

        reason, spec = _shared_precheck(artifact, task_id, self._store, self._env)
        if reason is not None:
            return reject(reason)
        try:
            steps = _steps_of(artifact)
        except SchemaError:
            return reject("artifact_inconsistent")
        reason = _macro_reason(steps, artifact, library, macros, self._env, self._menu)
        if reason is not None:
            return reject(reason)
        try:
            rendered = self._menu.render_steps(steps)
        except FixtureError:
            return reject("artifact_inconsistent")
        if rendered != artifact.tactic_text:
            return reject("artifact_inconsistent")
        for s in steps:
            spec_a = self._menu.get(s.action_id)
            bad = [a for a in spec_a.axioms if a not in ALLOWED_AXIOMS]
            if spec_a.forbidden or bad:
                return reject("forbidden_axiom", forbidden_action=s.action_id,
                              axioms=sorted(bad))
        lex = lexical_trust_check(artifact.tactic_text)
        if lex is not None:
            return reject(lex)
        if accepted and check_answer_reuse(artifact, accepted) \
                and not self._target_derived(steps, task_id):
            return reject("answer_reuse")
        graph = self._store.goal_graph(task_id, self._access)
        run = graph.run(steps, seed=seed, attempt_no=attempt_no)
        diag["final_state"] = graph.kind(run.final_state)
        for idx, r in enumerate(run.results):
            if not r.applied:
                return reject("inapplicable_step", failed_step=idx, step_reason=r.reason)
        if not run.closed:
            return reject("does_not_close")
        return "accept", None, diag

    def verify(self, artifact: Artifact, *, task_id: str, library: IndexSnapshot,
               macros: Mapping[str, Mapping[str, Any]], seed: int, attempt_no: int,
               checked_ns: int, origin_trace_ids: Tuple[str, ...] = (),
               subject: str = "task_proof",
               accepted: Optional[Mapping[str, Tuple[str, str]]] = None) -> Certificate:
        """check(); on accept, re-check with ``self.fresh()``; build the Certificate.
        certificate_id = stable_id('cert', label, subject, artifact_hash,
        theorem_fingerprint, env) (docs/architecture.md, section 3)."""
        if subject not in SIM_CERT_SUBJECTS:
            raise VerificationError(f"bad certificate subject {subject!r}")
        verdict, reason, diag = self.check(artifact, task_id=task_id, library=library,
                                           macros=macros, seed=seed, attempt_no=attempt_no,
                                           accepted=accepted)
        recheck_label: Optional[str] = None
        if verdict == "accept":
            rv, rr, _ = self.fresh().check(artifact, task_id=task_id, library=library,
                                           macros=macros, seed=seed, attempt_no=attempt_no,
                                           accepted=accepted)
            if (rv, rr) != (verdict, reason):
                verdict, reason = "infra_error", RECHECK_REASON
                diag["recheck"] = "disagrees"
            else:
                diag["recheck"] = "agrees"
                recheck_label = self.recheck_label
        art_hash = artifact.artifact_hash()
        fingerprint = artifact.theorem_fingerprint
        used_macro_id = macro_cert = None
        origins: Tuple[str, ...] = ()
        if artifact.used_macro_id is not None:
            rec = macros.get(artifact.used_macro_id)
            if rec is not None and rec.get("certificate_id"):
                origins = tuple(origin_trace_ids) or tuple(rec.get("origin_trace_ids", ()))
                if origins:
                    used_macro_id = artifact.used_macro_id
                    macro_cert = str(rec["certificate_id"])
        cert = Certificate(
            certificate_id=stable_id("cert", self.label, subject, art_hash, fingerprint, self._env),
            subject=subject, task_id=task_id, artifact_hash=art_hash,
            theorem_fingerprint=fingerprint, env_fingerprint=self._env,
            verifier_version=self.version, evidence_label=self.label,
            recheck_label=recheck_label,
            dependency_ids=(macro_cert,) if macro_cert else (),
            diagnostic=diag, kernel_verdict=verdict, reason_code=reason,
            checked_ns=checked_ns, service_ns=self.service_ns(artifact), simulated=True,
            used_macro_id=used_macro_id, macro_certificate_id=macro_cert,
            origin_trace_ids=origins if used_macro_id else ())
        cert.validate()
        return cert

    def admission_certificate(self, candidate: Candidate, gate_certificates: Sequence[Certificate],
                              *, gate_summary: Mapping[str, Any], checked_ns: int) -> Certificate:
        """This verifier's check of a macro admission: the aggregate of its own
        accepted 'macro_gate' certificates (see _admission_certificate)."""
        return _admission_certificate(candidate, gate_certificates, label=self.label,
                                      recheck_label=self.recheck_label, version=self.version,
                                      env=self._env, gate_summary=gate_summary,
                                      checked_ns=checked_ns)

    def fresh(self) -> "SimVerifier":
        """A new instance with a newly loaded store and graph cache (the re-checker)."""
        store = FixtureStore(self._store.root)
        return SimVerifier(store, store.grant_hidden("sim_verifier"), env_fingerprint=self._env,
                           menu=store.actions(), verify_base_ns=self._base,
                           verify_per_step_ns=self._per_step)


# ---------------------------------------------------------------- Lean toolchain
@dataclass(frozen=True)
class LeanToolchain:
    """Pinned toolchain record. Every field is part of the env fingerprint."""

    lean_executable: str          # absolute path from local config, never from fixtures
    lean_sha256: str              # sha256 of the executable bytes
    toolchain_name: str           # e.g. contents of lean-toolchain
    mathlib_rev: str              # 40-hex commit from lake-manifest.json
    lake_manifest_sha256: str
    lean_path: Tuple[str, ...]    # absolute library directories, in LEAN_PATH order
    olean_digest: str             # olean_tree_digest(lean_path)
    max_heartbeats: int
    common_lean_sha256: str       # fixtures/lean/RsiLean/Common.lean

    def to_record(self) -> Dict[str, Any]:
        """Record without local paths (paths are replaced by their digests)."""
        return {
            "kind": "lean",
            "lean_sha256": self.lean_sha256,
            "toolchain_name": self.toolchain_name,
            "mathlib_rev": self.mathlib_rev,
            "lake_manifest_sha256": self.lake_manifest_sha256,
            "lean_path_entries": len(self.lean_path),
            "olean_digest": self.olean_digest,
            "max_heartbeats": self.max_heartbeats,
            "common_lean_sha256": self.common_lean_sha256,
        }


@dataclass(frozen=True)
class LeanLimits:
    timeout_ns: int
    memory_bytes: int
    output_bytes: int


@dataclass(frozen=True)
class LeanRunResult:
    """How one Lean process ended. ``timed_out``: the wall-clock timeout or the
    CPU-time limit was hit; ``output_truncated``: the output cap or the
    file-size limit; ``memory_exceeded``: the memory limit."""

    returncode: Optional[int]
    stdout: bytes
    stderr: bytes
    timed_out: bool
    output_truncated: bool
    memory_exceeded: bool
    wall_ns: int


_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
TOOLCHAIN_KEYS: Tuple[str, ...] = (
    "lean_executable", "lean_sha256", "toolchain_name", "mathlib_rev", "lake_manifest_sha256",
    "lean_path", "olean_digest", "max_heartbeats", "common_lean_sha256", "limits",
)


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise VerificationError(f"toolchain config: {name} must be a positive int")
    return value


def load_toolchain(path: Path) -> Tuple[LeanToolchain, LeanLimits]:
    """Read a local, untracked toolchain config. Every key of
    configs/lean_toolchain.example.json is required; placeholders, missing keys
    and malformed values are refused (VerificationError)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise VerificationError("toolchain config must be a JSON object")
    if any("<" in str(v) for k, v in data.items() if not k.startswith("_")):
        raise VerificationError("toolchain config still contains <placeholder> values")
    missing = [k for k in TOOLCHAIN_KEYS if k not in data]
    if missing:
        raise VerificationError(f"toolchain config lacks required keys {missing}")
    for k in ("lean_sha256", "lake_manifest_sha256", "olean_digest", "common_lean_sha256"):
        if not isinstance(data[k], str) or not _HEX64.fullmatch(data[k]):
            raise VerificationError(f"toolchain config: {k} must be 64 lowercase hex characters")
    if not isinstance(data["mathlib_rev"], str) or not _HEX40.fullmatch(data["mathlib_rev"]):
        raise VerificationError("toolchain config: mathlib_rev must be a 40-hex commit")
    lean_path = data["lean_path"]
    if not isinstance(lean_path, list) or not lean_path or \
            not all(isinstance(p, str) and p for p in lean_path):
        raise VerificationError("toolchain config: lean_path must be a non-empty list of paths")
    lim = data["limits"]
    if not isinstance(lim, dict):
        raise VerificationError("toolchain config: limits must be an object")
    tc = LeanToolchain(
        lean_executable=str(data["lean_executable"]), lean_sha256=data["lean_sha256"],
        toolchain_name=str(data["toolchain_name"]), mathlib_rev=data["mathlib_rev"],
        lake_manifest_sha256=data["lake_manifest_sha256"],
        lean_path=tuple(lean_path), olean_digest=data["olean_digest"],
        max_heartbeats=_positive_int(data["max_heartbeats"], "max_heartbeats"),
        common_lean_sha256=data["common_lean_sha256"])
    limits = LeanLimits(timeout_ns=_positive_int(lim.get("timeout_ns"), "limits.timeout_ns"),
                        memory_bytes=_positive_int(lim.get("memory_bytes"), "limits.memory_bytes"),
                        output_bytes=_positive_int(lim.get("output_bytes"), "limits.output_bytes"))
    return tc, limits


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def olean_tree_digest(lean_path: Sequence[str]) -> str:
    """The toolchain record's olean_digest: sha256_hex of the list of
    manifest.tree_digest(entry, include_suffixes=('.olean',)) over the
    LEAN_PATH entries, in order. A missing entry digests as an empty tree."""
    return sha256_hex([tree_digest(Path(e), include_suffixes=(".olean",)) for e in lean_path])


def lean_available(toolchain: Optional[LeanToolchain]) -> bool:
    """True iff the executable exists and its sha256 matches the pinned digest."""
    if toolchain is None:
        return False
    exe = Path(toolchain.lean_executable)
    if not exe.is_absolute() or not exe.is_file():
        return False
    try:
        return _file_sha256(exe) == toolchain.lean_sha256
    except OSError:
        return False


# First word of the detail text for a toolchain record whose lean_path cannot
# be used. Such a record is refused like an absent executable: infra_error
# with reason toolchain_missing, before any process starts.
LEAN_PATH_PROBLEM = "lean_path_invalid"
# Environment variable that names a toolchain record anywhere on disk. The
# command line (rsi.cli: verify, and live table, calibrate and run) and the
# tests that start Lean read it; this module does not.
TOOLCHAIN_FILE_ENV = "RSI_LEAN_TOOLCHAIN_FILE"


def lean_path_problem(lean_path: Sequence[str]) -> Optional[str]:
    """None when every lean_path entry of a toolchain record is an absolute
    path of an existing directory. Otherwise the first problem, as
    'lean_path_invalid: entry K of N <what>' (K counts from 1; the text never
    holds the path), where <what> is 'is not an absolute path' or 'is not a
    directory'; an empty list gives 'lean_path_invalid: no entry'.

    LeanVerifier starts Lean in a fresh working directory, so Lean would look
    for a relative entry there: such an entry can never be right."""
    entries = tuple(lean_path)
    if not entries:
        return f"{LEAN_PATH_PROBLEM}: no entry"
    for k, entry in enumerate(entries, 1):
        if not isinstance(entry, str) or not entry or not Path(entry).is_absolute():
            what = "is not an absolute path"
        elif not Path(entry).is_dir():
            what = "is not a directory"
        else:
            continue
        return f"{LEAN_PATH_PROBLEM}: entry {k} of {len(entries)} {what}"
    return None


def lean_argv(toolchain: LeanToolchain, check_file: Path) -> Tuple[str, ...]:
    """The single allowlisted command: (lean_executable, '--json',
    f'-DmaxHeartbeats={max_heartbeats}', str(check_file)). Nothing else."""
    mh = toolchain.max_heartbeats
    if isinstance(mh, bool) or not isinstance(mh, int) or mh <= 0:
        raise VerificationError("max_heartbeats must be a positive int")
    if Path(check_file).name != "Check.lean":
        raise VerificationError("the Lean verifier only compiles files named Check.lean")
    return (toolchain.lean_executable, "--json", f"-DmaxHeartbeats={mh}", str(check_file))


# ---------------------------------------------------------------- process limits
# POSIX: RLIMIT_NPROC counts every process and thread of the user account on
# Linux, not only the children of the Lean process.
LEAN_NPROC_LIMIT = 64
LEAN_FSIZE_LIMIT = 64 << 20
# Windows: a single-file check starts no child process; a few are allowed.
WINDOWS_ACTIVE_PROCESS_LIMIT = 4
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
# Exit status of processes ended by the job user-time limit (ERROR_NOT_ENOUGH_QUOTA).
WINDOWS_JOB_TIME_EXIT = 1816
# POSIX signal numbers, read from the signal module where it has them (the
# defaults are the Linux and macOS values; they let the pure mapping below be
# tested on any platform).
POSIX_SIGNALS: Dict[str, int] = {
    name: int(getattr(signal, name, default))
    for name, default in (("SIGKILL", 9), ("SIGSEGV", 11), ("SIGXCPU", 24), ("SIGXFSZ", 25))}
_OOM_RE = re.compile(rb"(?i)out of memory|std::bad_alloc|cannot allocate memory")


def cpu_limit_seconds(timeout_ns: int) -> int:
    """CPU-time limit for the Lean process: the timeout rounded up to whole
    seconds, plus one."""
    return -(-int(timeout_ns) // 1_000_000_000) + 1


def posix_rlimits(limits: LeanLimits) -> Tuple[Tuple[str, int, int], ...]:
    """(resource name, soft, hard) set in the child before exec. RLIMIT_CPU's
    hard limit is one second above the soft limit, so the CPU limit ends the
    process with SIGXCPU, which is reported as a timeout."""
    cpu = cpu_limit_seconds(limits.timeout_ns)
    return (("RLIMIT_AS", limits.memory_bytes, limits.memory_bytes),
            ("RLIMIT_CPU", cpu, cpu + 1),
            ("RLIMIT_NPROC", LEAN_NPROC_LIMIT, LEAN_NPROC_LIMIT),
            ("RLIMIT_FSIZE", LEAN_FSIZE_LIMIT, LEAN_FSIZE_LIMIT),
            ("RLIMIT_CORE", 0, 0))


def windows_job_limits(limits: LeanLimits) -> Dict[str, int]:
    """Job-object limits for the Lean process on Windows: per-process memory,
    a job user-time limit (100 ns units) as long as the POSIX CPU limit, at most
    WINDOWS_ACTIVE_PROCESS_LIMIT processes, and kill on close."""
    return {"LimitFlags": (JOB_OBJECT_LIMIT_JOB_TIME | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                           | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                           | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE),
            "PerJobUserTimeLimit": cpu_limit_seconds(limits.timeout_ns) * 10_000_000,
            "ActiveProcessLimit": WINDOWS_ACTIVE_PROCESS_LIMIT,
            "ProcessMemoryLimit": limits.memory_bytes}


def posix_end_reason(returncode: Optional[int], stderr: bytes) -> Optional[str]:
    """infra_error reason for a POSIX Lean process that this verifier did not
    kill itself (neither timeout nor output cap), or None: SIGXCPU -> timeout
    (CPU limit), SIGXFSZ -> output_limit (file-size limit), SIGKILL, SIGSEGV or
    an out-of-memory message -> memory_limit."""
    if returncode in (0, None):
        return None
    if returncode == -POSIX_SIGNALS["SIGXCPU"]:
        return "timeout"
    if returncode == -POSIX_SIGNALS["SIGXFSZ"]:
        return "output_limit"
    if returncode in (-POSIX_SIGNALS["SIGKILL"], -POSIX_SIGNALS["SIGSEGV"]) \
            or _OOM_RE.search(stderr or b""):
        return "memory_limit"
    return None


def windows_end_reason(returncode: Optional[int], stderr: bytes, *, peak_bytes: int,
                       memory_bytes: int) -> Optional[str]:
    """Windows counterpart of posix_end_reason: the job user-time exit status
    -> timeout; a failed exit with peak memory at the cap or an out-of-memory
    message -> memory_limit."""
    if returncode in (0, None):
        return None
    if returncode == WINDOWS_JOB_TIME_EXIT:
        return "timeout"
    if peak_bytes >= memory_bytes - (1 << 20) or _OOM_RE.search(stderr or b""):
        return "memory_limit"
    return None


def _windows_job(limits: LeanLimits):
    """Create a Job object with windows_job_limits(limits). Returns (kernel32,
    job handle, peak-memory function)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD)
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    k32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD, ctypes.c_void_p)
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise LaunchRefused("memory_limit", "CreateJobObject failed")
    want = windows_job_limits(limits)
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = want["LimitFlags"]
    info.BasicLimitInformation.PerJobUserTimeLimit = want["PerJobUserTimeLimit"]
    info.BasicLimitInformation.ActiveProcessLimit = want["ActiveProcessLimit"]
    info.ProcessMemoryLimit = want["ProcessMemoryLimit"]
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        k32.CloseHandle(job)
        raise LaunchRefused("memory_limit", "SetInformationJobObject failed")

    def peak() -> int:
        out = EXTENDED()
        if k32.QueryInformationJobObject(job, 9, ctypes.byref(out), ctypes.sizeof(out), None):
            return int(out.PeakProcessMemoryUsed)
        return 0

    return k32, job, peak


# ---------------------------------------------------------------- Lean messages
_AXIOMS_RE = re.compile(r"depends on axioms:\s*\[(.*?)\]", re.S)
PRINT_AXIOMS_COMMAND = "#print axioms RsiLean.Check.rsi_check_target"


def print_axioms_line(check_text: str) -> int:
    """1-based line number of the '#print axioms' command in a check file
    built by LeanVerifier.build_check_file (exactly one such line)."""
    hits = [i + 1 for i, ln in enumerate(check_text.split("\n")) if ln == PRINT_AXIOMS_COMMAND]
    if len(hits) != 1:
        raise VerificationError("the check file must hold exactly one '#print axioms' line")
    return hits[0]


def _message_line(msg: Mapping[str, Any]) -> Optional[int]:
    pos = msg.get("pos")
    if isinstance(pos, Mapping):
        line = pos.get("line")
        if isinstance(line, int) and not isinstance(line, bool):
            return line
    return None


def check_file_imports(spec: TaskSpec) -> Tuple[str, ...]:
    """The modules a check file imports: the fixture's imports, then
    'RsiLean.Common' unless the fixture already lists it."""
    imports = list(spec.imports)
    if "RsiLean.Common" not in imports:
        imports.append("RsiLean.Common")
    return tuple(imports)


def check_file_text(spec: TaskSpec, tactic_text: str) -> str:
    """The text of Check.lean for a task and a tactic block (the bytes that
    LeanVerifier.build_check_file returns): the imports of
    check_file_imports, the namespace RsiLean.Check, the fixture's
    decl_prefix, 'theorem rsi_check_target <statement> := by', the tactic
    block indented by two spaces (blank lines stay empty), the end of the
    namespace and PRINT_AXIOMS_COMMAND, with a final line feed."""
    out = [f"import {imp}" for imp in check_file_imports(spec)]
    out += ["", "namespace RsiLean.Check", ""]
    if spec.decl_prefix.strip():
        out += [spec.decl_prefix.strip(), ""]
    out.append(f"theorem rsi_check_target {spec.statement_text} := by")
    for line in tactic_text.split("\n"):
        out.append("  " + line if line.strip() else "")
    out += ["", "end RsiLean.Check", "", PRINT_AXIOMS_COMMAND, ""]
    return "\n".join(out)


def _axiom_list(data: str) -> Optional[Tuple[str, ...]]:
    """The axioms named by a '#print axioms' message text, or None if the text
    is not such a message."""
    m = _AXIOMS_RE.search(data)
    if m:
        return tuple(sorted({a.strip() for a in m.group(1).replace("\n", " ").split(",")
                             if a.strip()}))
    if "does not depend on any axioms" in data:
        return ()
    return None


class LeanVerifier:
    """Stage-2 verifier (stage pinned_lean). Runs of stage fixture_fake_clock
    do not use it.

    verify(): precheck (fixed-menu text only) -> build Check.lean in a fresh
    directory under the work root -> run process 1 -> require no error
    messages and the '#print axioms' message, at that command's line, to list
    only ALLOWED_AXIOMS -> copy the same bytes to a second fresh directory ->
    run process 2 -> both must agree -> Certificate(evidence_label='lean_kernel',
    recheck_label='lean_recheck'). Before each launch the executable digest,
    the record's lean_path (lean_path_problem) and the on-disk environment
    (environment_problem) are checked again."""

    label = "lean_kernel"
    recheck_label = "lean_recheck"
    version = LEAN_VERIFIER_VERSION

    def __init__(self, toolchain: LeanToolchain, limits: LeanLimits, store: FixtureStore,
                 access: HiddenAccess, work_root: Path) -> None:
        if not isinstance(access, HiddenAccess) or access.purpose != "lean_verifier":
            raise VerificationError("LeanVerifier needs a HiddenAccess token with purpose "
                                    "'lean_verifier'")
        for name in ("timeout_ns", "memory_bytes", "output_bytes"):
            v = getattr(limits, name)
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise VerificationError(f"limits.{name} must be a positive int")
        self._tc = toolchain
        self._limits = limits
        self._store = store
        self._access = access
        self._work_root = Path(work_root)

    def env_fingerprint(self) -> str:
        return sha256_hex({**self._tc.to_record(), "allowed_axioms": list(ALLOWED_AXIOMS),
                           "allowlist_version": self._store.actions().version,
                           "verifier_version": self.version})

    def admission_certificate(self, candidate: Candidate, gate_certificates: Sequence[Certificate],
                              *, gate_summary: Mapping[str, Any], checked_ns: int) -> Certificate:
        """This verifier's check of a macro admission: the aggregate of its own
        accepted 'macro_gate' certificates (see _admission_certificate)."""
        return _admission_certificate(candidate, gate_certificates, label=self.label,
                                      recheck_label=self.recheck_label, version=self.version,
                                      env=self.env_fingerprint(), gate_summary=gate_summary,
                                      checked_ns=checked_ns)

    def environment_problem(self) -> Optional[str]:
        """Recompute what the toolchain record pins on disk: olean_tree_digest
        over lean_path and the SHA-256 of fixtures/lean/RsiLean/Common.lean.
        None when both equal the record; otherwise the names of the fields that
        differ (or cannot be read). _run_lean calls this before every launch."""
        problems: List[str] = []
        try:
            if olean_tree_digest(self._tc.lean_path) != self._tc.olean_digest:
                problems.append("olean_digest")
        except (OSError, SchemaError):
            problems.append("olean_digest")
        try:
            if _file_sha256(self._store.root / COMMON_LEAN_PATH) != self._tc.common_lean_sha256:
                problems.append("common_lean_sha256")
        except OSError:
            problems.append("common_lean_sha256")
        return ",".join(problems) or None

    def precheck(self, artifact: Artifact, spec: TaskSpec) -> Optional[str]:
        """The reason code of precheck_detail (None: the text may be compiled)."""
        return self.precheck_detail(artifact, spec)[0]

    def precheck_detail(self, artifact: Artifact, spec: TaskSpec, *,
                        expected_env: Optional[str] = None
                        ) -> Tuple[Optional[str], Dict[str, Any]]:
        """Checks before any file is written, in order: wrong_goal,
        env_mismatch, missing_proof; the lexical second layer
        (forbidden_token / not_allowlisted); the fixed-menu binding
        (_menu_binding: not_allowlisted for macro steps or actions outside the
        menu, artifact_inconsistent unless the text is the menu rendering with
        target-derived bindings). Returns (reason, diagnostic).

        ``expected_env`` is the fingerprint the artifact must carry; None means
        this verifier's own env_fingerprint() (a persistent checker passes its
        session fingerprint)."""
        if artifact.task_id != spec.task.task_id or \
                artifact.theorem_fingerprint != _target_fingerprint(spec) or \
                artifact.theorem_fingerprint != spec.task.theorem_fingerprint:
            return "wrong_goal", {}
        if artifact.env_fingerprint != (self.env_fingerprint() if expected_env is None
                                        else expected_env):
            return "env_mismatch", {}
        if not artifact.steps or not artifact.tactic_text.strip():
            return "missing_proof", {}
        found = lexical_finding(artifact.tactic_text)
        if found is not None:
            return found[0], {"lexical": found[1]}
        return _menu_binding(artifact, self._store.actions(),
                             self._store.view_of(spec.task.task_id))

    def build_check_file(self, spec: TaskSpec, tactic_text: str) -> str:
        """Header from the fixture (imports, 'import RsiLean.Common', namespace,
        decl_prefix) + 'theorem rsi_check_target <statement> := by' + indented
        tactic_text + '#print axioms rsi_check_target'. The candidate supplies
        only the tactic block, and precheck admits only fixed-menu text."""
        return check_file_text(spec, tactic_text)

    def parse_messages(self, result: LeanRunResult, *, axioms_line: Optional[int] = None
                       ) -> Tuple[bool, Tuple[str, ...], Dict[str, Any]]:
        """(no_errors, axioms, diagnostic) from Lean's JSON message stream.

        One JSON object per stdout line (``lean --json``). Errors are messages
        with severity 'error'; a warning containing "declaration uses 'sorry'"
        sets ``uses_sorry``. The axiom list is taken only from an 'information'
        message whose pos.line equals ``axioms_line``, the line of the
        '#print axioms' command in the check file; verify() always passes it
        (None is only for message samples without a check file, and then skips
        the position test). Axiom-like text in any other message is ignored and
        counted; zero or several matching messages leave ``axioms_reported``
        False, and the caller then rejects (lean_error). A non-zero exit code
        without an error message still counts as an error."""
        n_err = n_warn = n_info = unparsed = ignored = 0
        uses_sorry = False
        reports: List[Tuple[str, ...]] = []
        for raw in result.stdout.decode("utf-8", errors="replace").split("\n"):
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                unparsed += 1
                continue
            if not isinstance(msg, dict):
                unparsed += 1
                continue
            sev = str(msg.get("severity", ""))
            data = str(msg.get("data", ""))
            if sev == "error":
                n_err += 1
            elif sev == "warning":
                n_warn += 1
                if "declaration uses 'sorry'" in data:
                    uses_sorry = True
            else:
                n_info += 1
            listed = _axiom_list(data)
            if listed is None:
                continue
            if sev == "information" and (axioms_line is None
                                         or _message_line(msg) == axioms_line):
                reports.append(listed)
            else:
                ignored += 1
        axioms = reports[0] if len(reports) == 1 else None
        exit_bad = result.returncode not in (0, None)
        no_errors = n_err == 0 and not exit_bad and not result.timed_out \
            and not result.output_truncated and not result.memory_exceeded
        diag = {"n_errors": n_err, "n_warnings": n_warn, "n_info": n_info,
                "unparsed_lines": unparsed, "uses_sorry": uses_sorry,
                "axioms_reported": axioms is not None, "axiom_reports": len(reports),
                "axiom_reports_ignored": ignored, "axioms_line": axioms_line,
                "returncode": result.returncode, "messages_digest": sha256_bytes(result.stdout)}
        return no_errors, axioms or (), diag

    def _run_lean(self, check_file: Path) -> LeanRunResult:
        """subprocess.Popen(lean_argv(...), shell=False, cwd=fresh dir, env=minimal
        {LEAN_PATH, PATH-free}, stdin=DEVNULL); bounded reads (output_bytes);
        wall timeout; POSIX rlimits (posix_rlimits) or a Windows job object
        (windows_job_limits); kill the process tree on any limit. Raises
        LaunchRefused, before anything is started, if the executable digest or
        the on-disk environment differs from the toolchain record, or if the
        record's lean_path has an entry that is not an absolute path of an
        existing directory."""
        if not lean_available(self._tc):
            raise LaunchRefused("toolchain_missing", "pinned lean executable absent or changed")
        problem = lean_path_problem(self._tc.lean_path)
        if problem is not None:
            raise LaunchRefused("toolchain_missing", problem)
        problem = self.environment_problem()
        if problem is not None:
            raise LaunchRefused("env_changed", problem)
        check_file = Path(check_file)
        argv = lean_argv(self._tc, Path(check_file.name))
        env = {"LEAN_PATH": os.pathsep.join(self._tc.lean_path)}
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
        limits = self._limits
        cap = limits.output_bytes
        job = k32 = peak = None
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            k32, job, peak = _windows_job(limits)
            kwargs["creationflags"] = 0x00000004 | 0x00000200  # CREATE_SUSPENDED | NEW_PROCESS_GROUP
        else:
            try:
                import resource  # POSIX only
            except ImportError:
                raise LaunchRefused("memory_limit", "no way to cap memory on this platform") from None
            plan = posix_rlimits(limits)
            missing = [name for name, _soft, _hard in plan if not hasattr(resource, name)]
            if missing:
                raise LaunchRefused("memory_limit", f"process limits unavailable: {missing}")

            def _limit() -> None:  # runs in the child before exec
                for name, soft, hard in plan:
                    res = getattr(resource, name)
                    cur_hard = resource.getrlimit(res)[1]
                    if cur_hard != resource.RLIM_INFINITY:
                        hard = min(hard, cur_hard)
                        soft = min(soft, hard)
                    resource.setrlimit(res, (soft, hard))

            kwargs["preexec_fn"] = _limit
            kwargs["start_new_session"] = True
        t0 = time.monotonic_ns()
        try:
            proc = subprocess.Popen(argv, shell=False, cwd=str(check_file.parent), env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, close_fds=True, **kwargs)
        except subprocess.SubprocessError:      # the hook that sets the limits failed
            if job is not None:
                k32.CloseHandle(job)
            raise LaunchRefused("memory_limit", "process limits could not be applied") from None
        bufs = {"out": bytearray(), "err": bytearray()}
        state = {"total": 0, "truncated": False}
        lock = threading.Lock()

        def kill_tree() -> None:
            try:
                if os.name == "nt" and job is not None:
                    k32.TerminateJobObject(job, 1)
                elif os.name != "nt":
                    os.killpg(proc.pid, POSIX_SIGNALS["SIGKILL"])
            except OSError:
                pass
            try:
                proc.kill()
            except OSError:
                pass

        if os.name == "nt":
            hproc = k32.OpenProcess(0x0001 | 0x0100 | 0x0800 | 0x1000, False, proc.pid)
            ok = bool(hproc) and bool(k32.AssignProcessToJobObject(job, hproc))
            if ok:
                import ctypes
                ntdll = ctypes.WinDLL("ntdll")
                ntdll.NtResumeProcess.argtypes = (ctypes.c_void_p,)
                ok = ntdll.NtResumeProcess(hproc) == 0
            if hproc:
                k32.CloseHandle(hproc)
            if not ok:
                kill_tree()
                k32.CloseHandle(job)
                raise LaunchRefused("memory_limit", "could not place lean in a job object")

        def reader(stream, key: str) -> None:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    return
                with lock:
                    room = cap - state["total"]
                    if len(chunk) > room:
                        bufs[key] += chunk[:max(room, 0)]
                        state["total"] = cap
                        state["truncated"] = True
                        kill_tree()
                        return
                    bufs[key] += chunk
                    state["total"] += len(chunk)

        threads = [threading.Thread(target=reader, args=(proc.stdout, "out"), daemon=True),
                   threading.Thread(target=reader, args=(proc.stderr, "err"), daemon=True)]
        for th in threads:
            th.start()
        timed_out = False
        deadline = t0 + limits.timeout_ns
        while proc.poll() is None:
            if time.monotonic_ns() >= deadline:
                timed_out = True
                kill_tree()
                break
            time.sleep(0.01)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill_tree()
        for th in threads:
            th.join(timeout=5)
        for th, stream in zip(threads, (proc.stdout, proc.stderr)):
            if not th.is_alive():  # a reader still inside read() keeps its stream
                stream.close()
        wall = time.monotonic_ns() - t0
        stderr = bytes(bufs["err"])
        truncated = bool(state["truncated"])
        memory_exceeded = False
        if not timed_out and not truncated:
            if os.name == "nt":
                end = windows_end_reason(proc.returncode, stderr,
                                         peak_bytes=peak() if job is not None else 0,
                                         memory_bytes=limits.memory_bytes)
            else:
                end = posix_end_reason(proc.returncode, stderr)
            timed_out = end == "timeout"
            truncated = end == "output_limit"
            memory_exceeded = end == "memory_limit"
        if os.name == "nt" and job is not None:
            k32.CloseHandle(job)
        return LeanRunResult(returncode=proc.returncode, stdout=bytes(bufs["out"]),
                             stderr=stderr, timed_out=timed_out, output_truncated=truncated,
                             memory_exceeded=memory_exceeded, wall_ns=wall)

    def _certificate(self, artifact: Artifact, task_id: str, verdict: str, reason: Optional[str],
                     diag: Dict[str, Any], checked_ns: int, service_ns: int) -> Certificate:
        env = self.env_fingerprint()
        art_hash = artifact.artifact_hash()
        cert = Certificate(
            certificate_id=stable_id("cert", self.label, "task_proof", art_hash,
                                     artifact.theorem_fingerprint, env),
            subject="task_proof", task_id=task_id, artifact_hash=art_hash,
            theorem_fingerprint=artifact.theorem_fingerprint, env_fingerprint=env,
            verifier_version=self.version, evidence_label=self.label,
            recheck_label=self.recheck_label if verdict == "accept" else None,
            dependency_ids=(), diagnostic=diag, kernel_verdict=verdict, reason_code=reason,
            checked_ns=checked_ns, service_ns=service_ns, simulated=False)
        cert.validate()
        return cert

    def _fresh_dir(self, validation_id: str, proc_name: str) -> Path:
        base = self._work_root / validation_id
        k = 0
        while (base / f"run{k}").exists() and (base / f"run{k}" / proc_name).exists():
            k += 1
        d = base / f"run{k}" / proc_name
        d.mkdir(parents=True, exist_ok=False)
        return d

    def _judge(self, result: LeanRunResult, *, axioms_line: Optional[int] = None
               ) -> Tuple[str, Optional[str], Dict[str, Any], Tuple[str, ...]]:
        if result.timed_out:
            return "infra_error", "timeout", {}, ()
        if result.output_truncated:
            return "infra_error", "output_limit", {}, ()
        if result.memory_exceeded:
            return "infra_error", "memory_limit", {}, ()
        ok, axioms, diag = self.parse_messages(result, axioms_line=axioms_line)
        if diag["uses_sorry"]:
            return "reject", "forbidden_token", diag, axioms
        if not ok:
            return "reject", "lean_error", diag, axioms
        if not diag["axioms_reported"]:
            diag["axioms_missing"] = True
            return "reject", "lean_error", diag, axioms
        bad = [a for a in axioms if a not in ALLOWED_AXIOMS]
        if bad:
            diag["forbidden_axioms"] = bad
            return "reject", "forbidden_axiom", diag, axioms
        return "accept", None, diag, axioms

    def verify(self, artifact: Artifact, *, task_id: str, checked_ns: int,
               accepted: Optional[Mapping[str, Tuple[str, str]]] = None) -> Certificate:
        """precheck, then two Lean processes on the same check-file bytes.
        ``accepted`` is the answer-reuse map of SimVerifier.check: an artifact
        whose text was accepted for another statement is rejected
        (answer_reuse) unless every binding is re-derived from this target.
        An executable that is absent or changed, and a record whose lean_path
        cannot be used (lean_path_problem), give infra_error with reason
        toolchain_missing before anything else is looked at."""
        if not lean_available(self._tc):
            return self._certificate(artifact, task_id, "infra_error", "toolchain_missing",
                                     {"lean": "not_run"}, checked_ns, 0)
        problem = lean_path_problem(self._tc.lean_path)
        if problem is not None:
            return self._certificate(artifact, task_id, "infra_error", "toolchain_missing",
                                     {"lean": "not_run", "detail": problem}, checked_ns, 0)
        if not self._store.has_task(task_id):
            return self._certificate(artifact, task_id, "reject", "wrong_goal", {}, checked_ns, 0)
        spec = self._store.spec(task_id)
        reason, pdiag = self.precheck_detail(artifact, spec)
        if reason is not None:
            return self._certificate(artifact, task_id, "reject", reason, pdiag, checked_ns, 0)
        if accepted and check_answer_reuse(artifact, accepted) and not _target_derived(
                self._store.actions(), self._store.view_of(task_id), _steps_of(artifact)):
            return self._certificate(artifact, task_id, "reject", "answer_reuse", {},
                                     checked_ns, 0)
        text = self.build_check_file(spec, artifact.tactic_text)
        line = print_axioms_line(text)
        data = text.encode("utf-8")
        validation_id = stable_id("val", self.label, artifact.artifact_hash(),
                                  self.env_fingerprint())
        runs: List[Tuple[LeanRunResult, str, Optional[str], Dict[str, Any], Tuple[str, ...]]] = []
        for proc_name in ("p1", "p2"):
            d = self._fresh_dir(validation_id, proc_name)
            path = d / "Check.lean"
            with open(path, "wb") as fh:  # identical bytes for both processes
                fh.write(data)
            try:
                res = self._run_lean(path)
            except LaunchRefused as exc:
                diag = {"process": proc_name, "lean": "not_started", "detail": exc.detail}
                return self._certificate(artifact, task_id, "infra_error", exc.reason_code, diag,
                                         checked_ns, sum(r[0].wall_ns for r in runs))
            except VerificationError:
                return self._certificate(artifact, task_id, "infra_error", "toolchain_missing",
                                         {"process": proc_name, "lean": "not_started"},
                                         checked_ns, sum(r[0].wall_ns for r in runs))
            verdict, reason, diag, axioms = self._judge(res, axioms_line=line)
            runs.append((res, verdict, reason, diag, axioms))
            if verdict != "accept":
                break
        service = sum(r[0].wall_ns for r in runs)
        first = runs[0]
        diag = {"check_file_sha256": sha256_bytes(data), "p1": dict(first[3], wall_ns=first[0].wall_ns)}
        if first[1] != "accept":
            return self._certificate(artifact, task_id, first[1], first[2], diag, checked_ns, service)
        second = runs[1]
        diag["p2"] = dict(second[3], wall_ns=second[0].wall_ns)
        if (second[1], second[2], second[4]) != (first[1], first[2], first[4]):
            diag["recheck"] = "disagrees"
            return self._certificate(artifact, task_id, "infra_error", RECHECK_REASON, diag,
                                     checked_ns, service)
        diag["recheck"] = "agrees"
        diag["axioms"] = list(first[4])
        return self._certificate(artifact, task_id, "accept", None, diag, checked_ns, service)


# ---------------------------------------------------------------- persistent session checkers
# Stage fixed_library_online. Checker A (every submitted plan that passes the
# lexical layer) and checker B (the final accepted plans only) are two
# long-lived Lean processes that run SESSION_CHECKER_SOURCE. Each imports the
# fixture import set once, then elaborates one check file per request in a
# fresh command state, replays the new constants through the kernel and
# returns the messages exactly as ``lean --json`` prints them, so the verdict
# comes from LeanVerifier._judge.
# Only check files whose SHA-256 is on the allowlist (the enumerated plans of
# the fixed menu) are ever sent.
SESSION_VERIFIER_VERSION = "lean-session/0.1.0"
# 0.2: the per-process token is the first stdin line (never in argv), the
# file, module and target names are fixed in the script, and the script caps
# the size of its own replies.
SESSION_PROTOCOL = "rsi-checker/0.2"
SESSION_FILE_ENV = "RSI_LEAN_SESSION_FILE"
SESSION_SCRIPT_NAME = "RsiChecker.lean"
SESSION_TRUST_LEVEL = 1024
SESSION_ROLES: Tuple[str, ...] = ("A", "B", "sentinel")
SESSION_KEYS: Tuple[str, ...] = ("request_timeout_ns", "request_cpu_ns", "response_bytes",
                                 "memory_bytes", "address_space_bytes", "start_timeout_ns")
SESSION_ACTIVE_PROCESS_LIMIT = 1
# seconds a persistent checker's transport waits, after the end of stdout,
# for the process to end and for the stderr reader to finish
SESSION_END_WAIT_S = 5
LEAN_IMAGE_NAMES: Tuple[str, ...] = ("lean", "lean.exe")
SESSION_CHECKER_SOURCE = r"""/-
Persistent checker of rsi-lean, protocol rsi-checker/0.2.

Started as

    lean --run RsiChecker.lean maxHeartbeats=<n> <module> [<module> ...]

with LEAN_PATH set exactly as for a fresh-process check. The first stdin line
is {"token": <string>, "response_bytes": <n>}: the per-process token that
every reply carries, and the largest reply in bytes. The process then imports
`Init` and the given modules once, in that order (the `Import` array that
`Lean.Elab.headerToImports` builds for the header of a check file), prints a
"ready" line and answers one JSON request per stdin line with one JSON line on
stdout.

Request:  {"id": any, "text": check-file text}
Control:  {"id": any, "op": "ping"} | {"id": any, "op": "exit"}

The file name `Check.lean`, the main module `Check`, the target
`RsiLean.Check.rsi_check_target` and the kernel replay are fixed here. The
header of `text` is parsed as the fresh-process frontend parses it; its
imports must equal the preloaded ones (header "matched") or be absent (header
"none"), otherwise nothing is elaborated. Every request is elaborated by
`Lean.Elab.IO.processCommands` in a new `Command.State` built from the
imported environment and the base options, so nothing a request declares or
sets is seen by the next one. Every constant the request added is then
replayed into the imported environment through the kernel
(`Lean.Environment.replay`), and the axioms of the target are collected
(`Lean.CollectAxioms`) in the elaborated and in the replayed environment.

Every message is returned as the exact line that `lean --json` prints for it
(`Message.toJson`, compressed). A reply longer than the cap is replaced by a
short reply with status "too_large".
-/
import Lean

open Lean Elab

namespace RsiChecker

def proto : String := "rsi-checker/0.2"
def checkFileName : String := "Check.lean"
def checkMainModule : Name := `Check
def checkTarget : Name := `RsiLean.Check.rsi_check_target

structure Base where
  env     : Environment
  imports : Array Import
  opts    : Options
  token   : String
  cap     : Nat

def strToName (s : String) : Name :=
  (s.splitOn ".").foldl (fun n p => Name.mkStr n p) Name.anonymous

def importsEq (a b : Array Import) : Bool :=
  a.size == b.size &&
    (a.zip b).all fun (x, y) => x.module == y.module && x.runtimeOnly == y.runtimeOnly

def importNames (a : Array Import) : Json :=
  toJson (a.map fun i => i.module.toString)

/-- Constants added after the import (stage 2 of the constant map). -/
def newConstants (env : Environment) : Std.HashMap Name ConstantInfo :=
  env.constants.foldStage2 (fun m n ci => m.insert n ci) {}

def stage2Count (env : Environment) : Nat :=
  env.constants.foldStage2 (fun k _ _ => k + 1) 0

def sortedNames (ns : Array Name) : Array String :=
  (ns.map toString).qsort (· < ·)

def axiomsOf (env : Environment) (c : Name) : Array String :=
  let (_, s) := ((CollectAxioms.collect c).run env).run {}
  sortedNames s.axioms

def kindOf : ConstantInfo → String
  | .axiomInfo _  => "axiom"
  | .defnInfo _   => "def"
  | .thmInfo _    => "theorem"
  | .opaqueInfo _ => "opaque"
  | .quotInfo _   => "quot"
  | .inductInfo _ => "inductive"
  | .ctorInfo _   => "ctor"
  | .recInfo _    => "rec"

def reply (b : Base) (id : Json) (status : String) (fields : List (String × Json)) : Json :=
  Json.mkObj ([("proto", toJson proto), ("token", toJson b.token), ("id", id),
               ("status", toJson status)] ++ fields)

def check (b : Base) (id : Json) (text : String) (seq : Nat) : IO Json := do
  let t0 ← IO.monoNanosNow
  let inputCtx := Parser.mkInputContext text checkFileName
  let (header, parserState, hmsgs) ← Parser.parseHeader inputCtx
  let reqImports := headerToImports header
  let mode :=
    if importsEq reqImports b.imports then "matched"
    else if importsEq reqImports #[{ module := `Init }] then "none"
    else "mismatch"
  if hmsgs.hasErrors || mode == "mismatch" then
    let reason := if hmsgs.hasErrors then "header_parse_error" else "import_mismatch"
    return reply b id "refused" [("reason", toJson reason),
      ("requested_imports", importNames reqImports), ("seq", toJson seq)]
  let env := b.env.setMainModule checkMainModule
  let cmdState := Command.mkState env {} b.opts
  let t1 ← IO.monoNanosNow
  let s ← Lean.Elab.IO.processCommands inputCtx parserState cmdState
  let t2 ← IO.monoNanosNow
  let env' := s.commandState.env
  let mut lines : Array Json := #[]
  let mut nErr := 0
  let mut nWarn := 0
  let mut nInfo := 0
  let mut nKernel := 0
  let mut sorryWarn := false
  for m in s.commandState.messages.toList do
    let sm ← m.serialize
    lines := lines.push (toJson (toJson sm).compress)
    match sm.severity with
    | .error =>
      nErr := nErr + 1
      if sm.data.startsWith "(kernel)" then nKernel := nKernel + 1
    | .warning =>
      nWarn := nWarn + 1
      if (sm.data.splitOn "declaration uses 'sorry'").length > 1 then sorryWarn := true
    | .information => nInfo := nInfo + 1
  let news := newConstants env'
  let t3 ← IO.monoNanosNow
  let mut replayStatus := "rejected"
  let mut replayError := ""
  let mut replayEnv? : Option Environment := none
  try
    let e ← Lean.Environment.replay news b.env
    replayEnv? := some e
    replayStatus := "ok"
  catch ex =>
    replayError := toString ex
  let t4 ← IO.monoNanosNow
  let targetJson : Json :=
    match env'.find? checkTarget with
    | none => Json.mkObj [("name", toJson checkTarget.toString), ("present", toJson false)]
    | some ci =>
      let replayAx : Json := match replayEnv? with
        | some e => if e.contains checkTarget then toJson (axiomsOf e checkTarget) else Json.null
        | none => Json.null
      Json.mkObj [("name", toJson checkTarget.toString), ("present", toJson true),
        ("kind", toJson (kindOf ci)), ("type_hash", toJson ci.type.hash.toNat),
        ("axioms", toJson (axiomsOf env' checkTarget)), ("axioms_replay", replayAx)]
  let t5 ← IO.monoNanosNow
  let newNames := sortedNames (news.toArray.map (·.1))
  return reply b id "checked" [
    ("seq", toJson seq), ("header", toJson mode), ("file_name", toJson checkFileName),
    ("message_lines", toJson lines), ("n_errors", toJson nErr), ("n_warnings", toJson nWarn),
    ("n_infos", toJson nInfo), ("kernel_errors", toJson nKernel),
    ("uses_sorry", toJson sorryWarn),
    ("new_constants", toJson news.size),
    ("new_constant_names", toJson (newNames.extract 0 40)),
    ("replay", toJson replayStatus), ("replay_error", toJson replayError),
    ("target", targetJson), ("base_stage2", toJson (stage2Count b.env)),
    ("header_ns", toJson (t1 - t0)), ("elab_ns", toJson (t2 - t1)),
    ("replay_ns", toJson (t4 - t3)), ("total_ns", toJson (t5 - t0))]

def handle (b : Base) (line : String) (seq : Nat) : IO Json := do
  match Json.parse line with
  | .error e =>
    return reply b Json.null "malformed" [("error", toJson s!"not JSON: {e}"), ("seq", toJson seq)]
  | .ok j =>
    let id := j.getObjValD "id"
    match j.getObjValAs? String "op" with
    | .ok "ping" => return reply b id "pong" [("seq", toJson seq)]
    | .ok "exit" => return reply b id "bye" [("seq", toJson seq)]
    | .ok other =>
      return reply b id "malformed" [("error", toJson s!"unknown op {other}"), ("seq", toJson seq)]
    | .error _ =>
      match j.getObjValAs? String "text" with
      | .error _ =>
        return reply b id "malformed"
          [("error", toJson "request has no string field 'text'"), ("seq", toJson seq)]
      | .ok text =>
        try
          check b id text seq
        catch ex =>
          return reply b id "internal_error" [("error", toJson (toString ex)), ("seq", toJson seq)]

partial def loop (b : Base) (stdin stdout : IO.FS.Stream) (seq : Nat) : IO Unit := do
  let line ← stdin.getLine
  if line.isEmpty then return  -- end of input
  let line := line.trimRight
  if line.isEmpty then
    loop b stdin stdout seq
  else
    let resp ← handle b line seq
    let out := resp.compress
    let out := if out.utf8ByteSize > b.cap then
        (reply b (resp.getObjValD "id") "too_large"
          [("bytes", toJson out.utf8ByteSize), ("seq", toJson seq)]).compress
      else out
    stdout.putStrLn out
    stdout.flush
    if resp.getObjValD "status" == Json.str "bye" then return
    loop b stdin stdout (seq + 1)

def readInit (line : String) : Except String (String × Nat) := do
  let j ← Json.parse line
  let token ← j.getObjValAs? String "token"
  let cap ← j.getObjValAs? Nat "response_bytes"
  return (token, cap)

end RsiChecker

open RsiChecker in
unsafe def main (args : List String) : IO UInt32 := do
  let t0 ← IO.monoNanosNow
  let stdout ← IO.getStdout
  let stdin ← IO.getStdin
  let first ← stdin.getLine
  match readInit first.trimRight with
  | .error e =>
    IO.eprintln s!"the first stdin line must be the session object: {e}"
    return 2
  | .ok (token, cap) =>
    let mut hb := 200000
    let mut mods : Array Import := #[{ module := `Init }]
    for a in args do
      if a.startsWith "maxHeartbeats=" then
        hb := (a.drop "maxHeartbeats=".length).toNat!
      else
        mods := mods.push { module := strToName a }
    let opts : Options :=
      (({} : Options).setNat `maxHeartbeats hb).setBool `internal.cmdlineSnapshots true
    enableInitializersExecution
    let env ← importModules mods opts (trustLevel := 1024) (leakEnv := true)
    let t1 ← IO.monoNanosNow
    let b : Base := { env, imports := mods, opts, token, cap }
    let nConst := env.constants.fold (fun k _ _ => k + 1) 0
    stdout.putStrLn (reply b Json.null "ready" [("import_ns", toJson (t1 - t0)),
      ("imports", importNames mods), ("constants", toJson nConst),
      ("max_heartbeats", toJson hb)]).compress
    stdout.flush
    loop b stdin stdout 0
    return 0
"""


@dataclass(frozen=True)
class SessionLimits:
    """Limits of one persistent checker (the local session record named by
    RSI_LEAN_SESSION_FILE; keys SESSION_KEYS): the wall backstop and the CPU
    cap of one request, the largest reply line, the per-process memory cap
    (Windows job object), the address-space limit (POSIX RLIMIT_AS) and the
    time a process may take to become ready. Nanoseconds or bytes."""

    request_timeout_ns: int
    request_cpu_ns: int
    response_bytes: int
    memory_bytes: int
    address_space_bytes: int
    start_timeout_ns: int


def _session_limits_problem(limits: Any) -> Optional[str]:
    if not isinstance(limits, SessionLimits):
        return "limits must be SessionLimits"
    for name in SESSION_KEYS:
        v = getattr(limits, name)
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            return f"{name} must be a positive int"
    return None


def load_session_limits(path: Path) -> SessionLimits:
    """Read a local session record: a JSON object with every key of
    SESSION_KEYS as a positive integer (floats, booleans and missing keys are
    refused); keys starting with '_' are comments, any other key is refused.
    VerificationError names the problem, never the path."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VerificationError(f"session record is not readable JSON ({type(exc).__name__})") \
            from None
    if not isinstance(data, dict):
        raise VerificationError("session record must be a JSON object")
    unknown = sorted(k for k in data if k not in SESSION_KEYS and not str(k).startswith("_"))
    if unknown:
        raise VerificationError(f"session record has unknown keys {unknown}")
    missing = [k for k in SESSION_KEYS if k not in data]
    if missing:
        raise VerificationError(f"session record lacks required keys {missing}")
    for k in SESSION_KEYS:
        v = data[k]
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise VerificationError(f"session record: {k} must be a positive int")
    return SessionLimits(**{k: data[k] for k in SESSION_KEYS})


def fixture_import_set(store: FixtureStore) -> Tuple[str, ...]:
    """The modules a persistent checker imports: check_file_imports of every
    task, which must be one and the same tuple for all tasks (otherwise
    VerificationError, and no persistent checker can serve the fixtures)."""
    sets = {check_file_imports(store.spec(t.task_id)) for t in store.tasks()}
    if len(sets) != 1:
        raise VerificationError(f"the fixtures use {len(sets)} different import sets; a "
                                "persistent checker needs exactly one")
    return next(iter(sets))


_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")


def lean_session_argv(toolchain: LeanToolchain, script_name: str,
                      modules: Sequence[str]) -> Tuple[str, ...]:
    """The second allowlisted command, for the persistent checkers:
    (lean_executable, '--run', SESSION_SCRIPT_NAME, f'maxHeartbeats={n}',
    *modules). The token is never part of it (it is the first stdin line)."""
    mh = toolchain.max_heartbeats
    if isinstance(mh, bool) or not isinstance(mh, int) or mh <= 0:
        raise VerificationError("max_heartbeats must be a positive int")
    if script_name != SESSION_SCRIPT_NAME:
        raise VerificationError(f"the persistent checker only runs {SESSION_SCRIPT_NAME}")
    mods = tuple(modules)
    if not mods or not all(isinstance(m, str) and _MODULE_NAME.fullmatch(m) for m in mods):
        raise VerificationError("modules must be a non-empty list of Lean module names")
    return (toolchain.lean_executable, "--run", script_name, f"maxHeartbeats={mh}", *mods)


def session_options(toolchain: LeanToolchain) -> Dict[str, Any]:
    """The checker options that enter the session fingerprint."""
    return {"maxHeartbeats": toolchain.max_heartbeats, "trustLevel": SESSION_TRUST_LEVEL,
            "replay": True}


def session_env_fingerprint(toolchain: LeanToolchain, menu_version: str) -> str:
    """SHA-256 of the toolchain record (no paths), SESSION_VERIFIER_VERSION,
    the SHA-256 of SESSION_CHECKER_SOURCE, SESSION_PROTOCOL, the options of
    session_options, ALLOWED_AXIOMS and the menu version. Artifacts sent to a
    persistent checker carry it (LeanVerifier.env_fingerprint is a different
    value, so a stage-2 artifact is refused with env_mismatch)."""
    return sha256_hex({**toolchain.to_record(), "verifier_version": SESSION_VERIFIER_VERSION,
                       "checker_source_sha256": sha256_text(SESSION_CHECKER_SOURCE),
                       "protocol": SESSION_PROTOCOL, "options": session_options(toolchain),
                       "allowed_axioms": list(ALLOWED_AXIOMS),
                       "allowlist_version": menu_version})


def session_rlimits(limits: SessionLimits) -> Tuple[Tuple[str, int, int], ...]:
    """POSIX limits of a persistent checker: posix_rlimits without RLIMIT_CPU
    (it is cumulative over the life of the process; the per-request CPU cap is
    checked from /proc instead), with RLIMIT_AS = address_space_bytes."""
    base = posix_rlimits(LeanLimits(timeout_ns=limits.request_timeout_ns,
                                    memory_bytes=limits.address_space_bytes,
                                    output_bytes=limits.response_bytes))
    return tuple(r for r in base if r[0] != "RLIMIT_CPU")


def _windows_session_job(memory_bytes: int):
    """A Job object for one persistent checker: kill on close, one active
    process, the per-process memory cap. Returns (kernel32, job, peak-memory
    function, CPU-time function in ns)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class ACCOUNTING(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                    ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD),
                    ("TotalTerminatedProcesses", wintypes.DWORD)]

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD)
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    k32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD, ctypes.c_void_p)
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise LaunchRefused("memory_limit", "CreateJobObject failed")
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = (JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                                             | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                                             | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    info.BasicLimitInformation.ActiveProcessLimit = SESSION_ACTIVE_PROCESS_LIMIT
    info.ProcessMemoryLimit = memory_bytes
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        k32.CloseHandle(job)
        raise LaunchRefused("memory_limit", "SetInformationJobObject failed")

    def peak() -> Optional[int]:
        out = EXTENDED()
        if k32.QueryInformationJobObject(job, 9, ctypes.byref(out), ctypes.sizeof(out), None):
            return int(out.PeakProcessMemoryUsed)
        return None

    def cpu() -> Optional[int]:
        acc = ACCOUNTING()
        if k32.QueryInformationJobObject(job, 1, ctypes.byref(acc), ctypes.sizeof(acc), None):
            return (int(acc.TotalUserTime) + int(acc.TotalKernelTime)) * 100
        return None

    return k32, job, peak, cpu


def _proc_cpu_ns(pid: int) -> Optional[int]:
    """utime + stime of a POSIX process from /proc/<pid>/stat, or None."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = raw[raw.rindex(")") + 2:].split()
        ticks = int(fields[11]) + int(fields[12])
        return ticks * 1_000_000_000 // int(os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def _proc_peak_bytes(pid: int) -> Optional[int]:
    """The peak resident set (VmHWM) of a POSIX process, or None."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").split("\n"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class _SessionProcess:
    """The process of one persistent checker (the transport that
    LeanSessionChecker uses unless a test passes another). Windows: started
    suspended inside a job object (kill on close, one active process, process
    memory cap), assigned, then resumed, as _run_lean does. POSIX: a new
    session under session_rlimits. A reader thread splits stdout into lines of
    at most ``limits.response_bytes`` bytes and stamps each with the checker's
    clock when it has been read; stderr is drained into a bounded tail. At
    the end of stdout, read() first waits for the process and then for the
    stderr reader, each for at most SESSION_END_WAIT_S, as _run_lean does
    before it classifies an ended process; kill() waits for both readers
    before it closes the streams."""

    def __init__(self, toolchain: LeanToolchain, modules: Sequence[str], cwd: Path,
                 env: Mapping[str, str], limits: SessionLimits, clock: Callable[[], int]) -> None:
        self._tc = toolchain
        self._modules = tuple(modules)
        self._cwd = Path(cwd)
        self._env = dict(env)
        self._limits = limits
        self._clock = clock
        self._q: "queue.Queue[Tuple[str, Optional[bytes], int]]" = queue.Queue()
        self._err = bytearray()
        self._proc: Optional[subprocess.Popen] = None
        self._readers: Dict[str, threading.Thread] = {}
        self._k32 = self._job = self._peak = self._cpu = None

    def start(self, init_line: bytes) -> None:
        argv = lean_session_argv(self._tc, SESSION_SCRIPT_NAME, self._modules)
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            self._k32, self._job, self._peak, self._cpu = \
                _windows_session_job(self._limits.memory_bytes)
            kwargs["creationflags"] = 0x00000004 | 0x00000200  # CREATE_SUSPENDED | NEW_PROCESS_GROUP
        else:
            try:
                import resource  # POSIX only
            except ImportError:
                raise LaunchRefused("memory_limit", "no way to cap memory on this platform") from None
            plan = session_rlimits(self._limits)
            missing = [name for name, _soft, _hard in plan if not hasattr(resource, name)]
            if missing:
                raise LaunchRefused("memory_limit", f"process limits unavailable: {missing}")

            def _limit() -> None:  # runs in the child before exec
                for name, soft, hard in plan:
                    res = getattr(resource, name)
                    cur_hard = resource.getrlimit(res)[1]
                    if cur_hard != resource.RLIM_INFINITY:
                        hard = min(hard, cur_hard)
                        soft = min(soft, hard)
                    resource.setrlimit(res, (soft, hard))

            kwargs["preexec_fn"] = _limit
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(argv, shell=False, cwd=str(self._cwd), env=self._env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, close_fds=True, **kwargs)
        except subprocess.SubprocessError:      # the hook that sets the limits failed
            raise LaunchRefused("memory_limit", "process limits could not be applied") from None
        self._proc = proc
        if os.name == "nt":
            k32 = self._k32
            hproc = k32.OpenProcess(0x0001 | 0x0100 | 0x0800 | 0x1000, False, proc.pid)
            ok = bool(hproc) and bool(k32.AssignProcessToJobObject(self._job, hproc))
            if ok:
                import ctypes
                ntdll = ctypes.WinDLL("ntdll")
                ntdll.NtResumeProcess.argtypes = (ctypes.c_void_p,)
                ok = ntdll.NtResumeProcess(hproc) == 0
            if hproc:
                k32.CloseHandle(hproc)
            if not ok:
                self.kill()
                raise LaunchRefused("memory_limit", "could not place lean in a job object")
        self._readers = {"out": threading.Thread(target=self._read_out, daemon=True),
                         "err": threading.Thread(target=self._read_err, daemon=True)}
        for th in self._readers.values():
            th.start()
        self.write(init_line)

    def _read_out(self) -> None:
        cap = self._limits.response_bytes
        stream = self._proc.stdout
        try:
            while True:
                raw = stream.readline(cap + 2)
                if not raw:
                    break
                if not raw.endswith(b"\n") and len(raw) >= cap + 2:
                    while raw and not raw.endswith(b"\n"):   # drop the rest of the line
                        raw = stream.readline(cap + 2)
                    self._q.put(("oversize", None, self._clock()))
                    continue
                line = raw.rstrip(b"\n").rstrip(b"\r")
                if len(line) > cap:
                    self._q.put(("oversize", None, self._clock()))
                else:
                    self._q.put(("line", line, self._clock()))
        except (OSError, ValueError):
            pass
        self._q.put(("eof", None, self._clock()))

    def _read_err(self) -> None:
        stream = self._proc.stderr
        try:
            for chunk in iter(lambda: stream.read1(4096), b""):   # what is there, at once
                self._err += chunk
                del self._err[:-65536]
        except (OSError, ValueError):
            pass

    def write(self, data: bytes) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise OSError("the checker process is not running")
        self._proc.stdin.write(data)
        self._proc.stdin.flush()

    def read(self, timeout_ns: int) -> Tuple[str, Optional[bytes], int]:
        """("line", bytes, stamp), ("oversize", None, stamp), ("eof", None,
        stamp) or ("timeout", None, now) after ``timeout_ns``."""
        try:
            item = self._q.get(timeout=max(timeout_ns, 0) / 1e9)
        except queue.Empty:
            return ("timeout", None, self._clock())
        if item[0] == "eof":
            self._settle()
        return item

    def _settle(self) -> None:
        """After the end of stdout: wait for the process, then for the stderr
        reader, so that returncode() and stderr_tail() are final for a
        process that has ended. A process that stays alive is left alone."""
        proc = self._proc
        if proc is None:
            return
        try:
            proc.wait(timeout=SESSION_END_WAIT_S)
        except subprocess.TimeoutExpired:
            return
        reader = self._readers.get("err")
        if reader is not None:
            reader.join(timeout=SESSION_END_WAIT_S)

    def cpu_ns(self) -> Optional[int]:
        if self._proc is None:
            return None
        if os.name == "nt":
            return self._cpu() if self._cpu is not None else None
        return _proc_cpu_ns(self._proc.pid)

    def peak_bytes(self) -> Optional[int]:
        if self._proc is None:
            return None
        if os.name == "nt":
            return self._peak() if self._peak is not None else None
        return _proc_peak_bytes(self._proc.pid)

    def returncode(self) -> Optional[int]:
        return self._proc.poll() if self._proc is not None else None

    def stderr_tail(self) -> bytes:
        return bytes(self._err)

    def kill(self) -> None:
        proc = self._proc
        if proc is not None:
            try:
                if os.name == "nt" and self._job is not None:
                    self._k32.TerminateJobObject(self._job, 1)
                elif os.name != "nt" and proc.poll() is None:
                    # only while the process has not been waited for: after
                    # that its id no longer names this process group
                    os.killpg(proc.pid, POSIX_SIGNALS["SIGKILL"])
            except OSError:
                pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            for th in self._readers.values():
                th.join(timeout=SESSION_END_WAIT_S)
            for key, stream in (("in", proc.stdin), ("out", proc.stdout), ("err", proc.stderr)):
                reader = self._readers.get(key)
                if reader is not None and reader.is_alive():
                    continue    # a reader still inside a read keeps its stream
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        if os.name == "nt" and self._job is not None:
            self._k32.CloseHandle(self._job)
            self._job = None


def _parsed_messages(lines: Sequence[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for line in lines:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            out.append(msg)
    return out


def _refusal_blame(menu: ActionMenu, artifact: Artifact, reason: str) -> Tuple[Optional[int], str]:
    """A precheck refusal blames the first trust-trap step of the plan (the
    lexical layer refuses its text) and nothing otherwise."""
    if reason in ("forbidden_token", "not_allowlisted"):
        for i, raw in enumerate(artifact.steps):
            aid = raw.get("action_id") if isinstance(raw, Mapping) else None
            if isinstance(aid, str) and aid in menu and menu.get(aid).forbidden:
                return i, "in_step"
    return None, "none"


def _blamed_outcome(menu: ActionMenu, text: str, steps: Sequence[Step],
                    messages: Sequence[Mapping[str, Any]]) -> Tuple[Optional[int], str,
                                                                    Optional[Tuple[int, int]]]:
    blame = failing_step(line_map(text, menu, steps), messages)
    first = (blame.line, blame.column) if blame.line is not None else None
    return blame.step, blame.kind, first


class LeanSessionChecker:
    """liveproto.Checker for roles A, B and sentinel: one persistent Lean
    process running SESSION_CHECKER_SOURCE under ``lean_session_argv``.

    check(), in order: precheck_detail with the session fingerprint and the
    answer-reuse rule of LeanVerifier.verify (refusals are rejects with no
    check file and no process involved); the check file
    (``check_file_text``) must be on the allowlist for this task, else reject
    not_allowlisted before anything is sent; then {"id", "text"} goes to the
    process. Per request: the wall backstop (``request_timeout_ns``) kills
    and restarts the process (infra_error timeout); a reply line over
    ``response_bytes`` or a "too_large" reply restarts it (infra_error
    output_limit); CPU time over ``request_cpu_ns`` (job accounting on
    Windows, /proc on POSIX) restarts it (infra_error timeout); a process
    that ends restarts (infra_error from the end reason); replies without the
    process token or with another id are stray and counted; a malformed reply
    is infra_error lean_error. The verdict is LeanVerifier._judge on the
    message lines (return code 1 iff an error message), and an accept also
    needs kernel replay "ok" and equal axioms before and after replay, else
    infra_error replay_disagrees. The failing step follows
    grammar.failing_step; an error outside every step is infra_error
    lean_error. Running checks are never interrupted for deadlines."""

    def __init__(self, verifier: LeanVerifier, limits: SessionLimits, *, role: str,
                 work_dir: Path, allowlist: Mapping[str, str], clock: Callable[[], int],
                 instance: int = 0, transport: Optional[Callable[..., Any]] = None) -> None:
        if not isinstance(verifier, LeanVerifier):
            raise VerificationError("LeanSessionChecker needs a LeanVerifier")
        problem = _session_limits_problem(limits)
        if problem is not None:
            raise VerificationError(f"session limits: {problem}")
        if role not in SESSION_ROLES:
            raise VerificationError(f"role must be one of {SESSION_ROLES}")
        if isinstance(instance, bool) or not isinstance(instance, int) or instance < 0:
            raise VerificationError("instance must be a non-negative int")
        self.role = role
        self._v = verifier
        self._limits = limits
        self._work_dir = Path(work_dir)
        self._allowlist = {str(k): str(v) for k, v in allowlist.items()}
        self._clock = clock
        self._instance = instance
        self._factory = transport if transport is not None else _SessionProcess
        self._store = verifier._store
        self._menu = self._store.actions()
        self._modules = fixture_import_set(self._store)
        self._env = session_env_fingerprint(verifier._tc, self._menu.version)
        self._proc: Any = None
        self._token: Optional[str] = None
        self._accepted: Dict[str, Tuple[str, str]] = {}
        self._requests = 0
        self._restarts = 0
        self._stray = 0
        self._started = False

    # -- process management
    def env_fingerprint(self) -> str:
        return self._env

    def _spawn(self) -> Dict[str, Any]:
        tc = self._v._tc
        if not lean_available(tc):
            raise LaunchRefused("toolchain_missing", "pinned lean executable absent or changed")
        problem = lean_path_problem(tc.lean_path)
        if problem is not None:
            raise LaunchRefused("toolchain_missing", problem)
        self._work_dir.mkdir(parents=True, exist_ok=True)
        with open(self._work_dir / SESSION_SCRIPT_NAME, "wb") as fh:
            fh.write(SESSION_CHECKER_SOURCE.encode("utf-8"))
        env = {"LEAN_PATH": os.pathsep.join(tc.lean_path)}
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
        token = secrets.token_hex(16)
        t0 = self._clock()
        proc = self._factory(tc, self._modules, self._work_dir, env, self._limits, self._clock)
        init = {"token": token, "response_bytes": self._limits.response_bytes}
        try:
            proc.start((json.dumps(init) + "\n").encode("utf-8"))
        except OSError as exc:
            proc.kill()
            raise LaunchRefused("toolchain_missing", f"the checker did not start "
                                f"({type(exc).__name__})") from None
        deadline = t0 + self._limits.start_timeout_ns
        ready: Optional[Dict[str, Any]] = None
        stamp = t0
        while ready is None:
            kind, data, stamp = proc.read(deadline - self._clock())
            if kind != "line":
                break
            msg = self._reply(data, token)
            if msg is not None and msg.get("status") == "ready" and msg.get("id") is None:
                ready = msg
            else:
                self._stray += 1
        if ready is None:
            proc.kill()
            raise LaunchRefused("toolchain_missing", "the persistent checker did not become ready")
        self._proc, self._token = proc, token
        return {"role": self.role, "instance": self._instance, "protocol": SESSION_PROTOCOL,
                "verifier_version": SESSION_VERIFIER_VERSION, "ready_ns": max(stamp - t0, 0),
                "import_ns": ready.get("import_ns"), "constants": ready.get("constants"),
                "max_heartbeats": ready.get("max_heartbeats"), "modules": list(self._modules),
                "peak_bytes": proc.peak_bytes()}

    def start(self) -> Dict[str, Any]:
        """Start the process and wait for its ready line (at most
        ``start_timeout_ns``). Readiness facts, without paths or process ids."""
        if self._proc is not None:
            raise VerificationError("the checker is already running")
        facts = self._spawn()
        self._started = True
        return facts

    def _kill(self) -> None:
        if self._proc is not None:
            self._proc.kill()
        self._proc, self._token = None, None

    def restart(self, why: str) -> Dict[str, Any]:
        """Kill the process and start a new one. Raises LaunchRefused if the
        new process does not become ready."""
        t0 = self._clock()
        self._kill()
        t1 = self._clock()
        self._restarts += 1
        self._spawn()
        return {"why": str(why), "kill_ns": max(t1 - t0, 0), "restart_ns": max(self._clock() - t1, 0),
                "restarts": self._restarts, "instance": self._instance}

    def close(self) -> Dict[str, Any]:
        """Ask the process to exit, then end it; final facts without paths."""
        facts: Dict[str, Any] = {"role": self.role, "instance": self._instance,
                                 "requests": self._requests, "restarts": self._restarts,
                                 "stray_lines": self._stray, "cpu_ns": None, "peak_bytes": None}
        proc = self._proc
        if proc is not None:
            facts["cpu_ns"] = proc.cpu_ns()
            facts["peak_bytes"] = proc.peak_bytes()
            try:
                proc.write((json.dumps({"id": "exit", "op": "exit"}) + "\n").encode("utf-8"))
                deadline = self._clock() + 10_000_000_000
                while True:
                    kind, data, _stamp = proc.read(deadline - self._clock())
                    if kind != "line":
                        break
                    msg = self._reply(data, self._token)
                    if msg is not None and msg.get("status") == "bye":
                        break
            except OSError:
                pass
            self._kill()
        return facts

    # -- one request
    @staticmethod
    def _reply(data: Optional[bytes], token: Optional[str]) -> Optional[Dict[str, Any]]:
        if data is None or token is None:
            return None
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(msg, dict) or msg.get("proto") != SESSION_PROTOCOL \
                or msg.get("token") != token:
            return None
        return msg

    def _exchange(self, job_id: str, text: str) -> Tuple[str, Any, int, int, Optional[int]]:
        """Send one request. Returns (kind, reply or reason, started_ns,
        finished_ns, cpu delta), kind "reply" or "infra"; "infra" carries the
        infra_error reason and has restarted the process."""
        if self._proc is None:
            self._spawn()
        proc = self._proc
        cpu0 = proc.cpu_ns()
        started = self._clock()
        try:
            proc.write((json.dumps({"id": job_id, "text": text}, ensure_ascii=False) + "\n")
                       .encode("utf-8"))
        except OSError:
            return "infra", "lean_error", started, self._clock(), None
        deadline = started + self._limits.request_timeout_ns
        while True:
            kind, data, stamp = proc.read(deadline - self._clock())
            if kind == "timeout":
                return "infra", "timeout", started, stamp, None
            if kind == "oversize":
                return "infra", "output_limit", started, stamp, None
            if kind == "eof":
                return "infra", self._end_reason(proc), started, stamp, None
            msg = self._reply(data, self._token)
            if msg is None or msg.get("id") != job_id:
                self._stray += 1
                continue
            cpu1 = proc.cpu_ns()
            delta = cpu1 - cpu0 if cpu0 is not None and cpu1 is not None else None
            if msg.get("status") == "too_large":
                return "infra", "output_limit", started, stamp, delta
            if delta is not None and delta > self._limits.request_cpu_ns:
                return "infra", "timeout", started, stamp, delta
            return "reply", msg, started, stamp, delta

    def _end_reason(self, proc: Any) -> str:
        rc = proc.returncode()
        peak = proc.peak_bytes()
        if os.name == "nt":
            end = windows_end_reason(rc, proc.stderr_tail(), peak_bytes=peak or 0,
                                     memory_bytes=self._limits.memory_bytes)
        else:
            end = posix_end_reason(rc, proc.stderr_tail())
        return end or "lean_error"

    def _outcome(self, request: CheckRequest, *, sha: Optional[str], verdict: str,
                 reason: Optional[str], started: int, finished: int,
                 axioms: Tuple[str, ...] = (), failing: Optional[int] = None,
                 blame: str = "none", first: Optional[Tuple[int, int]] = None,
                 replay: str = "not_run", type_hash: Optional[str] = None,
                 lines: Optional[Tuple[str, ...]] = None, cpu: Optional[int] = None,
                 peak: Optional[int] = None, restarted: bool = False) -> CheckOutcome:
        started = max(started, request.submitted_ns)
        finished = max(finished, started)
        digest = sha256_text("\n".join(lines)) if lines is not None else None
        out = CheckOutcome(
            job_id=request.job_id, role=self.role, task_id=request.artifact.task_id,
            check_file_sha256=sha, verdict=verdict, reason=reason, axioms=tuple(axioms),
            failing_step=failing, blame_kind=blame, first_error=first, replay=replay,
            target_type_hash=type_hash, messages_digest=digest, message_lines=lines or (),
            submitted_ns=request.submitted_ns, started_ns=started, finished_ns=finished,
            service_ns=finished - started, cpu_ns=cpu, peak_bytes=peak, restarted=restarted,
            instance=self._instance)
        out.validate()
        return out

    def _precheck(self, art: Artifact) -> Optional[str]:
        if not self._store.has_task(art.task_id):
            return "wrong_goal"
        spec = self._store.spec(art.task_id)
        reason, _diag = self._v.precheck_detail(art, spec, expected_env=self._env)
        if reason is None and self._accepted and check_answer_reuse(art, self._accepted) \
                and not _target_derived(self._menu, self._store.view_of(art.task_id),
                                        _steps_of(art)):
            reason = "answer_reuse"
        return reason

    def check(self, request: CheckRequest) -> CheckOutcome:
        if request.role != self.role:
            raise VerificationError(f"a {request.role} request sent to the {self.role} checker")
        art = request.artifact
        self._requests += 1
        now = self._clock()
        reason = self._precheck(art)
        if reason is not None:
            failing, blame = _refusal_blame(self._menu, art, reason)
            return self._outcome(request, sha=None, verdict="reject", reason=reason,
                                 started=now, finished=now, failing=failing, blame=blame)
        spec = self._store.spec(art.task_id)
        text = check_file_text(spec, art.tactic_text)
        sha = sha256_text(text)
        if self._allowlist.get(sha) != art.task_id:
            return self._outcome(request, sha=sha, verdict="reject", reason="not_allowlisted",
                                 started=now, finished=now)
        try:
            kind, got, started, finished, cpu = self._exchange(request.job_id, text)
        except LaunchRefused as exc:
            self._kill()
            end = self._clock()
            return self._outcome(request, sha=sha, verdict="infra_error", reason=exc.reason_code,
                                 started=now, finished=end)
        if kind == "infra":
            peak = self._proc.peak_bytes() if self._proc is not None else None
            try:
                self.restart(got)
            except LaunchRefused:
                self._kill()
            return self._outcome(request, sha=sha, verdict="infra_error", reason=got,
                                 started=started, finished=finished, cpu=cpu, peak=peak,
                                 restarted=True)
        peak = self._proc.peak_bytes()
        return self._judged(request, text, sha, got, started, finished, cpu, peak)

    def _judged(self, request: CheckRequest, text: str, sha: str, msg: Dict[str, Any],
                started: int, finished: int, cpu: Optional[int],
                peak: Optional[int]) -> CheckOutcome:
        art = request.artifact
        lines_raw = msg.get("message_lines")
        target = msg.get("target")
        replay = msg.get("replay")
        if msg.get("status") != "checked" or not isinstance(lines_raw, list) \
                or not all(isinstance(x, str) for x in lines_raw) \
                or replay not in ("ok", "rejected") or not isinstance(target, dict):
            return self._outcome(request, sha=sha, verdict="infra_error", reason="lean_error",
                                 started=started, finished=finished, cpu=cpu, peak=peak)
        lines = tuple(lines_raw)
        messages = _parsed_messages(lines)
        rc = 1 if any(m.get("severity") == "error" for m in messages) else 0
        result = LeanRunResult(returncode=rc, stdout="\n".join(lines).encode("utf-8"), stderr=b"",
                               timed_out=False, output_truncated=False, memory_exceeded=False,
                               wall_ns=max(finished - started, 0))
        verdict, reason, _diag, axioms = self._v._judge(result, axioms_line=print_axioms_line(text))
        present = target.get("present") is True
        th = target.get("type_hash")
        type_hash = str(th) if present and isinstance(th, int) and not isinstance(th, bool) \
            else None
        if verdict == "accept":
            ax, ax_replay = target.get("axioms"), target.get("axioms_replay")
            if replay != "ok" or not present or not isinstance(ax, list) or ax != ax_replay:
                verdict, reason = "infra_error", "replay_disagrees"
        failing: Optional[int] = None
        blame, first = "none", None
        if verdict == "reject":
            failing, blame, first = _blamed_outcome(self._menu, text, _steps_of(art), messages)
            if blame == "outside":
                verdict, reason = "infra_error", "lean_error"
        elif verdict == "accept":
            self._accepted[sha256_text(art.tactic_text)] = (art.theorem_fingerprint,
                                                            request.job_id)
        return self._outcome(request, sha=sha, verdict=verdict, reason=reason, started=started,
                             finished=finished, axioms=axioms, failing=failing, blame=blame,
                             first=first, replay=replay, type_hash=type_hash, lines=lines,
                             cpu=cpu, peak=peak)


class FreshTableChecker:
    """liveproto.Checker of role "table": LeanVerifier.verify, unchanged, on
    the same artifact (two fresh Lean processes on identical bytes; evidence
    labels lean_kernel and lean_recheck). The verdict and reason are the
    certificate's. The judge's input of each process is observed (verify runs
    on a shallow copy of the verifier whose _judge records its arguments and
    returns the original result), so the outcome carries what the persistent
    checkers report in the same form: the axioms, the failing step by
    grammar.failing_step on process 1's messages (an error outside every step
    is infra_error lean_error), ``messages_digest`` = SHA-256 of process 1's
    message lines joined by line feeds, and ``message_lines`` = the digests of
    process 1 and, for an accept, process 2. The message text of the last
    check stays in memory (``last_message_lines``)."""

    role = "table"

    def __init__(self, verifier: LeanVerifier, *, clock: Callable[[], int]) -> None:
        if not isinstance(verifier, LeanVerifier):
            raise VerificationError("FreshTableChecker needs a LeanVerifier")
        self._v = verifier
        self._clock = clock
        self._local = threading.local()
        self._checks = 0
        self._menu = verifier._store.actions()
        self._runner = copy.copy(verifier)
        judge = verifier._judge
        local = self._local

        def recording_judge(result: LeanRunResult, *, axioms_line: Optional[int] = None):
            out = judge(result, axioms_line=axioms_line)
            runs = getattr(local, "runs", None)
            if runs is not None:
                runs.append((bytes(result.stdout), out))
            return out

        self._runner._judge = recording_judge
        self.last_message_lines: Tuple[Tuple[str, ...], ...] = ()

    def env_fingerprint(self) -> str:
        return self._v.env_fingerprint()

    def start(self) -> Dict[str, Any]:
        return {"role": self.role, "verifier_version": self._v.version}

    def close(self) -> Dict[str, Any]:
        return {"role": self.role, "checks": self._checks}

    def check(self, request: CheckRequest) -> CheckOutcome:
        art = request.artifact
        self._checks += 1
        started = max(self._clock(), request.submitted_ns)
        self._local.runs = []
        try:
            cert = self._runner.verify(art, task_id=art.task_id, checked_ns=started)
        finally:
            runs, self._local.runs = self._local.runs, None
        finished = max(self._clock(), started)
        sha = cert.diagnostic.get("check_file_sha256")
        verdict, reason = cert.kernel_verdict, cert.reason_code
        per_proc = [tuple(ln for ln in out.decode("utf-8", errors="replace").split("\n") if ln.strip())
                    for out, _judged in runs]
        self.last_message_lines = tuple(per_proc)
        digests = tuple(sha256_text("\n".join(lines)) for lines in per_proc)
        axioms = tuple(runs[0][1][3]) if runs else ()
        failing: Optional[int] = None
        blame, first = "none", None
        if sha is None:
            if verdict == "reject":
                failing, blame = _refusal_blame(self._menu, art, reason or "")
        elif verdict == "reject" and per_proc and self._v._store.has_task(art.task_id):
            text = check_file_text(self._v._store.spec(art.task_id), art.tactic_text)
            failing, blame, first = _blamed_outcome(self._menu, text, _steps_of(art),
                                                    _parsed_messages(per_proc[0]))
            if blame == "outside":
                verdict, reason = "infra_error", "lean_error"
        if verdict == "accept":
            digests = digests[:2]
        else:
            digests = digests[:1]
        out = CheckOutcome(
            job_id=request.job_id, role=self.role, task_id=art.task_id, check_file_sha256=sha,
            verdict=verdict, reason=reason, axioms=axioms, failing_step=failing,
            blame_kind=blame, first_error=first, replay="not_run", target_type_hash=None,
            messages_digest=digests[0] if digests else None, message_lines=digests,
            submitted_ns=request.submitted_ns, started_ns=started, finished_ns=finished,
            service_ns=finished - started, cpu_ns=None, peak_bytes=None, restarted=False,
            instance=0)
        out.validate()
        return out


def _count_lean_processes() -> int:
    """Running processes whose image base name is in LEAN_IMAGE_NAMES; -1
    where the platform gives no process list."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ENTRY(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        k32.Process32NextW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return -1
        try:
            entry = ENTRY()
            entry.dwSize = ctypes.sizeof(ENTRY)
            count = 0
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() in LEAN_IMAGE_NAMES:
                    count += 1
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return count
        finally:
            k32.CloseHandle(snap)
    proc = Path("/proc")
    if not proc.is_dir():
        return -1
    count = 0
    for d in proc.iterdir():
        if d.name.isdigit():
            try:
                name = (d / "comm").read_text(encoding="utf-8", errors="replace").strip()
                if name in LEAN_IMAGE_NAMES:
                    count += 1
            except OSError:
                continue
    return count


def _free_host_bytes() -> Optional[int]:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class STATUS(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + [
                (n, ctypes.c_ulonglong) for n in (
                    "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                    "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GlobalMemoryStatusEx.restype = wintypes.BOOL
        k32.GlobalMemoryStatusEx.argtypes = (ctypes.c_void_p,)
        st = STATUS()
        st.dwLength = ctypes.sizeof(STATUS)
        return int(st.ullAvailPhys) if k32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").split("\n"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def host_census() -> Dict[str, Any]:
    """Counts only, for the machine guards (no names, paths or process ids):
    ``other_lean_processes``, the running processes whose image base name is
    lean (-1 where the platform gives no process list); ``free_host_bytes``,
    the free physical memory (None if unknown); ``logical_cpus``."""
    return {"other_lean_processes": _count_lean_processes(),
            "free_host_bytes": _free_host_bytes(), "logical_cpus": int(os.cpu_count() or 1)}


__all__ = [
    "ALLOWED_AXIOMS", "ALLOWED_TACTICS", "COMMAND_KEYWORDS", "FORBIDDEN_IDENT_PREFIXES",
    "FORBIDDEN_TOKENS",
    "LEAN_FSIZE_LIMIT", "LEAN_NPROC_LIMIT", "LEAN_PATH_MACRO_NOTE", "LEAN_PATH_PROBLEM",
    "LEAN_VERIFIER_VERSION",
    "POSIX_SIGNALS", "PRINT_AXIOMS_COMMAND", "RECHECK_REASON", "SIM_VERIFIER_VERSION",
    "TOOLCHAIN_FILE_ENV", "TOOLCHAIN_KEYS", "WINDOWS_ACTIVE_PROCESS_LIMIT",
    "WINDOWS_JOB_TIME_EXIT",
    "LaunchRefused", "LeanLimits", "LeanRunResult", "LeanToolchain", "LeanVerifier",
    "SimVerifier", "VerificationError", "command_keyword_in", "cpu_limit_seconds",
    "forbidden_token_in",
    "lean_argv", "lean_available", "lean_path_problem", "lexical_finding",
    "lexical_trust_check", "load_toolchain",
    "olean_tree_digest", "posix_end_reason", "posix_rlimits", "print_axioms_line",
    "windows_end_reason", "windows_job_limits",
    "LEAN_IMAGE_NAMES", "SESSION_ACTIVE_PROCESS_LIMIT", "SESSION_CHECKER_SOURCE",
    "SESSION_FILE_ENV", "SESSION_KEYS", "SESSION_PROTOCOL", "SESSION_ROLES",
    "SESSION_SCRIPT_NAME", "SESSION_TRUST_LEVEL", "SESSION_VERIFIER_VERSION",
    "FreshTableChecker", "LeanSessionChecker", "SessionLimits", "check_file_imports",
    "check_file_text", "fixture_import_set", "host_census", "lean_session_argv",
    "load_session_limits", "session_env_fingerprint", "session_options",
    "session_rlimits",
]
