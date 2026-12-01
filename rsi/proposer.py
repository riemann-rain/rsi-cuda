"""Macro proposal from verified training traces, and the macro admission gate.
See docs/architecture.md, section 5.

Inputs are verified traces only: accepted task_proof certificates of split
'train' that are visible at proposal time. Held-out, diag and dev tasks never
enter proposal; dev tasks are used only by the gate. This module must not use
the hidden-material capability of rsi.theorem nor open hidden fixture folders
(a boundary test greps this file for those names).

A macro is (I, T, O, C, S):
  I entry: required visible features + every slot resolvable on the TaskView;
  T transform: >= 2 base steps with slot placeholders '?<slot>' in bindings;
  O exit: expected final state kind ('closed');
  C contract: verifier label, allowed axioms, allowlist version, must_close;
  S scope: env_fingerprint, min index version, revocation version (none).

The macro's admission certificate is produced by the verifier
(``SimVerifier.admission_certificate`` / ``LeanVerifier.admission_certificate``)
as the aggregate of its own accepted gate checks; this module only computes
its id (``admission_certificate_id``) for publication.

Everything here is deterministic (no model, no randomness). Outcomes produced
with these macros in stage ``fixture_fake_clock`` are simulated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .schema import (
    CERTIFICATE_LABELS, STOP_ACTION, Candidate, Certificate, PublishedMacro, SchemaError, Step,
    TaskView, assert_visible, sha256_hex, stable_id,
)
from .theorem import ActionMenu
from .verifier import ALLOWED_AXIOMS

PROPOSER_RULE_VERSION = "macro-proposer/0.1.0"
MACRO_GATE_RULE_VERSION = "macro-gate/0.1.0"

# Features that may enter a macro precondition.
ENTRY_FEATURES: Tuple[str, ...] = ("has_iterate", "has_prod", "has_mod", "has_zmod", "has_int")
# State kind of every fixture goal graph's start state (visible state vocabulary).
START_STATE_KIND = "open"
SLOT_PREFIX = "?"

# Candidate rejection codes returned by MacroProposer.screen (logged by callers).
PROPOSER_REJECT_CODES: Tuple[str, ...] = (
    "single_action",        # fewer than two distinct base actions
    "forbidden_action",     # contains a trust-trap / forbidden action
    "unknown_action",       # an action outside the fixed menu
    "no_slot",              # no explicit parameter slot (would be a concrete proof)
    "concrete_value",       # a binding value survived normalisation
    "not_closing",          # some supporting window does not end the proof
    "known",                # candidate id already proposed
    "subsumed",             # sub-window of an accepted longer fragment, same support
    "few_sources",          # fewer than min_sources distinct source groups
)

Pattern = Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...]
Binder = Callable[[Any, TaskView], Optional[Dict[str, Any]]]


class HeldoutLeak(RuntimeError):
    """A non-train trace reached the proposer (or a non-train/dev task the gate)."""


@dataclass(frozen=True)
class Trace:
    """A verified training trace (one accepted certificate)."""

    trace_id: str                     # = certificate_id
    task_id: str
    split: str                        # must be 'train'
    source_group: str
    steps: Tuple[Step, ...]
    features: Tuple[str, ...]
    view: TaskView
    visible_ns: int


@dataclass(frozen=True)
class Fragment:
    pattern: Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...]  # (action_id, normalised binding)
    trace_ids: Tuple[str, ...]
    source_groups: Tuple[str, ...]
    slots: Tuple[str, ...]


@dataclass(frozen=True)
class GateJob:
    candidate_id: str
    task_id: str
    split: str                        # 'train' (replay) or 'dev'
    steps: Tuple[Step, ...]
    # Gate-side metadata (not visible to routers): source group of a train job,
    # needed for the ">= 2 source groups among the passes" rule. None for dev.
    source_group: Optional[str] = None


@dataclass(frozen=True)
class GateDecision:
    candidate_id: str
    admitted: bool
    reason_code: str
    summary: Dict[str, int]           # train_pass, train_fail, dev_pass, dev_fail, dev_reject
    certificate_ids: Tuple[str, ...]


# ---------------------------------------------------------------- helpers
def _default_binder() -> Binder:
    from . import theorem
    return theorem.resolve_binding


def _section(config: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Accept either the full stage config or the named sub-section itself."""
    sub = config.get(name) if isinstance(config, Mapping) else None
    return sub if isinstance(sub, Mapping) else config


