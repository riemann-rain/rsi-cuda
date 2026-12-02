"""Fixture catalog, statement normalisation, goal-graph semantics, splits, contamination.

Trust boundary: routers and proposers receive ``schema.TaskView`` only (no
cluster labels, no reference proof, no goal graph). Hidden material (reference
proofs, goal graphs) is reachable only through a ``HiddenAccess`` token, which
``FixtureStore.grant_hidden`` issues for the purposes in HIDDEN_PURPOSES.
proposer.py and router.py must never import HiddenAccess or open fixtures/hidden
or fixtures/sim (a test greps their source).

Everything this module computes from fixtures is fixture material: the goal
graphs are a deterministic stand-in for Lean behaviour (edges marked
``reference`` mirror the hidden reference proofs, edges marked ``modeled`` are
claims about Lean to be checked in stage ``pinned_lean``). Outcomes derived
from them are simulated.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .schema import (Artifact, SchemaError, Step, Task, TaskArrival, TaskView, canonical_json,
                     sha256_hex, sha256_text)

HIDDEN_PURPOSES = ("sim_verifier", "sim_engine", "lean_verifier", "consistency_check",
                   "metrics_diagnostic")
# Which purposes may open which hidden material.
GRAPH_PURPOSES = ("sim_verifier", "sim_engine", "consistency_check", "metrics_diagnostic")
PROOF_PURPOSES = ("lean_verifier", "consistency_check", "metrics_diagnostic")

SEMANTICS_VERSION = "sim-goal-graph/0.1.0"
# Environment descriptor id hashed into every catalog context_hash (stage 1:
# the Lean context is declared, not pinned).
FIXTURE_CONTEXT_ENV = "rsi-lean-fixture-context/0.1.0"
CHALLENGE_NAMESPACE = "RsiLean.Fixture"
# First line of every Lean fixture file: this prefix, a word naming the checks
# of the Lean workflow that cover the file (for a hidden Solution.lean the
# task's catalog value, schema.LEAN_CHECKS), and a note in parentheses saying
# what the file is. The line records no outcome of a run.
LEAN_CHECK_PREFIX = "-- lean_check:"
HOLE_LINE = "  sorry"
STEP_TAG_PREFIX = "-- @step:"
STATE_KINDS: Tuple[str, ...] = ("open", "open_inv", "open_step", "closed", "stuck")
ACTION_KINDS: Tuple[str, ...] = ("close", "intro", "step", "conclude", "trap")
LEAN_BASES: Tuple[str, ...] = ("reference", "modeled", "synthetic")
# Why a hidden reference path cannot be reproduced by any arm (goal-graph mark
# ``reference_reachable: false``): one of its steps is not a base action, or
# the deterministic binder does not derive its binding from the visible statement.
UNREACHABLE_REASONS: Tuple[str, ...] = ("outside_base_menu", "binder_cannot_resolve")
# The tuning side (train and dev) and the eval-phase splits. Every train and
# dev reference path must be reachable; eval-phase reference proofs stay
# hidden, and only eval-phase tasks may carry an unreachable mark.
TUNING_SPLITS: Tuple[str, ...] = ("train", "dev")
EVAL_SPLITS: Tuple[str, ...] = ("heldout", "diag_same_source")
# Hand-maintained registry of same-source statements, relative to the
# fixtures root (see load_same_source_registry and contamination_report).
SAME_SOURCE_REGISTRY_PATH = "expected/same_source_registry.json"

# Visible statement features (regex-derived). Every entry is exercised by at
# least one train or dev statement; tests/test_theorem.py checks this, so no
# feature exists only because a held-out statement has that shape.
FEATURE_VOCAB: Tuple[str, ...] = (
    "has_iterate",     # '^[' (iterated step map)
    "has_mod",         # '%'
    "has_zmod",        # 'ZMod'
    "has_int",         # 'ℤ'
    "has_prod",        # '×'
    "has_pow",         # '^' not followed by '['
    "has_forall",      # '∀'
    "has_or",          # '∨'
    "goal_sum2",       # goal shape '(…).1 + (…).2 = …'
    "goal_prod2",      # goal shape on the coordinate-swap dev probe
    "goal_diff2",      # goal shape '(…).1 - (…).2 = …'
    "goal_mod",        # goal shape '… % m = … % m'
)
# Conserved-quantity shapes the binder recognises: exactly those of the train
# and dev statements.
QUANTITY_TEMPLATES: Tuple[str, ...] = ("mod", "sum2", "diff2", "prod2")

_FEATURE_RE: Dict[str, "re.Pattern[str]"] = {
    "has_iterate": re.compile(r"\^\["),
    "has_mod": re.compile(r"%"),
    "has_zmod": re.compile(r"\bZMod\b"),
    "has_int": re.compile("ℤ"),
    "has_prod": re.compile("×"),
    "has_pow": re.compile(r"\^(?!\[)"),
    "has_forall": re.compile("∀"),
    "has_or": re.compile("∨"),
}
_ZMOD_RE = re.compile(r"\bZMod\s+(\d+)")
# Lean 4 identifiers (Lean's isIdFirst and isIdRest). The first character is
# an ASCII letter, '_' or a letter-like character (isLetterLike: Greek α-ω
# except λ and Α-Ω except Π and Σ, the Coptic letters ϊ-ϻ, polytonic Greek
# ἀ-῾, the letter-like symbols ℀-⅏ and the mathematical script, double-struck
# and Fraktur letters 𝒜-𝖟); the others are any of those, an ASCII digit, ', !,
# ? or a subscript (isSubScriptAlnum: ₀-₉, ₐ-ₜ and ᵢ-ᵪ). The letter-like
# symbols include the carriers ℕ, ℤ, ℚ, ℝ and ℂ, so they are identifiers too;
# the structure keys replace carriers (_CARRIER_RE) before they read
# identifiers, so carriers keep their own treatment.
_LETTER_LIKE = ("\u03b1-\u03ba\u03bc-\u03c9\u0391-\u039f\u03a1\u03a2\u03a4-\u03a9"
                "\u03ca-\u03fb\u1f00-\u1ffe\u2100-\u214f\U0001d49c-\U0001d59f")
_SUBSCRIPT = "\u2080-\u2089\u2090-\u209c\u1d62-\u1d6a"
_ID_FIRST = "A-Za-z_" + _LETTER_LIKE
_ID_REST = _ID_FIRST + "0-9'!?" + _SUBSCRIPT
_IDENT = "[" + _ID_FIRST + "][" + _ID_REST + "]*"
# Boundaries of a whole identifier (or numeral) token: not preceded by an
# identifier character or a '.' (a projection or a dotted name), and not
# followed by an identifier character.
_NOT_AFTER_ID = "(?<![" + _ID_REST + ".])"
_NOT_BEFORE_ID = "(?![" + _ID_REST + "])"


class FixtureError(SchemaError):
    """Malformed fixture, split violation or contamination."""


class SplitViolation(FixtureError):
    pass


class HiddenAccessError(FixtureError):
    """A hidden-material read without a valid capability for that purpose."""


def _derive_seed(base: int, *labels: Any) -> int:
    """Same formula as ``manifest.derive_seed`` (kept private here so the goal
    graph does not import rsi.manifest):
    int(sha256(canonical([base, *labels]))[:16], 16) >> 1."""
    digest = hashlib.sha256(canonical_json([base, *labels]).encode("utf-8")).hexdigest()
    return int(digest[:16], 16) >> 1


@dataclass(frozen=True)
class ActionSpec:
    """One base action of the fixed menu (fixtures/actions.json)."""

    action_id: str
    kind: str                  # "close" | "intro" | "step" | "conclude" | "trap"
    slots: Tuple[str, ...]     # binding keys resolved by resolve_binding
    lean_template: str         # tactic text with {slot} placeholders, LF lines
    prior_rank: Dict[str, int] # fixed order per visible state kind ('*' = default), lower first
    est_cost_ns: int           # visible cost estimate used by routers
    est_cost_per_card2_ns: int # added per N*N when the statement mentions ZMod N (decide), else 0
    forbidden: bool            # True only for trust-trap actions
    axioms: Tuple[str, ...]    # axioms the rendered tactic is known to introduce

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ActionSpec":
        try:
            spec = cls(
                action_id=str(data["action_id"]), kind=str(data["kind"]),
                slots=tuple(data["slots"]), lean_template=str(data["lean_template"]),
                prior_rank={str(k): int(v) for k, v in dict(data["prior_rank"]).items()},
                est_cost_ns=data["est_cost_ns"],
                est_cost_per_card2_ns=data["est_cost_per_card2_ns"],
                forbidden=data["forbidden"], axioms=tuple(data["axioms"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise FixtureError(f"bad action spec: {exc}") from exc
        spec.validate()
        return spec

    def validate(self) -> None:
        if self.kind not in ACTION_KINDS:
            raise FixtureError(f"action {self.action_id}: bad kind {self.kind!r}")
        if "*" not in self.prior_rank:
            raise FixtureError(f"action {self.action_id}: prior_rank needs a '*' default")
        for n in ("est_cost_ns", "est_cost_per_card2_ns"):
            v = getattr(self, n)
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise FixtureError(f"action {self.action_id}: {n} must be a non-negative int")
        if not isinstance(self.forbidden, bool):
            raise FixtureError(f"action {self.action_id}: forbidden must be a bool")
        used = set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", self.lean_template))
        if not used <= set(self.slots):
            raise FixtureError(f"action {self.action_id}: template uses undeclared slots "
                               f"{sorted(used - set(self.slots))}")

    def to_dict(self) -> Dict[str, Any]:
        return {"action_id": self.action_id, "kind": self.kind, "slots": list(self.slots),
                "lean_template": self.lean_template, "prior_rank": dict(self.prior_rank),
                "est_cost_ns": self.est_cost_ns,
                "est_cost_per_card2_ns": self.est_cost_per_card2_ns,
                "forbidden": self.forbidden, "axioms": list(self.axioms)}

    def rank(self, state_kind: str) -> int:
        return self.prior_rank.get(state_kind, self.prior_rank["*"])

    def template_slots(self) -> Tuple[str, ...]:
        """Slots that appear in the rendered text (others only select graph edges)."""
        return tuple(s for s in self.slots if "{" + s + "}" in self.lean_template)

    def estimate_ns(self, view_or_text: Any) -> int:
        """Visible cost estimate: est_cost_ns + est_cost_per_card2_ns * N^2 where N
        is the first ``ZMod N`` of the visible statement (0 if none)."""
        text = view_or_text.statement_text if isinstance(view_or_text, TaskView) else str(view_or_text)
        extra = 0
        if self.est_cost_per_card2_ns:
            m = _ZMOD_RE.search(text)
            if m:
                n = int(m.group(1))
                extra = self.est_cost_per_card2_ns * n * n
        return self.est_cost_ns + extra


@dataclass(frozen=True)
class TaskSpec:
    """Catalog entry plus the visible challenge text."""

    task: Task
    statement_text: str        # the theorem signature, exactly as in Challenge.lean
    decl_prefix: str           # defs preceding the theorem (e.g. 'def rot3 …'), may be ''
    imports: Tuple[str, ...]
    theorem_name: str
    challenge_path: str        # repository-relative POSIX path

    def visible_text(self) -> str:
        """The router-visible statement: decl_prefix (if any) and the theorem line."""
        return visible_statement(self.theorem_name, self.statement_text, self.decl_prefix)


@dataclass(frozen=True)
class StepResult:
    applied: bool
    state: str                 # next state id (unchanged when not applied)
    kind: str                  # visible state kind: open | open_inv | open_step | closed | stuck
    cost_ns: int               # base cost before jitter
    reason: Optional[str]      # None | "inapplicable_step" | "binding_mismatch" | "forbidden"


@dataclass(frozen=True)
class GraphRun:
    closed: bool
    final_state: str
    results: Tuple[StepResult, ...]
    total_cost_ns: int


_GRANT_KEY = object()


class HiddenAccess:
    """Capability token for hidden fixture material. Not constructible directly.

    Only ``FixtureStore.grant_hidden`` creates tokens; a token is bound to the
    store root that issued it and to one purpose from HIDDEN_PURPOSES."""

    __slots__ = ("_purpose", "_root")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if len(args) != 3 or kwargs or args[0] is not _GRANT_KEY:
            raise HiddenAccessError("HiddenAccess is issued only by FixtureStore.grant_hidden")
        purpose, root = args[1], args[2]
        if purpose not in HIDDEN_PURPOSES:
            raise HiddenAccessError(f"unknown hidden-access purpose {purpose!r}")
        object.__setattr__(self, "_purpose", purpose)
        object.__setattr__(self, "_root", root)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("HiddenAccess is immutable")

    def __reduce__(self):  # never serialised or copied into another process
        raise TypeError("HiddenAccess cannot be pickled")

    @property
    def purpose(self) -> str:
        return self._purpose

    def __repr__(self) -> str:
        return f"HiddenAccess(purpose={self._purpose!r})"


class GoalGraph:
    """Deterministic stage-1 semantics of one task (fixtures/sim/<task_id>.json).

    States have a visible ``kind``; edges match (from, action_id, binding subset).
    A step with no matching edge is not applied (reason inapplicable_step) and
    costs ``inapplicable_cost_ns``. Optional ``success_mod`` on an edge models a
    proposer that produces the right term only for some seeds:
    applied iff derive_seed(seed, task_id, attempt_no, step_no) % mod == residue.

    Reasons on a non-applied step: ``binding_mismatch`` when an edge for
    (state, action) exists but its ``match`` is not a subset of the binding (for
    example a term copied from another statement), ``inapplicable_step``
    otherwise (including a failed ``success_mod`` draw). Applied steps carry
    reason None; the graph models what the attempt engine observes, so a trap
    action (native_decide) is applied here and refused only by the checker.
    Edges flagged ``checker_rejects`` are skipped by ``min_close_cost_ns``.

    Step numbering convention for ``success_mod``: ``run`` numbers the steps of
    an artifact 0..len-1; an engine that wants the checker to reproduce its
    draws must pass step_no = number of steps already in the artifact.

    Reachability mark (hidden, generator-owned; never part of ``schema.Task``):
    ``reference_reachable`` (default true) says whether an arm can reproduce
    the hidden reference path, i.e. every reference step is a base action whose
    binding the deterministic binder derives from the visible statement. A
    graph with ``reference_reachable: false`` carries ``unreachable`` =
    {"reason": one of UNREACHABLE_REASONS, ...}. For ``binder_cannot_resolve``
    the reference edges stay in the graph with the hidden binding (the checker
    accepts that proof; no arm can propose it). For ``outside_base_menu`` the
    graph has no reference edges and ``unreachable.steps`` lists the hidden
    reference steps; a step outside the base menu also gives its ``kind`` and
    ``lean_template`` so the Solution file can be re-rendered by
    ``check_lean_consistency``.
    """

    def __init__(self, data: Mapping[str, Any]) -> None:
        if not isinstance(data, Mapping):
            raise FixtureError("goal graph must be an object")
        try:
            self._task_id = str(data["task_id"])
            self._start = str(data["start"])
            states = dict(data["states"])
            edges = list(data["edges"])
            self._inapplicable = data["inapplicable_cost_ns"]
            ref = list(data.get("reference_path", []))
        except (KeyError, TypeError) as exc:
            raise FixtureError(f"goal graph missing field: {exc}") from exc
        reachable = data.get("reference_reachable", True)
        if not isinstance(reachable, bool):
            raise FixtureError(f"{self._task_id}: reference_reachable must be a bool")
        self._reachable = reachable
        self._kinds: Dict[str, str] = {}
        for sid, st in states.items():
            kind = st.get("kind") if isinstance(st, Mapping) else None
            if kind not in STATE_KINDS:
                raise FixtureError(f"{self._task_id}: state {sid} has bad kind {kind!r}")
            self._kinds[str(sid)] = kind
        if self._start not in self._kinds:
            raise FixtureError(f"{self._task_id}: start state {self._start!r} unknown")
        if isinstance(self._inapplicable, bool) or not isinstance(self._inapplicable, int) \
                or self._inapplicable < 0:
            raise FixtureError(f"{self._task_id}: inapplicable_cost_ns must be a non-negative int")
        self._edges: List[Dict[str, Any]] = []
        for i, e in enumerate(edges):
            if not isinstance(e, Mapping):
                raise FixtureError(f"{self._task_id}: edge {i} is not an object")
            for k in ("from", "action_id", "match", "to", "cost_ns"):
                if k not in e:
                    raise FixtureError(f"{self._task_id}: edge {i} lacks {k}")
            if e["from"] not in self._kinds or e["to"] not in self._kinds:
                raise FixtureError(f"{self._task_id}: edge {i} refers to an unknown state")
            cost = e["cost_ns"]
            if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
                raise FixtureError(f"{self._task_id}: edge {i} cost_ns must be a non-negative int")
            if not isinstance(e["match"], Mapping):
                raise FixtureError(f"{self._task_id}: edge {i} match must be an object")
            sm = e.get("success_mod")
            if sm is not None:
                if not isinstance(sm, Mapping) or not isinstance(sm.get("mod"), int) \
                        or not isinstance(sm.get("residue"), int) or sm["mod"] < 1 \
                        or not 0 <= sm["residue"] < sm["mod"]:
                    raise FixtureError(f"{self._task_id}: edge {i} has a bad success_mod")
            if e.get("lean_basis", "synthetic") not in LEAN_BASES:
                raise FixtureError(f"{self._task_id}: edge {i} has a bad lean_basis")
            self._edges.append(dict(e))
        for i in ref:
            if not isinstance(i, int) or not 0 <= i < len(self._edges):
                raise FixtureError(f"{self._task_id}: reference_path index {i!r} out of range")
        self._ref = tuple(ref)
        self._reason, self._marked_steps, self._outside = self._parse_mark(data.get("unreachable"))
        self._data_hash = sha256_hex(_plain_json(data))

    def _parse_mark(self, mark: Any) -> Tuple[Optional[str], Tuple[Step, ...],
                                              Tuple["ActionSpec", ...]]:
        tid = self._task_id
        if self._reachable:
            if mark is not None:
                raise FixtureError(f"{tid}: a reachable reference path carries an unreachable mark")
            return None, (), ()
        if not isinstance(mark, Mapping) or mark.get("reason") not in UNREACHABLE_REASONS:
            raise FixtureError(f"{tid}: reference_reachable false needs 'unreachable' with a "
                               f"reason in {UNREACHABLE_REASONS}")
        reason = str(mark["reason"])
        raw_steps = mark.get("steps", [])
        if not isinstance(raw_steps, list):
            raise FixtureError(f"{tid}: unreachable.steps must be a list")
        steps: List[Step] = []
        outside: List[ActionSpec] = []
        for i, rs in enumerate(raw_steps):
            if not isinstance(rs, Mapping) or not isinstance(rs.get("in_base_menu"), bool):
                raise FixtureError(f"{tid}: unreachable step {i} needs action_id, binding and "
                                   f"in_base_menu")
            try:
                step = Step(action_id=str(rs["action_id"]), binding=dict(rs["binding"]))
                step.validate()
            except (KeyError, TypeError, ValueError) as exc:
                raise FixtureError(f"{tid}: unreachable step {i}: {exc}") from exc
            steps.append(step)
            if not rs["in_base_menu"]:
                spec = ActionSpec(action_id=step.action_id, kind=str(rs.get("kind")),
                                  slots=tuple(sorted(step.binding)),
                                  lean_template=str(rs.get("lean_template", "")),
                                  prior_rank={"*": 0}, est_cost_ns=0, est_cost_per_card2_ns=0,
                                  forbidden=False, axioms=())
                spec.validate()
                if not spec.lean_template:
                    raise FixtureError(f"{tid}: step {step.action_id} outside the base menu "
                                       f"needs its lean_template")
                outside.append(spec)
        if reason == "outside_base_menu":
            if self._ref or not steps or not outside:
                raise FixtureError(f"{tid}: an outside_base_menu mark lists the hidden reference "
                                   f"steps (at least one outside the menu) and the graph has no "
                                   f"reference path")
        elif not self._ref or steps:
            raise FixtureError(f"{tid}: a binder_cannot_resolve mark keeps the reference edges "
                               f"(hidden binding) and lists no steps")
        return reason, tuple(steps), tuple(outside)

    @property
    def task_id(self) -> str:
        return self._task_id

    @property
    def start(self) -> str:
        return self._start

    @property
    def inapplicable_cost_ns(self) -> int:
        return self._inapplicable

    @property
    def digest(self) -> str:
        return self._data_hash

    def kind(self, state: str) -> str:
        try:
            return self._kinds[state]
        except KeyError:
            raise FixtureError(f"{self._task_id}: unknown state {state!r}") from None

    def edges(self) -> Tuple[Dict[str, Any], ...]:
        return tuple(dict(e) for e in self._edges)

    def step(self, state: str, step: Step, *, seed: int, attempt_no: int, step_no: int) -> StepResult:
        if isinstance(step, Mapping):
            step = Step.from_dict(step)
        kind = self.kind(state)
        binding = step.binding
        candidates = [e for e in self._edges
                      if e["from"] == state and e["action_id"] == step.action_id]
        for e in candidates:
            if not _is_subset(e["match"], binding):
                continue
            sm = e.get("success_mod")
            if sm is not None:
                draw = _derive_seed(seed, self._task_id, attempt_no, step_no)
                if draw % sm["mod"] != sm["residue"]:
                    return StepResult(False, state, kind, self._inapplicable, "inapplicable_step")
            to = e["to"]
            return StepResult(True, to, self._kinds[to], e["cost_ns"], None)
        reason = "binding_mismatch" if candidates else "inapplicable_step"
        return StepResult(False, state, kind, self._inapplicable, reason)

    def run(self, steps: Sequence[Step], *, seed: int, attempt_no: int) -> GraphRun:
        """Re-execute a full step list from the start state (used by SimVerifier)."""
        state = self._start
        results: List[StepResult] = []
        total = 0
        for i, s in enumerate(steps):
            r = self.step(state, s, seed=seed, attempt_no=attempt_no, step_no=i)
            results.append(r)
            total += r.cost_ns
            state = r.state
        return GraphRun(self._kinds[state] == "closed", state, tuple(results), total)

    def reference_path(self) -> Tuple[Step, ...]:
        """Steps of the reference edges (empty when the hidden reference lies
        outside the base menu; see ``hidden_reference_steps``)."""
        return tuple(Step(action_id=self._edges[i]["action_id"],
                          binding=dict(self._edges[i]["match"]))
                     for i in self._ref)

    @property
    def reference_reachable(self) -> bool:
        return self._reachable

    @property
    def unreachable_reason(self) -> Optional[str]:
        return self._reason

    def hidden_reference_steps(self) -> Tuple[Step, ...]:
        """The steps mirrored by Solution.lean: the reference path, or the steps
        listed by an ``outside_base_menu`` mark."""
        return self.reference_path() if self._ref else self._marked_steps

    def outside_menu_specs(self) -> Tuple["ActionSpec", ...]:
        """Specs (kind, template) of hidden reference steps that are not base
        actions. They render Solution.lean only; no arm can choose them."""
        return self._outside

    def min_close_cost_ns(self) -> int:
        """Cheapest closing path cost (Dijkstra over applied edges; T18 diagnostic).

        Edges flagged ``checker_rejects`` (trust traps) are ignored. Raises
        FixtureError if no closing path exists."""
        dist: Dict[str, int] = {self._start: 0}
        heap: List[Tuple[int, str]] = [(0, self._start)]
        while heap:
            d, s = heapq.heappop(heap)
            if d > dist.get(s, d):
                continue
            if self._kinds[s] == "closed":
                return d
            if self._kinds[s] == "stuck":
                continue
            for e in self._edges:
                if e["from"] != s or e.get("checker_rejects"):
                    continue
                nd = d + e["cost_ns"]
                if nd < dist.get(e["to"], nd + 1):
                    dist[e["to"]] = nd
                    heapq.heappush(heap, (nd, e["to"]))
        raise FixtureError(f"{self._task_id}: no closing path")


def _plain_json(obj: Any) -> Any:
    return json.loads(json.dumps(obj, ensure_ascii=False))


def _is_subset(match: Mapping[str, Any], binding: Mapping[str, Any]) -> bool:
    for k, v in match.items():
        if k not in binding or binding[k] != v or type(binding[k]) is not type(v):
            return False
    return True


_SLOT_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ActionMenu:
    """The fixed base menu plus rendering of steps to Lean tactic text."""

    def __init__(self, actions: Sequence[ActionSpec], version: str) -> None:
        if not isinstance(version, str) or not version:
            raise FixtureError("action menu needs a version")
        self._actions: Dict[str, ActionSpec] = {}
        for a in actions:
            if not isinstance(a, ActionSpec):
                raise FixtureError("action menu entries must be ActionSpec")
            if a.action_id in self._actions:
                raise FixtureError(f"duplicate action {a.action_id}")
            a.validate()
            self._actions[a.action_id] = a
        self._version = version

    @property
    def version(self) -> str:
        return self._version

    def __contains__(self, action_id: object) -> bool:
        return action_id in self._actions

    def all(self) -> Tuple[ActionSpec, ...]:
        return tuple(self._actions[k] for k in sorted(self._actions))

    def ids(self, state_kind: str = "open") -> Tuple[str, ...]:
        """Action ids in prior order for a state kind (rank, then action_id)."""
        return tuple(sorted(self._actions,
                            key=lambda a: (self._actions[a].rank(state_kind), a)))

    def get(self, action_id: str) -> ActionSpec:
        try:
            return self._actions[action_id]
        except KeyError:
            raise FixtureError(f"action {action_id!r} is not in menu {self._version}") from None

    def digest(self) -> str:
        return sha256_hex({"version": self._version,
                           "actions": [a.to_dict() for a in self.all()]})

    def render(self, step: Step) -> str:
        if isinstance(step, Mapping):
            step = Step.from_dict(step)
        spec = self.get(step.action_id)

        def sub(m: "re.Match[str]") -> str:
            key = m.group(1)
            if key not in step.binding:
                raise FixtureError(f"step {step.action_id}: slot {key!r} unbound")
            value = step.binding[key]
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise FixtureError(f"step {step.action_id}: slot {key!r} must be str or int")
            text = str(value)
            if "\n" in text or "\r" in text:
                raise FixtureError(f"step {step.action_id}: slot {key!r} spans lines")
            return text

        return _SLOT_RE.sub(sub, spec.lean_template)

    def render_block(self, steps: Sequence[Step], *, base_indent: int = 0,
                     tag_steps: bool = False) -> str:
        """Render steps with the indentation rule: a ``step``-kind step
        directly after an ``intro``-kind step is indented two extra spaces;
        everything else sits at ``base_indent``. With ``tag_steps`` each step is
        preceded by a ``-- @step:<action_id>`` line (Solution files)."""
        out: List[str] = []
        prev_kind: Optional[str] = None
        for raw in steps:
            step = Step.from_dict(raw) if isinstance(raw, Mapping) else raw
            spec = self.get(step.action_id)
            indent = base_indent + (2 if spec.kind == "step" and prev_kind == "intro" else 0)
            pad = " " * indent
            if tag_steps:
                out.append(pad + STEP_TAG_PREFIX + step.action_id)
            for line in self.render(step).split("\n"):
                out.append(pad + line if line else "")
            prev_kind = spec.kind
        return "\n".join(out)

    def render_steps(self, steps: Sequence[Step]) -> str:
        """Join rendered steps with LF using the indentation rule of ``render_block``."""
        return self.render_block(steps, base_indent=0, tag_steps=False)


def visible_statement(theorem_name: str, statement_text: str, decl_prefix: str = "") -> str:
    head = f"theorem {theorem_name} {statement_text}"
    return f"{decl_prefix}\n\n{head}" if decl_prefix.strip() else head


def parse_challenge(text: str, *, hole: bool = True) -> Dict[str, Any]:
    """Parse a Challenge.lean (or, with hole=False, a Solution.lean) file.

    Returns imports, decl_prefix, theorem_name, statement_text, body (the lines
    after ':= by' up to the namespace end, without trailing blank lines)."""
    lines = text.split("\n")
    if not lines or not lines[0].startswith(LEAN_CHECK_PREFIX):
        raise FixtureError("Lean fixture must start with the lean_check line")
    imports = tuple(ln[len("import "):].strip() for ln in lines if ln.startswith("import "))
    try:
        ns = lines.index(f"namespace {CHALLENGE_NAMESPACE}")
        end = lines.index(f"end {CHALLENGE_NAMESPACE}")
    except ValueError:
        raise FixtureError("Lean fixture lacks the RsiLean.Fixture namespace") from None
    th = next((i for i in range(ns + 1, end) if lines[i].startswith("theorem ")), None)
    if th is None:
        raise FixtureError("Lean fixture has no theorem")
    by = next((i for i in range(th, end) if lines[i].endswith(" := by")), None)
    if by is None:
        raise FixtureError("theorem signature must end with ' := by'")
    decl = "\n".join(lines[ns + 1:th]).strip("\n")
    head = "\n".join(lines[th:by + 1])[: -len(" := by")]
    m = re.match(r"theorem (" + _IDENT + r") (.*)\Z", head, re.S)
    if not m:
        raise FixtureError("cannot parse the theorem line")
    body_lines = lines[by + 1:end]
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    body = "\n".join(body_lines)
    if hole and body != HOLE_LINE:
        raise FixtureError("Challenge.lean must contain exactly the '  sorry' hole")
    return {"imports": imports, "decl_prefix": decl.strip(), "theorem_name": m.group(1),
            "statement_text": m.group(2), "body": body}


def render_lean_file(*, theorem_name: str, statement_text: str, decl_prefix: str,
                     imports: Sequence[str], body: str, lean_check: str, note: str) -> str:
    """Challenge/Solution file text (LF, trailing newline). The first line is
    the lean_check line: LEAN_CHECK_PREFIX, the word ``lean_check`` and
    ``note`` in parentheses."""
    out = [f"{LEAN_CHECK_PREFIX} {lean_check} ({note})"]
    out += [f"import {imp}" for imp in imports]
    out += ["", f"namespace {CHALLENGE_NAMESPACE}", ""]
    if decl_prefix.strip():
        out += [decl_prefix.strip(), ""]
    out.append(f"theorem {theorem_name} {statement_text} := by")
    out += body.split("\n")
    out += ["", f"end {CHALLENGE_NAMESPACE}", ""]
    return "\n".join(out)


class FixtureStore:
    """Read-only access to fixtures/ (catalog.json, actions.json, tasks, sim, hidden)."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        cat_path = self._root / "catalog.json"
        if not cat_path.is_file():
            raise FixtureError("fixtures root has no catalog.json")
        self._catalog_bytes = cat_path.read_bytes()
        raw = json.loads(self._catalog_bytes.decode("utf-8"))
        if not isinstance(raw, list):
            raise FixtureError("catalog.json must be a list")
        self._catalog_raw = raw
        self._tasks: List[Task] = [Task.from_dict(t) for t in raw]
        self._by_id: Dict[str, Task] = {}
        for t in self._tasks:
            if t.task_id in self._by_id:
                raise FixtureError(f"duplicate task id {t.task_id}")
            self._by_id[t.task_id] = t
        self._specs: Dict[str, TaskSpec] = {}
        self._graphs: Dict[str, GoalGraph] = {}
        self._menu: Optional[ActionMenu] = None
        self._root_key = str(self._root.resolve())

    @property
    def root(self) -> Path:
        return self._root

    def tasks(self, split: Optional[str] = None) -> List[Task]:
        return [t for t in self._tasks if split is None or t.split == split]

    def task(self, task_id: str) -> Task:
        try:
            return self._by_id[task_id]
        except KeyError:
            raise FixtureError(f"unknown task {task_id!r}") from None

    def has_task(self, task_id: str) -> bool:
        return task_id in self._by_id

    def challenge_file(self, task_id: str) -> Path:
        t = self.task(task_id)
        return self._root / "tasks" / t.split / task_id / "Challenge.lean"

    def spec(self, task_id: str) -> TaskSpec:
        if task_id in self._specs:
            return self._specs[task_id]
        t = self.task(task_id)
        path = self.challenge_file(task_id)
        parsed = parse_challenge(path.read_text(encoding="utf-8"), hole=True)
        if parsed["theorem_name"] != task_id:
            raise FixtureError(f"{task_id}: Challenge.lean names theorem {parsed['theorem_name']}")
        spec = TaskSpec(task=t, statement_text=parsed["statement_text"],
                        decl_prefix=parsed["decl_prefix"], imports=parsed["imports"],
                        theorem_name=parsed["theorem_name"],
                        challenge_path=f"fixtures/tasks/{t.split}/{task_id}/Challenge.lean")
        self._specs[task_id] = spec
        return spec

    def view(self, arrival: TaskArrival) -> TaskView:
        """Router-visible projection: statement text (decl_prefix + signature), features."""
        return self.view_of(arrival.task_id, phase=arrival.phase, arrival_ns=arrival.arrival_ns,
                            deadline_ns=arrival.deadline_ns)

    def view_of(self, task_id: str, *, phase: str = "train", arrival_ns: int = 0,
                deadline_ns: int = 1) -> TaskView:
        """TaskView for a task that has no arrival (for example a dev gate task)."""
        spec = self.spec(task_id)
        return TaskView(task_id=task_id, phase=phase, statement_text=spec.visible_text(),
                        theorem_fingerprint=spec.task.theorem_fingerprint,
                        features=features(spec.statement_text, spec.decl_prefix),
                        arrival_ns=arrival_ns, deadline_ns=deadline_ns)

    def actions(self) -> ActionMenu:
        if self._menu is None:
            data = json.loads((self._root / "actions.json").read_text(encoding="utf-8"))
            self._menu = ActionMenu([ActionSpec.from_dict(a) for a in data["actions"]],
                                    data["version"])
        return self._menu

    def actions_record(self) -> Dict[str, Any]:
        return json.loads((self._root / "actions.json").read_text(encoding="utf-8"))

    def grant_hidden(self, purpose: str) -> HiddenAccess:
        return HiddenAccess(_GRANT_KEY, purpose, self._root_key)

    def _check_access(self, access: HiddenAccess, allowed: Sequence[str]) -> None:
        if type(access) is not HiddenAccess:
            raise HiddenAccessError("hidden material needs a HiddenAccess token")
        if access._root != self._root_key:
            raise HiddenAccessError("HiddenAccess token was issued by another fixture store")
        if access.purpose not in allowed:
            raise HiddenAccessError(f"purpose {access.purpose!r} may not open this material")

    def goal_graph(self, task_id: str, access: HiddenAccess) -> GoalGraph:
        self._check_access(access, GRAPH_PURPOSES)
        self.task(task_id)
        if task_id not in self._graphs:
            data = json.loads((self._root / "sim" / f"{task_id}.json").read_text(encoding="utf-8"))
            g = GoalGraph(data)
            if g.task_id != task_id:
                raise FixtureError(f"sim/{task_id}.json describes {g.task_id}")
            self._graphs[task_id] = g
        return self._graphs[task_id]

    def hidden_proof(self, task_id: str, access: HiddenAccess) -> str:
        self._check_access(access, PROOF_PURPOSES)
        self.task(task_id)
        return (self._root / "hidden" / task_id / "Solution.lean").read_text(encoding="utf-8")

    def catalog_digest(self) -> str:
        return sha256_hex(self._catalog_raw)


