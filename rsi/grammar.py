"""The visible grammar of the fixed menu (stage ``fixed_library_online``) and
the rule that charges a failed check to one step of the plan.

The grammar is built from the menu's action kinds only: which kinds a state
kind allows, which state follows a step, which kinds end a plan, and how many
steps a plan may have. Bindings come from the deterministic binder
(``theorem.resolve_binding``), so the plans of a task are a finite set that
anyone can enumerate from the visible statement.

Rule ``first_error_step/0.2.0`` (``failing_step``) reads the error messages of
one check against the line map of the check file (``line_map``):

1. only messages with severity "error" count;
2. an error on a step's lines, or an ``unsolved goals`` error at a ``by``
   inside a step, is a step error (kind ``in_step`` or ``nested_by``); the
   innermost step error wins (the step inside the most blocks, an ``unsolved
   goals`` at a nested ``by`` one level deeper than its line), then the
   smallest line and column;
3. otherwise an ``unsolved goals`` error at the theorem's ``by`` goes to the
   last top-level step (kind ``theorem_by``);
4. otherwise the first remaining error is ``outside`` every step (no step; the
   checker turns it into an infra_error);
5. no error: kind ``none``.

A ``by`` that ends a step's last line opens a block that holds the following,
more indented steps (``inv_intro`` then ``inv_step``); an ``unsolved goals`` at
such a ``by`` is charged to the last step inside the block, the step that left
the goal open. Every other nested ``by`` (``⟨by norm_num⟩`` in ``frob_close``)
is charged to the step that contains it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from .schema import SchemaError, Step, TaskView, sha256_hex
from .theorem import ActionMenu, resolve_binding

GRAMMAR_VERSION = "menu-grammar/0.1.0"
FAILING_STEP_RULE = "first_error_step/0.2.0"
START_STATE = "open"
CLOSED_STATE = "closed"
THEOREM_LINE_PREFIX = "theorem rsi_check_target "
UNSOLVED_GOALS = "unsolved goals"
_BY_RE = re.compile(r"(?<![A-Za-z0-9_'])by(?![A-Za-z0-9_'!?])")


@dataclass(frozen=True)
class MenuGrammar:
    """State kind -> allowed action kinds; action kind -> next state kind;
    the terminal action kinds; the most steps a plan may have."""

    version: str
    allowed: Mapping[str, Tuple[str, ...]]
    after: Mapping[str, str]
    terminal: Tuple[str, ...]
    max_steps: int


def _str_list(value: Any, name: str) -> Tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise SchemaError(f"grammar: {name} must be a list of names")
    return tuple(value)


def grammar_from_config(cfg: Mapping[str, Any]) -> MenuGrammar:
    """The grammar object of a stage config (``configs/stage3.json`` key
    ``grammar``): version, allowed, after, terminal and max_steps. Every state
    named by ``after`` must have an ``allowed`` entry, and no terminal kind may
    have a successor state."""
    if not isinstance(cfg, Mapping):
        raise SchemaError("grammar must be an object")
    missing = [k for k in ("version", "allowed", "after", "terminal", "max_steps") if k not in cfg]
    if missing:
        raise SchemaError(f"grammar lacks keys {missing}")
    version = cfg["version"]
    if version != GRAMMAR_VERSION:
        raise SchemaError(f"grammar version must be {GRAMMAR_VERSION!r}")
    if not isinstance(cfg["allowed"], Mapping) or START_STATE not in cfg["allowed"]:
        raise SchemaError(f"grammar.allowed must be an object with the state {START_STATE!r}")
    allowed = {str(k): _str_list(v, f"allowed.{k}") for k, v in cfg["allowed"].items()}
    if not isinstance(cfg["after"], Mapping):
        raise SchemaError("grammar.after must be an object")
    after = {str(k): str(v) for k, v in cfg["after"].items()}
    terminal = _str_list(cfg["terminal"], "terminal")
    for kind, state in after.items():
        if state not in allowed:
            raise SchemaError(f"grammar: the state after {kind!r} has no allowed kinds")
        if kind in terminal:
            raise SchemaError(f"grammar: the terminal kind {kind!r} has a successor")
    max_steps = cfg["max_steps"]
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
        raise SchemaError("grammar.max_steps must be a positive int")
    return MenuGrammar(version=version, allowed=allowed, after=after, terminal=terminal,
                       max_steps=max_steps)


def grammar_digest(g: MenuGrammar) -> str:
    return sha256_hex({"version": g.version,
                       "allowed": {k: list(v) for k, v in sorted(g.allowed.items())},
                       "after": dict(sorted(g.after.items())), "terminal": list(g.terminal),
                       "max_steps": g.max_steps})


def _kind(menu: ActionMenu, step: Step) -> str:
    return menu.get(step.action_id).kind


def is_terminal(menu: ActionMenu, g: MenuGrammar, step: Step) -> bool:
    return _kind(menu, step) in g.terminal


def state_after(menu: ActionMenu, g: MenuGrammar, prefix: Sequence[Step]) -> str:
    """The state kind after ``prefix``; "closed" after a terminal step. A step
    the grammar does not allow where it stands, or any step after a terminal
    one, raises SchemaError."""
    state = START_STATE
    for i, step in enumerate(prefix):
        if state == CLOSED_STATE:
            raise SchemaError(f"step {i} follows a terminal step")
        kind = _kind(menu, step)
        if kind not in g.allowed.get(state, ()):
            raise SchemaError(f"step {i} ({step.action_id}) is not allowed at {state}")
        state = CLOSED_STATE if kind in g.terminal else g.after[kind]
    if len(prefix) > g.max_steps:
        raise SchemaError(f"a plan has at most {g.max_steps} steps")
    return state


def point_options(menu: ActionMenu, g: MenuGrammar, view: TaskView, state_kind: str
                  ) -> Tuple[Tuple[Step, ...], Dict[str, str]]:
    """The scorer request set of a decision point and the exclusions
    ({action_id: "grammar" | "unresolvable"}). Options keep the order of
    ``menu.ids(state_kind)``; each carries the binder's binding. The set does
    not depend on the attempt's history, so the request of a point is the same
    for every arm and attempt."""
    allowed = g.allowed.get(state_kind)
    if allowed is None:
        raise SchemaError(f"the grammar has no state {state_kind!r}")
    options: List[Step] = []
    excluded: Dict[str, str] = {}
    for aid in menu.ids(state_kind):
        spec = menu.get(aid)
        if spec.kind not in allowed:
            excluded[aid] = "grammar"
            continue
        binding = resolve_binding(spec, view)
        if binding is None:
            excluded[aid] = "unresolvable"
            continue
        options.append(Step(action_id=aid, binding=binding))
    return tuple(options), excluded


def _live(menu: ActionMenu, g: MenuGrammar, view: TaskView, state: str, steps_left: int,
          tried_failed: FrozenSet[Tuple[str, str]], memo: Dict[Tuple[str, int], bool]) -> bool:
    """True if some plan can still be finished from ``state`` with at most
    ``steps_left`` more steps, avoiding the tried-and-failed pairs."""
    key = (state, steps_left)
    if key in memo:
        return memo[key]
    memo[key] = False
    ok = False
    if steps_left > 0:
        for step in point_options(menu, g, view, state)[0]:
            if (state, step.action_id) in tried_failed:
                continue
            kind = _kind(menu, step)
            if kind in g.terminal or _live(menu, g, view, g.after[kind], steps_left - 1,
                                           tried_failed, memo):
                ok = True
                break
    memo[key] = ok
    return ok


def engine_exclusions(menu: ActionMenu, g: MenuGrammar, view: TaskView, state_kind: str,
                      prefix: Sequence[Step], options: Sequence[Step],
                      tried_failed: FrozenSet[Tuple[str, str]]
                      ) -> Tuple[Tuple[Step, ...], Dict[str, str]]:
    """The options left after the engine's within-task memory, and the
    exclusions it adds: "tried_failed" for a (state kind, action) pair a
    checker blamed earlier in the task, "dead_end" for a non-terminal option
    after which no plan can be finished within the grammar's step limit."""
    steps_left = g.max_steps - len(prefix) - 1
    memo: Dict[Tuple[str, int], bool] = {}
    kept: List[Step] = []
    excluded: Dict[str, str] = {}
    for step in options:
        if (state_kind, step.action_id) in tried_failed:
            excluded[step.action_id] = "tried_failed"
            continue
        kind = _kind(menu, step)
        if kind not in g.terminal and not _live(menu, g, view, g.after[kind], steps_left,
                                                tried_failed, memo):
            excluded[step.action_id] = "dead_end"
            continue
        kept.append(step)
    return tuple(kept), excluded


