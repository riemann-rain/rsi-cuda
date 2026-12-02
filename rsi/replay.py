"""Controllable clocks, the deterministic discrete-event simulator, arm runs,
crash/resume and offline replay of run logs. See docs/architecture.md,
sections 4 and 8.

The simulator is the only place where (simulated) time passes. It drives the
router (rsi.router), the stage-1 checker (rsi.verifier.SimVerifier), the
macro proposer and gate (rsi.proposer, arm A3 only), and writes every record
through rsi.events. Every certificate, including the aggregate admission
certificate of a macro, is produced by the verifier; the simulator never
builds or edits one. Determinism: a run is a pure function of (config,
fixtures, arrival manifest, seeds, arm, layout, crash point); host facts are
written to host.json only.

Every outcome produced here is simulated (fixture goal graphs, fake clock,
stage-1 checker); records carry simulated evidence labels and no outcome is
a project result.

Timing semantics:
* time is integer ns on a FakeClock that starts at 0 per sequence;
* same-time events run in the order COMPLETION < COMMIT < DEADLINE <
  ARRIVAL < DISPATCH, so a check finishing exactly at d_t is timely;
* y_t is fixed at d_t (accept with c_t <= d_t); work may continue until the
  grace horizon h_t = d_t + late_grace_ns; verifier jobs are never stopped by
  deadlines; index visibility (commit + index_delay_ns) is recorded
  separately and never charged to the deadline;
* the live budget given to routers and recorded in
  Decision.budget_remaining_ns is the time left to the grace horizon,
  max(0, h_t - now), not the time left to the deadline;
* a stopped attempt is ``cancelled`` (explicit policy: cancel_after_ns, run
  horizon, unsubscribed job) or ``timed_out`` (grace horizon while running,
  verifier time limit while pending); a never-started attempt is
  ``not_attempted``; a job still running at the run horizon leaves its
  attempt ``pending``. Cancelled, pending and not_attempted feedback carries
  reward null (censored), never a zero.
"""

from __future__ import annotations

import dataclasses
import heapq
import json
import platform
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import schema as S
from .events import RUN_FILES, IndexSnapshot
from .resource import (NOT_MEASURED, RESOURCE_COMPONENTS, RESOURCE_STATUS, ColdHotCache,
                       CostConfig, CostModel, DurationModel, PhysicalLayout, ResourceMeter,
                       Subscriber, VerifierPool, WorkerPool)
from .schema import RunManifest, TaskArrival

# Same-time processing order on the fake clock (lower first). Completions at
# t are processed before deadlines at t, so c_t <= d_t counts as timely.
PRIORITY_COMPLETION = 0     # step end, validation finish
PRIORITY_COMMIT = 1         # evidence_committed, index visibility, feedback effective
PRIORITY_DEADLINE = 2       # task_deadline, cancel_after
PRIORITY_ARRIVAL = 3        # task_arrived (+ admission)
PRIORITY_DISPATCH = 4       # start queued attempts / verify jobs on free slots

SIM_REPORT_FILE = "simulation.json"     # deterministic run-side report (not hashed)
CONFIG_COPY_FILE = "config.json"        # frozen copy of the config, used by resume()
HASHED_FILES: Tuple[str, ...] = ("events", "decisions", "attempts", "feedback",
                                 "certificates", "library")
JSONL_FILES: Tuple[str, ...] = HASHED_FILES + ("artifacts",)
# RecordStore key field per file. Certificates are keyed by the producing job
# (validation_id) or admission (adm-...), because certificate_id carries no
# sequence and the same artifact may be checked again in a later sequence.
STORE_KEYS: Dict[str, str] = {
    "decisions": "decision_id", "attempts": "attempt_id", "feedback": "event_id",
    "certificates": "cert_key", "artifacts": "artifact_hash", "library": "key",
}
CONSUMING_ARMS = frozenset({"A2", "A3"})   # arms that consume feedback (A0/A1 never do)
ADMISSION_POLICY_VERSION = "admission/0.1.0"
ENV_DEPENDENCY = "env"
STATE_CLOSED = "closed"
STATE_STUCK = "stuck"
LIVE_STATES = ("created", "queued", "running", "pending")


class SimulatedCrash(RuntimeError):
    """Raised at an injected CrashPoint (T04)."""


class ReplayError(RuntimeError):
    """A log violates an invariant during replay."""


class FakeClock:
    """Deterministic integer-ns clock; only advances, never reads the host."""

    domain = "fake"

    def __init__(self, start_ns: int = 0) -> None:
        self._now = S.check_ns(start_ns, "start_ns")

    def now_ns(self) -> int:
        return self._now

    def advance_to(self, t_ns: int) -> None:
        """Raise ValueError when t_ns < now (time never moves backwards)."""
        if isinstance(t_ns, bool) or not isinstance(t_ns, int):
            raise ValueError(f"time must be an int ns value, got {t_ns!r}")
        if t_ns < self._now:
            raise ValueError(f"fake clock cannot move backwards: {t_ns} < {self._now}")
        self._now = t_ns


class MonotonicClock:
    """time.monotonic_ns() relative to construction. Stage 2 only; values from
    this clock never enter hashed records in stage 1."""

    domain = "monotonic"

    def __init__(self) -> None:
        self._start = time.monotonic_ns()

    def now_ns(self) -> int:
        return time.monotonic_ns() - self._start


class EventQueue:
    """Heap of (time_ns, priority, tie_seq, item); tie_seq is an insertion counter."""

    def __init__(self) -> None:
        self._heap: List[Tuple[int, int, int, Any]] = []
        self._tie = 0

    def push(self, time_ns: int, priority: int, item: Any) -> None:
        S.check_ns(time_ns, "time_ns")
        if priority not in (PRIORITY_COMPLETION, PRIORITY_COMMIT, PRIORITY_DEADLINE,
                            PRIORITY_ARRIVAL, PRIORITY_DISPATCH):
            raise ValueError(f"unknown priority {priority!r}")
        heapq.heappush(self._heap, (time_ns, priority, self._tie, item))
        self._tie += 1

    def pop(self) -> Tuple[int, int, Any]:
        t, prio, _, item = heapq.heappop(self._heap)
        return t, prio, item

    def peek_time(self) -> Optional[int]:
        return self._heap[0][0] if self._heap else None

    def __len__(self) -> int:
        return len(self._heap)


@dataclass(frozen=True)
class CrashPoint:
    """Crash after the nth (1-based) event of this kind is durably written."""

    event_type: str
    nth: int = 1

    def __post_init__(self) -> None:
        S.check_in(self.event_type, S.EVENT_KINDS, "crash event_type")
        if isinstance(self.nth, bool) or not isinstance(self.nth, int) or self.nth < 1:
            raise ValueError("crash nth must be a positive int")

    @classmethod
    def parse(cls, text: str) -> "CrashPoint":
        """'TYPE:N' as used by ``run-arm --crash-after``."""
        kind, _, n = text.partition(":")
        return cls(kind, int(n) if n else 1)


@dataclass
class SequenceResult:
    seq_id: str
    closed_tasks: int
    end_ns: int
    boundary_state_digest: Optional[str] = None   # router state at the train/eval boundary
    end_state_digest: Optional[str] = None        # router state at sequence end
    cache: Dict[str, int] = field(default_factory=dict)


@dataclass
class RunResult:
    run_dir: Path
    manifest_hash: str
    hashes: Dict[str, str]
    sequences: List[SequenceResult] = field(default_factory=list)


@dataclass
class SimDeps:
    """Collaborating modules. Default: the real rsi modules. Tests may inject
    small synthetic stand-ins with the same API (never used in real runs)."""

    manifest: Any
    events: Any
    theorem: Any
    verifier: Any
    router: Any
    proposer: Any

    @classmethod
    def default(cls) -> "SimDeps":
        from . import events, manifest, proposer, router, theorem, verifier
        return cls(manifest=manifest, events=events, theorem=theorem, verifier=verifier,
                   router=router, proposer=proposer)


# ---------------------------------------------------------------- small helpers
def _write_json(path: Path, obj: Any) -> None:
    text = json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    S.canonical_json(obj)  # rejects floats
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class _FloatSeen(ValueError):
    pass


def _no_float(text: str) -> Any:
    raise _FloatSeen(text)


def _read_jsonl(path: Path, *, reject_floats: bool = False) -> List[Dict[str, Any]]:
    """Read complete lines (a torn final line without LF is ignored)."""
    if not path.exists():
        return []
    data = path.read_bytes().decode("utf-8")
    lines = data.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    elif lines:
        lines = lines[:-1]          # torn tail: not a durable record
    out = []
    for i, line in enumerate(lines):
        try:
            if reject_floats:
                out.append(json.loads(line, parse_float=_no_float))
            else:
                out.append(json.loads(line))
        except _FloatSeen as exc:
            raise ReplayError(f"{path.name}:{i + 1}: float value {exc}") from None
        except json.JSONDecodeError as exc:
            raise ReplayError(f"{path.name}:{i + 1}: malformed line ({exc.msg})") from None
    return out


def run_dir_name(run_id: str, repeat_index: int,
                 layout: PhysicalLayout = PhysicalLayout.ON_DEMAND) -> str:
    """runs/<run_id>-r<k>/ (a non-default layout adds '-<layout>' before -r<k>)."""
    if layout is PhysicalLayout.ON_DEMAND:
        return f"{run_id}-r{repeat_index}"
    return f"{run_id}-{layout.value}-r{repeat_index}"


# ---------------------------------------------------------------- per-sequence state
@dataclass
class _IndexVersion:
    version: int
    visible_ns: int
    added: Tuple[str, ...]
    removed: Tuple[str, ...]


class _SeqIndex:
    """Versioned visibility of committed evidence for one sequence (version 0 =
    base menu, nothing committed). Visibility is defined by visible_ns alone."""

    def __init__(self) -> None:
        self.versions: List[_IndexVersion] = []
        self.macro_ids: set = set()

    def next_version(self) -> int:
        return len(self.versions) + 1

    def add(self, visible_ns: int, added: Tuple[str, ...], *, macros: bool = False) -> int:
        v = _IndexVersion(self.next_version(), visible_ns, tuple(added), ())
        if self.versions and visible_ns < self.versions[-1].visible_ns:
            raise ReplayError("index versions must become visible in version order")
        self.versions.append(v)
        if macros:
            self.macro_ids.update(added)
        return v.version

    def get(self, version: int) -> _IndexVersion:
        return self.versions[version - 1]

    def snapshot(self, t_ns: int) -> IndexSnapshot:
        vis = [v for v in self.versions if v.visible_ns <= t_ns]
        if not vis:
            return IndexSnapshot(index_version=0, visible_ns=0, evidence_ids=(), macro_ids=())
        ids: List[str] = []
        for v in vis:
            ids.extend(v.added)
        ev = tuple(sorted(i for i in ids if i not in self.macro_ids))
        mac = tuple(sorted(i for i in ids if i in self.macro_ids))
        return IndexSnapshot(index_version=vis[-1].version, visible_ns=vis[-1].visible_ns,
                             evidence_ids=ev, macro_ids=mac)


@dataclass
class _Attempt:
    attempt_id: str
    task_id: str
    attempt_no: int
    created_ns: int
    state: str                               # goal-graph node (engine instance)
    status: str = "created"
    queued_ns: Optional[int] = None
    started_ns: Optional[int] = None
    ended_ns: Optional[int] = None
    decision_ids: List[str] = field(default_factory=list)
    applied: List[S.Step] = field(default_factory=list)
    executed: int = 0                        # executed step count (jitter index)
    artifact: Optional[S.Artifact] = None
    artifact_hash: Optional[str] = None
    sim_claim: Optional[str] = None
    certificate_id: Optional[str] = None
    used_macro_id: Optional[str] = None
    service_ns: int = 0
    wait_ns: int = 0
    planning_ns: int = 0
    cold_ns: int = 0
    hot_ns: int = 0
    token: int = 0                           # invalidates stale segment completions
    segment_finish: Optional[int] = None
    segment: List[Tuple[S.Step, Any, str]] = field(default_factory=list)
    segment_kind: str = ""
    segment_macro: Optional[str] = None
    stop_pending: bool = False
    job_key: Optional[str] = None
    written: bool = False

    def set(self, new: str) -> None:
        S.check_attempt_transition(self.status, new)
        self.status = new


@dataclass
class _Task:
    arrival: TaskArrival
    view: S.TaskView
    meta: S.Task
    horizon_ns: int
    attempt_ids: List[str] = field(default_factory=list)
    tried_failed: set = field(default_factory=set)
    admitted: bool = False
    admission_rejected: bool = False
    stopped: bool = False                    # no new attempts (policy, horizon, STOP)
    accepted: bool = False
    c_ns: Optional[int] = None
    accept_label: Optional[str] = None
    verdict_label: Optional[str] = None      # label of the last validation verdict delivered
    index_visible_ns: Optional[int] = None
    deadline_fired: bool = False
    closed: bool = False

    @property
    def task_id(self) -> str:
        return self.arrival.task_id

    @property
    def deadline_ns(self) -> int:
        return self.arrival.deadline_ns


