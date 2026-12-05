"""Fakes for the stage-3 live tests: a table-driven checker, a synthetic
verdict table and score table shaped like the fixtures, clock helpers, and
stand-ins for the grammar, request and router interfaces that are used only
while those modules still raise NotImplementedError (``interfaces()``
patches exactly the missing pieces). Standard library only; no Lean, no GPU.
Every time here is simulated.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple
from unittest import mock

from rsi import grammar as G
from rsi import live as L
from rsi import pilot as P
from rsi import router as R
from rsi import scorer as SC
from rsi.liveproto import Budget, CheckOutcome, CheckRequest, LiveScoreRequest
from rsi.schema import STOP_ACTION, Step, TaskArrival, sha256_hex, sha256_text
from rsi.theorem import FixtureStore, resolve_binding

REPO = Path(__file__).resolve().parents[1]
STAGE3 = json.loads((REPO / "configs" / "stage3.json").read_text(encoding="utf-8"))
FAKE_ENV = "e" * 64
MS = 1_000_000
CHAIN = ("inv_intro", "inv_step", "inv_conclude")
# A fixed global order: ring_close is fifth at the open state of tr_ring.
GLOBAL_ORDER = ("inv_intro", "inv_step", "inv_conclude", "frob_close", "induction_simp",
                "native_decide_close", "norm_num_close", "simp_close", "decide_close",
                "ring_close", "omega_close")


def store() -> FixtureStore:
    return FixtureStore(REPO / "fixtures")


# ---------------------------------------------------------------- grammar stand-ins
def fake_grammar_from_config(cfg: Mapping[str, Any]) -> Any:
    return G.MenuGrammar(version=cfg["version"],
                         allowed={k: tuple(v) for k, v in cfg["allowed"].items()},
                         after=dict(cfg["after"]), terminal=tuple(cfg["terminal"]),
                         max_steps=int(cfg["max_steps"]))


def fake_is_terminal(menu: Any, g: Any, step: Step) -> bool:
    return menu.get(step.action_id).kind in g.terminal


def fake_state_after(menu: Any, g: Any, prefix: Sequence[Step]) -> str:
    state = "open"
    for s in prefix:
        kind = menu.get(s.action_id).kind
        if kind in g.terminal:
            return "closed"
        state = g.after[kind]
    return state


def fake_point_options(menu: Any, g: Any, view: Any, state_kind: str
                       ) -> Tuple[Tuple[Step, ...], Dict[str, str]]:
    opts, excl = [], {}
    for aid in menu.ids(state_kind):
        spec = menu.get(aid)
        if spec.kind not in g.allowed.get(state_kind, ()):
            excl[aid] = "grammar"
            continue
        binding = resolve_binding(spec, view)
        if binding is None:
            excl[aid] = "unresolvable"
        else:
            opts.append(Step(aid, binding))
    return tuple(opts), excl


def _successor_open(menu: Any, g: Any, view: Any, prefix: Sequence[Step],
                    tried: FrozenSet[Tuple[str, str]]) -> bool:
    if len(prefix) >= g.max_steps:
        return False
    state = fake_state_after(menu, g, prefix)
    opts, _ = fake_point_options(menu, g, view, state)
    for o in opts:
        if (state, o.action_id) in tried:
            continue
        if fake_is_terminal(menu, g, o) or _successor_open(menu, g, view, tuple(prefix) + (o,),
                                                            tried):
            return True
    return False


def fake_engine_exclusions(menu: Any, g: Any, view: Any, state_kind: str,
                           prefix: Sequence[Step], options: Sequence[Step],
                           tried_failed: FrozenSet[Tuple[str, str]]
                           ) -> Tuple[Tuple[Step, ...], Dict[str, str]]:
    keep, excl = [], {}
    for o in options:
        if (state_kind, o.action_id) in tried_failed:
            excl[o.action_id] = "tried_failed"
        elif not fake_is_terminal(menu, g, o) and not _successor_open(
                menu, g, view, tuple(prefix) + (o,), tried_failed):
            excl[o.action_id] = "dead_end"
        else:
            keep.append(o)
    return tuple(keep), excl


def fake_enumerate_plans(menu: Any, g: Any, view: Any) -> Tuple[Tuple[Step, ...], ...]:
    out: List[Tuple[Step, ...]] = []

    def walk(prefix: Tuple[Step, ...]) -> None:
        if len(prefix) >= g.max_steps:
            return
        for o in fake_point_options(menu, g, view, fake_state_after(menu, g, prefix))[0]:
            if fake_is_terminal(menu, g, o):
                out.append(prefix + (o,))
            else:
                walk(prefix + (o,))

    walk(())
    return tuple(out)


def fake_remaining_decisions(menu: Any, g: Any, step: Step) -> int:
    kind = menu.get(step.action_id).kind
    if kind in g.terminal:
        return 1
    best = None
    state = g.after[kind]
    for k in g.allowed.get(state, ()):
        d = 1 if k in g.terminal else fake_remaining_decisions(
            menu, g, Step(next(a for a in menu.ids(state) if menu.get(a).kind == k), {}))
        best = d if best is None else min(best, d)
    return 1 + (best or 0)


FAKE_GRAMMAR = {"grammar_from_config": fake_grammar_from_config,
                "is_terminal": fake_is_terminal, "state_after": fake_state_after,
                "point_options": fake_point_options,
                "engine_exclusions": fake_engine_exclusions,
                "enumerate_plans": fake_enumerate_plans,
                "remaining_decisions": fake_remaining_decisions}


def fake_request_id(task_id: str, state_kind: str, prefix: Sequence[Step],
                    template: str) -> str:
    return "w." + sha256_hex([task_id, state_kind, [s.to_dict() for s in prefix],
                              template])[:24]


def fake_make_request(spec: Any, view: Any, menu: Any, g: Any, state_kind: str,
                      prefix: Sequence[Step]) -> LiveScoreRequest:
    opts, _ = G.point_options(menu, g, view, state_kind)
    return LiveScoreRequest(SC.request_id(view.task_id, state_kind, tuple(prefix), SC.TEMPLATE),
                            view.task_id, state_kind, tuple(prefix), tuple(opts), SC.TEMPLATE)


# ---------------------------------------------------------------- router stand-ins
@dataclass(frozen=True)
class FakeLiveDecisionContext:
    run_id: str
    seq_id: str
    view: Any
    attempt_id: str
    attempt_no: int
    step_index: int
    state_kind: str
    prefix: Tuple[Step, ...]
    now_ns: int
    deadline_ns: int
    budget_remaining_ns: int
    options: Tuple[Step, ...]
    engine_excluded: Dict[str, str]
    w_rank: Dict[str, int]
    w_means: Dict[str, str]
    estimates_ns: Dict[str, int]
    queue_wait_ns: int
    feedback: Tuple[Any, ...]
    feedback_decisions: Tuple[Any, ...]
    blamed: Dict[str, Optional[str]]
    phase: str


@dataclass(frozen=True)
class FakeLiveVariant:
    late: Optional[int] = None
    credit: str = "blamed_step"
    epsilon_eval: str = "0/1"
    a1_late_success: bool = False
    order: str = "w"
    name: str = "declared"


class FakeRouter:
    """W's top eligible option with probability 1 (the A0 rule), whatever
    the arm; STOP when nothing is eligible. Learns nothing."""

    uses_budget = False
    learns = False

    def __init__(self, arm: str = "A0", *, learns: bool = False) -> None:
        self.arm = arm
        self.learns = learns
        self.observed: List[Tuple[str, Optional[str]]] = []

    @property
    def policy_version(self) -> str:
        return "reset/0.2.0"

    def reset_sequence(self, seq_id: str) -> None:
        self.observed = []

    def reward_for(self, status: str, timely: Optional[bool]) -> Optional[int]:
        if status == "proved":
            return 1 if timely else None
        return 0 if status == "kernel_reject" else None

    def choose(self, ctx: Any) -> R.Choice:
        menu = tuple(o.action_id for o in ctx.options)
        if not menu:
            return R.Choice(STOP_ACTION, (), (), {}, {STOP_ACTION: Fraction(1)}, "no_eligible",
                            "b:0", None, None, (), 0)
        best = min(ctx.options, key=lambda o: (ctx.w_rank.get(o.action_id, 99), o.action_id))
        return R.Choice(best.action_id, (best,), menu, {}, {best.action_id: Fraction(1)},
                        "w_top", "b:0", None, None, (), 0)

    def observe(self, feedback: Any, decisions: Sequence[Any], *, decision_ns: int,
                blamed_decision_id: Optional[str]) -> bool:
        self.observed.append((feedback.event_id, blamed_decision_id))
        return True

    def state_digest(self) -> str:
        return sha256_hex(self.observed)


def fake_make_live_router(arm: str, menu: Any, config: Mapping[str, Any], router_seed: int,
                          **kw: Any) -> FakeRouter:
    if arm not in ("A0", "A1", "A2"):
        raise NotImplementedError(f"arm {arm} is not a live arm")
    return FakeRouter(arm)


def _stub(call: Any) -> bool:
    try:
        call()
    except NotImplementedError:
        return True
    except Exception:
        return False
    return False


def real_router_available() -> bool:
    return hasattr(R, "make_live_router") and hasattr(R, "LiveDecisionContext")


@contextlib.contextmanager
def interfaces():
    """Patch the grammar functions, the request builder and the router
    interface that are still stubs; leave every implemented piece alone."""
    st = store()
    menu, view = st.actions(), st.view_of("tr_affine_01")
    g = fake_grammar_from_config(STAGE3["grammar"])
    step = Step("ring_close", {})
    probes = {"grammar_from_config": lambda: G.grammar_from_config(STAGE3["grammar"]),
              "state_after": lambda: G.state_after(menu, g, ()),
              "point_options": lambda: G.point_options(menu, g, view, "open"),
              "engine_exclusions": lambda: G.engine_exclusions(menu, g, view, "open", (), (),
                                                               frozenset()),
              "is_terminal": lambda: G.is_terminal(menu, g, step),
              "enumerate_plans": lambda: G.enumerate_plans(menu, g, view),
              "remaining_decisions": lambda: G.remaining_decisions(menu, g, step)}
    patches = [mock.patch.object(G, n, FAKE_GRAMMAR[n]) for n, p in probes.items() if _stub(p)]
    if _stub(lambda: SC.request_id("t", "open", (), SC.TEMPLATE)):
        patches.append(mock.patch.object(SC, "request_id", fake_request_id))
    if _stub(lambda: SC.make_request(st.spec("tr_affine_01"), view, menu, g, "open", ())):
        patches.append(mock.patch.object(SC, "make_request", fake_make_request))
    if not real_router_available():
        patches += [mock.patch.object(R, "LiveDecisionContext", FakeLiveDecisionContext,
                                      create=True),
                    mock.patch.object(R, "LiveVariant", FakeLiveVariant, create=True),
                    mock.patch.object(R, "make_live_router", fake_make_live_router,
                                      create=True)]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield


# ---------------------------------------------------------------- synthetic tables
def fake_sha(task_id: str, action_ids: Sequence[str]) -> str:
    return sha256_text(task_id + "\n" + "\n".join(action_ids))


def accepted_plans(task_id: str) -> Tuple[Tuple[str, ...], ...]:
    """A fixture-shaped accept rule: chains accept only the full chain, residue
    tasks frob_close or decide_close, decide tasks decide_close, ring tasks
    ring_close, the floor tasks nothing."""
    if task_id.startswith(("tr_affine", "tr_piles", "dev_walk", "diag_affine", "diag_piles")):
        return (CHAIN,)
    if task_id.startswith("tr_frob"):
        return (("frob_close",), ("decide_close",))
    if task_id.startswith(("dev_sq", "diag_frob", "diag_sq_cube")):
        return (("decide_close",),)
    if task_id.startswith(("tr_ring", "ho_det", "diag_ring")):
        return (("ring_close",),)
    return ()


def synthetic_rows(st: FixtureStore, *, service_ms: Optional[Mapping[str, int]] = None
                   ) -> List[Dict[str, Any]]:
    """One row per non-trap plan of every task (enumerated with the grammar);
    rejects blame the last step at the theorem's ``by``."""
    menu = st.actions()
    g = G.grammar_from_config(STAGE3["grammar"])
    svc = {"ring_close": 880, "chain": 600, "other": 500}
    svc.update(service_ms or {})
    rows = []
    for task in st.tasks():
        view = st.view_of(task.task_id)
        ok = set(accepted_plans(task.task_id))
        for plan in G.enumerate_plans(menu, g, view):
            ids = tuple(s.action_id for s in plan)
            if any(menu.get(a).forbidden for a in ids):
                continue
            acc = ids in ok
            ms = svc["chain"] if len(ids) == 3 else svc.get(ids[-1], svc["other"])
            fields = {"verdict": "accept" if acc else "reject",
                      "reason": None if acc else "does_not_close", "axioms": [],
                      "failing_step": None if acc else len(ids) - 1,
                      "blame_kind": "none" if acc else "theorem_by",
                      "first_error": None if acc else [3, 0],
                      "messages_digest": sha256_text(""), "type_hash": f"th-{task.task_id}",
                      "replay": "ok" if acc else "not_run"}
            passes = {n: dict(fields) for n in ("p1", "p2", "fresh_p1")}
            passes["fresh_p2"] = dict(fields) if acc else None
            rows.append({"task_id": task.task_id, "split": task.split, "steps": list(ids),
                         "check_file_sha256": fake_sha(task.task_id, ids), **fields,
                         "passes": passes, "service_ns": [ms * MS, ms * MS]})
    return rows