def enumerate_plans(menu: ActionMenu, g: MenuGrammar, view: TaskView
                    ) -> Tuple[Tuple[Step, ...], ...]:
    """Every plan the grammar and the binder allow for a task, depth first in
    ``menu.ids`` order at each state; a plan ends with its terminal step."""
    plans: List[Tuple[Step, ...]] = []

    def walk(state: str, prefix: Tuple[Step, ...]) -> None:
        if len(prefix) >= g.max_steps:
            return
        for step in point_options(menu, g, view, state)[0]:
            kind = _kind(menu, step)
            if kind in g.terminal:
                plans.append(prefix + (step,))
            else:
                walk(g.after[kind], prefix + (step,))

    walk(START_STATE, ())
    return tuple(plans)


def remaining_decisions(menu: ActionMenu, g: MenuGrammar, step: Step) -> int:
    """d of rule estimate_rule/0.1.0: 1 + the fewest further decisions to a
    terminal action, over the grammar's kinds (bindings are not consulted)."""

    def further(kind: str, depth: int) -> Optional[int]:
        if kind in g.terminal:
            return 0
        if depth >= g.max_steps:
            return None
        best: Optional[int] = None
        for nxt in g.allowed.get(g.after[kind], ()):
            sub = further(nxt, depth + 1)
            if sub is not None and (best is None or sub + 1 < best):
                best = sub + 1
        return best

    out = further(_kind(menu, step), 1)
    if out is None:
        raise SchemaError(f"no plan can be finished after {step.action_id}")
    return 1 + out