@dataclass
class _JobMeta:
    validation_id: str
    subject: str                             # task_proof | macro_gate
    task_id: str                             # task proof task or gate task
    artifact: S.Artifact
    artifact_hash: str
    attempt_no: int
    timed_out: bool = False
    candidate_id: Optional[str] = None
    gate_job: Any = None
    join_ns: Dict[str, int] = field(default_factory=dict)


@dataclass
class _Gate:
    candidate: S.Candidate
    jobs: List[Any]
    results: Dict[str, Tuple[Any, Optional[S.Certificate]]] = field(default_factory=dict)
    decided: bool = False


@dataclass
class _TrainAccept:
    certificate: S.Certificate
    task_id: str
    artifact: S.Artifact
    visible_ns: int


class _Seq:
    def __init__(self, seq_id: str, *, prover_slots: int, verifier_slots: int,
                 cancel_when_unsubscribed: bool, layout: PhysicalLayout) -> None:
        self.seq_id = seq_id
        self.clock = FakeClock(0)
        self.queue = EventQueue()
        self.prover = WorkerPool("prover", prover_slots)
        self.vpool = VerifierPool(verifier_slots, cancel_when_unsubscribed=cancel_when_unsubscribed)
        self.cache = ColdHotCache(layout)
        self.index = _SeqIndex()
        self.tasks: Dict[str, _Task] = {}
        self.attempts: Dict[str, _Attempt] = {}
        self.fifo: List[str] = []
        self.feedback: List[S.Feedback] = []
        self.feedback_by_id: Dict[str, S.Feedback] = {}
        self.consumed: set = set()
        self.decisions: Dict[str, S.Decision] = {}
        # decision ids whose step(s) entered their attempt's artifact (credit)
        self.applied_decisions: set = set()
        # answer-reuse map: sha256(tactic_text) -> (theorem_fingerprint,
        # certificate_id) of the first accepted task proof with that text
        self.accepted_texts: Dict[str, Tuple[str, str]] = {}
        self.eval_started = False
        self.boundary_digest: Optional[str] = None
        self.dispatch_at: Optional[int] = None
        self.job_meta: Dict[str, _JobMeta] = {}
        self.finished_jobs: Dict[str, Tuple[Optional[S.Certificate], _JobMeta]] = {}
        self.macros: Dict[str, S.PublishedMacro] = {}
        self.candidates: Dict[str, S.Candidate] = {}
        self.gates: Dict[str, _Gate] = {}
        self.train_accepts: List[_TrainAccept] = []

    @property
    def now(self) -> int:
        return self.clock.now_ns()