def synthetic_verdict_table(st: Optional[FixtureStore] = None, **kw: Any) -> P.VerdictTable:
    return P.VerdictTable(synthetic_rows(st or store(), **kw), meta={"label": "simulated"})


class SyntheticWTable:
    """Score rows with means following one global order (simulated)."""

    def __init__(self, st: FixtureStore, order: Sequence[str] = GLOBAL_ORDER) -> None:
        self._rows: Dict[str, Any] = {}
        menu = st.actions()
        g = G.grammar_from_config(STAGE3["grammar"])
        for task in st.tasks():
            view, spec = st.view_of(task.task_id), st.spec(task.task_id)
            for plan in G.enumerate_plans(menu, g, view):
                for k in range(len(plan)):
                    prefix = tuple(plan[:k])
                    req = SC.make_request(spec, view, menu, g,
                                          G.state_after(menu, g, prefix), prefix)
                    if req.request_id not in self._rows:
                        self._rows[req.request_id] = self._row(req, order)

    @staticmethod
    def _row(req: LiveScoreRequest, order: Sequence[str]) -> Any:
        ids = tuple(o.action_id for o in req.options)
        means = tuple(Fraction(-(list(order).index(a) + 1) if a in order else -99) for a in ids)
        rank = tuple(ids[i] for i in sorted(range(len(ids)), key=lambda i: (-means[i], i)))
        top = sorted(means, reverse=True)
        margin = None if len(ids) == 1 else top[0] - top[1]
        s = lambda f: f"{f.numerator}/{f.denominator}"          # noqa: E731
        return SC.WTableRow(
            request_id=req.request_id, task_id=req.task_id, state_kind=req.state_kind,
            prefix=tuple(x.action_id for x in req.prefix), options=ids,
            n_tokens=tuple(1 for _ in ids), sums=tuple(s(m) for m in means),
            means=tuple(s(m) for m in means),
            bits_sha256=tuple(sha256_text(req.request_id + a) for a in ids),
            request_bits_sha256=sha256_text(req.request_id), ranking=rank,
            margin=None if margin is None else s(margin), pass_index=0, latency_ns=320 * MS)

    def lookup(self, request_id: str) -> Any:
        return self._rows[request_id]

    def rows(self) -> List[Any]:
        return list(self._rows.values())

    def digest(self) -> str:
        return sha256_hex(sorted(self._rows))