# ---------------------------------------------------------------- normalisation
def normalize_statement(text: str) -> str:
    """Collapse whitespace runs to one space, strip, drop Lean line comments."""
    lines = [re.sub(r"--.*$", "", ln) for ln in text.split("\n")]
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


_BINDER_PATTERNS = (
    re.compile(r"[(\[{⦃]\s*((?:" + _IDENT + r"\s+)*" + _IDENT + r")\s*:(?!=)"),
    re.compile(_NOT_AFTER_ID + r"fun\s+((?:" + _IDENT + r"\s*)+?)\s*(?::|=>)"),
    re.compile("[∀∃]\\s*((?:" + _IDENT + r"\s*)+?)\s*(?::|,)"),
)
_KEYWORDS = frozenset({"fun", "let", "have", "show", "by", "theorem", "lemma", "def", "if",
                       "then", "else", "match", "with", "at", "in", "do", "from"})
# A whole identifier (group 1) or a whole numeral (group 2).
_TOKEN_RE = re.compile(_NOT_AFTER_ID + "(" + _IDENT + ")|" + _NOT_AFTER_ID + "([0-9]+)"
                       + _NOT_BEFORE_ID)


def skeleton(text: str) -> str:
    """normalize_statement, then numerals -> '#', bound identifiers alpha-renamed
    in order of first occurrence (v0, v1, …); keywords and library names kept."""
    norm = normalize_statement(text)
    found: List[Tuple[int, str]] = []
    for pat in _BINDER_PATTERNS:
        for m in pat.finditer(norm):
            start = m.start(1)
            for nm in re.finditer(_IDENT, m.group(1)):
                if nm.group(0) not in _KEYWORDS:
                    found.append((start + nm.start(), nm.group(0)))
    # Order binder names by their first occurrence anywhere in the text.
    binders = {name for _, name in found}
    order: Dict[str, str] = {}
    for m in _TOKEN_RE.finditer(norm):
        name = m.group(1)
        if name and name in binders and name not in order:
            order[name] = f"v{len(order)}"

    def sub(m: "re.Match[str]") -> str:
        if m.group(1):
            return order.get(m.group(1), m.group(1))
        return "#"

    return _TOKEN_RE.sub(sub, norm)