# ---------------------------------------------------------------- simulator
class Simulator:
    """Discrete-event simulation of one arm over all sequences of a manifest.

    Per sequence (state reset at sequence start): arrivals -> admission ->
    prover FIFO -> attempts of up to max_decisions_per_attempt router decisions
    -> closed artifact -> VerifierPool -> SimVerifier verdict -> certificate,
    feedback, commit, index visibility -> (A3) proposer and macro gate on the
    verifier queue, admission certificate from the verifier -> deadlines ->
    task_closed."""

    def __init__(self, *, config: Mapping[str, Any], manifest: RunManifest, repo_root: Path,
                 run_dir: Path, layout: PhysicalLayout = PhysicalLayout.ON_DEMAND,
                 crash: Optional[CrashPoint] = None, deps: Optional[SimDeps] = None) -> None:
        if manifest.arm not in S.IMPLEMENTED_ARMS:
            raise NotImplementedError(f"arm {manifest.arm} is reserved for a later stage")
        if manifest.stage not in S.IMPLEMENTED_STAGES:
            raise NotImplementedError(f"stage {manifest.stage} is not implemented")
        self.deps = deps or SimDeps.default()
        self.config = config
        self.manifest = manifest
        self.repo_root = Path(repo_root)
        self.run_dir = Path(run_dir)
        self.layout = layout
        self.crash = crash
        self.arm = manifest.arm
        self.run_id = manifest.run_id

        budget = dict(config.get("budget", {}))
        budget.update(manifest.resource_budget)
        self.budget = budget
        self.deadline_budget_ns = int(budget["deadline_ns"])
        self.late_grace_ns = int(budget.get("late_grace_ns") or 0)
        self.max_attempts = int(budget["max_attempts_per_task"])
        self.max_decisions = int(budget["max_decisions_per_attempt"])
        self.horizon_after_ns = int(budget.get("horizon_after_last_deadline_ns") or 0)
        cancel = budget.get("cancel_after_ns")
        self.cancel_after_ns = None if cancel is None else S.check_ns(cancel, "cancel_after_ns")
        vt = budget.get("verifier_timeout_ns")
        self.verifier_timeout_ns = None if vt is None else S.check_ns(vt, "verifier_timeout_ns")
        self.costs = CostConfig.from_config(config["costs"])
        conc = dict(config.get("concurrency", {}))
        conc.update(manifest.concurrency)
        self.prover_slots = int(conc.get("prover_slots", 1))
        self.verifier_slots = int(conc.get("verifier_slots", 1))
        self.cancel_when_unsubscribed = bool(
            config.get("verification", {}).get("cancel_when_unsubscribed", False))
        self.max_queue = int(config.get("admission", {}).get("max_queue", 1000))
        self.bucket_features = tuple(config.get("routers", {}).get("bucket_features", ()))
        self.sim_seed = int(manifest.seeds["sim"])
        self.router_seed = int(manifest.seeds["router"])
        self.env = manifest.env_fingerprint

        ev = self.deps.events
        self.rd = ev.RunDir(self.run_dir).ensure()
        self.log = ev.EventLog(self.rd, self.run_id, clock_domain=FakeClock.domain)
        self.stores = {name: ev.RecordStore(self.rd.path(name), key)
                       for name, key in STORE_KEYS.items()}
        self.ledger = ev.FeedbackLedger(self.log, self.stores["feedback"])

        th = self.deps.theorem
        self.store = th.FixtureStore(self.repo_root / config.get("fixtures_root", "fixtures"))
        self.menu = self.store.actions()
        self.catalog: Dict[str, S.Task] = {t.task_id: t for t in self.store.tasks()}
        self._engine_access = self.store.grant_hidden("sim_engine")
        self.verifier = self.deps.verifier.SimVerifier(
            self.store, self.store.grant_hidden("sim_verifier"), env_fingerprint=self.env,
            menu=self.menu, verify_base_ns=self.costs.verify_base_ns,
            verify_per_step_ns=self.costs.verify_per_step_ns)
        self.router = self.deps.router.make_router(self.arm, self.menu, config, self.router_seed)
        self.consumer = f"router:{self.arm}"
        self.consumes = self.arm in CONSUMING_ARMS
        self.proposer = None
        self.gate = None
        if self.arm == "A3":
            pm = self.deps.proposer
            self.proposer = pm.MacroProposer(self.menu, config, self.env)
            self.gate = pm.MacroGate(config)
        self.cost_model = CostModel(self.costs,
                                    {a: self.menu.get(a) for a in manifest.action_menu})
        self.durations = DurationModel(self.sim_seed, self.costs.jitter_pct)
        self.meter = ResourceMeter()
        self._graphs: Dict[str, Any] = {}
        self._emitted: Counter = Counter()
        self.sq: Optional[_Seq] = None
        self.sequence_results: List[SequenceResult] = []

    # ------------------------------------------------------------ infrastructure
    def _graph(self, task_id: str) -> Any:
        g = self._graphs.get(task_id)
        if g is None:
            g = self.store.goal_graph(task_id, self._engine_access)
            self._graphs[task_id] = g
        return g

    def _emit(self, kind: str, task_id: Optional[str], payload: Dict[str, Any],
              parts: Tuple[Any, ...]) -> Dict[str, Any]:
        sq = self.sq
        stored = self.log.emit(kind, seq_id=sq.seq_id, task_id=task_id, recorded_ns=sq.now,
                               payload=payload, idem_parts=parts)
        self._emitted[kind] += 1
        if self.crash is not None and kind == self.crash.event_type \
                and self._emitted[kind] == self.crash.nth:
            raise SimulatedCrash(f"injected crash after {kind} #{self.crash.nth}")
        return stored

    def _put(self, store: str, record: Mapping[str, Any]) -> None:
        self.stores[store].put(record)

    def _push(self, t: int, prio: int, item: Tuple[Any, ...]) -> None:
        self.sq.queue.push(t, prio, item)

    def _request_dispatch(self) -> None:
        sq = self.sq
        if sq.dispatch_at != sq.now:
            sq.dispatch_at = sq.now
            self._push(sq.now, PRIORITY_DISPATCH, ("dispatch",))

    def _library(self, record_type: str, ident: str, record: Mapping[str, Any]) -> None:
        sq = self.sq
        self._put("library", {"record_type": record_type,
                              "key": f"{sq.seq_id}:{record_type}:{ident}",
                              "seq_id": sq.seq_id, "record": dict(record)})

    def _put_certificate(self, cert: S.Certificate, cert_key: str) -> None:
        rec = cert.to_dict()
        rec["cert_key"] = cert_key
        rec["seq_id"] = self.sq.seq_id
        self._put("certificates", rec)

    def _macro_dicts(self) -> Dict[str, Dict[str, Any]]:
        return {mid: m.to_dict() for mid, m in sorted(self.sq.macros.items())}

    def _view_for_gate(self, task_id: str) -> S.TaskView:
        now = self.sq.now
        arr = TaskArrival(seq_id=self.sq.seq_id, task_id=task_id, phase="train",
                          arrival_ns=now, deadline_ns=now + self.deadline_budget_ns)
        return self.store.view(arr)

    # ------------------------------------------------------------ run
    def run(self) -> RunResult:
        arrivals = self.deps.manifest.load_arrivals(
            self.repo_root / self.config["arrivals_path"])
        self.sequence_results = []
        try:
            for seq_id in self.manifest.sequence_ids:
                self.sequence_results.append(self.run_sequence(seq_id, arrivals.get(seq_id, [])))
        finally:
            self.close()       # also on SimulatedCrash: release file handles
        self._write_report()
        hashes = run_hashes(self.run_dir)
        _write_json(self.run_dir / RUN_FILES["hashes"], hashes)
        return RunResult(run_dir=self.run_dir, manifest_hash=self.manifest.manifest_hash(),
                         hashes=hashes, sequences=list(self.sequence_results))

    def close(self) -> None:
        """Close the event log and record stores (idempotent)."""
        for obj in [self.log, *self.stores.values()]:
            closer = getattr(obj, "close", None)
            if closer is not None:
                closer()

    def run_sequence(self, seq_id: str, arrivals: Sequence[TaskArrival]) -> SequenceResult:
        self.router.reset_sequence(seq_id)
        sq = _Seq(seq_id, prover_slots=self.prover_slots, verifier_slots=self.verifier_slots,
                  cancel_when_unsubscribed=self.cancel_when_unsubscribed, layout=self.layout)
        self.sq = sq
        sq.cache.prefetch((ENV_DEPENDENCY,), self.costs.env_cold_ns)   # no-op unless PREFETCH_DEPS
        ordered = sorted(arrivals, key=lambda a: (a.arrival_ns, a.task_id))
        for arr in ordered:
            if arr.seq_id != seq_id:
                raise ReplayError(f"arrival of {arr.task_id} belongs to {arr.seq_id}, not {seq_id}")
            if arr.task_id in sq.tasks:
                raise ReplayError(f"{arr.task_id} arrives twice in {seq_id}")
            if arr.task_id not in self.catalog:
                raise ReplayError(f"{arr.task_id} is not in the fixture catalog")
            task = _Task(arrival=arr, view=self.store.view(arr), meta=self.catalog[arr.task_id],
                         horizon_ns=arr.deadline_ns + self.late_grace_ns)
            sq.tasks[arr.task_id] = task
            self._push(arr.arrival_ns, PRIORITY_ARRIVAL, ("arrival", arr.task_id))
            self._push(arr.deadline_ns, PRIORITY_DEADLINE, ("deadline", arr.task_id))
            if self.cancel_after_ns is not None:
                self._push(arr.arrival_ns + self.cancel_after_ns, PRIORITY_DEADLINE,
                           ("cancel", arr.task_id))
            self._push(task.horizon_ns, PRIORITY_DEADLINE, ("grace", arr.task_id))
        horizon = (max(a.deadline_ns for a in ordered) + self.horizon_after_ns) if ordered else 0
        while len(sq.queue):
            t = sq.queue.peek_time()
            if t > horizon:
                break
            t, _, item = sq.queue.pop()
            sq.clock.advance_to(t)
            self._handle(item)
        self._finalize(horizon)
        if sq.boundary_digest is None:
            sq.boundary_digest = self.router.state_digest()
        return SequenceResult(seq_id=seq_id,
                              closed_tasks=sum(1 for t in sq.tasks.values() if t.closed),
                              end_ns=sq.now, boundary_state_digest=sq.boundary_digest,
                              end_state_digest=self.router.state_digest(),
                              cache=sq.cache.stats())

    def _handle(self, item: Tuple[Any, ...]) -> None:
        kind = item[0]
        sq = self.sq
        if kind == "arrival":
            self._on_arrival(sq.tasks[item[1]])
        elif kind == "deadline":
            self._on_deadline(sq.tasks[item[1]])
        elif kind == "cancel":
            self._on_cancel(sq.tasks[item[1]])
        elif kind == "grace":
            self._on_grace(sq.tasks[item[1]])
        elif kind == "dispatch":
            self._on_dispatch()
        elif kind == "segment":
            self._on_segment(item[1], item[2])
        elif kind == "vfinish":
            self._on_vfinish(item[1])
        elif kind == "reuse":
            self._on_reuse(item[1], item[2])
        elif kind == "index_visible":
            self._on_index_visible(item[1])
        elif kind == "propose":
            self._on_propose()
        else:  # pragma: no cover - internal error
            raise ReplayError(f"unknown queue item {item!r}")

    # ------------------------------------------------------------ arrival / admission
    def _on_arrival(self, task: _Task) -> None:
        sq = self.sq
        arr, meta = task.arrival, task.meta
        if arr.phase == "eval" and not sq.eval_started:
            sq.eval_started = True
            sq.boundary_digest = self.router.state_digest()
        self._emit("task_arrived", task.task_id, {
            "arrival_ns": arr.arrival_ns, "deadline_ns": arr.deadline_ns, "phase": arr.phase,
            "split": meta.split, "family_id": meta.family_id, "source_group": meta.source_group,
            "template_group": meta.template_group, "operation_id": meta.operation_id,
            "variant_group": meta.variant_group,
            "theorem_fingerprint": task.view.theorem_fingerprint,
            "horizon_ns": task.horizon_ns,
        }, (sq.seq_id, task.task_id))
        queue_length = len(sq.fifo)
        admitted = queue_length < self.max_queue
        chosen = "admit" if admitted else "reject"
        snap = sq.index.snapshot(sq.now)
        decision = S.Decision(
            decision_id=S.stable_id("dec", self.run_id, sq.seq_id, task.task_id, 0, 0),
            run_id=self.run_id, seq_id=sq.seq_id, task_id=task.task_id, attempt_id=None,
            step_index=0, arm=self.arm, policy_version=ADMISSION_POLICY_VERSION,
            library_version=snap.index_version,
            bucket=self.deps.theorem.bucket_key(task.view.features, self.bucket_features),
            state_kind="arrival", menu=("admit", "reject"), excluded={},
            probabilities={chosen: "1/1"}, chosen=chosen, binding={},
            reason_code="queue_below_max" if admitted else "queue_full",
            used_macro_id=None, macro_certificate_id=None, visible_evidence_ids=(),
            # live budget: time left to the grace horizon h_t = d_t + late_grace_ns
            budget_remaining_ns=max(0, task.horizon_ns - sq.now), decision_ns=sq.now,
            deadline_ns=task.deadline_ns, planning_ns=0)
        decision.validate()
        self._put("decisions", decision.to_dict())
        sq.decisions[decision.decision_id] = decision
        self._emit("admission_decision", task.task_id, {
            "admitted": admitted, "reason_code": decision.reason_code, "decision_ns": sq.now,
            "decision_id": decision.decision_id, "queue_length": queue_length,
        }, (sq.seq_id, task.task_id))
        if not admitted:
            task.admission_rejected = True
            task.stopped = True
            self._close(task)
            return
        task.admitted = True
        self._new_attempt(task)

    def _new_attempt(self, task: _Task) -> None:
        sq = self.sq
        no = len(task.attempt_ids) + 1
        att = _Attempt(attempt_id=S.stable_id("att", self.run_id, sq.seq_id, task.task_id, no),
                       task_id=task.task_id, attempt_no=no, created_ns=sq.now,
                       state=self._graph(task.task_id).start)
        att.set("queued")
        att.queued_ns = sq.now
        sq.attempts[att.attempt_id] = att
        task.attempt_ids.append(att.attempt_id)
        sq.fifo.append(att.attempt_id)
        self._request_dispatch()

    # ------------------------------------------------------------ dispatch
    def _on_dispatch(self) -> None:
        sq = self.sq
        sq.dispatch_at = None
        while sq.fifo and sq.prover.free_at(sq.now):
            sq.fifo.sort(key=lambda a: (sq.attempts[a].queued_ns, sq.attempts[a].task_id,
                                        sq.attempts[a].attempt_no))
            att = sq.attempts[sq.fifo.pop(0)]
            self._start_attempt(att)
        for job in sq.vpool.start_ready(sq.now):
            self._on_job_started(job)

    # ------------------------------------------------------------ attempts
    def _start_attempt(self, att: _Attempt) -> None:
        sq = self.sq
        task = sq.tasks[att.task_id]
        choice, planning = self._decide(task, att)
        if choice.chosen == S.STOP_ACTION:
            # STOP at decision 0: the attempt never ran (not an empty failure).
            att.set("not_attempted")
            att.ended_ns = sq.now
            self._write_attempt(att)
            task.stopped = True
            self._maybe_close(task)
            return
        self._mark_running(att)
        self._launch_first(att, choice, planning)

    def _mark_running(self, att: _Attempt) -> None:
        sq = self.sq
        att.set("running")
        att.started_ns = sq.now
        att.wait_ns = sq.now - att.queued_ns
        self.meter.add("queued_ns", att.wait_ns, seq_id=sq.seq_id, task_id=att.task_id)
        self._emit("attempt_started", att.task_id, {
            "attempt_id": att.attempt_id, "attempt_no": att.attempt_no,
            "started_ns": sq.now, "wait_ns": att.wait_ns,
        }, (att.attempt_id,))

    def _launch_first(self, att: _Attempt, choice: Any, planning: int) -> None:
        sq = self.sq
        cost, kind = sq.cache.load(ENV_DEPENDENCY, cold_ns=self.costs.env_cold_ns, hot_ns=0)
        self._charge_dependency(att, cost, kind)
        self._launch(att, choice, planning, cost)

    def _charge_dependency(self, att: _Attempt, cost: int, kind: str) -> None:
        if kind == "cold":
            att.cold_ns += cost
            self.meter.add("cold_ns", cost, seq_id=self.sq.seq_id, task_id=att.task_id)
        else:
            att.hot_ns += cost
            self.meter.add("hot_ns", cost, seq_id=self.sq.seq_id, task_id=att.task_id)

    def _history(self, now: int) -> Tuple[Tuple[S.Feedback, ...], Tuple[S.Decision, ...]]:
        """Visible verified timely successes of this sequence (train phase,
        writeback, effective_ns <= now, proved, reward 1) and their applied
        decisions (step entered the accepted artifact; a step that was tried
        and failed earns no credit). The same history is offered to A1, A2 and
        A3; reading is not consumption."""
        rows = sorted((fb for fb in self.sq.feedback
                       if fb.writeback and fb.effective_ns <= now and fb.status == "proved"
                       and fb.reward == 1), key=lambda f: (f.effective_ns, f.event_id))
        seen, decs = set(), []
        for fb in rows:
            for did in fb.decision_ids:
                if did not in seen and did in self.sq.decisions \
                        and did in self.sq.applied_decisions:
                    seen.add(did)
                    decs.append(self.sq.decisions[did])
        return tuple(rows), tuple(decs)

    def _consume(self, now: int) -> None:
        """Train phase only: consume every available writeback feedback for this
        router exactly once (FeedbackLedger.consume emits feedback_consumed),
        then let the router observe it together with the ids of the decisions
        whose step(s) entered the attempt's artifact (only those earn credit
        from a reward-1 row). Availability is computed from this execution's
        records so a resumed run rebuilds the same router state."""
        sq = self.sq
        if not self.consumes or sq.eval_started:
            return
        avail = sorted((fb for fb in sq.feedback
                        if fb.writeback and fb.effective_ns <= now
                        and fb.event_id not in sq.consumed),
                       key=lambda f: (f.effective_ns, f.event_id))
        for fb in avail:
            self.ledger.consume(self.consumer, fb, seq_id=sq.seq_id, decision_ns=now)
            self._emitted["feedback_consumed"] += 1
            if self.crash is not None and self.crash.event_type == "feedback_consumed" \
                    and self._emitted["feedback_consumed"] == self.crash.nth:
                raise SimulatedCrash(f"injected crash after feedback_consumed #{self.crash.nth}")
            sq.consumed.add(fb.event_id)
            decisions = [sq.decisions[d] for d in fb.decision_ids if d in sq.decisions]
            applied = tuple(d for d in fb.decision_ids if d in sq.applied_decisions)
            self.router.observe(fb, decisions, decision_ns=now, applied_decision_ids=applied)

    def _visible_macros(self, snap: IndexSnapshot, now: int) -> Tuple[Dict[str, Any], ...]:
        out = []
        for mid in snap.macro_ids:
            m = self.sq.macros.get(mid)
            if m is not None and m.usable_at(now, self.env, snap.index_version):
                out.append(m.to_dict())
        return tuple(out)

    def _check_choice_visibility(self, choice: Any, now: int, snap: IndexSnapshot,
                                 history: Tuple[S.Feedback, ...]) -> None:
        sq = self.sq
        hist_evidence = {fb.evidence_id for fb in history if fb.evidence_id}
        # A visible macro makes its admission certificate visible with it.
        for mid in snap.macro_ids:
            if mid in sq.macros:
                hist_evidence.add(sq.macros[mid].certificate_id)
        for eid in choice.visible_evidence_ids:
            fb = sq.feedback_by_id.get(eid)
            if fb is not None:
                S.assert_visible(fb.effective_ns, now, f"feedback {eid}")
            elif eid in sq.macros:
                if eid not in snap.macro_ids:
                    S.assert_visible(sq.macros[eid].visible_ns, now, f"macro {eid}")
            elif eid not in snap.evidence_ids and eid not in hist_evidence:
                raise S.VisibilityViolation(f"decision at {now} ns read evidence {eid} "
                                            f"that is not visible")
        if choice.used_macro_id is not None:
            m = sq.macros.get(choice.used_macro_id)
            if m is None or choice.used_macro_id not in snap.macro_ids:
                raise S.VisibilityViolation(f"macro {choice.used_macro_id} not visible at {now}")
            if choice.macro_certificate_id != m.certificate_id:
                raise ReplayError("decision macro_certificate_id does not match the macro")

    def _decision_context(self, task: _Task, att: _Attempt) -> Any:
        sq = self.sq
        now = sq.now
        self._consume(now)
        snap = sq.index.snapshot(now)
        macros = self._visible_macros(snap, now)
        history, history_decisions = self._history(now)
        graph = self._graph(task.task_id)
        step_index = len(att.decision_ids)
        return self.deps.router.DecisionContext(
            run_id=self.run_id, seq_id=sq.seq_id, view=task.view, attempt_id=att.attempt_id,
            attempt_no=att.attempt_no, step_index=step_index, state_kind=graph.kind(att.state),
            now_ns=now, deadline_ns=task.deadline_ns,
            # live budget = time left to the grace horizon (d_t + late_grace_ns)
            budget_remaining_ns=max(0, task.horizon_ns - now),
            tried_failed=frozenset(task.tried_failed), library=snap, macros=macros,
            cost_model=self.cost_model, loaded_deps=frozenset(sq.cache.loaded()),
            history=history, history_decisions=history_decisions)

    def _decide(self, task: _Task, att: _Attempt) -> Tuple[Any, int]:
        ctx = self._decision_context(task, att)
        choice = self.router.choose(ctx)
        return self._record_choice(task, att, ctx, choice)

    def _record_choice(self, task: _Task, att: _Attempt, ctx: Any, choice: Any) -> Tuple[Any, int]:
        sq = self.sq
        now = sq.now
        snap = ctx.library
        step_index = ctx.step_index
        if choice.chosen != S.STOP_ACTION and not choice.steps:
            raise ReplayError(f"router chose {choice.chosen} without steps")
        self._check_choice_visibility(choice, ctx.now_ns, snap, ctx.history)
        planning = self.costs.planning_for(self.arm, macros_visible=bool(ctx.macros))
        binding: Dict[str, Any] = {}
        for st in choice.steps:
            binding.update(st.binding)
        probs = {a: (p if isinstance(p, str) else S.fraction_str(Fraction(p)))
                 for a, p in choice.probabilities.items()}
        decision = S.Decision(
            decision_id=S.stable_id("dec", self.run_id, sq.seq_id, task.task_id,
                                    att.attempt_no, step_index),
            run_id=self.run_id, seq_id=sq.seq_id, task_id=task.task_id,
            attempt_id=att.attempt_id, step_index=step_index, arm=self.arm,
            policy_version=self.router.policy_version, library_version=snap.index_version,
            bucket=choice.bucket, state_kind=ctx.state_kind, menu=tuple(choice.menu),
            excluded=dict(choice.excluded), probabilities=probs, chosen=choice.chosen,
            binding=binding, reason_code=choice.reason_code, used_macro_id=choice.used_macro_id,
            macro_certificate_id=choice.macro_certificate_id,
            visible_evidence_ids=tuple(choice.visible_evidence_ids),
            budget_remaining_ns=max(0, task.horizon_ns - now), decision_ns=now,
            deadline_ns=task.deadline_ns, planning_ns=planning)
        decision.validate()
        self._put("decisions", decision.to_dict())
        sq.decisions[decision.decision_id] = decision
        att.decision_ids.append(decision.decision_id)
        att.planning_ns += planning
        self.meter.add("planning_ns", planning, seq_id=sq.seq_id, task_id=task.task_id)
        return choice, planning

    def _launch(self, att: _Attempt, choice: Any, planning: int, extra_ns: int) -> None:
        """Occupy the prover for planning + dependency loads + step durations and
        schedule the segment completion. Step results are computed now on the
        engine graph (deterministic) and committed at completion."""
        sq = self.sq
        task_id = att.task_id
        total = planning + extra_ns
        att.segment = []
        att.segment_macro = None
        att.stop_pending = choice.chosen == S.STOP_ACTION
        graph = self._graph(task_id)
        att.segment_kind = graph.kind(att.state)
        if not att.stop_pending:
            if choice.used_macro_id is not None:
                cost, kind = sq.cache.load(choice.used_macro_id, cold_ns=self.costs.macro_cold_ns,
                                           hot_ns=self.costs.macro_hot_ns)
                self._charge_dependency(att, cost, kind)
                total += cost
                att.segment_macro = choice.used_macro_id
            state = att.state
            applied = len(att.applied)
            for step in choice.steps:
                before = graph.kind(state)
                res = graph.step(state, step, seed=self.sim_seed, attempt_no=att.attempt_no,
                                 step_no=applied)
                dur = self.durations.step_ns(res.cost_ns, task_id, att.attempt_no, att.executed)
                att.executed += 1
                total += dur
                att.service_ns += dur
                self.meter.add("prover_service_ns", dur, seq_id=sq.seq_id, task_id=task_id)
                att.segment.append((step, res, before))
                if not res.applied or res.kind in (STATE_CLOSED, STATE_STUCK):
                    break
                state = res.state
                applied += 1
        att.segment_finish = sq.prover.occupy(sq.now, total)
        att.token += 1
        self._push(att.segment_finish, PRIORITY_COMPLETION, ("segment", att.attempt_id, att.token))

    def _on_segment(self, attempt_id: str, token: int) -> None:
        sq = self.sq
        att = sq.attempts[attempt_id]
        if att.token != token or att.status != "running":
            return   # stopped before completion (cancel / timeout)
        att.segment_finish = None
        task = sq.tasks[att.task_id]
        graph = self._graph(att.task_id)
        if att.stop_pending:
            self._end_failed(att, "inapplicable")
            self._maybe_next_attempt(task)
            return
        failed = False
        for step, res, before in att.segment:
            if res.applied:
                att.state = res.state
                att.applied.append(step)
                if res.kind == STATE_STUCK:
                    task.tried_failed.add((before, step.action_id))
                    failed = True
            else:
                task.tried_failed.add((before, step.action_id))
                failed = True
        if att.segment_macro is not None:
            att.used_macro_id = att.segment_macro
            if failed:
                task.tried_failed.add((att.segment_kind, att.segment_macro))
        if att.segment and not failed:
            # every step of this decision entered the artifact: it earns credit
            sq.applied_decisions.add(att.decision_ids[-1])
        att.segment = []
        kind = graph.kind(att.state)
        if kind == STATE_CLOSED:
            self._end_closed(att)
            return
        if kind == STATE_STUCK or len(att.decision_ids) >= self.max_decisions:
            self._end_failed(att, "inapplicable")
            self._maybe_next_attempt(task)
            return
        choice, planning = self._decide(task, att)
        self._launch(att, choice, planning, 0)

    def _stop_running(self, att: _Attempt, status: str) -> None:
        """Stop a running attempt now (timeout or cancel): free its prover slot."""
        sq = self.sq
        if att.segment_finish is not None and att.segment_finish > sq.now:
            sq.prover.release_early(sq.now, att.segment_finish)
        att.segment_finish = None
        att.token += 1
        att.segment = []
        self._end_failed(att, status)
        self._request_dispatch()

    def _end_closed(self, att: _Attempt) -> None:
        sq = self.sq
        task = sq.tasks[att.task_id]
        steps = tuple(att.applied)
        artifact = S.Artifact(task_id=task.task_id,
                              theorem_fingerprint=task.view.theorem_fingerprint,
                              env_fingerprint=self.env, steps=tuple(s.to_dict() for s in steps),
                              tactic_text=self.menu.render_steps(steps),
                              used_macro_id=att.used_macro_id)
        artifact.validate()
        ahash = artifact.artifact_hash()
        self._put("artifacts", dict(artifact.to_dict(), artifact_hash=ahash))
        att.artifact, att.artifact_hash, att.sim_claim = artifact, ahash, "closed"
        att.set("pending")
        att.ended_ns = sq.now
        self._emit("attempt_ended", task.task_id, {
            "attempt_id": att.attempt_id, "status": "pending", "ended_ns": sq.now,
            "decision_ids": list(att.decision_ids), "sim_claim": "closed",
            "sim_claim_label": "sim_attempt", "artifact_hash": ahash,
            "service_ns": att.service_ns, "planning_ns": att.planning_ns,
            "cold_ns": att.cold_ns, "hot_ns": att.hot_ns,
        }, (att.attempt_id,))
        self._submit_task_job(att, task, artifact, ahash)

    def _end_failed(self, att: _Attempt, status: str) -> None:
        """End a running attempt without an artifact (attempt-stage feedback)."""
        sq = self.sq
        task = sq.tasks[att.task_id]
        att.set(status)
        att.ended_ns = sq.now
        att.sim_claim = "open"
        self._emit("attempt_ended", task.task_id, {
            "attempt_id": att.attempt_id, "status": status, "ended_ns": sq.now,
            "decision_ids": list(att.decision_ids), "sim_claim": "open",
            "sim_claim_label": "sim_attempt", "artifact_hash": None,
            "service_ns": att.service_ns, "planning_ns": att.planning_ns,
            "cold_ns": att.cold_ns, "hot_ns": att.hot_ns,
        }, (att.attempt_id,))
        reward = 0 if status in ("inapplicable", "timed_out") else None
        self._feedback(att, task, stage="attempt", status=status, evidence_id=None,
                       label="sim_attempt", generated_ns=sq.now, checked_ns=None,
                       service_ns=att.service_ns, wait_ns=att.wait_ns, reward=reward,
                       timely=False if reward == 0 else None, writeback=task.arrival.phase == "train")
        self._write_attempt(att)

    def _end_unstarted(self, att: _Attempt, status: str) -> None:
        """created/queued -> not_attempted or cancelled; no attempt_ended event."""
        sq = self.sq
        att.set(status)
        att.ended_ns = sq.now
        if att.attempt_id in sq.fifo:
            sq.fifo.remove(att.attempt_id)
        self._write_attempt(att)

    def _maybe_next_attempt(self, task: _Task) -> None:
        sq = self.sq
        if task.closed or task.accepted or task.stopped:
            self._maybe_close(task)
            return
        if any(sq.attempts[a].status in LIVE_STATES for a in task.attempt_ids):
            return
        if len(task.attempt_ids) < self.max_attempts and sq.now < task.horizon_ns:
            self._new_attempt(task)
            return
        task.stopped = True
        self._maybe_close(task)

    def _maybe_close(self, task: _Task) -> None:
        if task.closed:
            return
        if any(self.sq.attempts[a].status in LIVE_STATES for a in task.attempt_ids):
            return
        self._close(task)

    def _outcome(self, task: _Task) -> Tuple[str, int]:
        if task.admission_rejected:
            return "admission_reject", 0
        if task.accepted:
            return ("timely_checked", 1) if task.c_ns <= task.deadline_ns else ("late_checked", 0)
        statuses = {self.sq.attempts[a].status for a in task.attempt_ids}
        for outcome in S.TASK_OUTCOMES[2:]:
            if outcome in statuses:
                return outcome, 0
        return "not_attempted", 0

    def _close(self, task: _Task) -> None:
        sq = self.sq
        outcome, y = self._outcome(task)
        task.closed = True
        used = sorted({sq.attempts[a].used_macro_id for a in task.attempt_ids
                       if sq.attempts[a].used_macro_id})
        # Evidence label of the outcome: the accepting checker's label for an
        # accept (timely or late), the label of the last validation verdict for
        # kernel_reject / infra_error, and null when no checker verdict decided
        # the outcome (inapplicable, censored, admission_reject).
        if task.accepted:
            label = task.accept_label
        elif outcome in ("kernel_reject", "infra_error"):
            label = task.verdict_label
        else:
            label = None
        self._emit("task_closed", task.task_id, {
            "closed_ns": sq.now, "outcome": outcome, "y": y, "c_ns": task.c_ns,
            "attempt_ids": list(task.attempt_ids), "arrival_ns": task.arrival.arrival_ns,
            "deadline_ns": task.deadline_ns, "phase": task.arrival.phase,
            "evidence_label": label, "index_visible_ns": task.index_visible_ns,
            "used_macro_ids": used, "resources": self.meter.vector(sq.seq_id, task.task_id),
            "label": "simulated",
        }, (sq.seq_id, task.task_id))

    def _write_attempt(self, att: _Attempt) -> None:
        if att.written:
            raise ReplayError(f"attempt {att.attempt_id} written twice")
        att.written = True
        rec = S.AttemptRecord(
            attempt_id=att.attempt_id, run_id=self.run_id, seq_id=self.sq.seq_id,
            task_id=att.task_id, attempt_no=att.attempt_no, status=att.status,
            created_ns=att.created_ns, started_ns=att.started_ns, ended_ns=att.ended_ns,
            decision_ids=tuple(att.decision_ids), artifact_hash=att.artifact_hash,
            sim_claim=att.sim_claim, certificate_id=att.certificate_id,
            used_macro_id=att.used_macro_id, service_ns=att.service_ns, wait_ns=att.wait_ns,
            planning_ns=att.planning_ns, cold_ns=att.cold_ns)
        rec.validate()
        self._put("attempts", rec.to_dict())

    def _feedback(self, att: _Attempt, task: _Task, **kw: Any) -> S.Feedback:
        """Feedback for one attempt of a task (event id per attempt, never per artifact)."""
        return self._make_feedback(attempt_id=att.attempt_id, decision_ids=tuple(att.decision_ids),
                                   task_id=task.task_id, censor_cap_ns=task.horizon_ns, **kw)

    def _make_feedback(self, *, attempt_id: str, decision_ids: Tuple[str, ...], task_id: str,
                       censor_cap_ns: int, stage: str, status: str,
                       evidence_id: Optional[str], label: str, generated_ns: int,
                       checked_ns: Optional[int], service_ns: int, wait_ns: int,
                       reward: Optional[int], timely: Optional[bool],
                       writeback: bool) -> S.Feedback:
        sq = self.sq
        fb = S.Feedback(
            event_id=S.stable_id("fb", self.run_id, attempt_id, stage, evidence_id),
            run_id=self.run_id, seq_id=sq.seq_id, task_id=task_id, attempt_id=attempt_id,
            decision_ids=decision_ids, evidence_id=evidence_id, stage=stage, status=status,
            evidence_label=label, generated_ns=generated_ns, checked_ns=checked_ns,
            effective_ns=(checked_ns if checked_ns is not None else generated_ns)
            + self.costs.feedback_delay_ns,
            service_ns=service_ns, wait_ns=wait_ns, censor_cap_ns=censor_cap_ns,
            timely=timely, reward=reward, writeback=writeback)
        fb.validate()
        self.ledger.record(fb)
        sq.feedback.append(fb)
        sq.feedback_by_id[fb.event_id] = fb
        return fb

    # ------------------------------------------------------------ verification
    def _submit_task_job(self, att: _Attempt, task: _Task, artifact: S.Artifact,
                         ahash: str) -> None:
        sq = self.sq
        key = f"{ahash}:{artifact.theorem_fingerprint}"
        att.job_key = key
        if key in sq.finished_jobs:
            # The same artifact for the same goal was already checked in this
            # sequence: the certificate is shared, feedback stays per attempt.
            self._push(sq.now, PRIORITY_COMPLETION, ("reuse", att.attempt_id, key))
            return
        if sq.vpool.get(key) is None:
            service = self.verifier.service_ns(artifact)
            timed_out = self.verifier_timeout_ns is not None and service > self.verifier_timeout_ns
            sq.job_meta[key] = _JobMeta(
                validation_id=S.stable_id("val", self.run_id, sq.seq_id, key),
                subject="task_proof", task_id=task.task_id, artifact=artifact,
                artifact_hash=ahash, attempt_no=att.attempt_no, timed_out=timed_out)
            service = self.verifier_timeout_ns if timed_out else service
        else:
            service = sq.vpool.get(key).service_ns
        sq.job_meta[key].join_ns.setdefault(att.attempt_id, sq.now)
        sq.vpool.submit(key, Subscriber(task.task_id, att.attempt_id, task.deadline_ns),
                        now_ns=sq.now, service_ns=service)
        self._request_dispatch()

    def _on_job_started(self, job: Any) -> None:
        sq = self.sq
        meta = sq.job_meta[job.job_key]
        gate = meta.subject == "macro_gate"
        self._emit("validation_started", None if gate else meta.task_id, {
            "validation_id": meta.validation_id, "subject": meta.subject,
            "verifier_label": self.verifier.label, "started_ns": sq.now,
            "artifact_hash": meta.artifact_hash,
            "subscribers": [s.to_dict() for s in job.subscribers],
            "job_key": job.job_key, "queued_ns": sq.now - job.submitted_ns,
            "candidate_id": meta.candidate_id, "gate_task_id": meta.task_id if gate else None,
        }, (meta.validation_id,))
        self._push(sq.now + job.service_ns, PRIORITY_COMPLETION, ("vfinish", job.job_key))

    def _on_vfinish(self, key: str) -> None:
        sq = self.sq
        job = sq.vpool.get(key)
        if job is None or job.cancelled or job.started_ns is None:
            return   # cancelled after the last subscriber left
        job = sq.vpool.finish(key, sq.now)
        meta = sq.job_meta[key]
        gate = meta.subject == "macro_gate"
        cert: Optional[S.Certificate] = None
        if meta.timed_out:
            # Decided by the fake clock (task path and gate path alike); the
            # verifier is not called and no certificate exists: the simulator's
            # label sim_attempt, certificate_id null. The feedback of the
            # attempts carries sim_attempt as well (_deliver).
            verdict, reason, label, cert_id = "infra_error", "timeout", "sim_attempt", None
        else:
            snap = sq.index.snapshot(sq.now)
            origin: Tuple[str, ...] = ()
            used = meta.artifact.used_macro_id
            if used is not None and used in sq.macros:
                origin = tuple(sq.macros[used].origin_trace_ids)
            # answer reuse: the verifier sees every task-proof text accepted so
            # far in this sequence (a copy, so later accepts never alter it)
            cert = self.verifier.verify(meta.artifact, task_id=meta.task_id, library=snap,
                                        macros=self._macro_dicts(), seed=self.sim_seed,
                                        attempt_no=meta.attempt_no, checked_ns=sq.now,
                                        origin_trace_ids=origin, subject=meta.subject,
                                        accepted=dict(sq.accepted_texts))
            self._check_certificate(cert, meta)
            self._put_certificate(cert, meta.validation_id)
            verdict, reason = cert.kernel_verdict, cert.reason_code
            label, cert_id = cert.evidence_label, cert.certificate_id
            if not gate and verdict == "accept":
                sq.accepted_texts.setdefault(S.sha256_text(meta.artifact.tactic_text),
                                             (cert.theorem_fingerprint, cert.certificate_id))
        self.meter.add("verifier_service_ns", job.service_ns, seq_id=sq.seq_id,
                       task_id=None if gate else meta.task_id)
        self._emit("validation_finished", None if gate else meta.task_id, {
            "validation_id": meta.validation_id, "subject": meta.subject, "verdict": verdict,
            "reason_code": reason, "evidence_label": label, "finished_ns": sq.now,
            "service_ns": job.service_ns, "certificate_id": cert_id,
            "subscribers": [s.to_dict() for s in job.subscribers],
            "unsubscribed": [s.to_dict() for s in job.unsubscribed],
            "job_key": key, "candidate_id": meta.candidate_id,
            "gate_task_id": meta.task_id if gate else None,
        }, (meta.validation_id,))
        if cert is not None and verdict == "accept":
            self._emit("evidence_committed", None if gate else meta.task_id, {
                "evidence_id": cert.certificate_id,
                "evidence_kind": "macro_gate" if gate else "certificate",
                "commit_ns": sq.now, "artifact_hash": cert.artifact_hash,
                "evidence_label": cert.evidence_label,
            }, (cert.certificate_id,))
        sq.finished_jobs[key] = (cert, meta)
        if gate:
            self._gate_result(meta, cert)
        else:
            for sub in list(job.subscribers):
                att = sq.attempts[sub.attempt_id]
                wait = max(0, job.started_ns - meta.join_ns.get(att.attempt_id, job.submitted_ns))
                self._deliver(att, cert, service_ns=job.service_ns, wait_ns=wait)
            if cert is not None and verdict == "accept":
                visible = sq.now + self.costs.index_delay_ns
                version = sq.index.add(visible, (cert.certificate_id,))
                self._push(visible, PRIORITY_COMMIT, ("index_visible", version))
                task = sq.tasks[meta.task_id]
                if self.proposer is not None and task.meta.split == "train" \
                        and not sq.eval_started:
                    self._push(sq.now + self.costs.proposer_delay_ns, PRIORITY_COMMIT,
                               ("propose",))
        self._request_dispatch()

    def _on_reuse(self, attempt_id: str, key: str) -> None:
        sq = self.sq
        att = sq.attempts[attempt_id]
        cert, _meta = sq.finished_jobs[key]
        self._deliver(att, cert, service_ns=0, wait_ns=0)

    def _check_certificate(self, cert: S.Certificate, meta: _JobMeta) -> None:
        cert.validate()
        if cert.evidence_label not in S.CERTIFICATE_LABELS:
            raise ReplayError("a certificate must carry a verifier label")
        if cert.evidence_label != self.verifier.label:
            raise ReplayError("certificate label differs from the configured verifier")
        if cert.artifact_hash != meta.artifact_hash:
            raise ReplayError("certificate does not refer to the checked artifact")
        if cert.subject != meta.subject or cert.task_id != meta.task_id:
            raise ReplayError("certificate subject or task differs from the submitted job")

    def _deliver(self, att: _Attempt, cert: Optional[S.Certificate], *, service_ns: int,
                 wait_ns: int) -> None:
        sq = self.sq
        if att.status != "pending":
            return   # left the job earlier (cancel)
        task = sq.tasks[att.task_id]
        writeback = task.arrival.phase == "train"
        self.meter.add("queued_ns", wait_ns, seq_id=sq.seq_id, task_id=task.task_id)
        if cert is None:   # verifier time limit while pending
            # The fake clock, not the verifier, decided this outcome (the
            # modelled service time exceeds verifier_timeout_ns and the
            # verifier is never called), so the feedback carries the
            # simulator's label and no evidence id. checked_ns is the time of
            # that decision.
            att.set("timed_out")
            self._feedback(att, task, stage="validation", status="timed_out", evidence_id=None,
                           label="sim_attempt", generated_ns=att.ended_ns,
                           checked_ns=sq.now, service_ns=service_ns, wait_ns=wait_ns,
                           reward=0, timely=False, writeback=writeback)
            self._write_attempt(att)
            self._maybe_next_attempt(task)
            return
        verdict = cert.kernel_verdict
        status = {"accept": "proved", "reject": "kernel_reject",
                  "infra_error": "infra_error"}[verdict]
        task.verdict_label = cert.evidence_label
        timely = sq.now <= task.deadline_ns
        if verdict == "accept":
            reward: Optional[int] = 1 if timely else 0
        elif verdict == "reject":
            reward = 0
        else:
            reward = None
        fb = self._feedback(att, task, stage="validation", status=status,
                            evidence_id=cert.certificate_id, label=cert.evidence_label,
                            generated_ns=att.ended_ns, checked_ns=sq.now,
                            service_ns=service_ns, wait_ns=wait_ns, reward=reward,
                            timely=(timely and verdict == "accept") if verdict != "infra_error"
                            else None, writeback=writeback)
        att.set(status)
        att.certificate_id = cert.certificate_id
        self._write_attempt(att)
        if verdict == "accept":
            if not task.accepted:
                task.accepted = True
                task.c_ns = sq.now
                task.accept_label = cert.evidence_label
                task.index_visible_ns = sq.now + self.costs.index_delay_ns
                self.meter.add("index_delay_ns", self.costs.index_delay_ns, seq_id=sq.seq_id,
                               task_id=task.task_id)
                if task.meta.split == "train" and cert.subject == "task_proof":
                    sq.train_accepts.append(_TrainAccept(cert, task.task_id, att.artifact,
                                                         fb.effective_ns))
            self._maybe_close(task)
        else:
            self._maybe_next_attempt(task)

    # ------------------------------------------------------------ index / macros
    def _on_index_visible(self, version: int) -> None:
        sq = self.sq
        v = sq.index.get(version)
        self._emit("index_version_visible", None, {
            "index_version": v.version, "visible_ns": v.visible_ns,
            "added_ids": list(v.added), "removed_ids": list(v.removed),
        }, (v.version,))
        self._library("index_version", str(v.version), {
            "index_version": v.version, "visible_ns": v.visible_ns,
            "added_ids": list(v.added), "removed_ids": list(v.removed)})
        macros = tuple(i for i in v.added if i in sq.macros)
        if macros:
            sq.cache.prefetch(macros, self.costs.macro_cold_ns)   # PREFETCH_DEPS only

    def _on_propose(self) -> None:
        sq = self.sq
        if self.proposer is None or sq.eval_started:
            return
        pm = self.deps.proposer
        traces = []
        for acc in sq.train_accepts:
            if acc.visible_ns > sq.now:
                continue
            task = sq.tasks[acc.task_id]
            traces.append(pm.Trace(
                trace_id=acc.certificate.certificate_id, task_id=acc.task_id, split="train",
                source_group=task.meta.source_group,
                steps=tuple(S.Step.from_dict(s) for s in acc.artifact.steps),
                features=tuple(task.view.features), view=task.view, visible_ns=acc.visible_ns))
        if not traces:
            return
        pm.assert_train_only(traces)
        reasons = self.config.get("proposer", {}).get("reason_by_source")
        if reasons is not None:
            for tr in traces:
                self._library("proposal_origin", tr.trace_id, {
                    "trace_id": tr.trace_id, "task_id": tr.task_id, "visible_ns": tr.visible_ns,
                    "raw_source": tr.source_group,
                    "effective_source": pm.source_reason(tr.source_group, reasons)})
        new = self.proposer.propose(traces, now_ns=sq.now, known=tuple(sorted(sq.candidates)))
        train_ids = sorted(t.task_id for t in self.catalog.values() if t.split == "train")
        dev_ids = sorted(t.task_id for t in self.catalog.values() if t.split == "dev")
        for cand in new:
            if cand.candidate_id in sq.candidates:
                continue
            cand.validate()
            known_traces = {tr.trace_id for tr in traces}
            if not set(cand.parent_trace_ids) <= known_traces:
                raise ReplayError("candidate parent traces must be visible train traces")
            sq.candidates[cand.candidate_id] = cand
            self._library("candidate", cand.candidate_id, cand.to_dict())
            train_views = [(self._view_for_gate(t), self.catalog[t].source_group)
                           for t in train_ids]
            dev_views = [self._view_for_gate(t) for t in dev_ids]
            jobs = list(self.gate.plan_jobs(cand, train_views, dev_views, self.proposer))
            gate = _Gate(candidate=cand, jobs=jobs)
            sq.gates[cand.candidate_id] = gate
            for job in jobs:
                if self.catalog[job.task_id].split not in ("train", "dev"):
                    raise ReplayError(f"gate job on {job.task_id}: only train/dev tasks allowed")
                self._submit_gate_job(cand, job)
            if not jobs:
                self._gate_decide(gate)

    def _submit_gate_job(self, cand: S.Candidate, job: Any) -> None:
        sq = self.sq
        steps = tuple(S.Step(action_id=s.action_id, binding=dict(s.binding)) for s in job.steps)
        view = self._view_for_gate(job.task_id)
        artifact = S.Artifact(task_id=job.task_id, theorem_fingerprint=view.theorem_fingerprint,
                              env_fingerprint=self.env, steps=tuple(s.to_dict() for s in steps),
                              tactic_text=self.menu.render_steps(steps), used_macro_id=None)
        artifact.validate()
        ahash = artifact.artifact_hash()
        self._put("artifacts", dict(artifact.to_dict(), artifact_hash=ahash))
        key = f"gate:{cand.candidate_id}:{job.task_id}"
        service = self.verifier.service_ns(artifact)
        timed_out = self.verifier_timeout_ns is not None and service > self.verifier_timeout_ns
        sq.job_meta[key] = _JobMeta(
            validation_id=S.stable_id("val", self.run_id, sq.seq_id, key), subject="macro_gate",
            task_id=job.task_id, artifact=artifact, artifact_hash=ahash, attempt_no=0,
            timed_out=timed_out, candidate_id=cand.candidate_id, gate_job=job)
        sq.vpool.submit(key, None, now_ns=sq.now,
                        service_ns=self.verifier_timeout_ns if timed_out else service)
        self._request_dispatch()

    def _gate_result(self, meta: _JobMeta, cert: Optional[S.Certificate]) -> None:
        sq = self.sq
        gate = sq.gates[meta.candidate_id]
        gate.results[meta.task_id] = (meta.gate_job, cert)
        if cert is not None:
            status = {"accept": "proved", "reject": "kernel_reject",
                      "infra_error": "infra_error"}[cert.kernel_verdict]
            # Witness result: writeback false, never consumed, never a router update.
            self._make_feedback(
                attempt_id=S.stable_id("gatechk", self.run_id, sq.seq_id, meta.candidate_id,
                                       meta.task_id),
                decision_ids=(), task_id=meta.task_id, censor_cap_ns=sq.now,
                stage="validation", status=status, evidence_id=cert.certificate_id,
                label=cert.evidence_label, generated_ns=sq.now, checked_ns=sq.now,
                service_ns=cert.service_ns, wait_ns=0, reward=None, timely=None,
                writeback=False)
        if len(gate.results) == len(gate.jobs):
            self._gate_decide(gate)

    def _gate_decide(self, gate: _Gate) -> None:
        sq = self.sq
        if gate.decided:
            return
        gate.decided = True
        cand = gate.candidate
        results = [gate.results[j.task_id] for j in gate.jobs
                   if gate.results.get(j.task_id, (None, None))[1] is not None]
        dec = self.gate.decide(cand, results)
        self._library("gate_decision", cand.candidate_id, {
            "candidate_id": dec.candidate_id, "admitted": dec.admitted,
            "reason_code": dec.reason_code, "summary": dict(dec.summary),
            "certificate_ids": list(dec.certificate_ids), "decided_ns": sq.now})
        if not dec.admitted:
            return
        # The admission certificate is the verifier's own aggregate of the
        # accepted gate certificates it produced (diagnostic kind
        # 'aggregate_of_gate_checks'); the simulator only passes them on.
        gate_certs = sorted((cert for _job, cert in results
                             if cert.kernel_verdict == "accept"),
                            key=lambda c: c.certificate_id)
        adm = self.verifier.admission_certificate(cand, gate_certs, gate_summary=dict(dec.summary),
                                                  checked_ns=sq.now)
        self._check_admission(adm, cand, gate_certs)
        self._put_certificate(adm, S.stable_id("adm", self.run_id, sq.seq_id, cand.candidate_id))
        self._emit("evidence_committed", None, {
            "evidence_id": adm.certificate_id, "evidence_kind": "macro", "commit_ns": sq.now,
            "artifact_hash": adm.artifact_hash, "evidence_label": adm.evidence_label,
            "candidate_id": cand.candidate_id,
        }, (adm.certificate_id,))
        version = sq.index.next_version()
        visible = sq.now + self.costs.index_delay_ns
        macro = self.deps.proposer.publish(cand, dec, index_version=version, persist_ns=sq.now,
                                           visible_ns=visible, env_fingerprint=self.env)
        if macro.certificate_id != adm.certificate_id:
            macro = dataclasses.replace(macro, certificate_id=adm.certificate_id)
        macro.validate()
        sq.macros[macro.macro_id] = macro
        got = sq.index.add(visible, (macro.macro_id,), macros=True)
        if got != version:
            raise ReplayError("index version changed during macro publication")
        self._library("macro", macro.macro_id, macro.to_dict())
        self._push(visible, PRIORITY_COMMIT, ("index_visible", version))

    def _check_admission(self, adm: S.Certificate, cand: S.Candidate,
                         gate_certs: Sequence[S.Certificate]) -> None:
        """Consistency of the verifier's admission certificate with what was
        submitted (the simulator checks, it never edits the record)."""
        adm.validate()
        if adm.evidence_label != self.verifier.label or adm.subject != "macro_gate" \
                or adm.task_id is not None or adm.kernel_verdict != "accept":
            raise ReplayError("admission certificate is not an accepted macro_gate record "
                              "of the configured verifier")
        if adm.env_fingerprint != self.env:
            raise ReplayError("admission certificate was checked in another environment")
        want = set(cand.parent_trace_ids) | {c.certificate_id for c in gate_certs}
        if set(adm.dependency_ids) != want:
            raise ReplayError("admission certificate dependencies differ from the origin "
                              "traces and accepted gate certificates")

    # ------------------------------------------------------------ deadlines / stops
    def _on_deadline(self, task: _Task) -> None:
        sq = self.sq
        task.deadline_fired = True
        statuses = [sq.attempts[a].status for a in task.attempt_ids]
        if task.accepted and task.c_ns <= task.deadline_ns:
            status = "delivered"
        elif task.closed:
            status = "closed_before"
        elif "running" in statuses:
            status = "running"
        elif "pending" in statuses:
            status = "pending_verification"
        elif "queued" in statuses or "created" in statuses:
            status = "queued"
        else:
            status = "not_attempted"
        self._emit("task_deadline", task.task_id, {
            "deadline_ns": task.deadline_ns, "status_at_deadline": status,
        }, (sq.seq_id, task.task_id))

    def _on_grace(self, task: _Task) -> None:
        """Grace horizon h_t: running -> timed_out, created/queued ->
        not_attempted; pending verification continues (never stopped by deadlines)."""
        sq = self.sq
        if task.closed:
            return
        task.stopped = True
        for aid in list(task.attempt_ids):
            att = sq.attempts[aid]
            if att.status == "running":
                self._stop_running(att, "timed_out")
            elif att.status in ("created", "queued"):
                self._end_unstarted(att, "not_attempted")
        self._maybe_close(task)

    def _on_cancel(self, task: _Task) -> None:
        """Explicit cancel policy (budget.cancel_after_ns, T05)."""
        sq = self.sq
        if task.closed or task.accepted:
            return
        task.stopped = True
        for aid in list(task.attempt_ids):
            att = sq.attempts[aid]
            if att.status == "running":
                self._stop_running(att, "cancelled")
            elif att.status in ("created", "queued"):
                self._end_unstarted(att, "cancelled")
            elif att.status == "pending":
                if att.job_key is not None:
                    sq.vpool.unsubscribe(att.job_key, att.attempt_id, now_ns=sq.now)
                att.set("cancelled")
                self._feedback(att, task, stage="attempt", status="cancelled", evidence_id=None,
                               label="sim_attempt", generated_ns=sq.now, checked_ns=None,
                               service_ns=att.service_ns, wait_ns=att.wait_ns, reward=None,
                               timely=None, writeback=task.arrival.phase == "train")
                self._write_attempt(att)
        self._maybe_close(task)
        self._request_dispatch()

    def _finalize(self, horizon: int) -> None:
        """Run horizon: running -> cancelled, created/queued -> not_attempted,
        pending stays pending (unresolved, never zero-filled); close every task."""
        sq = self.sq
        open_tasks = sorted((t for t in sq.tasks.values() if not t.closed),
                            key=lambda t: (t.arrival.arrival_ns, t.task_id))
        if not open_tasks:
            return
        sq.clock.advance_to(max(sq.now, horizon))
        for task in open_tasks:
            if not task.deadline_fired:
                self._on_deadline(task)
            for aid in task.attempt_ids:
                att = sq.attempts[aid]
                if att.status == "running":
                    self._stop_running(att, "cancelled")
                elif att.status in ("created", "queued"):
                    self._end_unstarted(att, "not_attempted")
                elif att.status == "pending" and not att.written:
                    self._write_attempt(att)
            task.stopped = True
            self._close(task)

    # ------------------------------------------------------------ side report
    def _storage_read_bytes(self) -> int:
        paths = [self.repo_root / self.config["arrivals_path"]]
        fx = self.repo_root / self.config.get("fixtures_root", "fixtures")
        paths += [fx / "catalog.json", fx / "actions.json"]
        for tid, task in sorted(self.catalog.items()):
            paths.append(fx / "tasks" / task.split / tid / "Challenge.lean")
            paths.append(fx / "sim" / f"{tid}.json")
        return sum(p.stat().st_size for p in paths if p.is_file())

    def _storage_write_bytes(self) -> int:
        names = list(JSONL_FILES) + ["manifest"]
        total = sum((self.run_dir / RUN_FILES[n]).stat().st_size for n in names
                    if (self.run_dir / RUN_FILES[n]).is_file())
        cfg = self.run_dir / CONFIG_COPY_FILE
        return total + (cfg.stat().st_size if cfg.is_file() else 0)

    def _write_report(self) -> None:
        seq0 = self.manifest.sequence_ids[0] if self.manifest.sequence_ids else "run"
        self.meter.add("storage_read_bytes", self._storage_read_bytes(), seq_id=seq0, task_id=None)
        self.meter.add("storage_write_bytes", self._storage_write_bytes(), seq_id=seq0,
                       task_id=None)
        report = {
            "label": "simulated", "banner": S.SIMULATED_BANNER, "run_id": self.run_id,
            "arm": self.arm, "layout": self.layout.value, "clock_domain": FakeClock.domain,
            "units": dict(RESOURCE_COMPONENTS), "status": dict(RESOURCE_STATUS),
            "not_measured": list(NOT_MEASURED),
            "totals": self.meter.totals(),
            "by_task": [dict(seq_id=s, task_id=t, **vec)
                        for (s, t), vec in self.meter.by_task().items()],
            "sequences": [{"seq_id": r.seq_id, "closed_tasks": r.closed_tasks,
                           "end_ns": r.end_ns, "boundary_state_digest": r.boundary_state_digest,
                           "end_state_digest": r.end_state_digest, "cache": dict(r.cache)}
                          for r in self.sequence_results],
            "note": "storage bytes are harness-measured from file sizes; every other "
                    "quantity is simulated on the fake clock; components are never summed.",
        }
        _write_json(self.run_dir / SIM_REPORT_FILE, report)


