"""Routers for arms A0-A3 (FixedLive / OnlineFixedMenu / GrowLibrary) and the
A4 extension point. See docs/architecture.md, sections 5 and 6.

A router chooses one action per decision point from the eligible menu. It sees
only DecisionContext: the TaskView, the visible state kind, the live budget
(time left to the grace horizon, see below), the visible library snapshot and
feedback whose effective_ns <= decision_ns. It never reads hidden fixtures or
cluster labels. All probabilities are exact Fractions; randomness comes from
random.Random(derive_seed(router_seed, seq_id, task_id, attempt_no,
step_index)) so a decision does not depend on how many random draws earlier
decisions used.

Live budget: ``budget_remaining_ns = max(0, deadline_ns + late_grace_ns -
now_ns)``, the time left to the task's grace horizon h_t = d_t +
late_grace_ns, not the time left to the deadline d_t. The A1-A3 cost filter
therefore drops only actions whose visible estimate cannot finish before the
grace horizon; an action that will miss the deadline but finish within the
grace window stays eligible (it can at best be checked late, y = 0).

Credit: only steps that entered the attempt's artifact earn credit. In an
accepted attempt, a decision whose step(s) were applied counts as a success
and a decision whose step was tried and failed (not applied) counts as a
failure; every decision of a rejected or failed attempt counts as a failure;
censored feedback (reward null) updates nothing.

Every Choice logs the attempted (eligible) set, the excluded actions with
their reasons and the full selection distribution, so that offline analysis
can check support (see ``support_gaps``). Stage-1 outcomes are simulated.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from fractions import Fraction
from typing import (Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence,
                    Tuple)

from .events import IndexSnapshot
from .proposer import START_STATE_KIND, instantiate_macro
from .resource import CostModel
from .schema import (
    RESERVED_ARMS, STOP_ACTION, Decision, Feedback, SchemaError, Step, TaskView,
    assert_visible, canonical_json, parse_fraction, sha256_hex, sha256_text,
)
from .theorem import ActionMenu

ROUTER_POLICY_VERSIONS = {
    "A0": "reset/0.1.0",
    "A1": "fixed-live/0.1.0",
    "A2": "online-fixed-menu/0.1.0",
    "A3": "grow-library/0.1.0",
}

REASON_CODES = (
    "prior_order",          # A0 / fallback: lowest prior_rank among eligible
    "history_successes",    # A1: most visible verified successes in (bucket, state)
    "exploit",              # A2/A3: highest posterior mean
    "explore",              # A2/A3: epsilon branch
    "macro_exploit",        # A3: exploit picked a macro
    "safe_fallback_stop",   # nothing eligible fits the time left to the grace horizon
    "no_eligible",          # menu empty after exclusions
)

# Exclusion reasons written to Choice.excluded / Decision.excluded.
EXCLUSION_REASONS = (
    "unresolvable",         # binder returned None for a slot (all arms alike)
    "tried_failed",         # (state_kind, action) already failed in this task
    "over_budget",          # A1-A3: visible cost estimate > time left to the grace horizon
    "precondition_failed",  # A3: macro entry condition I does not hold on the view
    "macro_not_usable",     # A3: macro not visible / revoked / other start state
)

MACRO_KEY = "*"             # bucket and state placeholder of the shared macro posterior

Binder = Callable[[Any, TaskView], Optional[Dict[str, Any]]]


@dataclass(frozen=True)
class DecisionContext:
    run_id: str
    seq_id: str
    view: TaskView
    attempt_id: str
    attempt_no: int
    step_index: int
    state_kind: str
    now_ns: int
    deadline_ns: int
    # Live budget = time left to the grace horizon:
    # max(0, deadline_ns + late_grace_ns - now_ns). Not deadline_ns - now_ns.
    budget_remaining_ns: int
    tried_failed: FrozenSet[Tuple[str, str]]   # (state_kind, action_id) inapplicable in this task
    library: IndexSnapshot
    macros: Tuple[Mapping[str, Any], ...]      # PublishedMacro dicts visible in ``library``
    cost_model: CostModel
    loaded_deps: FrozenSet[str]
    # Visible history (train phase, writeback true, effective_ns <= now_ns,
    # status proved, reward 1) and, of the decisions those feedback rows
    # reference, only the applied ones: decisions whose step(s) entered the
    # accepted artifact. Steps that were tried and failed earn no credit.
    # Identical for A1, A2, A3.
    history: Tuple[Feedback, ...]
    history_decisions: Tuple[Decision, ...]


@dataclass(frozen=True)
class Choice:
    """Router output; the simulator turns it into a schema.Decision record."""

    chosen: str                       # action id, macro id or STOP
    steps: Tuple[Step, ...]           # 1 step for base actions, expansion for a macro
    menu: Tuple[str, ...]
    excluded: Dict[str, str]
    probabilities: Dict[str, Fraction]
    reason_code: str
    bucket: str
    used_macro_id: Optional[str]
    macro_certificate_id: Optional[str]
    visible_evidence_ids: Tuple[str, ...]
    planning_ns: int

    def probability_strings(self) -> Dict[str, str]:
        """Probabilities as exact 'n/d' strings for the Decision record."""
        return {a: f"{p.numerator}/{p.denominator}" for a, p in self.probabilities.items()}

    def binding(self) -> Dict[str, Any]:
        """Decision.binding: the single step's binding, or the merged slot values
        of a macro expansion (identical keys carry identical values)."""
        out: Dict[str, Any] = {}
        for s in self.steps:
            out.update(s.binding)
        return out


# ---------------------------------------------------------------- helpers
def derive_seed(base: int, *labels: Any) -> int:
    """Private copy of manifest.derive_seed's documented formula:
    int(sha256(canonical([base, *labels]))[:16], 16) >> 1 (63-bit)."""
    return int(sha256_text(canonical_json([base, *labels]))[:16], 16) >> 1


def bucket_key(feats: Sequence[str], bucket_features: Sequence[str]) -> str:
    """Same formula as theorem.bucket_key: 'b:' + one bit per bucket feature."""
    present = set(feats)
    return "b:" + "".join("1" if f in present else "0" for f in bucket_features)


def _default_binder() -> Binder:
    from . import theorem
    return theorem.resolve_binding


def _lcm(values: Sequence[int]) -> int:
    out = 1
    for v in values:
        out = out * v // math.gcd(out, v)
    return out


def sample_exact(menu: Sequence[str], probs: Mapping[str, Fraction], rng: random.Random) -> str:
    """One draw u = rng.randrange(den) against the cumulative exact distribution
    in menu order (den = lcm of the denominators)."""
    total = sum((probs[a] for a in menu), Fraction(0))
    if total != 1:
        raise SchemaError("selection probabilities must sum to 1")
    den = _lcm([probs[a].denominator for a in menu])
    u = rng.randrange(den)
    cum = 0
    for a in menu:
        cum += probs[a].numerator * (den // probs[a].denominator)
        if u < cum:
            return a
    raise AssertionError("unreachable: cumulative distribution did not cover the draw")


@dataclass(frozen=True)
class _Option:
    option_id: str
    steps: Tuple[Step, ...]
    rank: int
    macro: Optional[Mapping[str, Any]] = None


class Router:
    """Base class. Subclasses implement choose(); observe() defaults to a no-op."""

    arm: str = ""
    uses_budget: bool = True
    learns: bool = False

    def __init__(self, menu: ActionMenu, config: Mapping[str, Any], router_seed: int,
                 *, binder: Optional[Binder] = None) -> None:
        if self.arm not in ROUTER_POLICY_VERSIONS:
            raise NotImplementedError(f"arm {self.arm!r} has no router in this stage")
        if isinstance(router_seed, bool) or not isinstance(router_seed, int) or router_seed < 0:
            raise ValueError("router_seed must be a non-negative int")
        self.menu = menu
        self.router_seed = router_seed
        routers = config.get("routers") if isinstance(config.get("routers"), Mapping) else config
        self.bucket_features: Tuple[str, ...] = tuple(routers.get("bucket_features") or ())
        costs = config.get("costs") if isinstance(config.get("costs"), Mapping) else {}
        self._planning_ns = int((costs.get("planning_ns") or {}).get(self.arm, 0))
        self._macro_match_ns = int(costs.get("macro_match_ns", 0))
        self.binder: Binder = binder or _default_binder()
        self._seq_id: Optional[str] = None
        self._configure(routers)

    def _configure(self, routers: Mapping[str, Any]) -> None:
        pass

    @property
    def policy_version(self) -> str:
        return ROUTER_POLICY_VERSIONS[self.arm]

    def reset_sequence(self, seq_id: str) -> None:
        """Clear all learned state at the start of a sequence."""
        self._seq_id = seq_id

    # -- menu ------------------------------------------------------------
    def bucket(self, view: TaskView) -> str:
        return bucket_key(view.features, self.bucket_features)

    def _base_options(self, ctx: DecisionContext) -> Tuple[List[_Option], Dict[str, str]]:
        options: List[_Option] = []
        excluded: Dict[str, str] = {}
        for rank, aid in enumerate(self.menu.ids(ctx.state_kind)):
            spec = self.menu.get(aid)
            if getattr(spec, "slots", ()):
                binding = self.binder(spec, ctx.view)
                if binding is None:
                    excluded[aid] = "unresolvable"
                    continue
                binding = {k: binding[k] for k in sorted(binding)}
            else:
                binding = {}
            if (ctx.state_kind, aid) in ctx.tried_failed:
                excluded[aid] = "tried_failed"
                continue
            if self.uses_budget and ctx.cost_model is not None:
                est = ctx.cost_model.estimate_action(aid, ctx.view.statement_text)
                if est > ctx.budget_remaining_ns:
                    excluded[aid] = "over_budget"
                    continue
            step = Step(action_id=aid, binding=binding)
            step.validate()
            options.append(_Option(aid, (step,), rank))
        return options, excluded

    def _macro_options(self, ctx: DecisionContext) -> Tuple[List[_Option], Dict[str, str], List[str]]:
        return [], {}, []

    def _options(self, ctx: DecisionContext) -> Tuple[List[_Option], Dict[str, str], List[str]]:
        base, excl = self._base_options(ctx)
        macros, mexcl, read_ids = self._macro_options(ctx)
        excl.update(mexcl)
        return macros + base, excl, read_ids

    def eligible(self, ctx: DecisionContext) -> Tuple[Tuple[str, ...], Dict[str, str]]:
        """(menu, excluded{action: reason}) with reasons 'unresolvable',
        'tried_failed', 'over_budget' (A1-A3 only: estimate > time left to the
        grace horizon), 'forbidden_never_explored' (not used: forbidden actions
        stay eligible so the trust gate is exercised)."""
        options, excluded, _ = self._options(ctx)
        return tuple(o.option_id for o in options), excluded

    def _stop(self, ctx: DecisionContext, excluded: Dict[str, str],
              read_ids: Sequence[str] = ()) -> Choice:
        reason = "safe_fallback_stop" if "over_budget" in excluded.values() else "no_eligible"
        return Choice(chosen=STOP_ACTION, steps=(), menu=(), excluded=dict(excluded),
                      probabilities={STOP_ACTION: Fraction(1)}, reason_code=reason,
                      bucket=self.bucket(ctx.view), used_macro_id=None,
                      macro_certificate_id=None, visible_evidence_ids=tuple(sorted(set(read_ids))),
                      planning_ns=self._planning(ctx))

    def _planning(self, ctx: DecisionContext) -> int:
        return self._planning_ns

    def _choice(self, ctx: DecisionContext, options: List[_Option], chosen: _Option,
                excluded: Dict[str, str], probs: Dict[str, Fraction], reason: str,
                read_ids: Sequence[str]) -> Choice:
        macro = chosen.macro
        return Choice(
            chosen=chosen.option_id, steps=chosen.steps,
            menu=tuple(o.option_id for o in options), excluded=dict(excluded),
            probabilities=dict(probs), reason_code=reason, bucket=self.bucket(ctx.view),
            used_macro_id=macro["macro_id"] if macro is not None else None,
            macro_certificate_id=macro["certificate_id"] if macro is not None else None,
            visible_evidence_ids=tuple(sorted(set(read_ids))), planning_ns=self._planning(ctx))

    def _check_ctx(self, ctx: DecisionContext) -> None:
        if self._seq_id is not None and ctx.seq_id != self._seq_id:
            raise ValueError(f"context of sequence {ctx.seq_id} given to a router reset for "
                             f"{self._seq_id}; call reset_sequence first")
        if ctx.state_kind in ("closed", "stuck"):
            raise ValueError(f"no decision is taken in state kind {ctx.state_kind!r}")

    def _rng(self, ctx: DecisionContext) -> random.Random:
        return random.Random(derive_seed(self.router_seed, ctx.seq_id, ctx.view.task_id,
                                         ctx.attempt_no, ctx.step_index))

    def choose(self, ctx: DecisionContext) -> Choice:
        raise NotImplementedError

    def observe(self, feedback: Feedback, decisions: Sequence[Decision], *,
                decision_ns: int, applied_decision_ids: Optional[Iterable[str]] = None) -> bool:
        """Update from one feedback the simulator has just consumed through
        events.FeedbackLedger (exactly once). ``decisions`` are the Decision
        records named in feedback.decision_ids; ``applied_decision_ids`` are
        those whose step(s) entered the attempt's artifact (None: every named
        decision was applied). Return True if state changed. A0 and A1 ignore
        it (return False)."""
        return False

    def state_digest(self) -> str:
        """Hash of the learned state (for replay comparison)."""
        return sha256_hex({"arm": self.arm, "policy_version": self.policy_version,
                           "learned_state": None})


class ResetRouter(Router):
    """A0: same start state for every task. No history, no live-budget filter.
    Picks the lowest prior_rank eligible action (probability 1)."""

    arm = "A0"
    uses_budget = False

    def choose(self, ctx: DecisionContext) -> Choice:
        self._check_ctx(ctx)
        options, excluded, read_ids = self._options(ctx)
        if not options:
            return self._stop(ctx, excluded)
        best = options[0]
        probs = {best.option_id: Fraction(1)}
        return self._choice(ctx, options, best, excluded, probs, "prior_order", ())


class FixedLiveRouter(Router):
    """A1: frozen rule over the same visible history as A2 plus live state.
    score(a) = number of visible verified timely successes whose accepted
    artifact contains a step of a chosen at the same (bucket, state_kind)
    (the simulator passes only applied decisions in history_decisions, so a
    step that was tried and failed in a successful attempt earns no credit);
    filter actions whose CostModel estimate exceeds budget_remaining_ns, the
    time left to the grace horizon (deadline + late_grace_ns), not to the
    deadline; argmax score, tie -> prior_rank -> action_id. Never updates
    parameters."""

    arm = "A1"

    @staticmethod
    def visible_successes(ctx: DecisionContext) -> List[Feedback]:
        """History rows A1 may read: verified, timely, positive, writeback,
        effective at or before the decision. Deduplicated by event id."""
        seen = set()
        out = []
        for fb in sorted(ctx.history, key=lambda f: (f.effective_ns, f.event_id)):
            if fb.event_id in seen:
                continue
            if not (fb.writeback and fb.reward == 1 and fb.status == "proved"
                    and fb.timely is True and fb.stage == "validation"
                    and fb.effective_ns <= ctx.now_ns):
                continue
            seen.add(fb.event_id)
            out.append(fb)
        return out

    def scores(self, ctx: DecisionContext) -> Tuple[Dict[str, int], List[str]]:
        bucket = self.bucket(ctx.view)
        decisions = {d.decision_id: d for d in ctx.history_decisions}
        score: Dict[str, int] = {}
        read: List[str] = []
        for fb in self.visible_successes(ctx):
            read.append(fb.event_id)
            actions = set()
            for did in fb.decision_ids:
                d = decisions.get(did)
                if d is None or d.used_macro_id is not None or d.chosen == STOP_ACTION:
                    continue
                if d.bucket == bucket and d.state_kind == ctx.state_kind:
                    actions.add(d.chosen)
            for a in actions:
                score[a] = score.get(a, 0) + 1
        return score, read

    def choose(self, ctx: DecisionContext) -> Choice:
        self._check_ctx(ctx)
        options, excluded, _ = self._options(ctx)
        score, read = self.scores(ctx)
        if not options:
            return self._stop(ctx, excluded, read)
        best = min(options, key=lambda o: (-score.get(o.option_id, 0), o.rank, o.option_id))
        reason = "history_successes" if score.get(best.option_id, 0) > 0 else "prior_order"
        probs = {best.option_id: Fraction(1)}
        return self._choice(ctx, options, best, excluded, probs, reason, read)


class OnlineFixedMenuRouter(Router):
    """A2: Beta-Bernoulli per (bucket, state_kind, action), prior (1, 1).
    epsilon-greedy with epsilon from config (default 1/10): P(a) = (1 - eps) *
    [a = argmax mean] + eps / |menu|; ties by prior_rank then action_id; same
    live-budget filter as A1 (estimate > time left to the grace horizon
    deadline + late_grace_ns); STOP when nothing fits (safe fallback).

    Updates from feedback (credit only applied steps): reward 1 -> alpha += 1
    for every decision of that attempt whose step(s) entered the accepted
    artifact, beta += 1 for every decision whose step was tried and failed
    (not applied); reward 0 (rejected, inapplicable, timed out or late) ->
    beta += 1 for every decision; reward None (pending/cancelled/
    not_attempted/infra_error) -> no update. Each feedback event id is used
    once. Eval-phase feedback is not consumed (eval_feedback = 'frozen')."""

    arm = "A2"
    learns = True

    def _configure(self, routers: Mapping[str, Any]) -> None:
        cfg = routers.get("A2") or {}
        self.epsilon = Fraction(str(cfg.get("epsilon", "1/10")))
        if not (0 <= self.epsilon <= 1):
            raise ValueError("epsilon must lie in [0, 1]")
        self.prior_alpha = int(cfg.get("prior_alpha", 1))
        self.prior_beta = int(cfg.get("prior_beta", 1))
        if self.prior_alpha < 1 or self.prior_beta < 1:
            raise ValueError("Beta prior parameters must be >= 1")
        mode = cfg.get("eval_feedback", "frozen")
        if mode == "online":
            raise NotImplementedError("eval_feedback 'online' (the online held-out-feedback layer) "
                                      "is not implemented in this stage")
        if mode != "frozen":
            raise ValueError(f"unknown eval_feedback {mode!r}")
        self._reset_state()

    def _reset_state(self) -> None:
        # (bucket, state_kind, option) -> [successes, failures]; macros use ('*', '*', macro_id)
        self._counts: Dict[Tuple[str, str, str], List[int]] = {}
        self._contrib: Dict[Tuple[str, str, str], List[str]] = {}
        self._seen_feedback: set = set()
        self._frozen = False

    def reset_sequence(self, seq_id: str) -> None:
        super().reset_sequence(seq_id)
        self._reset_state()

    @property
    def frozen(self) -> bool:
        return self._frozen

    def freeze(self) -> None:
        """Phase boundary: no further updates (held-out never tunes the selector)."""
        self._frozen = True

    # -- posterior -------------------------------------------------------
    def _key(self, bucket: str, state_kind: str, option: _Option) -> Tuple[str, str, str]:
        if option.macro is not None:
            return (MACRO_KEY, MACRO_KEY, option.option_id)
        return (bucket, state_kind, option.option_id)

    def _prior(self, option: _Option) -> Tuple[int, int]:
        return self.prior_alpha, self.prior_beta

    def posterior(self, bucket: str, state_kind: str, option: _Option) -> Tuple[int, int]:
        a0, b0 = self._prior(option)
        s, f = self._counts.get(self._key(bucket, state_kind, option), (0, 0))
        return a0 + s, b0 + f

    def mean(self, bucket: str, state_kind: str, option: _Option) -> Fraction:
        a, b = self.posterior(bucket, state_kind, option)
        return Fraction(a, a + b)

    def distribution(self, ctx: DecisionContext, options: List[_Option]
                     ) -> Tuple[_Option, Dict[str, Fraction], List[str]]:
        bucket = self.bucket(ctx.view)
        greedy = min(options, key=lambda o: (-self.mean(bucket, ctx.state_kind, o), o.rank,
                                              o.option_id))
        n = len(options)
        probs = {o.option_id: (1 - self.epsilon) * int(o is greedy) + self.epsilon / n
                 for o in options}
        read: List[str] = []
        for o in options:
            read.extend(self._contrib.get(self._key(bucket, ctx.state_kind, o), ()))
        return greedy, probs, read

    def choose(self, ctx: DecisionContext) -> Choice:
        self._check_ctx(ctx)
        if ctx.view.phase == "eval" and not self._frozen:
            self.freeze()
        options, excluded, macro_read = self._options(ctx)
        if not options:
            return self._stop(ctx, excluded, macro_read)
        greedy, probs, read = self.distribution(ctx, options)
        rng = self._rng(ctx)
        chosen_id = sample_exact([o.option_id for o in options], probs, rng)
        chosen = next(o for o in options if o.option_id == chosen_id)
        if chosen is greedy:
            reason = "macro_exploit" if chosen.macro is not None else "exploit"
        else:
            reason = "explore"
        return self._choice(ctx, options, chosen, excluded, probs, reason,
                            list(read) + list(macro_read))

    def observe(self, feedback: Feedback, decisions: Sequence[Decision], *,
                decision_ns: int, applied_decision_ids: Optional[Iterable[str]] = None) -> bool:
        """One consumed feedback row. Credit only applied steps: with reward 1,
        a decision named in ``applied_decision_ids`` (its step(s) entered the
        accepted artifact) is a success and any other named decision (tried
        and failed, not applied) is a failure; with reward 0 every decision is
        a failure; reward None changes nothing. ``applied_decision_ids=None``
        means every named decision was applied."""
        if self._frozen or not feedback.writeback:
            return False
        if feedback.event_id in self._seen_feedback:
            return False
        assert_visible(feedback.effective_ns, decision_ns, f"feedback {feedback.event_id}")
        ids = set(feedback.decision_ids)
        for d in decisions:
            if d.decision_id not in ids:
                raise ValueError(f"decision {d.decision_id} is not named by feedback "
                                 f"{feedback.event_id}")
        applied = None if applied_decision_ids is None else frozenset(applied_decision_ids)
        if applied is not None and not applied <= ids:
            raise ValueError(f"applied decisions {sorted(applied - ids)} are not named by "
                             f"feedback {feedback.event_id}")
        self._seen_feedback.add(feedback.event_id)
        if feedback.reward is None:
            return False
        changed = False
        done = set()
        for d in sorted(decisions, key=lambda x: x.decision_id):
            if d.decision_id in done or d.chosen == STOP_ACTION:
                continue
            done.add(d.decision_id)
            success = feedback.reward == 1 and (applied is None or d.decision_id in applied)
            if d.used_macro_id is not None:
                key = (MACRO_KEY, MACRO_KEY, d.used_macro_id)
            else:
                key = (d.bucket, d.state_kind, d.chosen)
            self._counts.setdefault(key, [0, 0])[0 if success else 1] += 1
            self._contrib.setdefault(key, []).append(feedback.event_id)
            changed = True
        return changed

    def state_digest(self) -> str:
        table = sorted([list(k) + list(v) for k, v in self._counts.items()])
        return sha256_hex({"arm": self.arm, "policy_version": self.policy_version,
                           "prior": [self.prior_alpha, self.prior_beta],
                           "epsilon": f"{self.epsilon.numerator}/{self.epsilon.denominator}",
                           "counts": table})


class GrowLibraryRouter(OnlineFixedMenuRouter):
    """A3: A2 plus visible PublishedMacros whose precondition holds on the view.
    A macro arm's prior is (1 + gate passes, 1 + gate failures) from its
    gate_summary (training replay + dev only), shared across buckets; the
    choice of a macro expands to its instantiated steps and records
    used_macro_id and macro_certificate_id. Macro decisions follow the A2
    credit rule: a macro decision is applied only when every step of its
    expansion entered the artifact. The cost filter (base actions and
    macros) compares estimates with the time left to the grace horizon."""

    arm = "A3"

    def _configure(self, routers: Mapping[str, Any]) -> None:
        super()._configure(routers)
        cfg = routers.get("A3") or {}
        prior = cfg.get("macro_prior", "gate_counts")
        if prior != "gate_counts":
            raise ValueError(f"unsupported macro_prior {prior!r}")

    def _prior(self, option: _Option) -> Tuple[int, int]:
        if option.macro is None:
            return self.prior_alpha, self.prior_beta
        g = option.macro.get("gate_summary") or {}
        return (1 + int(g.get("train_pass", 0)) + int(g.get("dev_pass", 0)),
                1 + int(g.get("train_fail", 0)) + int(g.get("dev_fail", 0)))

    @staticmethod
    def _usable(macro: Mapping[str, Any], ctx: DecisionContext) -> bool:
        snap = ctx.library
        if macro.get("macro_id") not in tuple(getattr(snap, "macro_ids", ()) or ()):
            return False
        if int(macro.get("visible_ns", ctx.now_ns + 1)) > ctx.now_ns:
            return False
        version = int(getattr(snap, "index_version", 0))
        if int(macro.get("index_version", version + 1)) > version:
            return False
        revoked = macro.get("revoked_version")
        return revoked is None or revoked > version

    def _macro_options(self, ctx: DecisionContext) -> Tuple[List[_Option], Dict[str, str], List[str]]:
        options: List[_Option] = []
        excluded: Dict[str, str] = {}
        read: List[str] = []
        for macro in sorted(ctx.macros, key=lambda m: m["macro_id"]):
            mid = macro["macro_id"]
            if not self._usable(macro, ctx):
                excluded[mid] = "macro_not_usable"
                continue
            assert_visible(int(macro["visible_ns"]), ctx.now_ns, f"macro {mid}")
            read.extend([mid, macro["certificate_id"]])
            start = (macro.get("entry") or {}).get("start_state_kind", START_STATE_KIND)
            if start is not None and start != ctx.state_kind:
                excluded[mid] = "macro_not_usable"
                continue
            steps = instantiate_macro(macro, ctx.view, self.menu, self.binder)
            if steps is None:
                excluded[mid] = "precondition_failed"
                continue
            if (ctx.state_kind, mid) in ctx.tried_failed:
                excluded[mid] = "tried_failed"
                continue
            if ctx.cost_model is not None:
                est = ctx.cost_model.estimate_macro(tuple(s.action_id for s in steps),
                                                    ctx.view.statement_text,
                                                    dep_loaded=mid in ctx.loaded_deps)
                if est > ctx.budget_remaining_ns:
                    excluded[mid] = "over_budget"
                    continue
            first = steps[0].action_id
            ids = self.menu.ids(ctx.state_kind)
            rank = ids.index(first) if first in ids else len(ids)
            options.append(_Option(mid, steps, rank, macro))
        return options, excluded, read

    def _planning(self, ctx: DecisionContext) -> int:
        n_visible = sum(1 for m in ctx.macros if self._usable(m, ctx))
        return self._planning_ns + (self._macro_match_ns if n_visible else 0)


class MaskedMacroRouter(GrowLibraryRouter):
    """A4 extension point (not implemented in this stage): macro use masked or selection frozen."""

    arm = "A4"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError("arm A4 is an extension point reserved for a later stage")


_ROUTERS = {"A0": ResetRouter, "A1": FixedLiveRouter, "A2": OnlineFixedMenuRouter,
            "A3": GrowLibraryRouter}


def make_router(arm: str, menu: ActionMenu, config: Mapping[str, Any], router_seed: int,
                **kwargs: Any) -> Router:
    """Factory for A0-A3; A4/B0/B1/M0/M1 raise NotImplementedError."""
    if arm in RESERVED_ARMS:
        raise NotImplementedError(f"arm {arm} is an extension point reserved for a later stage")
    if arm not in _ROUTERS:
        raise ValueError(f"unknown arm {arm!r}")
    return _ROUTERS[arm](menu, config, router_seed, **kwargs)


# ---------------------------------------------------------------- offline support (T11 logging side)
def support_gaps(logged: Sequence[Mapping[str, Any]],
                 target: Callable[[Mapping[str, Any]], Mapping[str, Fraction]]) -> List[Tuple[str, str]]:
    """(decision_id, action) pairs where the target policy puts positive mass on
    an action whose logged selection probability is 0 or absent. A non-empty
    result means an off-policy estimate of the target is not identifiable from
    this log (for example a macro that did not exist when the log was written);
    callers must refuse the estimate, never extrapolate."""
    gaps: List[Tuple[str, str]] = []
    for rec in logged:
        logged_p = {a: parse_fraction(p) if isinstance(p, str) else Fraction(p)
                    for a, p in (rec.get("probabilities") or {}).items()}
        for action, p in sorted(target(rec).items()):
            if p > 0 and logged_p.get(action, Fraction(0)) == 0:
                gaps.append((rec.get("decision_id", ""), action))
    return gaps


# ---------------------------------------------------------------- stage fixed_library_online (0.2.0)
# New policy versions for live arms; the 0.1.0 classes above are unchanged.
# The engine gives every arm the same context: the options left after the
# grammar, the binder and the engine's within-task memory (tried_failed,
# dead_end), the frozen scorer's ranks and exact means over the full option
# set of the point, the per-option estimates, the queue wait, and the
# train-phase writeback feedback visible at the decision with the decisions
# it names and the checker's blame map. W's rank is the first tie-break.
LIVE_POLICY_VERSIONS = {"A0": "reset/0.2.0", "A1": "fixed-live/0.2.0",
                        "A2": "online-fixed-menu/0.2.0"}
REWARD_RULE = "judged_reward/0.1.0"
LIVE_BUDGET_FILTER = "estimate_plus_queue_vs_grace/0.2.0"
LIVE_ORDERS = ("w", "static", "prior")
LIVE_CREDITS = ("blamed_step", "all_decisions")
LIVE_REASON_CODES = ("w_order", "static_order", "prior_order", "history_successes", "exploit",
                     "explore", "safe_fallback_stop", "no_eligible")
FIXED_HISTORY_RULES = ("r1_a1", "r2_success_minus_failure", "r3_r2_w_ties")
_ORDER_REASON = {"w": "w_order", "static": "static_order", "prior": "prior_order"}


@dataclass(frozen=True)
class LiveDecisionContext:
    """What a live router sees at one decision; identical fields for every
    arm. ``budget_remaining_ns`` is the time left to the grace horizon,
    max(0, d_t + grace - now). ``options`` are the options left after the
    engine's exclusions, in menu order; ``w_rank`` (0 = best) and ``w_means``
    cover the scored set; ``feedback`` holds train-phase writeback rows with
    effective_ns <= now_ns, ``feedback_decisions`` the decisions they name
    and ``blamed`` the decision a checker blamed per feedback event id."""

    run_id: str
    seq_id: str
    view: TaskView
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
    feedback: Tuple[Feedback, ...]
    feedback_decisions: Tuple[Decision, ...]
    blamed: Dict[str, Optional[str]]
    phase: str


@dataclass(frozen=True)
class LiveVariant:
    """A2 variants and controls of the prediction. ``late``: the reward of a
    late accept (None, 0 or 1; declared None); ``credit``: who a reject
    charges ("blamed_step" or "all_decisions"); ``epsilon_eval``: the
    exploration rate in the eval phase; ``a1_late_success``: A1 counts late
    accepts as successes; ``order``: the first tie-break, the frozen scorer's
    rank ("w"), a static order ("static") or the menu's prior_rank
    ("prior")."""

    late: Optional[int] = None
    credit: str = "blamed_step"
    epsilon_eval: str = "0/1"
    a1_late_success: bool = False
    order: str = "w"
    name: str = "declared"


def a2_variants() -> Tuple[LiveVariant, ...]:
    """The 2 x 3 x 2 grid of A2 variants (late accept, reject credit,
    eval exploration); the declared rule is named "declared"."""
    out = []
    for late in (None, 0, 1):
        for credit in LIVE_CREDITS:
            for eps in ("0/1", "1/10"):
                declared = late is None and credit == "blamed_step" and eps == "0/1"
                name = "declared" if declared else \
                    f"late={'null' if late is None else late},credit={credit},eps_eval={eps}"
                out.append(LiveVariant(late=late, credit=credit, epsilon_eval=eps, name=name))
    return tuple(out)


CONTROL_VARIANTS = {"A0_static": ("A0", LiveVariant(order="static", name="A0_static")),
                    "A0_prior": ("A0", LiveVariant(order="prior", name="A0_prior")),
                    "A1_late_success": ("A1", LiveVariant(a1_late_success=True,
                                                          name="A1_late_success"))}


def judged_reward(status: str, timely: Optional[bool], late: Optional[int] = None
                  ) -> Optional[int]:
    """Rule judged_reward/0.1.0: 1 for a plan accepted by both checkers in
    time; 0 for a checker reject (a precheck refusal included); ``late``
    (declared None) for a late accept; None for everything else (timed_out,
    inapplicable, cancelled, infra_error, pending, not_attempted)."""
    if status == "proved":
        return 1 if timely is True else late
    if status == "kernel_reject":
        return 0
    return None


def _live_rank(menu: ActionMenu, variant: LiveVariant,
               static_order: Optional[Mapping[str, Tuple[str, ...]]],
               ctx: LiveDecisionContext, aid: str) -> Tuple[int, int, str]:
    """(first tie-break, prior_rank, action_id) of an option."""
    prior = menu.get(aid).rank(ctx.state_kind)
    if variant.order == "w":
        first = ctx.w_rank.get(aid, len(ctx.w_rank))
    elif variant.order == "static":
        order = tuple((static_order or {}).get(ctx.state_kind, ()))
        first = order.index(aid) if aid in order else len(order)
    else:
        first = prior
    return first, prior, aid


def _budget_split(ctx: LiveDecisionContext) -> Tuple[List[Step], Dict[str, str]]:
    """Rule estimate_plus_queue_vs_grace/0.2.0: an option whose estimate plus
    the expected queue wait exceeds the time left to the grace horizon is
    excluded as over_budget."""
    kept: List[Step] = []
    out: Dict[str, str] = {}
    for step in ctx.options:
        if step.action_id not in ctx.estimates_ns:
            raise ValueError(f"no estimate for option {step.action_id}")
        if ctx.estimates_ns[step.action_id] + ctx.queue_wait_ns > ctx.budget_remaining_ns:
            out[step.action_id] = "over_budget"
        else:
            kept.append(step)
    return kept, out


def _visible_rows(ctx: LiveDecisionContext) -> List[Feedback]:
    """Train-phase writeback rows effective at or before the decision, once
    per event id, in (effective_ns, event_id) order."""
    seen = set()
    out = []
    for fb in sorted(ctx.feedback, key=lambda f: (f.effective_ns, f.event_id)):
        if fb.event_id in seen or not fb.writeback or fb.effective_ns > ctx.now_ns:
            continue
        seen.add(fb.event_id)
        out.append(fb)
    return out


def _visible_counts(ctx: LiveDecisionContext, bucket: str, *, late: Optional[int] = None,
                    credit: str = "blamed_step") -> Tuple[Dict[str, List[int]], List[str]]:
    """(successes, failures) per action at (bucket, state kind) under the
    judged reward, from the visible rows; the event ids read."""
    decisions = {d.decision_id: d for d in ctx.feedback_decisions}
    counts: Dict[str, List[int]] = {}
    read: List[str] = []
    for fb in _visible_rows(ctx):
        reward = judged_reward(fb.status, fb.timely, late)
        if reward is None:
            continue
        read.append(fb.event_id)
        if reward == 1 or credit == "all_decisions":
            named = list(fb.decision_ids)
        else:
            blamed = ctx.blamed.get(fb.event_id)
            named = [blamed] if blamed in fb.decision_ids else []
        for did in dict.fromkeys(named):
            d = decisions.get(did)
            if d is None or d.chosen == STOP_ACTION or d.bucket != bucket \
                    or d.state_kind != ctx.state_kind:
                continue
            counts.setdefault(d.chosen, [0, 0])[0 if reward == 1 else 1] += 1
    return counts, read


class LiveRouter:
    """Base of the 0.2.0 live routers (stage fixed_library_online)."""

    arm: str = ""
    uses_budget: bool = True
    learns: bool = False

    def __init__(self, menu: ActionMenu, config: Mapping[str, Any], router_seed: int, *,
                 variant: LiveVariant = LiveVariant(),
                 static_order: Optional[Mapping[str, Tuple[str, ...]]] = None) -> None:
        if self.arm not in LIVE_POLICY_VERSIONS:
            raise NotImplementedError(f"arm {self.arm!r} has no live router in this stage")
        if isinstance(router_seed, bool) or not isinstance(router_seed, int) or router_seed < 0:
            raise ValueError("router_seed must be a non-negative int")
        if variant.order not in LIVE_ORDERS or variant.credit not in LIVE_CREDITS \
                or variant.late not in (None, 0, 1):
            raise ValueError(f"unknown live variant {variant!r}")
        eps_eval = Fraction(str(variant.epsilon_eval))
        if not 0 <= eps_eval <= 1:
            raise ValueError("epsilon_eval must lie in [0, 1]")
        if variant.order == "static" and not static_order:
            raise ValueError("the static order variant needs static_order")
        self.menu = menu
        self.router_seed = router_seed
        self.variant = variant
        self.epsilon_eval = eps_eval
        self.static_order = {k: tuple(v) for k, v in (static_order or {}).items()}
        routers = config.get("routers") if isinstance(config.get("routers"), Mapping) else config
        self.bucket_features: Tuple[str, ...] = tuple(routers.get("bucket_features") or ())
        self._seq_id: Optional[str] = None
        self._configure(routers)

    def _configure(self, routers: Mapping[str, Any]) -> None:
        pass

    @property
    def policy_version(self) -> str:
        return LIVE_POLICY_VERSIONS[self.arm]

    def reset_sequence(self, seq_id: str) -> None:
        self._seq_id = seq_id

    def bucket(self, view: TaskView) -> str:
        return bucket_key(view.features, self.bucket_features)

    def reward_for(self, status: str, timely: Optional[bool]) -> Optional[int]:
        """The reward this router's rule gives a feedback row."""
        return judged_reward(status, timely, self.variant.late)

    def _rank(self, ctx: LiveDecisionContext, aid: str) -> Tuple[int, int, str]:
        return _live_rank(self.menu, self.variant, self.static_order, ctx, aid)

    def _check(self, ctx: LiveDecisionContext) -> None:
        if self._seq_id is not None and ctx.seq_id != self._seq_id:
            raise ValueError(f"context of sequence {ctx.seq_id} given to a router reset for "
                             f"{self._seq_id}; call reset_sequence first")
        if ctx.state_kind in ("closed", "stuck"):
            raise ValueError(f"no decision is taken in state kind {ctx.state_kind!r}")

    def _eligible(self, ctx: LiveDecisionContext) -> Tuple[List[Step], Dict[str, str]]:
        excluded = dict(ctx.engine_excluded)
        if not self.uses_budget:
            return list(ctx.options), excluded
        kept, over = _budget_split(ctx)
        excluded.update(over)
        return kept, excluded

    def _choice(self, ctx: LiveDecisionContext, eligible: Sequence[Step], chosen: Optional[Step],
                excluded: Dict[str, str], probs: Dict[str, Fraction], reason: str,
                read: Sequence[str]) -> Choice:
        if chosen is None:
            reason = "safe_fallback_stop" if "over_budget" in excluded.values() else "no_eligible"
            return Choice(chosen=STOP_ACTION, steps=(), menu=(), excluded=dict(excluded),
                          probabilities={STOP_ACTION: Fraction(1)}, reason_code=reason,
                          bucket=self.bucket(ctx.view), used_macro_id=None,
                          macro_certificate_id=None,
                          visible_evidence_ids=tuple(sorted(set(read))), planning_ns=0)
        return Choice(chosen=chosen.action_id, steps=(chosen,),
                      menu=tuple(s.action_id for s in eligible), excluded=dict(excluded),
                      probabilities=dict(probs), reason_code=reason, bucket=self.bucket(ctx.view),
                      used_macro_id=None, macro_certificate_id=None,
                      visible_evidence_ids=tuple(sorted(set(read))), planning_ns=0)

    def choose(self, ctx: LiveDecisionContext) -> Choice:
        raise NotImplementedError

    def observe(self, feedback: Feedback, decisions: Sequence[Decision], *, decision_ns: int,
                blamed_decision_id: Optional[str]) -> bool:
        """A0 and A1 never update (False)."""
        return False

    def state_digest(self) -> str:
        return sha256_hex({"arm": self.arm, "policy_version": self.policy_version,
                           "variant": self.variant.name, "learned_state": None})