def _reason_map(config: Mapping[str, Any]) -> Optional[Mapping[str, str]]:
    section = _section(config, "proposer")
    if "reason_by_source" not in section:
        return None
    reasons = section["reason_by_source"]
    if not isinstance(reasons, Mapping) or not reasons or not all(
            isinstance(s, str) and s.strip() and isinstance(r, str) and r.strip()
            for s, r in reasons.items()):
        raise ValueError("reason_by_source must map source names to nonempty reason names")
    return dict(reasons)


def source_reason(source: str, reasons: Optional[Mapping[str, str]]) -> str:
    if reasons is None:
        return source
    if source not in reasons:
        raise ValueError(f"unmapped train source in reason_by_source: {source!r}")
    return reasons[source]


def _step_dict(step: Any) -> Dict[str, Any]:
    if isinstance(step, Step):
        return step.to_dict()
    if isinstance(step, Mapping):
        return dict(step)
    raise SchemaError(f"not a step: {step!r}")


def is_slot(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(SLOT_PREFIX) and len(value) > 1


def assert_train_only(traces: Sequence[Trace]) -> None:
    """Raise HeldoutLeak if any trace is not split 'train'."""
    for tr in traces:
        if tr.split != "train":
            raise HeldoutLeak(f"trace {tr.trace_id} of task {tr.task_id} has split {tr.split!r}")
        if tr.view.phase != "train":
            raise HeldoutLeak(f"trace {tr.trace_id} comes from phase {tr.view.phase!r}")
        if tr.view.task_id != tr.task_id:
            raise HeldoutLeak(f"trace {tr.trace_id}: view task differs from trace task")


def normalize_trace(trace: Trace) -> Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...]:
    """Replace every binding value by its slot placeholder '?<key>'; keep action ids."""
    out = []
    for step in trace.steps:
        d = _step_dict(step)
        binding = d.get("binding") or {}
        out.append((d["action_id"],
                    tuple(sorted((k, SLOT_PREFIX + k) for k in binding))))
    return tuple(out)


def _windows(pattern: Pattern, min_len: int, max_len: int):
    n = len(pattern)
    for length in range(min_len, max_len + 1):
        for start in range(0, n - length + 1):
            yield start, length, pattern[start:start + length]


def find_fragments(traces: Sequence[Trace], *, min_len: int = 2, max_len: int = 3,
                   min_sources: int = 2,
                   reason_by_source: Optional[Mapping[str, str]] = None) -> List[Fragment]:
    """Contiguous normalised step windows supported by traces from >= min_sources
    distinct source groups. Order: longer first, then more sources, then more
    traces, then lexicographic pattern."""
    if min_len < 2 or max_len < min_len:
        raise ValueError("need 2 <= min_len <= max_len")
    assert_train_only(traces)
    support: Dict[Pattern, Dict[str, str]] = {}      # pattern -> {trace_id: source_group}
    reason = {tr.source_group: source_reason(tr.source_group, reason_by_source) for tr in traces}
    for tr in sorted(traces, key=lambda t: t.trace_id):
        for _start, _length, win in _windows(normalize_trace(tr), min_len, max_len):
            support.setdefault(win, {})[tr.trace_id] = tr.source_group
    frags = []
    for pat, by_trace in support.items():
        sources = tuple(sorted(set(by_trace.values())))
        if len({reason[s] for s in sources}) < min_sources:
            continue
        slots = tuple(sorted({k for _a, b in pat for k, _v in b}))
        frags.append(Fragment(pattern=pat, trace_ids=tuple(sorted(by_trace)),
                              source_groups=sources, slots=slots))
    frags.sort(key=lambda f: (-len(f.pattern), -len({reason[s] for s in f.source_groups}),
                              -len(f.trace_ids), f.pattern))
    return frags