# ---------------------------------------------------------------- entry points
def _resolve(path: Path, root: Path) -> Path:
    path = Path(path)
    return path if path.is_absolute() else root / path


def _write_host(run_dir: Path, *, repeat_index: int, layout: PhysicalLayout, seed_set: str,
                wall_start_ns: int, real_ns: int, status: str) -> None:
    _write_json(run_dir / RUN_FILES["host"], {
        "note": "host facts; excluded from every hash",
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform_system": platform.system(), "platform_machine": platform.machine(),
        "repeat_index": repeat_index, "layout": layout.value, "seed_set": seed_set,
        "wall_start_ns": wall_start_ns, "wall_end_ns": time.time_ns(),
        "real_elapsed_ns": real_ns, "status": status,
    })


def run_arm(config_path: Path, arm: str, *, runs_root: Path, repo_root: Path,
            seed_set: str = "fixed", repeat_index: int = 0,
            layout: PhysicalLayout = PhysicalLayout.ON_DEMAND,
            crash: Optional[CrashPoint] = None, deps: Optional[SimDeps] = None) -> RunResult:
    """Entry point ``run-arm`` for one arm: build + write manifest, simulate,
    write hashes.json. Reserved arms raise NotImplementedError."""
    if arm not in S.IMPLEMENTED_ARMS:
        raise NotImplementedError(f"arm {arm} is reserved for a later stage")
    deps = deps or SimDeps.default()
    repo_root = Path(repo_root)
    config = deps.manifest.load_config(_resolve(config_path, repo_root))
    manifest = deps.manifest.build_manifest(config, arm, repo_root=repo_root, seed_set=seed_set,
                                            repeat_index=repeat_index)
    if layout is not PhysicalLayout.ON_DEMAND:
        manifest = dataclasses.replace(manifest, factors=dict(manifest.factors,
                                                              layout=layout.value))
        manifest.validate()
    root = _resolve(runs_root, repo_root)
    root.mkdir(parents=True, exist_ok=True)          # the configured runs root
    run_dir = root / run_dir_name(manifest.run_id, repeat_index, layout)
    deps.events.RunDir(run_dir).ensure()
    deps.manifest.write_manifest(run_dir, manifest)
    cfg_path = run_dir / CONFIG_COPY_FILE
    if cfg_path.exists():
        if json.loads(cfg_path.read_text(encoding="utf-8")) != json.loads(json.dumps(config)):
            raise ReplayError(f"{run_dir.name} holds a different config")
    else:
        _write_json(cfg_path, config)
    wall, mono = time.time_ns(), MonotonicClock()
    status = "crashed"
    try:
        sim = Simulator(config=config, manifest=manifest, repo_root=repo_root, run_dir=run_dir,
                        layout=layout, crash=crash, deps=deps)
        result = sim.run()
        status = "complete"
        return result
    finally:
        _write_host(run_dir, repeat_index=repeat_index, layout=layout, seed_set=seed_set,
                    wall_start_ns=wall, real_ns=mono.now_ns(), status=status)