@dataclass(frozen=True)
class LineMap:
    """Where the parts of a check file are: the theorem's ``by`` as (line,
    column), lines counted from 1; (first_line, last_line) per step; (line,
    column, step) of each ``by`` inside a step; the last top-level step."""

    theorem_by: Tuple[int, int]
    steps: Tuple[Tuple[int, int], ...]
    nested_by: Tuple[Tuple[int, int, int], ...]
    last_top_level: int


@dataclass(frozen=True)
class Blame:
    """The step charged with a failed check, the blame kind
    (``schema.BLAME_KINDS``) and the position of the error."""

    step: Optional[int]
    kind: str
    line: Optional[int]
    column: Optional[int]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def line_map(check_text: str, menu: ActionMenu, steps: Sequence[Step]) -> LineMap:
    """The line map of a check file built for ``steps`` (the text of
    ``verifier.check_file_text``). Line numbers come from the text itself, so a
    statement over several lines shifts every step. SchemaError if the text
    does not hold the steps' rendering right after the theorem's ``by``."""
    lines = check_text.split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.startswith(THEOREM_LINE_PREFIX)), None)
    if start is None:
        raise SchemaError("the check file has no rsi_check_target theorem")
    by_line = next((i for i in range(start, len(lines)) if lines[i].rstrip().endswith(":= by")),
                   None)
    if by_line is None:
        raise SchemaError("the theorem line does not end with ':= by'")
    theorem_by = (by_line + 1, len(lines[by_line].rstrip()) - 2)
    if not steps:
        raise SchemaError("a line map needs at least one step")
    spans: List[Tuple[int, int]] = []
    rendered = menu.render_block(list(steps)).split("\n")
    first = by_line + 1                      # 0-based index of the first tactic line
    pos = 0
    for step in steps:
        n = len(menu.render(step).split("\n"))
        spans.append((first + pos + 1, first + pos + n))
        pos += n
    want = ["  " + ln if ln.strip() else "" for ln in rendered]
    if lines[first:first + len(want)] != want:
        raise SchemaError("the check file does not hold the steps' rendering")
    nested: List[Tuple[int, int, int]] = []
    for k, (lo, hi) in enumerate(spans):
        for ln_no in range(lo, hi + 1):
            text = lines[ln_no - 1]
            for m in _BY_RE.finditer(text):
                charged = k
                if ln_no == hi and m.end() == len(text.rstrip()):
                    base = _indent(text)
                    j = k + 1
                    while j < len(spans) and _indent(lines[spans[j][0] - 1]) > base:
                        charged = j
                        j += 1
                nested.append((ln_no, m.start(), charged))
    top = [k for k, (lo, _hi) in enumerate(spans) if _indent(lines[lo - 1]) == 2]
    return LineMap(theorem_by=theorem_by, steps=tuple(spans), nested_by=tuple(nested),
                   last_top_level=top[-1] if top else len(spans) - 1)