def _occurrences(pattern: Pattern, trace: Trace) -> List[int]:
    norm = normalize_trace(trace)
    n = len(pattern)
    return [i for i in range(len(norm) - n + 1) if norm[i:i + n] == pattern]


def _is_subwindow(small: Pattern, big: Pattern) -> bool:
    n = len(small)
    return n < len(big) and any(big[i:i + n] == small for i in range(len(big) - n + 1))


def macro_precondition(macro: Mapping[str, Any], view: TaskView, menu: ActionMenu,
                       binder: Binder) -> bool:
    """I holds: required features present, every action known and allowed, and
    every slot of every step resolvable from the visible statement."""
    return instantiate_macro(macro, view, menu, binder) is not None


def instantiate_macro(macro: Mapping[str, Any], view: TaskView, menu: ActionMenu,
                      binder: Binder) -> Optional[Tuple[Step, ...]]:
    """Concrete steps for ``view`` or None when I fails. A PublishedMacro dict
    (has 'macro_id') yields steps carrying macro_id / macro_step_index; a
    Candidate dict (gate replay before publication) yields plain base steps."""
    entry = macro.get("entry") or {}
    required = tuple(entry.get("required_features") or ())
    if not set(required) <= set(view.features):
        return None
    macro_id = macro.get("macro_id")
    steps: List[Step] = []
    for idx, tmpl in enumerate(macro.get("transform") or ()):
        t = _step_dict(tmpl)
        try:
            spec = menu.get(t["action_id"])
        except (KeyError, ValueError, LookupError):
            return None
        if getattr(spec, "forbidden", False):
            return None
        template_binding = t.get("binding") or {}
        resolved: Optional[Dict[str, Any]] = {}
        if template_binding:
            resolved = binder(spec, view)
            if resolved is None:
                return None
        binding: Dict[str, Any] = {}
        for key in sorted(template_binding):
            val = template_binding[key]
            if not is_slot(val):
                return None                      # constants never survive (no concrete proof)
            slot = val[len(SLOT_PREFIX):]
            if resolved.get(slot) is None:
                return None
            binding[key] = resolved[slot]
        step = Step(action_id=t["action_id"], binding=binding,
                    macro_id=macro_id if macro_id else None,
                    macro_step_index=idx if macro_id else None)
        step.validate()
        steps.append(step)
    if len(steps) < 2:
        return None
    return tuple(steps)