def synthetic_w_table(st: Optional[FixtureStore] = None,
                      order: Sequence[str] = GLOBAL_ORDER) -> SyntheticWTable:
    return SyntheticWTable(st or store(), order)


# ---------------------------------------------------------------- workers
class FakeChecker:
    """liveproto.Checker from a verdict table: ``verdicts`` maps (task_id,
    action ids) to a verdict string or a dict of outcome fields that
    overrides the table row; ``service_ns`` is an int or a function of the
    row and the request; ``blame`` maps a row to (failing_step, blame_kind).
    Forbidden menu actions are refused before any file. ``requests`` lists
    every request seen."""

    def __init__(self, table: P.VerdictTable, menu: Any, *, role: str = "A",
                 verdicts: Optional[Mapping[Tuple[str, Tuple[str, ...]], Any]] = None,
                 service_ns: Any = None, blame: Any = None, restarted: bool = False) -> None:
        self.role, self.requests = role, []
        self._overrides = dict(verdicts or {})
        self._blame, self._restarted = blame, restarted
        svc = service_ns
        if svc is None:
            svc = lambda row, req: row["service_ns"][0]          # noqa: E731
        elif isinstance(svc, int):
            svc = (lambda v: (lambda row, req: v))(svc)
        self._inner = P.TableChecker(table, menu, role=role, service=svc, env=FAKE_ENV)

    def env_fingerprint(self) -> str:
        return FAKE_ENV

    def start(self) -> Dict[str, Any]:
        return {"role": self.role, "ready": True}

    def close(self) -> Dict[str, Any]:
        return {"role": self.role, "requests": len(self.requests)}

    def check(self, request: CheckRequest) -> CheckOutcome:
        from dataclasses import replace
        self.requests.append(request)
        o = self._inner.check(request)
        key = (request.artifact.task_id, tuple(s["action_id"] for s in request.artifact.steps))
        over = self._overrides.get(key)
        if isinstance(over, str):
            over = {"verdict": over}
        if over:
            fields = dict(over)
            v = fields.get("verdict", o.verdict)
            if v == "accept":
                fields.setdefault("reason", None)
                fields.setdefault("failing_step", None)
                fields.setdefault("blame_kind", "none")
                fields.setdefault("first_error", None)
                fields.setdefault("replay", "ok")
            elif v == "reject" and o.verdict == "accept":
                fields.setdefault("reason", "does_not_close")
                fields.setdefault("failing_step", len(key[1]) - 1)
                fields.setdefault("blame_kind", "theorem_by")
                fields.setdefault("replay", "not_run")
            elif v == "infra_error":
                fields.setdefault("reason", "timeout")
                fields.setdefault("failing_step", None)
                fields.setdefault("blame_kind", "none")
                fields.setdefault("first_error", None)
                fields.setdefault("replay", "not_run")
            o = replace(o, **fields)
        if self._restarted:
            o = replace(o, restarted=True)
        return o