class ResetRouterV2(LiveRouter):
    """A0, reset/0.2.0: the top eligible option by the frozen scorer's rank
    (or the variant's order), probability 1. No history, no budget filter, no
    state across tasks."""

    arm = "A0"
    uses_budget = False

    def choose(self, ctx: LiveDecisionContext) -> Choice:
        self._check(ctx)
        eligible, excluded = self._eligible(ctx)
        if not eligible:
            return self._choice(ctx, eligible, None, excluded, {}, "", ())
        best = min(eligible, key=lambda s: self._rank(ctx, s.action_id))
        return self._choice(ctx, eligible, best, excluded, {best.action_id: Fraction(1)},
                            _ORDER_REASON[self.variant.order], ())


class FixedLiveRouterV2(LiveRouter):
    """A1, fixed-live/0.2.0: score(a) = the visible timely accepted plans
    that used a at the same (bucket, state kind) (late accepts too under the
    a1_late_success control); argmax score, ties by W rank, prior_rank,
    action_id; the budget filter; never updates; probability 1."""

    arm = "A1"

    def scores(self, ctx: LiveDecisionContext) -> Tuple[Dict[str, int], List[str]]:
        bucket = self.bucket(ctx.view)
        decisions = {d.decision_id: d for d in ctx.feedback_decisions}
        score: Dict[str, int] = {}
        read: List[str] = []
        for fb in _visible_rows(ctx):
            ok = fb.status == "proved" and (fb.timely is True or self.variant.a1_late_success)
            if not ok:
                continue
            read.append(fb.event_id)
            actions = set()
            for did in fb.decision_ids:
                d = decisions.get(did)
                if d is not None and d.chosen != STOP_ACTION and d.bucket == bucket \
                        and d.state_kind == ctx.state_kind:
                    actions.add(d.chosen)
            for a in actions:
                score[a] = score.get(a, 0) + 1
        return score, read

    def choose(self, ctx: LiveDecisionContext) -> Choice:
        self._check(ctx)
        eligible, excluded = self._eligible(ctx)
        score, read = self.scores(ctx)
        if not eligible:
            return self._choice(ctx, eligible, None, excluded, {}, "", read)
        best = min(eligible, key=lambda s: (-score.get(s.action_id, 0),)
                   + self._rank(ctx, s.action_id))
        reason = "history_successes" if score.get(best.action_id, 0) > 0 \
            else _ORDER_REASON[self.variant.order]
        return self._choice(ctx, eligible, best, excluded, {best.action_id: Fraction(1)},
                            reason, read)