# ---------------------------------------------------------------- proposer
class MacroProposer:
    """Deterministic proposer (no model). One candidate per new fragment."""

    def __init__(self, menu: ActionMenu, config: Mapping[str, Any], env_fingerprint: str,
                 *, binder: Optional[Binder] = None) -> None:
        cfg = _section(config, "proposer")
        self.menu = menu
        self.env_fingerprint = env_fingerprint
        self.reason_by_source = _reason_map(config)
        self.min_len = int(cfg.get("min_len", 2))
        self.max_len = int(cfg.get("max_len", 3))
        self.min_sources = int(cfg.get("min_sources", 2))
        if self.min_sources < 2:
            raise ValueError("macro proposal needs traces from at least two source groups")
        verification = config.get("verification") if isinstance(config, Mapping) else None
        self.verifier_label = (verification or {}).get("evidence_label", "sim_check")
        if self.verifier_label not in CERTIFICATE_LABELS:
            raise ValueError(f"not a checker label: {self.verifier_label!r}")
        self.binder: Binder = binder or _default_binder()
        self.last_rejections: List[Tuple[str, str]] = []   # (candidate_id, reject code)

    # -- screening -------------------------------------------------------
    def _screen(self, frag: Fragment, traces_by_id: Mapping[str, Trace]) -> Optional[str]:
        actions = [a for a, _b in frag.pattern]
        if len(set(actions)) < 2:
            return "single_action"
        for a in actions:
            try:
                spec = self.menu.get(a)
            except (KeyError, ValueError, LookupError):
                return "unknown_action"
            if getattr(spec, "forbidden", False) or a == STOP_ACTION:
                return "forbidden_action"
        if not frag.slots:
            return "no_slot"
        for _a, b in frag.pattern:
            for k, v in b:
                if v != SLOT_PREFIX + k:
                    return "concrete_value"
        # O: every supporting occurrence must end the (accepted, closed) trace;
        # the stage-1 gate can only certify closed proofs.
        for tid in frag.trace_ids:
            tr = traces_by_id[tid]
            ends = [i + len(frag.pattern) for i in _occurrences(frag.pattern, tr)]
            if len(tr.steps) not in ends:
                return "not_closing"
        return None

    def _start_state_kind(self, frag: Fragment, traces_by_id: Mapping[str, Trace]) -> Optional[str]:
        for tid in frag.trace_ids:
            tr = traces_by_id[tid]
            if (len(tr.steps) - len(frag.pattern)) != 0:
                return None
        return START_STATE_KIND

    def _est_cost(self, frag: Fragment) -> int:
        return sum(int(getattr(self.menu.get(a), "est_cost_ns", 0)) for a, _b in frag.pattern)

    # -- proposal --------------------------------------------------------
    def propose(self, traces: Sequence[Trace], *, now_ns: int,
                known: Sequence[str] = (), index_version: int = 0) -> List[Candidate]:
        """Rejects fragments that are a single base action, contain a forbidden
        action, have no slot, or equal a full concrete training artifact
        before abstraction. candidate_id = stable_id('cand', pattern)."""
        assert_train_only(traces)
        for tr in traces:
            assert_visible(tr.visible_ns, now_ns, f"trace {tr.trace_id}")
        traces_by_id = {tr.trace_id: tr for tr in traces}
        if len(traces_by_id) != len(traces):
            raise ValueError("duplicate trace ids")
        frags = find_fragments(traces, min_len=self.min_len, max_len=self.max_len,
                               min_sources=self.min_sources, reason_by_source=self.reason_by_source)
        known_set = set(known)
        accepted: List[Fragment] = []
        out: List[Candidate] = []
        self.last_rejections = []
        for frag in frags:
            cid = stable_id("cand", frag.pattern)
            code = self._screen(frag, traces_by_id)
            if code is None and any(_is_subwindow(frag.pattern, big.pattern)
                                    and set(frag.trace_ids) <= set(big.trace_ids)
                                    for big in accepted):
                code = "subsumed"
            if code is None:
                # a screened fragment subsumes its sub-windows even when it is
                # already known from an earlier proposal round
                accepted.append(frag)
                if cid in known_set:
                    code = "known"
            if code is not None:
                self.last_rejections.append((cid, code))
                continue
            known_set.add(cid)
            feats = None
            for tid in frag.trace_ids:
                f = set(traces_by_id[tid].features) & set(ENTRY_FEATURES)
                feats = f if feats is None else feats & f
            transform = tuple(
                Step(action_id=a, binding={k: v for k, v in b}).to_dict() for a, b in frag.pattern)
            cand = Candidate(
                candidate_id=cid,
                kind="macro",
                parent_trace_ids=frag.trace_ids,
                source_groups=frag.source_groups,
                entry={"required_features": sorted(feats or ()),
                       "slots": list(frag.slots),
                       "all_slots_resolvable": True,
                       "start_state_kind": self._start_state_kind(frag, traces_by_id)},
                transform=transform,
                exit={"state_kind": "closed"},
                contract={"verifier_label": self.verifier_label, "must_close": True,
                          "allowed_axioms": list(ALLOWED_AXIOMS),
                          "allowlist_version": self.menu.version},
                scope={"env_fingerprint": self.env_fingerprint,
                       "min_index_version": int(index_version) + 1,
                       "revoked_version": None},
                slots=frag.slots,
                rule_version=PROPOSER_RULE_VERSION,
                dependency_ids=frag.trace_ids,
                est_cost_ns=self._est_cost(frag),
                created_ns=now_ns,
                status="proposed",
            )
            cand.validate()
            out.append(cand)
        return out

    def precondition(self, macro: Mapping[str, Any], view: TaskView) -> bool:
        """I holds: required features present and all slots resolvable."""
        return macro_precondition(macro, view, self.menu, self.binder)

    def instantiate(self, macro: Mapping[str, Any], view: TaskView) -> Optional[Tuple[Step, ...]]:
        """Concrete steps (macro_id, macro_step_index set) or None if I fails."""
        return instantiate_macro(macro, view, self.menu, self.binder)