def fake_scorer(wtable: Any = None, latency_ns: Any = 320 * MS) -> P.RowScorer:
    lat = latency_ns if callable(latency_ns) else (lambda req: latency_ns)
    return P.RowScorer(wtable if wtable is not None else synthetic_w_table(), lat,
                       record={"record_digest": "d" * 64})


class ScriptedClock:
    """A monotonic-domain clock returning scripted readings, then the last."""

    domain = "monotonic"

    def __init__(self, readings: Sequence[int]) -> None:
        self._r, self._k = list(readings), 0

    def now_ns(self) -> int:
        v = self._r[min(self._k, len(self._r) - 1)]
        self._k += 1
        return v


def fake_estimates(menu: Any, *, w_ns: int = 320 * MS, s_ns: int = 600 * MS) -> P.EstimateTable:
    g = G.grammar_from_config(STAGE3["grammar"])
    per = {a.action_id: w_ns * G.remaining_decisions(menu, g, Step(a.action_id, {}))
           + (0 if a.forbidden else 2 * s_ns) for a in menu.all()}
    return P.EstimateTable(per, w_ns=w_ns, s_ns=s_ns)


def fake_budget(unit_ms: int = 900, *, units: int = 4) -> Budget:
    unit = unit_ms * MS
    d = units * unit
    scale = Fraction(d, 80 * MS)
    return Budget(unit_ns=unit, deadline_ns=d, grace_ns=int(Fraction(5, 2) * d),
                  horizon_ns=int(Fraction(25, 2) * d), scale=f"{scale.numerator}/{scale.denominator}",
                  backstop_ns=60_000 * MS, cpu_cap_ns=240_000 * MS, watermark_ns=20 * MS,
                  max_attempts=6, max_decisions=4, max_queue=1000, rule="budget_rule/0.2.0")