class OnlineFixedMenuRouterV2(LiveRouter):
    """A2, online-fixed-menu/0.2.0: Beta-Bernoulli per (bucket, state kind,
    action), prior (prior_alpha, prior_beta); greedy = the highest posterior
    mean, ties by W rank, prior_rank, action_id; P(a) = (1 - eps) [a =
    greedy] + eps / |eligible| with eps = epsilon in the train phase and
    epsilon_eval (declared 0) in the eval phase, where the state is frozen at
    the first eval decision; the budget filter of A1; the draw uses
    random.Random(derive_seed(router_seed, seq_id, task_id, attempt_no,
    step_index)), so it does not depend on timing. Updates (rule
    judged_reward/0.1.0, each feedback event once): reward 1 -> alpha + 1 for
    every decision of the attempt; reward 0 -> beta + 1 for the blamed
    decision only (credit "blamed_step") or for every decision
    ("all_decisions"); reward None -> nothing."""

    arm = "A2"
    learns = True

    def _configure(self, routers: Mapping[str, Any]) -> None:
        cfg = routers.get("A2") or {}
        self.epsilon = Fraction(str(cfg.get("epsilon", "1/10")))
        if not 0 <= self.epsilon <= 1:
            raise ValueError("epsilon must lie in [0, 1]")
        self.prior_alpha = int(cfg.get("prior_alpha", 1))
        self.prior_beta = int(cfg.get("prior_beta", 1))
        if self.prior_alpha < 1 or self.prior_beta < 1:
            raise ValueError("Beta prior parameters must be >= 1")
        if cfg.get("eval_feedback", "frozen") != "frozen":
            raise ValueError("live A2 freezes at the first eval decision (eval_feedback 'frozen')")
        self._reset_state()

    def _reset_state(self) -> None:
        self._counts: Dict[Tuple[str, str, str], List[int]] = {}
        self._contrib: Dict[Tuple[str, str, str], List[str]] = {}
        self._seen_feedback: set = set()
        self._frozen = False

    def reset_sequence(self, seq_id: str) -> None:
        super().reset_sequence(seq_id)
        self._reset_state()

    @property
    def frozen(self) -> bool:
        return self._frozen

    def freeze(self) -> None:
        self._frozen = True

    def posterior(self, bucket: str, state_kind: str, aid: str) -> Tuple[int, int]:
        s, f = self._counts.get((bucket, state_kind, aid), (0, 0))
        return self.prior_alpha + s, self.prior_beta + f

    def mean(self, bucket: str, state_kind: str, aid: str) -> Fraction:
        a, b = self.posterior(bucket, state_kind, aid)
        return Fraction(a, a + b)

    def distribution(self, ctx: LiveDecisionContext, eligible: Sequence[Step]
                     ) -> Tuple[Step, Dict[str, Fraction], List[str]]:
        bucket = self.bucket(ctx.view)
        greedy = min(eligible, key=lambda s: (-self.mean(bucket, ctx.state_kind, s.action_id),)
                     + self._rank(ctx, s.action_id))
        eps = self.epsilon_eval if ctx.phase == "eval" else self.epsilon
        n = len(eligible)
        probs = {s.action_id: (1 - eps) * int(s is greedy) + eps / n for s in eligible}
        read: List[str] = []
        for s in eligible:
            read.extend(self._contrib.get((bucket, ctx.state_kind, s.action_id), ()))
        return greedy, probs, read

    def ab_table(self, ctx: LiveDecisionContext) -> Dict[str, Tuple[int, int]]:
        """(alpha, beta) per option of the point, for the decision log."""
        bucket = self.bucket(ctx.view)
        return {s.action_id: self.posterior(bucket, ctx.state_kind, s.action_id)
                for s in ctx.options}

    def choose(self, ctx: LiveDecisionContext) -> Choice:
        self._check(ctx)
        if ctx.phase == "eval" and not self._frozen:
            self.freeze()
        eligible, excluded = self._eligible(ctx)
        if not eligible:
            return self._choice(ctx, eligible, None, excluded, {}, "", ())
        greedy, probs, read = self.distribution(ctx, eligible)
        rng = random.Random(derive_seed(self.router_seed, ctx.seq_id, ctx.view.task_id,
                                        ctx.attempt_no, ctx.step_index))
        chosen_id = sample_exact([s.action_id for s in eligible], probs, rng)
        chosen = next(s for s in eligible if s.action_id == chosen_id)
        return self._choice(ctx, eligible, chosen, excluded, probs,
                            "exploit" if chosen is greedy else "explore", read)

    def observe(self, feedback: Feedback, decisions: Sequence[Decision], *, decision_ns: int,
                blamed_decision_id: Optional[str]) -> bool:
        """One feedback row, consumed once through events.FeedbackLedger, in
        the train phase only. ``decisions`` are the decisions the row names;
        ``blamed_decision_id`` is the decision whose step the checker blamed
        (None when no step was blamed)."""
        if self._frozen or not feedback.writeback or feedback.event_id in self._seen_feedback:
            return False
        assert_visible(feedback.effective_ns, decision_ns, f"feedback {feedback.event_id}")
        ids = set(feedback.decision_ids)
        for d in decisions:
            if d.decision_id not in ids:
                raise ValueError(f"decision {d.decision_id} is not named by feedback "
                                 f"{feedback.event_id}")
        if blamed_decision_id is not None and blamed_decision_id not in ids:
            raise ValueError(f"blamed decision {blamed_decision_id} is not named by feedback "
                             f"{feedback.event_id}")
        self._seen_feedback.add(feedback.event_id)
        reward = self.reward_for(feedback.status, feedback.timely)
        if reward is None:
            return False
        changed = False
        done = set()
        for d in sorted(decisions, key=lambda x: x.decision_id):
            if d.decision_id in done or d.chosen == STOP_ACTION:
                continue
            done.add(d.decision_id)
            if reward == 0 and self.variant.credit == "blamed_step" \
                    and d.decision_id != blamed_decision_id:
                continue
            key = (d.bucket, d.state_kind, d.chosen)
            self._counts.setdefault(key, [0, 0])[0 if reward == 1 else 1] += 1
            self._contrib.setdefault(key, []).append(feedback.event_id)
            changed = True
        return changed

    def state_digest(self) -> str:
        table = sorted([list(k) + list(v) for k, v in self._counts.items()])
        return sha256_hex({"arm": self.arm, "policy_version": self.policy_version,
                           "variant": self.variant.name,
                           "prior": [self.prior_alpha, self.prior_beta],
                           "epsilon": f"{self.epsilon.numerator}/{self.epsilon.denominator}",
                           "counts": table})