# ---------------------------------------------------------------- gate
class MacroGate:
    """Admission gate on training replay and dev only (never heldout/diag).

    Admit iff: train_pass >= min_train_pass on train tasks where I holds, with
    train tasks from >= 2 source groups among the passes; dev_pass >= min_dev_pass;
    dev_reject == 0 (no kernel_reject on dev). Gate checks run as verifier jobs
    (they cost verifier time) and produce certificates with subject 'macro_gate'
    and writeback=False feedback (witness results never update routers, T13)."""

    def __init__(self, config: Mapping[str, Any]) -> None:
        cfg = _section(config, "macro_gate")
        self.reason_by_source = _reason_map(config)
        self.min_train_pass = int(cfg.get("min_train_pass", 2))
        self.min_train_sources = int(cfg.get("min_train_sources", 2))
        self.min_dev_pass = int(cfg.get("min_dev_pass", 1))
        self.max_dev_reject = int(cfg.get("max_dev_reject", 0))
        if self.min_train_sources < 2:
            raise ValueError("the gate needs passes from at least two source groups")

    def plan_jobs(self, candidate: Candidate, train_views: Sequence[Tuple[TaskView, str]],
                  dev_views: Sequence[TaskView], proposer: MacroProposer) -> List[GateJob]:
        """train_views pairs each view with its source_group (gate-side metadata)."""
        cdict = candidate.to_dict()
        jobs: List[GateJob] = []
        for view, source_group in sorted(train_views, key=lambda p: p[0].task_id):
            if view.phase != "train":
                raise HeldoutLeak(f"gate train job on {view.task_id} from phase {view.phase!r}")
            steps = proposer.instantiate(cdict, view)
            if steps is not None:
                jobs.append(GateJob(candidate.candidate_id, view.task_id, "train", steps,
                                    source_group))
        for view in sorted(dev_views, key=lambda v: v.task_id):
            if view.phase == "eval":
                raise HeldoutLeak(f"gate dev job on {view.task_id} from the eval phase")
            steps = proposer.instantiate(cdict, view)
            if steps is not None:
                jobs.append(GateJob(candidate.candidate_id, view.task_id, "dev", steps, None))
        return jobs

    def decide(self, candidate: Candidate, results: Sequence[Tuple[GateJob, Certificate]]) -> GateDecision:
        s = {"train_pass": 0, "train_fail": 0, "dev_pass": 0, "dev_fail": 0, "dev_reject": 0}
        pass_sources = set()
        cert_ids = []
        seen_tasks = set()
        for job, cert in results:
            if job.candidate_id != candidate.candidate_id:
                raise ValueError("gate result for another candidate")
            if job.split not in ("train", "dev"):
                raise HeldoutLeak(f"gate job on split {job.split!r}")
            if cert.subject != "macro_gate" or cert.task_id != job.task_id:
                raise ValueError("gate certificate does not match its job")
            if job.task_id in seen_tasks:
                raise ValueError(f"duplicate gate result for {job.task_id}")
            seen_tasks.add(job.task_id)
            cert_ids.append(cert.certificate_id)
            ok = cert.kernel_verdict == "accept"
            if job.split == "train":
                s["train_pass" if ok else "train_fail"] += 1
                if ok and job.source_group is not None:
                    pass_sources.add(source_reason(job.source_group, self.reason_by_source))
            else:
                s["dev_pass" if ok else "dev_fail"] += 1
                if cert.kernel_verdict == "reject":
                    s["dev_reject"] += 1
        if self.reason_by_source is not None:
            s["independent_train_pass_sources"] = len(pass_sources)
        if s["train_pass"] < self.min_train_pass:
            reason = "train_pass_below_min"
        elif len(pass_sources) < self.min_train_sources:
            reason = "train_sources_below_min"
        elif s["dev_pass"] < self.min_dev_pass:
            reason = "dev_pass_below_min"
        elif s["dev_reject"] > self.max_dev_reject:
            reason = "dev_reject"
        else:
            reason = "admitted"
        return GateDecision(candidate_id=candidate.candidate_id, admitted=reason == "admitted",
                            reason_code=reason, summary=s,
                            certificate_ids=tuple(sorted(set(cert_ids))))