def run_pair(config_path: Path, arm: str, *, runs_root: Path, repo_root: Path,
             seed_set: str = "fixed", deps: Optional[SimDeps] = None) -> Tuple[RunResult, RunResult]:
    """Run the same arm twice (repeat_index 0 and 1) with identical seeds and the
    fake clock. Acceptance: decisions/events hashes equal (host metadata excluded)."""
    a = run_arm(config_path, arm, runs_root=runs_root, repo_root=repo_root, seed_set=seed_set,
                repeat_index=0, deps=deps)
    b = run_arm(config_path, arm, runs_root=runs_root, repo_root=repo_root, seed_set=seed_set,
                repeat_index=1, deps=deps)
    return a, b


def pair_mismatches(a: RunResult, b: RunResult) -> List[str]:
    """Hash names that differ between two repeats (empty = reproduction holds)."""
    return sorted(k for k in set(a.hashes) | set(b.hashes) if a.hashes.get(k) != b.hashes.get(k))


def first_difference(run_a: Path, run_b: Path) -> Optional[Tuple[str, int]]:
    """(file name, 1-based line) of the first differing hashed record, host_meta
    excluded; None if all hashed files agree."""
    for name in HASHED_FILES:
        fa = _read_jsonl(Path(run_a) / RUN_FILES[name])
        fb = _read_jsonl(Path(run_b) / RUN_FILES[name])
        for i in range(max(len(fa), len(fb))):
            ra = S.event_content(fa[i]) if i < len(fa) else None
            rb = S.event_content(fb[i]) if i < len(fb) else None
            if ra != rb:
                return RUN_FILES[name], i + 1
    return None