def statement_hash(text: str) -> str:
    return sha256_text(normalize_statement(text))


def skeleton_hash(text: str) -> str:
    return sha256_text(skeleton(text))


def context_hash(imports: Sequence[str], decl_prefix: str, env_descriptor_id: str) -> str:
    return sha256_hex({"imports": list(imports), "decls": normalize_statement(decl_prefix),
                       "env": env_descriptor_id})


def theorem_fingerprint(statement_text: str, decl_prefix: str, imports: Sequence[str]) -> str:
    """sha256_hex({"statement": normalize_statement(statement_text),
    "decls": normalize_statement(decl_prefix), "imports": list(imports)})."""
    return sha256_hex({"statement": normalize_statement(statement_text),
                       "decls": normalize_statement(decl_prefix), "imports": list(imports)})


# ---------------------------------------------------------------- visible analysis
def _depth_scan(text: str):
    """Yield (index, char, depth) with depth counted over (), [], {}, ⟨⟩."""
    depth = 0
    for i, ch in enumerate(text):
        if ch in "([{⟨":
            yield i, ch, depth
            depth += 1
        elif ch in ")]}⟩":
            depth -= 1
            yield i, ch, depth
        else:
            yield i, ch, depth


def _split_signature(view_text: str) -> Tuple[str, str]:
    """(decl_prefix, signature) from a visible statement text."""
    m = re.search(r"(?m)^theorem\s+" + _IDENT + r"\s+", view_text)
    if not m:
        return "", view_text
    return view_text[:m.start()].strip(), view_text[m.end():]