# ---------------------------------------------------------------- admission / publication
def admission_artifact_hash(candidate: Candidate) -> str:
    """artifact_hash of a macro admission certificate = sha256 of the transform."""
    return sha256_hex([_step_dict(s) for s in candidate.transform])


def admission_certificate_id(candidate: Candidate, env_fingerprint: str) -> str:
    """Id of the macro's admission certificate: stable_id('cert', label,
    'macro_gate', admission_artifact_hash, None, env), label = the verifier
    named in the candidate's contract. The certificate itself is built only by
    that verifier (``admission_certificate`` on SimVerifier / LeanVerifier),
    from its own accepted gate certificates; there is no second
    implementation here."""
    label = candidate.contract["verifier_label"]
    return stable_id("cert", label, "macro_gate", admission_artifact_hash(candidate), None,
                     env_fingerprint)


def publish(candidate: Candidate, decision: GateDecision, *, index_version: int,
            persist_ns: int, visible_ns: int, env_fingerprint: str) -> PublishedMacro:
    """Build the PublishedMacro; macro_id = stable_id('mac', candidate_id,
    env_fingerprint); certificate_id = the macro's own admission certificate."""
    if not decision.admitted:
        raise ValueError(f"candidate {candidate.candidate_id} was not admitted "
                         f"({decision.reason_code}); rejected candidates are never routable")
    if decision.candidate_id != candidate.candidate_id:
        raise ValueError("gate decision belongs to another candidate")
    if candidate.scope.get("env_fingerprint") != env_fingerprint:
        raise ValueError("candidate scope environment differs from the publishing environment")
    cert_id = admission_certificate_id(candidate, env_fingerprint)
    macro = PublishedMacro(
        macro_id=stable_id("mac", candidate.candidate_id, env_fingerprint),
        candidate_id=candidate.candidate_id,
        certificate_id=cert_id,
        evidence_ids=tuple(sorted(set(decision.certificate_ids) | {cert_id})),
        origin_trace_ids=tuple(candidate.parent_trace_ids),
        source_groups=tuple(candidate.source_groups),
        entry=dict(candidate.entry),
        transform=tuple(dict(s) for s in candidate.transform),
        exit=dict(candidate.exit),
        contract=dict(candidate.contract),
        scope=dict(candidate.scope),
        slots=tuple(candidate.slots),
        index_version=index_version,
        persist_ns=persist_ns,
        visible_ns=visible_ns,
        revoked_version=None,
        last_verified_ns=persist_ns,
        env_fingerprint=env_fingerprint,
        gate_summary=dict(decision.summary),
    )
    macro.validate()
    return macro