def _position(msg: Mapping[str, Any]) -> Optional[Tuple[int, int]]:
    pos = msg.get("pos")
    if not isinstance(pos, Mapping):
        return None
    line, col = pos.get("line"), pos.get("column")
    if isinstance(line, bool) or isinstance(col, bool) or not isinstance(line, int) \
            or not isinstance(col, int) or line < 1 or col < 0:
        return None
    return line, col


def _step_of_line(lmap: LineMap, line: int) -> Optional[int]:
    return next((k for k, (lo, hi) in enumerate(lmap.steps) if lo <= line <= hi), None)


def _block_depth(lmap: LineMap, step: int) -> int:
    """How many block-opening ``by`` of earlier steps enclose ``step``."""
    return sum(1 for (ln, _c, charged) in lmap.nested_by
               if charged >= step and (_step_of_line(lmap, ln) or 0) < step)


def failing_step(lmap: LineMap, messages: Sequence[Mapping[str, Any]]) -> Blame:
    """Rule first_error_step/0.2.0 (see the module docstring) over parsed
    ``lean --json`` messages. Depth comes from the line map alone: an error on
    a step's lines lies as deep as the blocks enclosing the step, an
    ``unsolved goals`` at a nested ``by`` one level deeper than its line."""
    step_hits: List[Tuple[Tuple[int, int, int], int, str]] = []
    theorem_hits: List[Tuple[int, int]] = []
    outside: List[Tuple[int, int]] = []
    unplaced = False
    for msg in messages:
        if not isinstance(msg, Mapping) or msg.get("severity") != "error":
            continue
        where = _position(msg)
        if where is None:
            unplaced = True
            continue
        line, col = where
        unsolved = str(msg.get("data", "")).startswith(UNSOLVED_GOALS)
        nested = next((s for (ln, c, s) in lmap.nested_by if (ln, c) == where), None) \
            if unsolved else None
        inside = _step_of_line(lmap, line)
        if nested is not None:
            home = inside if inside is not None else nested
            step_hits.append(((-(2 * _block_depth(lmap, home) + 1), line, col), nested,
                              "nested_by"))
            continue
        if inside is not None:
            step_hits.append(((-2 * _block_depth(lmap, inside), line, col), inside, "in_step"))
        elif unsolved and where == lmap.theorem_by:
            theorem_hits.append(where)
        else:
            outside.append(where)
    if step_hits:
        key, step, kind = min(step_hits)
        return Blame(step=step, kind=kind, line=key[1], column=key[2])
    if theorem_hits:
        line, col = min(theorem_hits)
        return Blame(step=lmap.last_top_level, kind="theorem_by", line=line, column=col)
    if outside:
        line, col = min(outside)
        return Blame(step=None, kind="outside", line=line, column=col)
    if unplaced:
        return Blame(step=None, kind="outside", line=None, column=None)
    return Blame(step=None, kind="none", line=None, column=None)


__all__ = [
    "CLOSED_STATE", "FAILING_STEP_RULE", "GRAMMAR_VERSION", "START_STATE", "UNSOLVED_GOALS",
    "Blame", "LineMap", "MenuGrammar", "engine_exclusions", "enumerate_plans", "failing_step",
    "grammar_digest", "grammar_from_config", "is_terminal", "line_map", "point_options",
    "remaining_decisions", "state_after",
]