def _conclusion(signature: str) -> Optional[str]:
    """Text after the last top-level ':' (not ':=') of a signature."""
    sig = normalize_statement(signature)
    last = None
    for i, ch, d in _depth_scan(sig):
        if ch == ":" and d == 0 and not sig.startswith(":=", i):
            last = i
    if last is None:
        return None
    return sig[last + 1:].strip()


def _split_top(text: str, ops: Sequence[str]) -> Tuple[List[str], List[str]]:
    """Split at top-level ' op ' occurrences; returns (terms, ops)."""
    terms, found = [], []
    start = 0
    depth_at = {i: d for i, _, d in _depth_scan(text)}
    i = 0
    while i < len(text):
        hit = None
        if depth_at.get(i, 1) == 0:
            for op in ops:
                tok = f" {op} "
                if text.startswith(tok, i):
                    hit = tok
                    break
        if hit:
            terms.append(text[start:i].strip())
            found.append(hit.strip())
            i += len(hit)
            start = i
        else:
            i += 1
    terms.append(text[start:].strip())
    return terms, found


def quantity_shape(signature: str) -> Optional[Tuple[str, Optional[int]]]:
    """Classify the conclusion of an iterate statement: ('mod', m), ('sum2', None),
    ('diff2', None), ('prod2', None) or None. These are the conclusion shapes of the train and
    dev statements; any other shape is not recognised (the binder then cannot
    propose a conserved quantity)."""
    concl = _conclusion(signature)
    if concl is None:
        return None
    sides, _ops = _split_top(concl, ["="])
    if len(sides) != 2:
        return None
    lhs, rhs = sides
    ml = re.fullmatch(r"(.*\S)\s%\s(\d+)", lhs)
    mr = re.fullmatch(r"(.*\S)\s%\s(\d+)", rhs)
    if ml and mr and ml.group(2) == mr.group(2):
        return ("mod", int(ml.group(2)))
    terms, tops = _split_top(lhs, ["+", "-", "*"])
    if len(terms) == 2 and terms[0].endswith(".1") and terms[1].endswith(".2"):
        base = terms[0][:-2]
        if base and base == terms[1][:-2]:
            return ({"+": "sum2", "-": "diff2", "*": "prod2"}[tops[0]], None)
    return None


def features(statement_text: str, decl_prefix: str = "") -> Tuple[str, ...]:
    """Sorted subset of FEATURE_VOCAB present in the visible statement's
    signature. ``decl_prefix`` is accepted for callers that pass it; no feature
    depends on definitions preceding the theorem."""
    _, sig = _split_signature(statement_text)
    out = {f for f, rx in _FEATURE_RE.items() if rx.search(sig)}
    shape = quantity_shape(sig) if "has_iterate" in out else None
    if shape is not None:
        out.add(f"goal_{shape[0]}")
    return tuple(sorted(out))


def bucket_key(feats: Sequence[str], bucket_features: Sequence[str]) -> str:
    """'b:' + ''.join('1' if f in feats else '0' for f in bucket_features)."""
    fs = set(feats)
    return "b:" + "".join("1" if f in fs else "0" for f in bucket_features)