# ---------------------------------------------------------------- macro use statistics (T16 input)
# Kinds of an accepted macro use (one accepted task certificate carrying the
# macro id). Only 'cross_task' counts toward the cross_task_learning flag.
MACRO_USE_KINDS: Tuple[str, ...] = (
    "cross_task",     # split heldout, source group not among the origin tasks' source groups
    "same_source",    # a diag_same_source variant, or a task of an origin source group
    "in_split",       # a train or dev task from another source group (in-split reuse)
    "origin_task",    # one of the macro's own origin tasks
    "unlabelled",     # no catalog row, or the origin tasks could not be resolved
)


def macro_use_kind(task_id: Optional[str], macro: Mapping[str, Any],
                   certificates_by_id: Mapping[str, Mapping[str, Any]],
                   catalog: Optional[Mapping[str, Mapping[str, Any]]]) -> str:
    """Kind (MACRO_USE_KINDS) of one accepted use of ``macro`` on ``task_id``.

    The origin tasks are found through the macro's origin certificates (their
    task ids, from ``certificates_by_id`` of the same sequence), never by
    comparing certificate ids with the use. Split and source group come from
    the fixture catalog, joined after the run (routers never see them)."""
    if catalog is None or not task_id:
        return "unlabelled"
    origin_tasks: List[str] = []
    for oid in macro.get("origin_trace_ids") or ():
        oc = certificates_by_id.get(oid)
        if oc is None or not oc.get("task_id") or oc["task_id"] not in catalog:
            return "unlabelled"
        origin_tasks.append(oc["task_id"])
    row = catalog.get(task_id)
    if not origin_tasks or row is None:
        return "unlabelled"
    split, source = row.get("split"), row.get("source_group")
    if not split or not source:
        return "unlabelled"
    if task_id in origin_tasks:
        return "origin_task"
    origin_sources = {catalog[t].get("source_group") for t in origin_tasks}
    if split == "heldout" and source not in origin_sources:
        return "cross_task"
    if split == "diag_same_source" or source in origin_sources:
        return "same_source"
    return "in_split"


def macro_use_summary(macros: Sequence[Mapping[str, Any]],
                      decisions: Sequence[Mapping[str, Any]],
                      certificates: Sequence[Mapping[str, Any]] = (), *,
                      catalog: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, Any]:
    """Counts for the summary's macro table and the T16 flag input (records
    of one sequence).

    A published macro that is never invoked on a later task is a one-off
    extraction: it may be counted, but ``cross_task_learning`` stays
    'not_reportable'. It becomes 'reportable_simulated' only when an accepted
    task certificate carrying the macro's id is a 'cross_task' use: its task
    is in split 'heldout' and its source group is not among the source groups
    of the macro's origin tasks. Same-source uses (diag variants, tasks of an
    origin source group) and in-split reuse on train tasks are counted on
    their own lines and never set the flag. Without ``catalog`` (task_id ->
    row with 'split' and 'source_group') no use can be classified and the
    flag stays 'not_reportable'. The label stays simulated in stage 1."""
    by_id = {m["macro_id"]: m for m in macros}
    certs_by_id: Dict[str, Mapping[str, Any]] = {}
    for c in certificates:
        if c.get("certificate_id"):
            certs_by_id.setdefault(c["certificate_id"], c)
    invoked = [d for d in decisions if d.get("used_macro_id") in by_id
               and d.get("decision_ns", 0) >= by_id[d["used_macro_id"]]["visible_ns"]]
    accepted = [c for c in certificates
                if c.get("used_macro_id") in by_id and c.get("kernel_verdict") == "accept"
                and c.get("subject") == "task_proof"]
    kinds = {k: 0 for k in MACRO_USE_KINDS}
    for c in accepted:
        kinds[macro_use_kind(c.get("task_id"), by_id[c["used_macro_id"]], certs_by_id,
                             catalog)] += 1
    tasks = sorted({d["task_id"] for d in invoked})
    return {
        "label": "simulated",
        "published": len(by_id),
        "invocation_decisions": len(invoked),
        "invoked_tasks": len(tasks),
        "accepted_invocations": len(accepted),
        "accepted_by_kind": kinds,
        "cross_task_learning": "reportable_simulated" if kinds["cross_task"] else "not_reportable",
    }