_LIVE_ROUTERS = {"A0": ResetRouterV2, "A1": FixedLiveRouterV2, "A2": OnlineFixedMenuRouterV2}


def make_live_router(arm: str, menu: ActionMenu, config: Mapping[str, Any], router_seed: int,
                     **kw: Any) -> LiveRouter:
    """Factory of the live arms A0-A2. A3 (reserved for stage
    verified_library_growth), A4, B0, B1, M0 and M1 raise NotImplementedError."""
    if arm == "A3" or arm in RESERVED_ARMS:
        raise NotImplementedError(f"arm {arm} has no live router in stage fixed_library_online")
    if arm not in _LIVE_ROUTERS:
        raise ValueError(f"unknown arm {arm!r}")
    return _LIVE_ROUTERS[arm](menu, config, router_seed, **kw)


def fixed_history_choice(rule: str, ctx: LiveDecisionContext, bucket_features: Sequence[str],
                         menu: Optional[ActionMenu] = None) -> str:
    """Rule family fixed_history/0.1.0 over the visible history of a logged
    context (the same rows, blame map and budget filter A2 used); returns the
    chosen action id, or STOP when nothing is eligible.

    * r1_a1: A1's rule (visible timely accepts; W rank, prior_rank, id ties);
    * r2_success_minus_failure: argmax (successes - blamed failures) under
      judged_reward/0.1.0; ties by prior_rank (menu given) then action_id;
    * r3_r2_w_ties: the same counts ordered by their Beta(1, 1) posterior
      mean, ties by W rank, prior_rank, action_id. This is A2's greedy rule
      with its prior, so r3 reproduces every greedy choice of A2 whose state
      was built from exactly these rows; it orders like r2 whenever no action
      has both successes and failures."""
    if rule not in FIXED_HISTORY_RULES:
        raise ValueError(f"unknown fixed-history rule {rule!r}")
    eligible, _over = _budget_split(ctx)
    if not eligible:
        return STOP_ACTION
    bucket = bucket_key(ctx.view.features, bucket_features)

    def prior(aid: str) -> int:
        return menu.get(aid).rank(ctx.state_kind) if menu is not None else 0

    def w(aid: str) -> int:
        return ctx.w_rank.get(aid, len(ctx.w_rank))

    if rule == "r1_a1":
        decisions = {d.decision_id: d for d in ctx.feedback_decisions}
        score: Dict[str, int] = {}
        for fb in _visible_rows(ctx):
            if fb.status != "proved" or fb.timely is not True:
                continue
            for a in {decisions[did].chosen for did in fb.decision_ids if did in decisions
                      and decisions[did].bucket == bucket
                      and decisions[did].state_kind == ctx.state_kind
                      and decisions[did].chosen != STOP_ACTION}:
                score[a] = score.get(a, 0) + 1
        return min(eligible, key=lambda s: (-score.get(s.action_id, 0), w(s.action_id),
                                            prior(s.action_id), s.action_id)).action_id
    counts, _read = _visible_counts(ctx, bucket)
    if rule == "r2_success_minus_failure":
        def diff(aid: str) -> int:
            s, f = counts.get(aid, (0, 0))
            return s - f
        return min(eligible, key=lambda s: (-diff(s.action_id), prior(s.action_id),
                                            s.action_id)).action_id

    def mean(aid: str) -> Fraction:
        s, f = counts.get(aid, (0, 0))
        return Fraction(1 + s, 2 + s + f)

    return min(eligible, key=lambda s: (-mean(s.action_id), w(s.action_id), prior(s.action_id),
                                        s.action_id)).action_id