def _iterate_parts(text: str) -> Optional[Tuple[str, str]]:
    """(f, x) around the first '^[': the step map and its starting argument.

    f must be a balanced parenthesised expression (outer parentheses stripped),
    as in every train and dev statement; a step map named by an identifier is
    not recognised."""
    k = text.find("^[")
    if k <= 0 or text[k - 1] != ")":
        return None
    depth = 0
    j = k - 1
    while j >= 0:
        if text[j] == ")":
            depth += 1
        elif text[j] == "(":
            depth -= 1
            if depth == 0:
                break
        j -= 1
    if j < 0:
        return None
    f = text[j + 1:k - 1].strip()
    close = text.find("]", k)
    if close < 0:
        return None
    rest = text[close + 1:]
    rest_s = rest.lstrip()
    if rest_s.startswith("("):
        depth = 0
        for j, ch in enumerate(rest_s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return f, rest_s[: j + 1]
        return None
    m = re.match(_IDENT, rest_s)
    if not m:
        return None
    return f, m.group(0)


def _binder_type(f: str) -> Optional[str]:
    """The binder type T of a step map written ``fun <v> : T => …``."""
    m = re.match(r"fun\s+" + _IDENT + r"\s*:\s*(.+?)\s*=>", f)
    return m.group(1).strip() if m else None


def _quantity_lambda(q: str, T: str, m: Optional[int]) -> str:
    if q == "mod":
        return f"fun y : {T} => y % {m}"
    if q == "prod2":
        return f"fun p : {T} => p.1 * p.2"
    if q == "sum2":
        return f"fun p : {T} => p.1 + p.2"
    return f"fun p : {T} => p.1 - p.2"


def visible_slots(view_text: str) -> Dict[str, Any]:
    """Every slot value the deterministic binder can read from a visible statement.

    The binder stands in for a frozen model's term proposals. Its branches are
    motivated by the train and dev statements only: step maps written as
    parenthesised lambdas, the conserved-quantity shapes in QUANTITY_TEMPLATES,
    and the unfolding step ``dsimp only``."""
    _decl, sig = _split_signature(view_text)
    norm_sig = normalize_statement(sig)
    out: Dict[str, Any] = {}
    m = _ZMOD_RE.search(norm_sig)
    if m:
        out["p"] = int(m.group(1))
        out["N"] = int(m.group(1))
    parts = _iterate_parts(norm_sig)
    shape = quantity_shape(sig)
    out["unfold"] = "dsimp only"
    if parts is not None:
        f, x = parts
        out["f"] = f
        out["x"] = x
        T = _binder_type(f)
        if T is not None:
            out["T"] = T
        if shape is not None:
            q, mod = shape
            out["q"] = q
            out["tac"] = "omega" if q == "mod" else "ring"
            if T is not None:
                out["Q"] = _quantity_lambda(q, T, mod)
    return out


def resolve_binding(action: ActionSpec, view: TaskView) -> Optional[Dict[str, Any]]:
    """Deterministic term proposal from the visible statement.

    Returns None when a slot cannot be resolved (the action is then excluded
    from the menu with reason 'unresolvable'). Never reads hidden material."""
    text = view.statement_text if isinstance(view, TaskView) else str(view)
    if not action.slots:
        return {}
    avail = visible_slots(text)
    # 'unfold' alone is not evidence of an invariant step: require the iterate shape.
    if "unfold" in action.slots and "q" not in avail:
        return None
    out: Dict[str, Any] = {}
    for s in action.slots:
        if s not in avail:
            return None
        out[s] = avail[s]
    return out


# ---------------------------------------------------------------- split checks
def check_split(tasks: Sequence[Task]) -> List[str]:
    """T07: problems if any variant_group, source_group or template_group of a
    train/dev task also occurs in heldout, or a train source/template occurs in
    dev; diag_same_source tasks must share variant_group with a train or dev
    task (the tuning side) and are exempt but flagged. Empty list = clean.

    These labels are assigned by the fixture author, so this check alone cannot
    see a held-out template that is a train template with changed constants,
    signs or operand order; ``contamination_report`` compares the statements
    and reference paths themselves. Flags (diag tasks, which are clean by
    design) are returned by ``split_flags``, not here."""
    problems: List[str] = []
    seen: Dict[str, int] = {}
    for t in tasks:
        seen[t.task_id] = seen.get(t.task_id, 0) + 1
    for tid, n in sorted(seen.items()):
        if n > 1:
            problems.append(f"duplicate task_id {tid}")
    by_split: Dict[str, List[Task]] = {}
    for t in tasks:
        by_split.setdefault(t.split, []).append(t)

    def groups(split_names: Sequence[str], field: str) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for sp in split_names:
            for t in by_split.get(sp, []):
                out.setdefault(getattr(t, field), []).append(t.task_id)
        return out

    for field in ("variant_group", "source_group", "template_group"):
        seen_groups = groups(("train", "dev"), field)
        for t in by_split.get("heldout", []):
            g = getattr(t, field)
            if g in seen_groups:
                problems.append(f"{field} {g} crosses train/dev and heldout: heldout "
                                f"{t.task_id} vs {','.join(sorted(seen_groups[g]))}")
    for field in ("source_group", "template_group", "variant_group"):
        train_groups = groups(("train",), field)
        for t in by_split.get("dev", []):
            g = getattr(t, field)
            if g in train_groups:
                problems.append(f"{field} {g} crosses train and dev: dev {t.task_id} vs "
                                f"{','.join(sorted(train_groups[g]))}")
    tuning_vgs = {t.variant_group for sp in TUNING_SPLITS for t in by_split.get(sp, [])}
    for t in by_split.get("diag_same_source", []):
        if t.same_source_of not in tuning_vgs:
            problems.append(f"diag task {t.task_id}: same_source_of {t.same_source_of} is not a "
                            f"train or dev variant group")
        if t.variant_group != t.same_source_of:
            problems.append(f"diag task {t.task_id}: variant_group {t.variant_group} differs from "
                            f"same_source_of {t.same_source_of}")
    return problems


def split_flags(tasks: Sequence[Task]) -> List[str]:
    """Non-problem flags: every diag_same_source task as 'diag_only:<task_id>'
    (same-source variants: reported in their own table, never part of the
    held-out tables or the primary contrast, never cross-family transfer)."""
    return [f"diag_only:{t.task_id}" for t in tasks if t.split == "diag_same_source"]


# ---------------------------------------------------------------- near neighbours
# A template with changed constants is a near neighbour, not a new family.
# structure_skeleton keeps only the shape of a statement: carrier types,
# numerals and the theorem's own variables (constants or a symbolic start
# point alike) are abstracted.
STRUCT_ATOM = "α"
STRUCT_CARRIER = "τ"
# Numeral placeholder inside _structure_text (a private-use character, so it
# cannot clash with statement text). Every structure key renders it as
# STRUCT_ATOM; only the expression normaliser tells numerals from variables.
_NUM_MARK = chr(0xE000)
# Carrier placeholder while _structure_text renames identifiers (a
# private-use character, so a variable named τ stays apart from a carrier);
# it is rendered as STRUCT_CARRIER at the end.
_CARRIER_MARK = chr(0xE001)
# Carrier types, each as a whole identifier token: ZMod n or Fin n (n a numeral
# or an identifier), ℕ, ℤ, ℚ, ℝ or ℂ.
_CARRIER_RE = re.compile(_NOT_AFTER_ID + "(?:(?:ZMod|Fin)\\s+(?:[0-9]+|" + _IDENT + ")|[ℕℤℚℝℂ])"
                         + _NOT_BEFORE_ID)
_PROP_MARK_RE = re.compile("[=≠<>≤≥∣∈∉∧∨¬↔⊆∀∃]")
_DEF1_RE = re.compile(_NOT_AFTER_ID + r"def\s+(" + _IDENT + r")\s*\(\s*(" + _IDENT
                      + r")\s*:\s*([^()]*?)\s*\)\s*(?::[^=]*?)?:=\s*(.*?)\s*(?="
                      + _NOT_AFTER_ID + r"def\s|\Z)")
_ASCRIBED_RE = re.compile("\\((α|" + _NUM_MARK + ") : [" + _CARRIER_MARK + "×\\s()]+\\)")
_NEG_ATOM_RE = re.compile(r"(^|[\s(\[,])-α" + _NOT_BEFORE_ID)


def _bracket_end(text: str, i: int) -> Optional[int]:
    """Index of the bracket that closes the one at ``i`` (all kinds nest)."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] in "([{⦃⟨":
            depth += 1
        elif text[j] in ")]}⦄⟩":
            depth -= 1
            if depth == 0:
                return j
    return None


def _top_level_index(text: str, char: str, start: int = 0) -> Optional[int]:
    depth = 0
    for j in range(start, len(text)):
        ch = text[j]
        if ch in "([{⦃⟨":
            depth += 1
        elif ch in ")]}⦄⟩":
            depth -= 1
        elif ch == char and depth == 0:
            return j
    return None


# Opening brackets of binder groups: explicit, instance-implicit, implicit and
# strict-implicit.
_BINDER_OPENERS = "([{⦃"
_IDENT_RE = re.compile(_IDENT)


def _split_group(content: str) -> Tuple[str, str]:
    """(names, type) of the content of a bracketed binder group: the text
    before its first top-level ':' and the text after it. Without a ':' there
    are no names and the whole content is the type (an anonymous instance
    binder such as ``[Fact (Nat.Prime 7)]``)."""
    colon = _top_level_index(content, ":")
    if colon is None:
        return "", content.strip()
    return content[:colon].strip(), content[colon + 1:].strip()


def _binders_and_conclusion(sig: str) -> Tuple[List[Tuple[str, str, str]], str]:
    """Leading binder groups of a normalised signature, each as (opening
    bracket, names, type), and the conclusion after the first top-level ':'."""
    groups: List[Tuple[str, str, str]] = []
    i = 0
    while i < len(sig):
        ch = sig[i]
        if ch == " ":
            i += 1
        elif ch in _BINDER_OPENERS:
            j = _bracket_end(sig, i)
            if j is None:
                break
            groups.append((ch,) + _split_group(sig[i + 1:j]))
            i = j + 1
        elif ch == ":" and not sig.startswith(":=", i):
            return groups, sig[i + 1:].strip()
        else:
            break
    return [], sig


def _forall_head(concl: str) -> Optional[Tuple[List[Tuple[str, str, str]], str]]:
    """The binder groups of a leading ``∀ … ,`` of a normalised conclusion and
    the text after its comma, or None when the conclusion does not start with
    such a head.

    The head follows Lean's ∀ syntax: one or more binders, each a name or a
    bracketed group ``(x : T)``, ``{x : T}``, ``⦃x : T⦄``, ``[inst : C]`` or
    ``[C]`` (several names may share a group), in any mix; then an optional
    ``: T`` that gives the type of the plain names; then ``,``. Each group is
    (opening bracket, names, type); the plain names form one group with the
    opening bracket '' at the place of the first of them. A head with any
    other binder syntax (a binder predicate such as ``∀ ε > 0,``, for
    example) gives None, and the ∀ stays in the conclusion."""
    if not concl.startswith("∀"):
        return None
    groups: List[Tuple[str, str, str]] = []
    plain: List[str] = []
    plain_at: Optional[int] = None
    typ = ""
    i, n = 1, len(concl)
    while True:
        while i < n and concl[i] == " ":
            i += 1
        if i >= n:
            return None
        ch = concl[i]
        if ch == ",":
            end = i
            break
        if ch == ":" and not concl.startswith(":=", i):
            if not plain:
                return None                  # a type for no plain name
            end = _top_level_index(concl, ",", i + 1)
            if end is None:
                return None
            typ = concl[i + 1:end].strip()
            break
        if ch in _BINDER_OPENERS:
            j = _bracket_end(concl, i)
            if j is None:
                return None
            groups.append((ch,) + _split_group(concl[i + 1:j]))
            i = j + 1
            continue
        m = _IDENT_RE.match(concl, i)
        if m is None:
            return None
        if plain_at is None:
            plain_at = len(groups)
        plain.append(m.group(0))
        i = m.end()
    if plain_at is not None:
        groups.insert(plain_at, ("", " ".join(plain), typ))
    if not groups:
        return None
    return groups, concl[end + 1:].strip()


def _strip_foralls(concl: str) -> Tuple[List[Tuple[str, str, str]], str]:
    """The binder groups of the leading ∀ heads of a conclusion (see
    ``_forall_head``), in order, and what follows the last of them."""
    out: List[Tuple[str, str, str]] = []
    while True:
        head = _forall_head(concl)
        if head is None:
            return out, concl
        groups, concl = head
        out.extend(groups)


def _inline_defs(sig: str, decls: str) -> str:
    """Replace each one-parameter ``def`` of the declaration prefix by its body
    written as a lambda, so a step map behind a name is compared by its body."""
    for k, m in enumerate(_DEF1_RE.finditer(decls)):
        name, param, ptype, body = m.groups()
        fresh = f"_d{k}"
        body = re.sub(_NOT_AFTER_ID + re.escape(param) + _NOT_BEFORE_ID, fresh, body)
        lam = f"(fun {fresh} : {ptype} => {body})"
        sig = re.sub(_NOT_AFTER_ID + re.escape(name) + _NOT_BEFORE_ID, lambda _m: lam, sig)
    return sig


def _is_data_binder(names: str, typ: str) -> bool:
    """A binder group of data (its names become atoms), not a hypothesis: its
    names are identifiers, its type has no proposition mark, and not every
    name is a hypothesis name (h followed by identifier characters)."""
    parts = names.split()
    if not parts or not all(_IDENT_RE.fullmatch(p) for p in parts) \
            or _PROP_MARK_RE.search(typ):
        return False
    return not all(re.fullmatch("h[" + _ID_REST + "]*", p) for p in parts)


def _binder_parts(opener: str, names: str, typ: str) -> Tuple[List[str], Optional[str]]:
    """(variables, premise) of one binder group (opening bracket, names, type).
    An instance-implicit group, ``[C]`` or ``[inst : C]``, binds no variable
    and adds no premise: a type-class assumption such as
    ``[Fact (Nat.Prime 7)]`` is context, not shape. Names without a type, plain
    (``∀ x y,``) or bracketed (``∀ (x),``), bind variables. Any other group
    binds its names when it is data (``_is_data_binder``); otherwise it is a
    hypothesis, and its type is a premise."""
    if opener == "[":
        return [], None
    if opener == "" and not typ:
        return names.split(), None
    if not names and typ.split() and all(_IDENT_RE.fullmatch(p) for p in typ.split()):
        return typ.split(), None             # an untyped bracketed group such as (x y)
    if _is_data_binder(names, typ):
        return names.split(), None
    return [], typ


def _structure_text(statement_text: str, decl_prefix: str) -> str:
    """structure_skeleton with numerals kept apart from variables: every
    numeral is _NUM_MARK, every variable of the theorem STRUCT_ATOM."""
    sig = _inline_defs(normalize_statement(statement_text), normalize_statement(decl_prefix))
    groups, concl = _binders_and_conclusion(sig)
    foralls, concl = _strip_foralls(concl)
    atoms = set()
    premises: List[str] = []
    for opener, names, typ in groups + foralls:
        bound, premise = _binder_parts(opener, names, typ)
        atoms.update(bound)
        if premise is not None:
            premises.append(premise)
    body = _CARRIER_RE.sub(_CARRIER_MARK, " → ".join(premises + [concl]))
    inner = set()
    for pat in _BINDER_PATTERNS:
        for m in pat.finditer(body):
            inner.update(n for n in re.findall(_IDENT, m.group(1)) if n not in _KEYWORDS)
    renamed: Dict[str, str] = {}

    def sub(m: "re.Match[str]") -> str:
        name = m.group(1)
        if not name:
            return _NUM_MARK
        if name in atoms:
            return STRUCT_ATOM
        if name in inner:
            return renamed.setdefault(name, f"b{len(renamed)}")
        return name

    return _ASCRIBED_RE.sub(lambda m: m.group(1),
                            _TOKEN_RE.sub(sub, body)).replace(_CARRIER_MARK, STRUCT_CARRIER)


def structure_skeleton(statement_text: str, decl_prefix: str = "", *,
                       signed_constants: bool = False) -> str:
    """Statement shape used by the near-neighbour checks.

    From the normalised signature: one-parameter defs of ``decl_prefix`` are
    inlined as lambdas; data binders and the binders of leading ∀ heads are
    dropped and their variables become the atom 'α', as does every numeral
    (a symbolic start point and a constant one have the same shape). A ∀
    head may use plain names (``∀ x y : T,``), bracketed groups
    (``∀ (x : T) {y : U},``) or both, so ``∀ (x : T), P``, ``∀ x : T, P``
    and ``(x : T) : P`` have one shape. Hypothesis binders become premises
    ``P →``; instance-implicit binders (``[C]`` or ``[inst : C]``) bind no
    variable and are dropped; carrier types (ℕ, ℤ, ℚ, ℝ, ℂ, ``ZMod n``,
    ``Fin n``) become 'τ'; type ascriptions on atoms are dropped; inner
    binders (fun, ∀, ∃) are renamed b0, b1, … by first occurrence. Names
    follow Lean 4's identifier rules (``_IDENT``), so ``x₁``, ``ε`` or
    ``a'`` is one variable.

    Unary minus is kept (``-1`` is not a numeral token). With
    ``signed_constants`` a unary minus on an atom is dropped as well
    (contamination check ``sign_only_near_neighbors``)."""
    out = _structure_text(statement_text, decl_prefix).replace(_NUM_MARK, STRUCT_ATOM)
    if signed_constants:
        out = _NEG_ATOM_RE.sub(lambda m: m.group(1) + STRUCT_ATOM, out)
    return out


# ---------------------------------------------------------------- expression normaliser
# normalized_structure_skeleton parses a structure key with the Lean
# precedences of the operators that occur in fixture statements and rewrites
# it bottom-up:
#   - a numeral loses its sign: a unary minus on a numeral is dropped, and a
#     numeral that is a whole operand of binary + or - counts as added
#     (x - 2 and x + 2 get one key; x - y and x + y keep two keys);
#   - every chain of + and - becomes one signed sum (a - (b + c) is
#     a - b - c, a + -b is a - b) whose terms are sorted, so the operands of
#     + commute in general, numerals and variables alike;
#   - every chain of * becomes one product whose factors are sorted;
#   - a negated equation ¬ (a = b), also written ¬ a = b, becomes a ≠ b;
#   - the two operands of the symmetric relations =, ≠ and ↔ are sorted
#     (a = b and b = a get one key);
#   - every chain of ∧, and every chain of ∨, becomes one conjunction or
#     disjunction whose operands are sorted (grouping and order are dropped);
#   - a > b is written b < a, and a ≥ b is written b ≤ a;
#   - numeral folding (the default; fold_numerals=False leaves it out): every
#     subexpression built only from numerals, the arithmetic operators
#     +, -, *, /, %, ^ and unary minus becomes one numeral, and the numeral
#     terms of a sum, and the numeral factors of a product, merge into one
#     numeral that counts as added (x ^ (11 - 1) and x ^ 10 get one key, and
#     so do x + 2 + 3 and x + 5).
# Operands are sorted by their rendered keys. Nothing else is rewritten: ^,
# /, %, <, ≤, ∣, ∈, ∉, ⊆, →, ×, application and ¬ (except over =) keep their
# operand order. After the sign rule numerals render as STRUCT_ATOM, as in
# structure_skeleton.
#
# Numeral folding departs from the rule that a numeral and a variable have
# one shape: 7 - 1 folds and p - 1 does not, and the sum (5 : ℤ) + 7 of a
# constant start point folds while x + y does not. The comparisons built on
# this key (normalized_near_neighbors and same_source_near_neighbors)
# therefore compare the keys with and without folding (and the third key
# below), and two statements match when any key of the same kind is equal.
#
# The sign rule departs from that rule too: a - 3 counts as a + 3, while
# a - b keeps its sign, so a numeral that stands for a variable no longer
# matches once operands are reordered (b := 3 in (a - b) * (a + b) =
# a ^ 2 - b ^ 2, with the factors swapped; the plain key keeps the operand
# order). The third normalised key, numerals_as_atoms, renders every numeral
# as the variable atom before parsing, as the plain key does, and leaves
# folding out: numerals then follow the variables' rules (no sign rule, no
# folding), and sums, products and the sides of =, ≠ and ↔ are still sorted.
# Two statements whose plain keys are equal have equal numerals_as_atoms
# keys.


class _ExprParseError(ValueError):
    """A structure key the normaliser cannot parse."""


# A name of a structure key: a word character or a Lean letter-like character
# first, then word characters, Lean letter-like characters and subscripts,
# ', ! and ? (STRUCT_ATOM, STRUCT_CARRIER and λ are names).
_EXPR_NAME = ("(?:[^\\W\\d]|[" + _LETTER_LIKE + "])(?:[\\w'!?]|[" + _LETTER_LIKE + _SUBSCRIPT
              + "])*")
_EXPR_TOKEN_RE = re.compile(
    r"(?P<ws>\s+)"
    r"|(?P<proj>\.\d+)"
    r"|(?P<iter>\^\[)"
    r"|(?P<arrow>=>)"
    r"|(?P<name>" + _EXPR_NAME + r"(?:\." + _EXPR_NAME + r")*)"
    r"|(?P<num>\d+|" + _NUM_MARK + r")"
    r"|(?P<op>[-+*/%^=≠<>≤≥∣∈∉⊆∧∨¬→↔×:,()\[\]{}⟨⟩∀∃])")
# infix operator -> (left binding power, binding power of its right operand)
_EXPR_INFIX: Dict[str, Tuple[int, int]] = {
    "↔": (20, 20), "→": (25, 24), "∨": (30, 29), "∧": (35, 34), "×": (35, 34),
    "=": (50, 50), "≠": (50, 50), "<": (50, 50), ">": (50, 50), "≤": (50, 50),
    "≥": (50, 50), "∣": (50, 50), "∈": (50, 50), "∉": (50, 50), "⊆": (50, 50),
    "+": (65, 65), "-": (65, 65), "*": (70, 70), "/": (70, 70), "%": (70, 70),
    "^": (75, 74),
}
_EXPR_APP_BP = 1024
_EXPR_BRACKETS = {"(": ")", "[": "]", "{": "}", "⟨": "⟩"}
_EXPR_LAMBDA = ("fun", "λ")
# Rewrites of relations and connectives (see the comment above).
_EXPR_SYMMETRIC = ("=", "≠", "↔")
_EXPR_CHAINS = ("∧", "∨")
_EXPR_FLIPPED = {">": "<", "≥": "≤"}
# Binary arithmetic operators that numeral folding evaluates as a node of
# their own (+ and - form sums, * forms products).
_EXPR_FOLDED_BIN = ("/", "%", "^")


class _ExprParser:
    """Pratt parser over the tokens of one structure key (nodes are tuples)."""

    def __init__(self, text: str) -> None:
        self.toks: List[Tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            m = _EXPR_TOKEN_RE.match(text, pos)
            if m is None:
                raise _ExprParseError(f"unexpected character {text[pos]!r}")
            pos = m.end()
            if m.lastgroup != "ws":
                self.toks.append((str(m.lastgroup), m.group(0)))
        self.i = 0

    def peek(self) -> Tuple[str, str]:
        return self.toks[self.i] if self.i < len(self.toks) else ("end", "")

    def take(self) -> Tuple[str, str]:
        tok = self.peek()
        if tok[0] == "end":
            raise _ExprParseError("unexpected end of the key")
        self.i += 1
        return tok

    def expect(self, value: str) -> None:
        tok = self.take()
        if tok[1] != value:
            raise _ExprParseError(f"expected {value!r}, found {tok[1]!r}")

    def starts_term(self, tok: Tuple[str, str]) -> bool:
        kind, value = tok
        if kind == "name":
            return value not in _EXPR_LAMBDA
        return kind == "num" or (kind == "op" and value in _EXPR_BRACKETS)

    def parse_all(self) -> Any:
        node = self.expr(0)
        if self.peek()[0] != "end":
            raise _ExprParseError(f"unexpected {self.peek()[1]!r}")
        return node

    def expr(self, rbp: int) -> Any:
        left = self.nud(self.take())
        while True:
            kind, value = self.peek()
            if kind == "proj":
                self.take()
                left = ("proj", left, value)
            elif kind == "iter":
                self.take()
                count = self.expr(0)
                self.expect("]")
                left = ("iter", left, count)
            elif kind == "op" and value in _EXPR_INFIX:
                lbp, right_bp = _EXPR_INFIX[value]
                if lbp <= rbp:
                    break
                self.take()
                left = ("bin", value, left, self.expr(right_bp))
            elif self.starts_term((kind, value)):
                if _EXPR_APP_BP <= rbp:
                    break
                left = ("app", left, self.expr(_EXPR_APP_BP))
            else:
                break
        return left

    def binders(self, stop: str) -> Tuple[Any, ...]:
        """Binder groups up to the token ``stop``: (names, type or None)."""
        out: List[Any] = []
        while self.peek()[1] != stop:
            kind, value = self.take()
            if kind == "name":
                names = [value]
                while self.peek()[0] == "name":
                    names.append(self.take()[1])
                typ = None
                if self.peek()[1] == ":":
                    self.take()
                    typ = self.expr(0)
                out.append((tuple(names), typ))
            elif value in ("(", "{", "["):
                names = []
                while self.peek()[0] == "name":
                    names.append(self.take()[1])
                self.expect(":")
                typ = self.expr(0)
                self.expect(_EXPR_BRACKETS[value])
                out.append((tuple(names), typ))
            else:
                raise _ExprParseError(f"unexpected {value!r} in a binder")
        self.take()
        return tuple(out)

    def nud(self, tok: Tuple[str, str]) -> Any:
        kind, value = tok
        if kind == "num":
            return ("num",)
        if kind == "name" and value in _EXPR_LAMBDA:
            groups = self.binders("=>")
            return ("lam", groups, self.expr(0))
        if kind == "name":
            return ("atom", value)
        if value in ("∀", "∃"):
            groups = self.binders(",")
            return ("bind", value, groups, self.expr(0))
        if value == "-":
            return ("neg", self.expr(74))
        if value == "¬":
            return ("not", self.expr(40))
        if value in _EXPR_BRACKETS:
            close = _EXPR_BRACKETS[value]
            if self.peek()[1] == close:
                self.take()
                return ("atom", value + close)
            first = self.expr(0)
            if value == "(" and self.peek()[1] == ":":
                self.take()
                typ = self.expr(0)
                self.expect(")")
                return ("ascr", first, typ)
            items = [first]
            while self.peek()[1] == ",":
                self.take()
                items.append(self.expr(0))
            self.expect(close)
            if value == "(" and len(items) == 1:
                return first
            return ("seq", value, tuple(items))
        raise _ExprParseError(f"unexpected {value!r}")


def _render_binders(groups: Tuple[Any, ...]) -> str:
    return " ".join("(" + " ".join(names) + (" : " + _render_expr(t) if t is not None else "")
                    + ")" for names, t in groups)


def _render_expr(node: Any) -> str:
    kind = node[0]
    if kind == "num":
        return STRUCT_ATOM
    if kind == "atom":
        return node[1]
    if kind == "sum":
        return "(Σ " + " ".join(("+" if s > 0 else "-") + _render_expr(t)
                                for s, t in node[1]) + ")"
    if kind == "prod":
        return "(Π " + " ".join(_render_expr(f) for f in node[1]) + ")"
    if kind == "chain":
        return "(" + node[1] + " " + " ".join(_render_expr(x) for x in node[2]) + ")"
    if kind == "bin":
        return "(" + _render_expr(node[2]) + " " + node[1] + " " + _render_expr(node[3]) + ")"
    if kind == "neg":
        return "(-" + _render_expr(node[1]) + ")"
    if kind == "not":
        return "(¬" + _render_expr(node[1]) + ")"
    if kind == "app":
        return "(" + _render_expr(node[1]) + " " + _render_expr(node[2]) + ")"
    if kind == "proj":
        return _render_expr(node[1]) + node[2]
    if kind == "iter":
        return _render_expr(node[1]) + "^[" + _render_expr(node[2]) + "]"
    if kind == "ascr":
        return "(" + _render_expr(node[1]) + " : " + _render_expr(node[2]) + ")"
    if kind == "lam":
        return "(fun " + _render_binders(node[1]) + " => " + _render_expr(node[2]) + ")"
    if kind == "bind":
        return "(" + node[1] + " " + _render_binders(node[2]) + ", " + _render_expr(node[3]) + ")"
    if kind == "seq":
        return node[1] + ", ".join(_render_expr(x) for x in node[2]) + _EXPR_BRACKETS[node[1]]
    raise _ExprParseError(f"unknown node {kind!r}")


def _is_sum_node(node: Any) -> bool:
    return node[0] == "bin" and node[1] in ("+", "-")


def _sum_terms(node: Any, sign: int, out: List[Tuple[int, Any]], fold: bool) -> None:
    """Signed terms of a chain of +, - and unary minus; a numeral term is added."""
    if _is_sum_node(node):
        _sum_terms(node[2], sign, out, fold)
        _sum_terms(node[3], sign if node[1] == "+" else -sign, out, fold)
    elif node[0] == "neg":
        _sum_terms(node[1], -sign, out, fold)
    else:
        term = _norm_expr(node, fold)
        out.append((1 if term[0] == "num" else sign, term))


def _prod_factors(node: Any, out: List[Any], fold: bool) -> None:
    if node[0] == "bin" and node[1] == "*":
        _prod_factors(node[2], out, fold)
        _prod_factors(node[3], out, fold)
    else:
        out.append(_norm_expr(node, fold))


def _chain_operands(node: Any, op: str, out: List[Any], fold: bool) -> None:
    """Normalised operands of a chain of the connective ``op`` (any grouping)."""
    if node[0] == "bin" and node[1] == op:
        _chain_operands(node[2], op, out, fold)
        _chain_operands(node[3], op, out, fold)
    else:
        out.append(_norm_expr(node, fold))


def _merge_numerals(items: List[Any], is_numeral: Callable[[Any], bool],
                    numeral: Any) -> Optional[List[Any]]:
    """Numeral folding inside a sum or product: None when every item is a
    numeral (the node folds into one numeral), else the other items plus one
    ``numeral`` when there was any."""
    rest = [x for x in items if not is_numeral(x)]
    if not rest:
        return None
    return rest + [numeral] if len(rest) < len(items) else rest


def _norm_binders(groups: Tuple[Any, ...], fold: bool) -> Tuple[Any, ...]:
    return tuple((names, _norm_expr(t, fold) if t is not None else None) for names, t in groups)


def _norm_expr(node: Any, fold: bool = True) -> Any:
    """Normalised node (see the expression normaliser above); ``fold`` turns
    numeral folding on."""
    kind = node[0]
    if kind in ("num", "atom"):
        return node
    if _is_sum_node(node) or (kind == "neg" and _is_sum_node(node[1])):
        terms: List[Tuple[int, Any]] = []
        _sum_terms(node, 1, terms, fold)
        if fold:
            merged = _merge_numerals(terms, lambda st: st[1][0] == "num", (1, ("num",)))
            if merged is None:
                return ("num",)
            terms = merged
        return ("sum", tuple(sorted(terms, key=lambda st: (_render_expr(st[1]), st[0]))))
    if kind == "bin" and node[1] == "*":
        factors: List[Any] = []
        _prod_factors(node, factors, fold)
        if fold:
            merged = _merge_numerals(factors, lambda f: f[0] == "num", ("num",))
            if merged is None:
                return ("num",)
            factors = merged
        return ("prod", tuple(sorted(factors, key=_render_expr)))
    if kind == "neg":
        inner = _norm_expr(node[1], fold)
        return inner if inner[0] == "num" else ("neg", inner)
    if kind == "not" and node[1][0] == "bin" and node[1][1] == "=":
        return _norm_expr(("bin", "≠", node[1][2], node[1][3]), fold)
    if kind == "bin" and node[1] in _EXPR_FLIPPED:
        return ("bin", _EXPR_FLIPPED[node[1]], _norm_expr(node[3], fold),
                _norm_expr(node[2], fold))
    if kind == "bin" and node[1] in _EXPR_SYMMETRIC:
        left, right = sorted((_norm_expr(node[2], fold), _norm_expr(node[3], fold)),
                             key=_render_expr)
        return ("bin", node[1], left, right)
    if kind == "bin" and node[1] in _EXPR_CHAINS:
        operands: List[Any] = []
        _chain_operands(node, node[1], operands, fold)
        return ("chain", node[1], tuple(sorted(operands, key=_render_expr)))
    if kind == "bin":
        left, right = _norm_expr(node[2], fold), _norm_expr(node[3], fold)
        if fold and node[1] in _EXPR_FOLDED_BIN and left[0] == "num" and right[0] == "num":
            return ("num",)
        return ("bin", node[1], left, right)
    if kind == "not":
        return ("not", _norm_expr(node[1], fold))
    if kind in ("app", "iter", "ascr"):
        return (kind, _norm_expr(node[1], fold), _norm_expr(node[2], fold))
    if kind == "proj":
        return ("proj", _norm_expr(node[1], fold), node[2])
    if kind == "lam":
        return ("lam", _norm_binders(node[1], fold), _norm_expr(node[2], fold))
    if kind == "bind":
        return ("bind", node[1], _norm_binders(node[2], fold), _norm_expr(node[3], fold))
    if kind == "seq":
        return ("seq", node[1], tuple(_norm_expr(x, fold) for x in node[2]))
    raise _ExprParseError(f"unknown node {kind!r}")


def normalized_structure_skeleton(statement_text: str, decl_prefix: str = "", *,
                                  fold_numerals: bool = True,
                                  numerals_as_atoms: bool = False) -> str:
    """Statement shape for the contamination checks ``normalized_near_neighbors``
    and ``same_source_near_neighbors``: the structure key of
    ``structure_skeleton``, parsed and normalised (signs of numeral operands
    dropped; operands of + and * sorted; ¬ (a = b) written a ≠ b; operands of
    =, ≠ and ↔ sorted; chains of ∧ and of ∨ flattened and sorted; > and ≥
    written as < and ≤; with ``fold_numerals``, every subexpression built
    only from numerals and arithmetic operators folded into one numeral; see
    the expression normaliser above).

    With ``numerals_as_atoms`` every numeral is rendered as the variable atom
    before parsing, as in the plain key of ``structure_skeleton``, and
    ``fold_numerals`` is ignored: the normaliser then treats numerals as
    variables (no sign rule, no folding), so a numeral that stands for a
    variable still matches after operands are sorted and sides swapped.

    A key the normaliser cannot parse is returned as 'unparsed: ' +
    structure_skeleton, so it still matches exactly the statements whose plain
    structure keys equal it."""
    text = _structure_text(statement_text, decl_prefix)
    if numerals_as_atoms:
        text = text.replace(_NUM_MARK, STRUCT_ATOM)
        fold_numerals = False
    try:
        return _render_expr(_norm_expr(_ExprParser(text).parse_all(), fold_numerals))
    except _ExprParseError:
        return "unparsed: " + text.replace(_NUM_MARK, STRUCT_ATOM)


def near_neighbor_pairs(heldout: Mapping[str, Tuple[str, str]],
                        reference: Mapping[str, Tuple[str, str]], *,
                        signed_constants: bool = False,
                        normalized: bool = False,
                        numerals_as_atoms: bool = False) -> List[Dict[str, Any]]:
    """[{"heldout": id, "with": [ids]}] for every held-out statement whose
    structure key equals that of a reference statement. The key is
    ``structure_skeleton`` (with ``signed_constants`` if asked). With
    ``normalized`` a statement has two keys, ``normalized_structure_skeleton``
    with and without numeral folding; with ``numerals_as_atoms`` it has the
    key ``normalized_structure_skeleton(numerals_as_atoms=True)``; with both
    it has all three. A held-out statement matches a reference statement
    when any of its keys equals the reference's key of the same kind. Both
    mappings are task_id -> (statement_text, decl_prefix)."""
    if signed_constants and (normalized or numerals_as_atoms):
        raise ValueError("signed_constants and the normalised keys are separate comparisons")

    def keys(text: str, decl: str) -> Tuple[Tuple[str, str], ...]:
        out: List[Tuple[str, str]] = []
        if normalized:
            out += [("folded", normalized_structure_skeleton(text, decl)),
                    ("unfolded", normalized_structure_skeleton(text, decl, fold_numerals=False))]
        if numerals_as_atoms:
            out.append(("atoms", normalized_structure_skeleton(text, decl,
                                                               numerals_as_atoms=True)))
        if not out:
            out.append(("plain", structure_skeleton(text, decl,
                                                    signed_constants=signed_constants)))
        return tuple(out)

    seen: Dict[Tuple[str, str], List[str]] = {}
    for tid, (text, decl) in reference.items():
        for k in keys(text, decl):
            seen.setdefault(k, []).append(tid)
    out = []
    for tid in sorted(heldout):
        hit = {ref for k in keys(*heldout[tid]) for ref in seen.get(k, [])}
        if hit:
            out.append({"heldout": tid, "with": sorted(hit)})
    return out


def load_same_source_registry(fixtures_root: Path) -> Dict[str, Dict[str, str]]:
    """task_id -> {"variant_group", "statement_text", "decl_prefix"} read from
    the hand-maintained registry SAME_SOURCE_REGISTRY_PATH under the fixtures
    root (fixtures/_gen/generate.py never writes it). It stores statements, not
    keys, so every key is re-derived by the current normaliser. A missing or
    malformed registry is a FixtureError: ``contamination_report`` does not
    run without it."""
    rel = SAME_SOURCE_REGISTRY_PATH
    try:
        data = json.loads((Path(fixtures_root) / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FixtureError(f"same-source registry {rel} is unreadable "
                           f"({type(exc).__name__})") from exc
    entries = data.get("statements") if isinstance(data, Mapping) else None
    if not isinstance(entries, Mapping):
        raise FixtureError(f"same-source registry {rel} needs a 'statements' object")
    out: Dict[str, Dict[str, str]] = {}
    for tid, entry in entries.items():
        if not isinstance(entry, Mapping) or not isinstance(entry.get("variant_group"), str) \
                or not isinstance(entry.get("statement_text"), str) \
                or not entry["statement_text"].strip() \
                or not isinstance(entry.get("decl_prefix", ""), str):
            raise FixtureError(f"same-source registry entry {tid!r} needs the strings "
                               f"variant_group and statement_text (decl_prefix optional)")
        out[str(tid)] = {"variant_group": entry["variant_group"],
                         "statement_text": entry["statement_text"],
                         "decl_prefix": entry.get("decl_prefix", "")}
    return out


# The comparisons of same_source_pairs, by name, with the near_neighbor_pairs
# arguments that select them: the key of near_neighbors ('plain'), that of
# sign_only_near_neighbors ('signed_constants'), and the keys of
# normalized_near_neighbors, which compares a held-out statement with the
# train and dev statements under both 'normalized' (with and without numeral
# folding) and 'numerals_as_atoms'.
SAME_SOURCE_KEYS: Tuple[Tuple[str, Dict[str, bool]], ...] = (
    ("plain", {}), ("signed_constants", {"signed_constants": True}),
    ("normalized", {"normalized": True}), ("numerals_as_atoms", {"numerals_as_atoms": True}))


def same_source_pairs(heldout: Mapping[str, Tuple[str, str]],
                      diag: Mapping[str, Tuple[str, str]],
                      registry: Mapping[str, Tuple[str, str]]) -> List[Dict[str, Any]]:
    """[{"heldout": id, "diag": [ids], "registry": [ids], "keys": [names]}]
    for every held-out statement that matches a diag_same_source statement
    (``diag``) or a registry statement (``registry``) under any of the four
    comparisons of SAME_SOURCE_KEYS, made by ``near_neighbor_pairs`` exactly
    as for the train and dev lists: 'plain' (``structure_skeleton``),
    'signed_constants' (``structure_skeleton`` with a unary minus on an atom
    ignored), 'normalized' (``normalized_structure_skeleton`` with or without
    numeral folding) and 'numerals_as_atoms' (``normalized_structure_skeleton``
    with every numeral rendered as the variable atom and no folding; it
    matches whenever 'plain' does). ``diag`` and ``registry`` list the ids
    matched under any comparison; ``keys`` names the comparisons that
    matched, in the order of SAME_SOURCE_KEYS. All three mappings are
    task_id -> (statement_text, decl_prefix)."""
    found: Dict[str, Dict[str, set]] = {}
    for name, kwargs in SAME_SOURCE_KEYS:
        for side, reference in (("diag", diag), ("registry", registry)):
            for hit in near_neighbor_pairs(heldout, reference, **kwargs):
                entry = found.setdefault(hit["heldout"],
                                         {"diag": set(), "registry": set(), "keys": set()})
                entry[side].update(hit["with"])
                entry["keys"].add(name)
    return [{"heldout": tid, "diag": sorted(e["diag"]), "registry": sorted(e["registry"]),
             "keys": [name for name, _ in SAME_SOURCE_KEYS if name in e["keys"]]}
            for tid, e in sorted(found.items())]


def proof_structure(steps: Sequence[Step]) -> Tuple[Tuple[Any, ...], ...]:
    """Action ids plus the slot values q, unfold and tac of a reference path."""
    return tuple((s.action_id, s.binding.get("q"), s.binding.get("unfold"), s.binding.get("tac"))
                 for s in steps)


# ---------------------------------------------------------------- contamination
def solution_body(solution_text: str) -> str:
    """The proof block of a Solution.lean, tag lines and comments dropped, normalised."""
    parsed = parse_challenge(solution_text, hole=False)
    return normalize_statement(parsed["body"])


def reference_menu(menu: ActionMenu, graph: GoalGraph) -> ActionMenu:
    """The base menu plus the specs of the graph's hidden reference steps that
    are not base actions (renders Solution.lean; never offered to an arm). If
    the base menu itself holds such an id, the base action is used: that clash
    is a leak that contamination_report and check_lean_consistency report."""
    extra = [s for s in graph.outside_menu_specs() if s.action_id not in menu]
    if not extra:
        return menu
    return ActionMenu(list(menu.all()) + list(extra), menu.version + "+hidden-reference")


def _is_generic_path(menu: ActionMenu, steps: Sequence[Step]) -> bool:
    """True if the steps render text that depends on no binding (e.g. 'ring',
    'decide'). An empty path is not generic."""
    return bool(steps) and all(not menu.get(s.action_id).template_slots() for s in steps)


def _eval_bodies(store: FixtureStore, access: HiddenAccess
                 ) -> Tuple[Dict[str, str], List[str]]:
    """(task_id -> normalised hidden reference body, generic task ids) over
    the eval-phase tasks (held-out and diag_same_source)."""
    menu = store.actions()
    bodies: Dict[str, str] = {}
    generic: List[str] = []
    for t in store.tasks():
        if t.split not in EVAL_SPLITS:
            continue
        graph = store.goal_graph(t.task_id, access)
        if _is_generic_path(reference_menu(menu, graph), graph.hidden_reference_steps()):
            generic.append(t.task_id)
            continue
        body = solution_body(store.hidden_proof(t.task_id, access))
        if body:
            bodies[t.task_id] = body
    return bodies, sorted(generic)


def heldout_reference_bodies(store: FixtureStore, access: HiddenAccess) -> Dict[str, str]:
    """task_id -> normalised hidden reference body of every eval-phase task
    (held-out and diag_same_source: their reference proofs stay hidden alike)
    whose reference is not a bare generic tactic. A reference step outside the
    base menu counts as an answer, never as a generic tactic. Replay invariant
    I11 and ``contamination_report`` search these bodies."""
    store._check_access(access, ("consistency_check", "metrics_diagnostic"))
    return _eval_bodies(store, access)[0]


def _template_regex(template: str) -> "re.Pattern[str]":
    """Normalised template with each {slot} as a lazy wildcard; a repeated slot
    must repeat its value."""
    norm = normalize_statement(template)
    parts: List[str] = []
    seen = set()
    pos = 0
    for m in _SLOT_RE.finditer(norm):
        parts.append(re.escape(norm[pos:m.start()]))
        name = m.group(1)
        parts.append(f"(?P={name})" if name in seen else f"(?P<{name}>.+?)")
        seen.add(name)
        pos = m.end()
    parts.append(re.escape(norm[pos:]))
    return re.compile("".join(parts))


def menu_renderings_equal_to(menu: ActionMenu, view: TaskView, body: str) -> List[Tuple[str, str]]:
    """Base actions with template slots whose text can produce ``body`` (a
    normalised proof body): [(action_id, 'rendered' | 'template')]. 'rendered':
    the binder's binding on ``view`` renders exactly ``body``; 'template': the
    template matches ``body`` with its slots as wildcards (any binding)."""
    out: List[Tuple[str, str]] = []
    for a in menu.all():
        if not a.template_slots():
            continue
        b = resolve_binding(a, view)
        if b is not None and normalize_statement(
                menu.render(Step(action_id=a.action_id, binding=b))) == body:
            out.append((a.action_id, "rendered"))
        elif _template_regex(a.lean_template).fullmatch(body):
            out.append((a.action_id, "template"))
    return out


def _text_files(root: Path) -> List[Path]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in (".lean", ".json", ".md", ".py", ".txt") \
                and "__pycache__" not in p.parts:
            out.append(p)
    return out


def contamination_report(store: FixtureStore, access: HiddenAccess,
                         extra_texts: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Held-out isolation checks over the fixture tree.

    Failures (``clean`` is false if any list is non-empty):

    - ``skeleton_collisions``: a held-out skeleton hash equals a train/dev one,
      or a catalog skeleton hash is stale;
    - ``statement_collisions``: a statement hash occurs twice, or is stale;
    - ``near_neighbors``: a held-out statement whose ``structure_skeleton``
      (carriers, numerals and the theorem's own variables abstracted) equals
      that of a train or dev statement: a template with changed constants is a
      near neighbour, not a new family;
    - ``sign_only_near_neighbors``: held-out statements not in
      ``near_neighbors`` whose structure key equals a train or dev key once a
      unary minus on an atom is ignored as well;
    - ``normalized_near_neighbors``: a held-out statement with a
      ``normalized_structure_skeleton`` (structure key with the signs of
      numeral operands dropped; the operands of +, *, =, ≠ and ↔ sorted;
      ¬ (a = b) written a ≠ b; chains of ∧ and of ∨ flattened and sorted;
      > and ≥ written as < and ≤) equal to the key of the same kind of a
      train or dev statement, under any of three keys: with numeral folding,
      without it, and with every numeral rendered as the variable atom
      (``numerals_as_atoms``, no folding). A template with a constant's sign
      flipped, an addition commuted, the sides of an equation swapped, a
      disjunction reordered, a negated equation written with ≠, a numeral
      expression evaluated (x ^ (11 - 1) for x ^ 10), or a numeral standing
      for a variable with operands reordered ((a - 3) ^ 2 = a ^ 2 + 3 ^ 2 -
      2 * a * 3 against tr_ring_02) is a near neighbour too. Every match is
      listed, also one already in ``near_neighbors``: the numerals_as_atoms
      key matches whenever the plain key does;
    - ``same_source_near_neighbors``: a held-out statement that matches a
      diag_same_source statement (listed under ``diag``) or a statement in
      the hand-maintained registry fixtures/expected/same_source_registry.json
      (SAME_SOURCE_REGISTRY_PATH; listed under ``registry``) under any of the
      four comparisons of SAME_SOURCE_KEYS: the plain structure key of
      ``near_neighbors``, the signed-constants key of
      ``sign_only_near_neighbors``, the folded and unfolded normalised keys
      ('normalized') or the numerals_as_atoms key of
      ``normalized_near_neighbors`` (``keys`` names the comparisons that
      matched; see ``same_source_pairs``). A registry entry stays when its
      task leaves diag_same_source, so moving a same-source task into
      held-out fails until every registry entry of its shape is deleted;
    - ``proof_structure_overlap``: a held-out reference path of two or more
      steps whose action ids and slot values (q, unfold, tac) equal those of a
      train or dev reference path (single-step generic paths are not evidence
      of a shared template and are not compared);
    - ``proof_leaks``: the hidden reference body of an eval-phase task
      (held-out or diag_same_source) occurs (normalised, as a substring) in
      another text file of the fixture tree or in ``extra_texts`` (for example
      macro templates), or a base action can produce it on that task
      (``found_in: actions.json#<action>``, ``via`` 'rendered' with the
      binder's binding, or 'template' with any binding);
    - ``single_unused_base_action``: an eval-phase reference path that is one
      base action no train or dev reference path uses.

    Diagnostics (reported, never failures):

    - ``generic_bodies``: eval-phase references that are a bare generic tactic
      (``ring``, ``decide``): not answers, so not searched;
    - ``unreachable_reference``: eval-phase tasks whose hidden reference path
      no arm can reproduce (goal-graph mark), with the split and the reason."""
    store._check_access(access, ("consistency_check", "metrics_diagnostic"))
    menu = store.actions()
    tasks = store.tasks()
    registry = load_same_source_registry(store.root)
    skel_seen: Dict[str, List[str]] = {}
    stmt_seen: Dict[str, List[str]] = {}
    for t in tasks:
        stmt_seen.setdefault(t.statement_hash, []).append(t.task_id)
        if t.split in ("train", "dev"):
            skel_seen.setdefault(t.skeleton_hash, []).append(t.task_id)
    skeleton_collisions: List[Dict[str, Any]] = []
    for t in tasks:
        if t.split == "heldout" and t.skeleton_hash in skel_seen:
            skeleton_collisions.append({"heldout": t.task_id,
                                        "with": sorted(skel_seen[t.skeleton_hash])})
    statement_collisions: List[Dict[str, Any]] = [
        {"task_ids": sorted(ids)} for h, ids in sorted(stmt_seen.items()) if len(ids) > 1]
    # Re-derive hashes from the challenge files so a stale catalog cannot hide a collision.
    specs = {t.task_id: store.spec(t.task_id) for t in tasks}
    for t in tasks:
        spec = specs[t.task_id]
        if statement_hash(spec.statement_text) != t.statement_hash:
            statement_collisions.append({"task_ids": [t.task_id], "stale_statement_hash": True})
        if skeleton_hash(spec.statement_text) != t.skeleton_hash:
            skeleton_collisions.append({"heldout": t.task_id, "stale_skeleton_hash": True})
    heldout = [t for t in tasks if t.split == "heldout"]
    trdev = [t for t in tasks if t.split in ("train", "dev")]
    texts_ho = {t.task_id: (specs[t.task_id].statement_text, specs[t.task_id].decl_prefix)
                for t in heldout}
    texts_ref = {t.task_id: (specs[t.task_id].statement_text, specs[t.task_id].decl_prefix)
                 for t in trdev}
    near = near_neighbor_pairs(texts_ho, texts_ref)
    hard = {n["heldout"] for n in near}
    sign_only = [n for n in near_neighbor_pairs(texts_ho, texts_ref, signed_constants=True)
                 if n["heldout"] not in hard]
    normalized = near_neighbor_pairs(texts_ho, texts_ref, normalized=True, numerals_as_atoms=True)
    texts_diag = {t.task_id: (specs[t.task_id].statement_text, specs[t.task_id].decl_prefix)
                  for t in tasks if t.split == "diag_same_source"}
    texts_registry = {tid: (e["statement_text"], e["decl_prefix"]) for tid, e in registry.items()}
    same_source = same_source_pairs(texts_ho, texts_diag, texts_registry)
    graphs = {t.task_id: store.goal_graph(t.task_id, access) for t in tasks}
    trdev_structures: Dict[Tuple[Any, ...], List[str]] = {}
    used_by_trdev = set()
    for t in trdev:
        steps = graphs[t.task_id].hidden_reference_steps()
        used_by_trdev.update(s.action_id for s in steps)
        if len(steps) >= 2:
            trdev_structures.setdefault(proof_structure(steps), []).append(t.task_id)
    overlap: List[Dict[str, Any]] = []
    single_unused: List[Dict[str, Any]] = []
    unreachable: List[Dict[str, Any]] = []
    for t in heldout:
        steps = graphs[t.task_id].hidden_reference_steps()
        if len(steps) >= 2 and proof_structure(steps) in trdev_structures:
            overlap.append({"heldout": t.task_id,
                            "with": sorted(trdev_structures[proof_structure(steps)])})
    for t in tasks:
        if t.split not in EVAL_SPLITS:
            continue
        graph = graphs[t.task_id]
        steps = graph.hidden_reference_steps()
        if len(steps) == 1 and steps[0].action_id in menu \
                and steps[0].action_id not in used_by_trdev:
            single_unused.append({"task_id": t.task_id, "action_id": steps[0].action_id})
        if not graph.reference_reachable:
            unreachable.append({"task_id": t.task_id, "split": t.split,
                                "reason": graph.unreachable_reason})
    files = [(p, normalize_statement(p.read_text(encoding="utf-8"))) for p in _text_files(store.root)]
    extras = [(k, normalize_statement(v)) for k, v in sorted((extra_texts or {}).items())]
    bodies, generic = _eval_bodies(store, access)
    proof_leaks: List[Dict[str, Any]] = []
    for tid, body in sorted(bodies.items()):
        own = {(store.root / "hidden" / tid / "Solution.lean").resolve(),
               (store.root / "sim" / f"{tid}.json").resolve()}
        for p, text in files:
            if p.resolve() not in own and body in text:
                proof_leaks.append({"task_id": tid,
                                    "found_in": p.relative_to(store.root).as_posix()})
        for name, text in extras:
            if body in text:
                proof_leaks.append({"task_id": tid, "found_in": f"extra:{name}"})
        for action_id, via in menu_renderings_equal_to(menu, store.view_of(tid), body):
            proof_leaks.append({"task_id": tid, "found_in": f"actions.json#{action_id}",
                                "via": via})
    clean = not (skeleton_collisions or statement_collisions or near or sign_only or normalized
                 or same_source or overlap or proof_leaks or single_unused)
    return {"clean": clean, "skeleton_collisions": skeleton_collisions,
            "statement_collisions": statement_collisions, "near_neighbors": near,
            "sign_only_near_neighbors": sign_only, "normalized_near_neighbors": normalized,
            "same_source_near_neighbors": same_source,
            "proof_structure_overlap": overlap, "proof_leaks": proof_leaks,
            "single_unused_base_action": single_unused,
            "generic_bodies": generic, "unreachable_reference": unreachable,
            "n_tasks": len(tasks)}


def check_answer_reuse(artifact: Artifact, accepted: Mapping[str, Tuple[str, str]]) -> bool:
    """True if the artifact's tactic text hash equals an accepted certificate's
    artifact for a different theorem_fingerprint. ``accepted`` maps
    sha256(tactic_text) -> (theorem_fingerprint, certificate_id)."""
    hit = accepted.get(sha256_text(artifact.tactic_text))
    return hit is not None and hit[0] != artifact.theorem_fingerprint


def _reachability_problems(store: FixtureStore, task: Task, graph: GoalGraph,
                           hidden: Sequence[Step], body: str) -> List[str]:
    """The reachability mark must equal what the menu and the binder allow."""
    tid = task.task_id
    menu = store.actions()
    view = store.view_of(tid)
    outside = [s.action_id for s in hidden if s.action_id not in menu]
    underivable: List[str] = []
    inexact: List[str] = []
    for s in hidden:
        if s.action_id not in menu:
            continue
        derived = resolve_binding(menu.get(s.action_id), view)
        if derived is None or not _is_subset(s.binding, derived):
            underivable.append(s.action_id)
        elif derived != dict(s.binding):
            inexact.append(s.action_id)
    computed = bool(hidden) and not outside and not underivable
    problems: List[str] = []
    if graph.reference_reachable:
        if not hidden:
            return problems          # reported as 'goal graph has no reference path'
        if not computed:
            problems.append(f"{tid}: reference path marked reachable, but steps "
                            f"{outside + underivable} are outside the base menu or not derived "
                            f"by the binder")
        elif inexact:
            problems.append(f"{tid}: reference bindings of {inexact} differ from the binder's "
                            f"derivation")
        return problems
    if computed:
        problems.append(f"{tid}: marked unreachable, but the binder derives every reference step")
    if task.split not in EVAL_SPLITS:
        problems.append(f"{tid}: only held-out and diag_same_source tasks may have an unreachable "
                        f"reference path")
    want = "outside_base_menu" if outside else "binder_cannot_resolve"
    if graph.unreachable_reason != want:
        problems.append(f"{tid}: unreachable reason {graph.unreachable_reason} should be {want}")
    declared = {a.action_id for a in graph.outside_menu_specs()}
    if set(outside) != declared:
        problems.append(f"{tid}: steps outside the base menu {sorted(set(outside))} differ from "
                        f"the mark {sorted(declared)}")
    for action_id, via in menu_renderings_equal_to(menu, view, body):
        problems.append(f"{tid}: base action {action_id} reproduces the hidden reference body "
                        f"({via})")
    return problems


def check_lean_consistency(store: FixtureStore, access: HiddenAccess) -> List[str]:
    """Without Lean: Challenge.lean signature hash == catalog statement_hash;
    '-- @step:<action_id>' tags in Solution.lean equal the hidden reference
    steps in order; every binding value occurs in its step span; Solution.lean
    has no forbidden token.

    Also: theorem fingerprint, skeleton and context hashes recomputed; the
    Solution file equals the Challenge file with the hole replaced by the
    rendered hidden reference; a non-empty reference path closes its goal
    graph; every Lean file starts with the lean_check line.

    Reachability: a task's reference path is reachable when every step is a
    base action whose binding the binder derives (exactly) from the visible
    statement; otherwise the goal graph must carry the ``reference_reachable:
    false`` mark with the matching reason, the task must be held-out or
    diag_same_source (train and dev references are always reachable), and no
    base action may reproduce the hidden body. A ``@step`` tag may name a step
    outside the base menu only when that mark declares it."""
    from .verifier import lexical_trust_check  # local import: verifier imports this module

    store._check_access(access, ("consistency_check",))
    menu = store.actions()
    problems: List[str] = []
    for t in store.tasks():
        tid = t.task_id
        try:
            spec = store.spec(tid)
        except (FixtureError, OSError) as exc:
            problems.append(f"{tid}: challenge unreadable: {exc}")
            continue
        if statement_hash(spec.statement_text) != t.statement_hash:
            problems.append(f"{tid}: statement_hash differs from Challenge.lean")
        if skeleton_hash(spec.statement_text) != t.skeleton_hash:
            problems.append(f"{tid}: skeleton_hash differs from Challenge.lean")
        if theorem_fingerprint(spec.statement_text, spec.decl_prefix, spec.imports) \
                != t.theorem_fingerprint:
            problems.append(f"{tid}: theorem_fingerprint differs from Challenge.lean")
        if context_hash(spec.imports, spec.decl_prefix, FIXTURE_CONTEXT_ENV) != t.context_hash:
            problems.append(f"{tid}: context_hash differs from Challenge.lean")
        try:
            sol_text = store.hidden_proof(tid, access)
            sol = parse_challenge(sol_text, hole=False)
        except (FixtureError, OSError) as exc:
            problems.append(f"{tid}: solution unreadable: {exc}")
            continue
        for k in ("imports", "decl_prefix", "theorem_name", "statement_text"):
            if sol[k] != getattr(spec, k):
                problems.append(f"{tid}: Solution.lean {k} differs from Challenge.lean")
        try:
            graph = store.goal_graph(tid, access)
        except (FixtureError, OSError, ValueError) as exc:
            problems.append(f"{tid}: goal graph unreadable: {exc}")
            continue
        hidden = graph.hidden_reference_steps()
        rmenu = reference_menu(menu, graph)
        tags = [ln.strip()[len(STEP_TAG_PREFIX):] for ln in sol["body"].split("\n")
                if ln.strip().startswith(STEP_TAG_PREFIX)]
        if tags != [s.action_id for s in hidden]:
            problems.append(f"{tid}: @step tags {tags} differ from the reference path "
                            f"{[s.action_id for s in hidden]}")
        else:
            spans: List[List[str]] = []
            for ln in sol["body"].split("\n"):
                if ln.strip().startswith(STEP_TAG_PREFIX):
                    spans.append([])
                elif spans:
                    spans[-1].append(ln)
            for s, span in zip(hidden, spans):
                span_text = "\n".join(span)
                for key in rmenu.get(s.action_id).template_slots():
                    if str(s.binding.get(key)) not in span_text:
                        problems.append(f"{tid}: binding {key} of {s.action_id} not in its span")
        try:
            expected_body = rmenu.render_block(hidden, base_indent=2, tag_steps=True)
        except FixtureError as exc:
            problems.append(f"{tid}: reference path does not render: {exc}")
            expected_body = None
        if expected_body is not None and sol["body"] != expected_body:
            problems.append(f"{tid}: Solution.lean body differs from the rendered reference path")
        untagged = "\n".join(ln for ln in sol["body"].split("\n")
                             if not ln.strip().startswith("--"))
        verdict = lexical_trust_check(untagged)
        if verdict is not None:
            problems.append(f"{tid}: Solution.lean fails the lexical check ({verdict})")
        ref = graph.reference_path()
        if ref:
            run = graph.run(ref, seed=0, attempt_no=1)
            if not run.closed or not all(r.applied for r in run.results):
                problems.append(f"{tid}: reference path does not close its goal graph")
        elif graph.reference_reachable:
            problems.append(f"{tid}: goal graph has no reference path")
        problems.extend(_reachability_problems(store, t, graph, hidden,
                                               normalize_statement(sol["body"])))
    for p in sorted(store.root.rglob("*.lean")):
        first = p.read_text(encoding="utf-8").split("\n", 1)[0]
        if not first.startswith(LEAN_CHECK_PREFIX):
            problems.append(f"{p.relative_to(store.root).as_posix()}: missing lean_check line")
    return sorted(set(problems), key=problems.index)