def arrivals(task_ids: Sequence[str], *, budget: Budget, gap_units: int = 5,
             phase: str = "train", seq: str = "seq_00") -> List[TaskArrival]:
    gap = gap_units * budget.deadline_ns // 4
    return [TaskArrival(seq_id=seq, task_id=t, phase=phase, arrival_ns=k * gap,
                        deadline_ns=k * gap + budget.deadline_ns) for k, t in enumerate(task_ids)]


def make_core(task_ids: Sequence[str] = ("tr_affine_01",), *, arm: str = "A0",
              router: Any = None, checker_a: Any = None, checker_b: Any = None,
              table: Optional[P.VerdictTable] = None, scorer: Any = None,
              budget: Optional[Budget] = None, arrivals_list: Optional[List[TaskArrival]] = None,
              out: Any = None, clock: Any = None, mode: str = "virtual", **kw: Any) -> L.LiveCore:
    """A virtual-clock core over a few tasks with fake workers (call inside
    ``interfaces()``)."""
    st = store()
    menu = st.actions()
    tbl = table if table is not None else synthetic_verdict_table(st)
    bud = budget or fake_budget()
    arr = arrivals_list or arrivals(task_ids, budget=bud, **kw)
    spec = L.BlockSpec(arm=arm, seed_set="fixed", seq_id=arr[0].seq_id, replicate=0, position=0)
    return L.LiveCore(
        spec=spec, config=STAGE3, budget=bud, arrivals=arr, store=st, menu=menu,
        grammar=G.grammar_from_config(STAGE3["grammar"]),
        router=router if router is not None else R.make_live_router(arm, menu, STAGE3, 11),
        scorer=scorer or fake_scorer(),
        checker_a=checker_a or FakeChecker(tbl, menu, role="A"),
        checker_b=checker_b or FakeChecker(tbl, menu, role="B"),
        table=tbl, estimates=fake_estimates(menu), clock=clock or L.VirtualClock(), mode=mode,
        out=out)