def _host_value(run_dir: Path, key: str, default: Any) -> Any:
    """One field of an existing host.json (host metadata, never hashed)."""
    try:
        data = json.loads((Path(run_dir) / RUN_FILES["host"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data.get(key, default) if isinstance(data, dict) else default


def _repeat_index_of(run_dir: Path) -> int:
    m = re.search(r"-r(\d+)$", Path(run_dir).name)
    return int(m.group(1)) if m else 0


def resume(run_dir: Path, *, repo_root: Path, deps: Optional[SimDeps] = None) -> RunResult:
    """Recover torn tails, then re-execute the run deterministically from t=0 with
    idempotent appends (existing ids are verified and skipped). After a crash
    the final logs equal those of an uninterrupted run (T04). A successful
    resume rewrites host.json with status 'resumed' (host metadata only,
    outside every hash)."""
    deps = deps or SimDeps.default()
    run_dir = Path(run_dir)
    for name in JSONL_FILES:
        p = run_dir / RUN_FILES[name]
        if p.exists():
            deps.events.recover_tail(p)
    manifest = deps.manifest.read_manifest(run_dir / RUN_FILES["manifest"])
    config = json.loads((run_dir / CONFIG_COPY_FILE).read_text(encoding="utf-8"))
    layout = PhysicalLayout(manifest.factors.get("layout", PhysicalLayout.ON_DEMAND.value))
    repeat_index = _host_value(run_dir, "repeat_index", None)
    if isinstance(repeat_index, bool) or not isinstance(repeat_index, int):
        repeat_index = _repeat_index_of(run_dir)
    seed_set = _host_value(run_dir, "seed_set", None)
    if not isinstance(seed_set, str):
        seed_set = next((name for name, seeds in sorted(config.get("seed_sets", {}).items())
                         if all(manifest.seeds.get(k) == v for k, v in seeds.items())), "unknown")
    wall, mono = time.time_ns(), MonotonicClock()
    sim = Simulator(config=config, manifest=manifest, repo_root=Path(repo_root),
                    run_dir=run_dir, layout=layout, crash=None, deps=deps)
    result = sim.run()
    _write_host(run_dir, repeat_index=repeat_index, layout=layout, seed_set=seed_set,
                wall_start_ns=wall, real_ns=mono.now_ns(), status="resumed")
    return result


def run_hashes(run_dir: Path) -> Dict[str, str]:
    """{'events', 'decisions', 'attempts', 'feedback', 'certificates', 'library'}
    -> order-sensitive hashes excluding host_meta."""
    run_dir = Path(run_dir)
    out = {}
    for name in HASHED_FILES:
        rows = _read_jsonl(run_dir / RUN_FILES[name])
        out[name] = S.events_hash(rows) if name == "events" else S.records_hash(rows)
    return out


@dataclass
class Violation:
    code: str
    detail: str


_HOME_DIRS = ("home", "users")
_LOCAL_PATH = re.compile(r"(?i)(\b[a-z]:[\\/])|" + "|".join(
    r"([\\/]" + d + r"[\\/])" for d in _HOME_DIRS))


def _catalog_splits(repo_root: Path, deps: Optional[SimDeps]) -> Dict[str, str]:
    try:
        d = deps or SimDeps.default()
        cfg_root = Path(repo_root) / "fixtures"
        return {t.task_id: t.split for t in d.theorem.FixtureStore(cfg_root).tasks()}
    except (NotImplementedError, OSError, ValueError, KeyError):
        return {}


def _hidden_bodies(repo_root: Path, deps: Optional[SimDeps]) -> Dict[str, str]:
    """Normalised hidden reference bodies of the held-out and diag_same_source
    tasks, read through theorem.heldout_reference_bodies (consistency_check
    access). Bodies whose rendering depends on no binding (a bare 'decide' or
    'ring') are generic tactics, not answers, and are not searched (the same
    rule as theorem.contamination_report). A hidden reference outside the base
    menu (empty reference path) is an answer and is searched. A stand-in
    theorem module without heldout_reference_bodies (synthetic test inputs)
    is read directly, held-out tasks only."""
    try:
        d = deps or SimDeps.default()
        th = d.theorem
        store = th.FixtureStore(Path(repo_root) / "fixtures")
        access = store.grant_hidden("consistency_check")
        if hasattr(th, "heldout_reference_bodies"):
            return dict(th.heldout_reference_bodies(store, access))
        menu = store.actions()
        out = {}
        for t in store.tasks("heldout"):
            try:
                steps = store.goal_graph(t.task_id, access).reference_path()
                if all(not menu.get(s.action_id).template_slots() for s in steps):
                    continue
            except AttributeError:
                pass
            text = store.hidden_proof(t.task_id, access)
            if hasattr(th, "solution_body"):
                body = th.solution_body(text)
            else:
                body = th.normalize_statement(text.split(":= by", 1)[-1])
            if body:
                out[t.task_id] = body
        return out
    except (NotImplementedError, OSError, ValueError, KeyError):
        return {}


def _admission_problem(adm: Optional[Mapping[str, Any]], macro: Mapping[str, Any],
                       certs: Mapping[Tuple[Any, str], Mapping[str, Any]], seq: Any,
                       env: Optional[str]) -> Optional[str]:
    """Why a macro's admission certificate is not the verifier's aggregate of
    accepted gate checks (None when it is): an accepted, task-less
    'macro_gate' record with diagnostic kind 'aggregate_of_gate_checks' whose
    dependencies are the macro's origin traces (accepted task proofs) plus at
    least one accepted gate check of the same verifier label and environment
    in the same sequence."""
    if adm is None:
        return "no admission certificate"
    if adm.get("kernel_verdict") != "accept" or adm.get("subject") != "macro_gate" \
            or adm.get("task_id") is not None:
        return "admission certificate is not an accepted task-less macro_gate record"
    if (adm.get("diagnostic") or {}).get("kind") != "aggregate_of_gate_checks":
        return "admission certificate is not an aggregate of gate checks"
    if env is not None and adm.get("env_fingerprint") != env:
        return "admission certificate was checked in another environment"
    origins = list(macro.get("origin_trace_ids") or ())
    deps = list(adm.get("dependency_ids") or ())
    if not origins or not set(origins) <= set(deps):
        return "admission certificate does not depend on the macro's origin traces"
    for o in origins:
        c = certs.get((seq, o))
        if c is None or c.get("kernel_verdict") != "accept" or c.get("subject") != "task_proof":
            return f"origin trace {o} is not an accepted task proof"
    gates = [d for d in deps if d not in set(origins)]
    if not gates:
        return "admission certificate has no gate check"
    for g in gates:
        c = certs.get((seq, g))
        if (c is None
                or c.get("subject") != "macro_gate"
                or c.get("task_id") is None
                or c.get("kernel_verdict") != "accept"
                or c.get("evidence_label") != adm.get("evidence_label")
                or c.get("env_fingerprint") != adm.get("env_fingerprint")):
            return f"dependency {g} is not an accepted gate check of the same verifier"
    return None


def check_invariants(run_dir: Path, *, repo_root: Path,
                     deps: Optional[SimDeps] = None) -> List[Violation]:
    """Offline invariants I1-I12 over one run directory.

    I1 envelope and contiguous event_seq; I2 unique ids and keys; I3 decisions
    and consumption read only visible evidence, and every id an
    index_version_visible event adds (for a macro, its admission certificate)
    has an evidence_committed event in the same sequence with commit_ns <=
    visible_ns; I4 exactly-once consumption of writeback train feedback; I5
    legal attempt status sequences; I6 one arrival / deadline / close per
    arrival; I7 y = 1 iff an accepted checker certificate was delivered by
    d_t; I8 candidates from visible train traces, gate jobs on train/dev only;
    I9 macro use tied to an admission certificate that aggregates accepted
    gate checks, with origin traces and macro provenance; I10 time order per
    sequence; I11 no floats, local paths or early reference proofs; I12
    hashes."""
    run_dir = Path(run_dir)
    out: List[Violation] = []

    def bad(code: str, detail: str) -> None:
        out.append(Violation(code, detail))

    files: Dict[str, List[Dict[str, Any]]] = {}
    for name in JSONL_FILES:
        try:
            files[name] = _read_jsonl(run_dir / RUN_FILES[name], reject_floats=True)
        except ReplayError as exc:
            bad("I11" if "float" in str(exc) else "I1", str(exc))
            files[name] = _read_jsonl(run_dir / RUN_FILES[name])
    man_path = run_dir / RUN_FILES["manifest"]
    manifest = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {}
    env = manifest.get("env_fingerprint")
    events = files["events"]

    # I1 envelope + contiguous event_seq; I2 unique ids/keys; I10 time order per seq
    counters: Dict[str, int] = {}
    last_t: Dict[str, int] = {}
    ids: Counter = Counter()
    keys: Counter = Counter()
    for i, ev in enumerate(events):
        try:
            S.validate_event(ev)
        except S.SchemaError as exc:
            bad("I1", f"events line {i + 1}: {exc}")
            continue
        sid = ev["seq_id"]
        if ev["event_seq"] != counters.get(sid, 0):
            bad("I1", f"events line {i + 1}: event_seq {ev['event_seq']} != {counters.get(sid, 0)}")
        counters[sid] = ev["event_seq"] + 1
        ids[ev["event_id"]] += 1
        keys[(sid, ev["idempotency_key"])] += 1
        if ev["recorded_ns"] < last_t.get(sid, 0):
            bad("I10", f"events line {i + 1}: recorded_ns goes backwards in {sid}")
        last_t[sid] = ev["recorded_ns"]
    for k, n in ids.items():
        if n > 1:
            bad("I2", f"event id {k} appears {n} times")
    for k, n in keys.items():
        if n > 1:
            bad("I2", f"idempotency key {k[1]} appears {n} times in {k[0]}")

    by_kind: Dict[str, List[Dict[str, Any]]] = {}
    for ev in events:
        by_kind.setdefault(ev.get("type"), []).append(ev)
    arrivals = {(e["seq_id"], e["task_id"]): e["payload"] for e in by_kind.get("task_arrived", [])}

    # visibility map: per seq, id -> earliest visible_ns
    vis: Dict[str, Dict[str, int]] = {}

    def seen(seq: str, ident: Optional[str], t: int) -> None:
        if ident:
            m = vis.setdefault(seq, {})
            m[ident] = min(t, m.get(ident, t))

    macro_cert = {(r.get("seq_id"), r["record"]["macro_id"]): r["record"]["certificate_id"]
                  for r in files["library"] if r.get("record_type") == "macro"}
    for e in by_kind.get("index_version_visible", []):
        for ident in e["payload"]["added_ids"]:
            seen(e["seq_id"], ident, e["payload"]["visible_ns"])
            # a visible macro carries its admission certificate
            seen(e["seq_id"], macro_cert.get((e["seq_id"], ident)), e["payload"]["visible_ns"])

    # I3 (durable commit before visibility): evidence enters the index only
    # after its evidence_committed ACK in the same sequence.
    committed: Dict[Tuple[str, str], int] = {}
    for e in by_kind.get("evidence_committed", []):
        p = e["payload"]
        key = (e["seq_id"], p["evidence_id"])
        committed[key] = min(p["commit_ns"], committed.get(key, p["commit_ns"]))
    for e in by_kind.get("index_version_visible", []):
        p, seq = e["payload"], e["seq_id"]
        for ident in p["added_ids"]:
            need = macro_cert.get((seq, ident), ident)
            t_commit = committed.get((seq, need))
            if t_commit is None:
                bad("I3", f"index version {p['index_version']} in {seq} makes {ident} visible "
                          f"without a durable commit of {need}")
            elif t_commit > p["visible_ns"]:
                bad("I3", f"index version {p['index_version']} in {seq} makes {ident} visible "
                          f"at {p['visible_ns']} before its commit at {t_commit}")
    fb_by_id = {f["event_id"]: f for f in files["feedback"]}
    for f in files["feedback"]:
        seen(f["seq_id"], f["event_id"], f["effective_ns"])
        if f.get("stage") == "validation":
            seen(f["seq_id"], f.get("evidence_id"), f["effective_ns"])

    # I3 decisions read only visible evidence
    for d in files["decisions"]:
        if not all(k in d for k in ("decision_id", "seq_id", "decision_ns")):
            bad("I1", f"malformed decision record {str(d)[:60]}")
            continue
        m = vis.get(d["seq_id"], {})
        for eid in d.get("visible_evidence_ids", []):
            if eid not in m:
                bad("I3", f"decision {d['decision_id']} read unknown evidence {eid}")
            elif m[eid] > d["decision_ns"]:
                bad("I3", f"decision {d['decision_id']} read {eid} before it was visible")

    # I4 exactly-once consumption of writeback train feedback
    consumed: Counter = Counter()
    for e in by_kind.get("feedback_consumed", []):
        p = e["payload"]
        consumed[(p["consumer"], p["feedback_event_id"])] += 1
        fb = fb_by_id.get(p["feedback_event_id"])
        if fb is None:
            bad("I4", f"consumed feedback {p['feedback_event_id']} does not exist")
            continue
        if not fb.get("writeback"):
            bad("I4", f"feedback {fb['event_id']} with writeback false was consumed")
        arr = arrivals.get((fb["seq_id"], fb["task_id"]))
        if arr is not None and arr.get("phase") != "train":
            bad("I4", f"eval-phase feedback {fb['event_id']} was consumed")
        if p["visible_ns"] > p["decision_ns"]:
            bad("I3", f"feedback {fb['event_id']} consumed before visible")
    for k, n in consumed.items():
        if n > 1:
            bad("I4", f"{k[0]} consumed {k[1]} {n} times")

    # I5 attempt status sequences
    started = {e["payload"]["attempt_id"] for e in by_kind.get("attempt_started", [])}
    ended = {e["payload"]["attempt_id"]: e["payload"]["status"]
             for e in by_kind.get("attempt_ended", [])}
    for a in files["attempts"]:
        aid, final = a["attempt_id"], a["status"]
        path = ["created", "queued"]
        if aid in started or a.get("started_ns") is not None:
            path.append("running")
            es = ended.get(aid)
            if es is None:
                bad("I5", f"attempt {aid} started but never ended")
                continue
            path.append(es)
            if es != final:
                path.append(final)
        else:
            path.append(final)
        try:
            for x, y in zip(path, path[1:]):
                S.check_attempt_transition(x, y)
        except S.SchemaError as exc:
            bad("I5", f"attempt {aid}: {exc}")
        if final == "proved" and not a.get("certificate_id"):
            bad("I5", f"attempt {aid} proved without a certificate")

    # I6 one arrival / deadline / close per arrival
    for kind in ("task_arrived", "task_deadline", "task_closed"):
        cnt = Counter((e["seq_id"], e["task_id"]) for e in by_kind.get(kind, []))
        for key in set(cnt) | set(arrivals):
            if cnt.get(key, 0) != 1:
                bad("I6", f"{kind} for {key} appears {cnt.get(key, 0)} times")

    # certificates by (seq, certificate_id)
    certs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for c in files["certificates"]:
        certs.setdefault((c.get("seq_id"), c["certificate_id"]), c)

    # I7 y = 1 iff an accepted checker certificate with matching goal/env was
    # delivered to an attempt of the task by d_t (a job that finished after its
    # last subscriber left delivers nothing).
    accepted: Dict[Tuple[str, str], int] = {}
    for f in files["feedback"]:
        if f.get("stage") != "validation" or f.get("status") != "proved":
            continue
        c = certs.get((f.get("seq_id"), f.get("evidence_id")))
        if c is None or c.get("subject") != "task_proof":
            continue
        key = (f["seq_id"], f["task_id"])
        arr = arrivals.get(key)
        if (arr is None
                or c.get("kernel_verdict") != "accept"
                or c["evidence_label"] not in S.CERTIFICATE_LABELS
                or c["theorem_fingerprint"] != arr["theorem_fingerprint"]
                or (env is not None and c["env_fingerprint"] != env)):
            bad("I7", f"proved feedback {f['event_id']} lacks a matching accepted certificate")
            continue
        accepted[key] = min(f["checked_ns"], accepted.get(key, f["checked_ns"]))
    for e in by_kind.get("task_closed", []):
        p, key = e["payload"], (e["seq_id"], e["task_id"])
        arr = arrivals.get(key)
        if arr is None:
            continue
        expect = 1 if key in accepted and accepted[key] <= arr["deadline_ns"] else 0
        if p["y"] != expect:
            bad("I7", f"{key}: y={p['y']} but expected {expect}")
        if expect == 1 and p["c_ns"] != accepted[key]:
            bad("I7", f"{key}: c_ns {p['c_ns']} != first accept {accepted[key]}")

    # I8 candidates from visible train traces; gate jobs on train/dev only
    splits = {k[1]: v["split"] for k, v in arrivals.items()}
    splits.update(_catalog_splits(repo_root, deps))
    phases = {k: v["phase"] for k, v in arrivals.items()}
    lib = files["library"]
    for rec in lib:
        if rec.get("record_type") != "candidate":
            continue
        cand, seq = rec["record"], rec.get("seq_id")
        for tid in cand.get("parent_trace_ids", []):
            c = certs.get((seq, tid))
            if c is None or c["kernel_verdict"] != "accept" or c["subject"] != "task_proof":
                bad("I8", f"candidate {cand['candidate_id']}: parent {tid} is not an accepted proof")
                continue
            if splits.get(c["task_id"]) not in (None, "train"):
                bad("I8", f"candidate {cand['candidate_id']}: parent {tid} is not train split")
            if vis.get(seq, {}).get(tid, cand["created_ns"] + 1) > cand["created_ns"]:
                bad("I8", f"candidate {cand['candidate_id']}: parent {tid} not visible in time")
    for e in by_kind.get("validation_started", []):
        p = e["payload"]
        if p["subject"] != "macro_gate":
            continue
        gt = p.get("gate_task_id")
        if splits.get(gt) not in (None, "train", "dev") or phases.get((e["seq_id"], gt)) == "eval":
            bad("I8", f"gate job on {gt}, which is not a train/dev task")

    # I9 macro use tied to visible, accepted admission evidence; the admission
    # certificate is the verifier's aggregate of accepted gate checks
    macros = {(r.get("seq_id"), r["record"]["macro_id"]): r["record"]
              for r in lib if r.get("record_type") == "macro"}
    for (seq, mid), m in sorted(macros.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        problem = _admission_problem(certs.get((seq, m["certificate_id"])), m, certs, seq, env)
        if problem:
            bad("I9", f"macro {mid} in {seq}: {problem}")
    attempts = {a["attempt_id"]: a for a in files["attempts"]}
    for d in files["decisions"]:
        mid = d.get("used_macro_id")
        if not mid or "seq_id" not in d:
            continue
        seq = d["seq_id"]
        m = macros.get((seq, mid))
        if m is None:
            bad("I9", f"decision {d['decision_id']} uses unknown macro {mid}")
            continue
        if vis.get(seq, {}).get(mid, d["decision_ns"] + 1) > d["decision_ns"]:
            bad("I9", f"decision {d['decision_id']} used {mid} before it was visible")
        adm = certs.get((seq, m["certificate_id"]))
        if adm is None or adm["kernel_verdict"] != "accept" or not m.get("origin_trace_ids"):
            bad("I9", f"macro {mid} lacks an accepted admission certificate or origin traces")
        if d.get("macro_certificate_id") != m["certificate_id"]:
            bad("I9", f"decision {d['decision_id']} cites the wrong macro certificate")
        a = attempts.get(d.get("attempt_id"))
        if a is not None and a["status"] == "proved":
            c = certs.get((seq, a["certificate_id"]))
            if c is None or c.get("used_macro_id") != mid \
                    or c.get("macro_certificate_id") != m["certificate_id"] \
                    or list(c.get("origin_trace_ids", [])) != list(m["origin_trace_ids"]):
                bad("I9", f"certificate of {a['attempt_id']} does not carry the macro provenance")

    # I11 no local paths, no held-out reference proof before first arrival
    for name in JSONL_FILES + ("manifest",):
        p = run_dir / RUN_FILES[name]
        if p.exists() and _LOCAL_PATH.search(p.read_text(encoding="utf-8")):
            bad("I11", f"{RUN_FILES[name]} contains a local path")
    bodies = _hidden_bodies(repo_root, deps)
    if bodies:
        art_text = {r["artifact_hash"]: r.get("tactic_text", "") for r in files["artifacts"]}
        d_mod = (deps or SimDeps.default()).theorem
        made: List[Tuple[str, int, str]] = []
        for e in by_kind.get("attempt_ended", []):
            h = e["payload"].get("artifact_hash")
            if h in art_text:
                made.append((e["seq_id"], e["recorded_ns"], d_mod.normalize_statement(art_text[h])))
        lib_text = d_mod.normalize_statement(" ".join(S.canonical_json(r) for r in lib))
        for tid, body in bodies.items():
            if body in lib_text:
                bad("I11", f"reference proof of {tid} occurs in the library")
            for seq, t, text in made:
                arr = arrivals.get((seq, tid))
                if arr is not None and t < arr["arrival_ns"] and body in text:
                    bad("I11", f"reference proof of {tid} produced before its arrival in {seq}")

    # I12 hashes
    hp = run_dir / RUN_FILES["hashes"]
    if hp.exists():
        stored = json.loads(hp.read_text(encoding="utf-8"))
        try:
            now = run_hashes(run_dir)
        except (S.SchemaError, ReplayError) as exc:
            bad("I12", f"logs cannot be hashed: {exc}")
            now = {}
        for k in HASHED_FILES:
            if now and stored.get(k) != now[k]:
                bad("I12", f"hash of {k} differs from hashes.json")
    else:
        bad("I12", "hashes.json is missing")
    return out


def replay_log(run_dir: Path, *, repo_root: Path,
               deps: Optional[SimDeps] = None) -> Dict[str, Any]:
    """Entry point ``replay``: rebuild attempts, feedback counts, library versions
    and task outcomes from the logs alone; run check_invariants; recompute
    hashes and compare with hashes.json. Returns a report dict."""
    run_dir = Path(run_dir)
    violations = check_invariants(run_dir, repo_root=repo_root, deps=deps)
    events = _read_jsonl(run_dir / RUN_FILES["events"])
    attempts = _read_jsonl(run_dir / RUN_FILES["attempts"])
    feedback = _read_jsonl(run_dir / RUN_FILES["feedback"])
    library = _read_jsonl(run_dir / RUN_FILES["library"])
    consumed = Counter(e["payload"]["consumer"] for e in events
                       if e.get("type") == "feedback_consumed")
    versions: Dict[str, int] = {}
    for e in events:
        if e.get("type") == "index_version_visible":
            versions[e["seq_id"]] = max(versions.get(e["seq_id"], 0),
                                        e["payload"]["index_version"])
    closed = [e for e in events if e.get("type") == "task_closed"]
    try:
        hashes: Dict[str, Optional[str]] = dict(run_hashes(run_dir))
    except (S.SchemaError, ReplayError):
        hashes = {k: None for k in HASHED_FILES}
    hp = run_dir / RUN_FILES["hashes"]
    stored = json.loads(hp.read_text(encoding="utf-8")) if hp.exists() else {}
    return {
        "label": "simulated",
        "banner": S.SIMULATED_BANNER,
        "run": run_dir.name,
        "ok": not violations,
        "violations": [dataclasses.asdict(v) for v in violations],
        "hashes": hashes,
        "hashes_match": all(hashes[k] is not None and stored.get(k) == hashes[k]
                            for k in HASHED_FILES),
        "attempt_status_counts": dict(sorted(Counter(a["status"] for a in attempts).items())),
        "feedback_rows": len(feedback),
        "feedback_consumed": dict(sorted(consumed.items())),
        "library_versions": dict(sorted(versions.items())),
        "macros_published": sum(1 for r in library if r.get("record_type") == "macro"),
        "candidates": sum(1 for r in library if r.get("record_type") == "candidate"),
        "task_outcomes": dict(sorted(Counter(e["payload"]["outcome"] for e in closed).items())),
        "timely_checked": sum(e["payload"]["y"] for e in closed),
        "arrivals": sum(1 for e in events if e.get("type") == "task_arrived"),
    }
