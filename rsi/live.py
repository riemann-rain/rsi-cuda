"""The live core of stage ``fixed_library_online``: one orchestrator thread
with a heap of timed events and a completion queue fed by the scorer and the
two checkers, run on a real clock (``mode`` "real") or on a virtual clock
with scheduled workers and no threads (``mode`` "virtual"); blocks and the
block schedule.

Same-time order: completion < commit < deadline < arrival < dispatch. On the
real clock the watermark rule (``watermark/0.1.0``) processes a timed event
at t only when now >= t + L and after every completion stamped <= t has been
drained; a completion stamped before an item already processed is still
processed, and the block is flagged ``ordering``. Times on the real clock
are measured (integer ns from the block origin); times on the virtual clock
are computed from the workers' service times. The core reads no hidden
material and starts no process: the checkers and the scorer are passed in.
"""

from __future__ import annotations

import heapq
import json
import queue
import random
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import schema as S
from .events import JsonlWriter, event_id_for, idempotency_key
from .liveproto import (LIVE_ATTEMPT_LABEL, SESSION_LABEL, SESSION_RECHECK_LABEL, Budget,
                        CheckOutcome, CheckRequest, LiveScore, LiveScoreRequest)
from .metrics import TaskOutcome
from .schema import (Artifact, AttemptRecord, Certificate, CheckRecord, Decision, Feedback,
                     LiveScoreRecord, Step, TaskArrival, canonical_json, stable_id)

if TYPE_CHECKING:
    from .events import RunDir
    from .grammar import MenuGrammar
    from .liveproto import Checker, Clock, Scorer
    from .pilot import EstimateTable, VerdictTable
    from .router import LiveRouter
    from .theorem import ActionMenu, FixtureStore

COMPLETION, COMMIT, DEADLINE, ARRIVAL, DISPATCH = 0, 1, 2, 3, 4
WATERMARK_RULE = "watermark/0.1.0"
SCHEDULE_ORDER = "latin_square/0.1.0"
SESSION_VERSION = "lean-session/0.1.0"
BLOCK_FLAGS = ("restart", "recheck_disagrees", "table_disagrees", "ordering",
               "nondeterministic_device", "drift", "env_end_failed", "replay_disagrees",
               "lean_error", "infra_error")
RECORD_FILES = ("events", "decisions", "attempts", "feedback", "certificates", "artifacts",
                "library", "checks", "scores")
SEED_SETS = ("fixed", "alt")


class LiveRefused(RuntimeError):
    """A block or schedule was refused before anything started (guards,
    missing pilot files, a reserved arm)."""


class RealClock:
    """liveproto.Clock on the host's performance counter, from the block
    origin."""

    domain = "monotonic"

    def __init__(self) -> None:
        self._origin = time.perf_counter_ns()

    def now_ns(self) -> int:
        return time.perf_counter_ns() - self._origin


class VirtualClock:
    """liveproto.Clock driven by the core."""

    domain = "virtual"

    def __init__(self, start_ns: int = 0) -> None:
        self._t = int(start_ns)

    def now_ns(self) -> int:
        return self._t

    def advance_to(self, t_ns: int) -> None:
        if t_ns < self._t:
            raise ValueError("a virtual clock never goes back")
        self._t = int(t_ns)


def clock_step_ns(clock: Any, samples: int = 2000) -> int:
    """The smallest positive step seen between successive readings (measured);
    a block refuses a clock coarser than 1 ms."""
    best = None
    last = clock.now_ns()
    for _ in range(samples):
        now = clock.now_ns()
        if now > last and (best is None or now - last < best):
            best = now - last
        last = now
    return best if best is not None else 0


@dataclass(frozen=True)
class BlockSpec:
    arm: str
    seed_set: str
    seq_id: str
    replicate: int
    position: int
    deadline_units: str = "4/1"
    variant: str = "declared"
    model_role: str = "primary"

    def key(self) -> str:
        return f"{self.arm}-{self.seed_set}-{self.seq_id}"


@dataclass(frozen=True)
class BlockResult:
    """``status``: "complete", "crashed" or "incomplete". ``flags`` among
    restart, recheck_disagrees, table_disagrees, ordering,
    nondeterministic_device, drift and env_end_failed (and replay_disagrees,
    lean_error, infra_error)."""

    spec: BlockSpec
    status: str
    flags: Tuple[str, ...]
    hashes: Dict[str, str]
    outcomes: Tuple[TaskOutcome, ...]
    block_dir: Optional[Path]


# ---------------------------------------------------------------- core state
@dataclass
class _Attempt:
    attempt_id: str
    task: "_Task"
    attempt_no: int
    created_ns: int
    status: str = "queued"
    started_ns: Optional[int] = None
    ended_ns: Optional[int] = None
    steps: List[Step] = field(default_factory=list)
    decision_ids: List[str] = field(default_factory=list)
    decision_states: List[str] = field(default_factory=list)
    decision_steps: List[int] = field(default_factory=list)
    artifact: Optional[Artifact] = None
    reason: Optional[str] = None
    certificate_id: Optional[str] = None
    claim: Optional[str] = None
    planning_ns: int = 0
    service_ns: int = 0
    wait_ns: int = 0
    verifier_ns: int = 0
    a_outcome: Optional[CheckOutcome] = None
    c_ns: Optional[int] = None
    timely: Optional[bool] = None


@dataclass
class _Task:
    index: int
    arrival: TaskArrival
    row: Dict[str, Any]
    view: Any
    spec: Any
    attempts: List[_Attempt] = field(default_factory=list)
    tried_failed: Set[Tuple[str, str]] = field(default_factory=set)
    closed: bool = False
    grace_passed: bool = False
    stop: bool = False
    admitted: bool = True
    outcome: Optional[TaskOutcome] = None


@dataclass
class _Job:
    kind: str                     # "score" | "A" | "B"
    job_id: str
    attempt: _Attempt
    request: Any
    submitted_ns: int
    started_ns: int = 0
    concurrent: int = 0


_STATUS_OUTCOME = {"pending": "pending", "timed_out": "timed_out", "cancelled": "cancelled",
                   "infra_error": "infra_error", "kernel_reject": "kernel_reject",
                   "inapplicable": "inapplicable", "not_attempted": "not_attempted",
                   "queued": "not_attempted", "created": "not_attempted",
                   "running": "cancelled"}


def _plain(obj: Any) -> Any:
    return json.loads(canonical_json(obj))


class LiveCore:
    """One block: the arrivals of one sequence under one arm."""

    def __init__(self, *, spec: BlockSpec, config: Mapping[str, Any], budget: Budget,
                 arrivals: Sequence[TaskArrival], store: FixtureStore, menu: ActionMenu,
                 grammar: MenuGrammar, router: LiveRouter, scorer: Scorer, checker_a: Checker,
                 checker_b: Checker, table: VerdictTable, estimates: EstimateTable,
                 clock: Clock, mode: str, out: Optional[RunDir]) -> None:
        if mode not in ("real", "virtual"):
            raise ValueError("mode is 'real' or 'virtual'")
        if (mode == "virtual") != (clock.domain == "virtual"):
            raise ValueError("a virtual block needs a virtual clock and a real block a real one")
        if not arrivals:
            raise ValueError("a block needs at least one arrival")
        seqs = {a.seq_id for a in arrivals}
        if len(seqs) != 1:
            raise ValueError("a block runs one sequence")
        self.spec, self.config, self.budget = spec, config, budget
        self.store, self.menu, self.g, self.router = store, menu, grammar, router
        self.scorer, self.checkers = scorer, {"A": checker_a, "B": checker_b}
        self.table, self.estimates, self.clock, self.mode = table, estimates, clock, mode
        self.out = out
        self.seq = seqs.pop()
        self.run_id = stable_id("live", spec.arm, spec.seed_set, spec.seq_id, spec.replicate,
                                spec.position, spec.variant, spec.deadline_units,
                                spec.model_role)
        self.tasks = [self._task(k, a) for k, a in enumerate(
            sorted(arrivals, key=lambda a: (a.arrival_ns, a.task_id)))]
        self.records: Dict[str, List[Dict[str, Any]]] = {n: [] for n in RECORD_FILES}
        self.flags: Set[str] = set()
        self.lags: List[int] = []
        self.processing: List[Tuple[int, int, str]] = []
        self._writers: Dict[str, JsonlWriter] = {}
        self._heap: List[Tuple[int, int, int, str, Any]] = []
        self._n = 0
        self._fifo: List[_Attempt] = []
        self._prover: Optional[_Attempt] = None
        self._queues: Dict[str, List[_Job]] = {"A": [], "B": []}
        self._busy: Dict[str, Optional[_Job]] = {"A": None, "B": None}
        self._feedback: List[Feedback] = []
        self._blamed: Dict[str, Optional[str]] = {}
        self._consumed: Set[str] = set()
        self._decisions: Dict[str, Decision] = {}
        self._dispatch_pending = False
        self._ended = False
        self._last_key = (-1, -1)
        self._last_rec = 0
        self._inflight = 0
        self._done: "queue.Queue[Any]" = queue.Queue()
        self._threads: List[threading.Thread] = []
        self._inputs: Dict[str, "queue.Queue[Any]"] = {}
        # light: no records, no validation (prediction runs; outcomes and
        # decisions only); cache: request sets and exclusions shared by runs
        # over the same fixtures (they depend on the visible task only).
        self.light = False
        self.cache: Dict[Any, Any] = {}

    # -- set-up
    def _task(self, k: int, a: TaskArrival) -> _Task:
        row = self.store.task(a.task_id).to_dict()
        return _Task(k, a, row, self.store.view(a), self.store.spec(a.task_id))

    def _push(self, t: int, prio: int, kind: str, data: Any) -> None:
        self._n += 1
        heapq.heappush(self._heap, (int(t), prio, self._n, kind, data))

    def _now(self) -> int:
        return self.clock.now_ns()

    # -- records
    def _write(self, name: str, record: Mapping[str, Any]) -> None:
        if self.light:
            return
        rec = _plain(dict(record))
        self.records[name].append(rec)
        if self.out is not None:
            w = self._writers.get(name)
            if w is None:
                w = self._writers[name] = JsonlWriter(Path(self.out.root) / f"{name}.jsonl",
                                                      fsync=(name == "feedback"))
            w.append(rec)

    def _emit(self, kind: str, task_id: Optional[str], t: int, payload: Mapping[str, Any],
              *parts: Any) -> None:
        if self.light:
            return
        t = max(int(t), self._last_rec)
        self._last_rec = t
        key = idempotency_key(kind, *parts)
        ev = {"schema_version": S.SCHEMA_VERSION, "event_id": event_id_for(self.run_id, self.seq, key),
              "run_id": self.run_id, "seq_id": self.seq, "event_seq": len(self.records["events"]),
              "type": kind, "recorded_ns": t, "task_id": task_id, "idempotency_key": key,
              "clock_domain": "monotonic" if self.mode == "real" else "fake",
              "payload": _plain(dict(payload)), "host_meta": {}}
        S.validate_event(ev)
        self._write("events", ev)

    # -- run
    def run(self) -> BlockResult:
        self.router.reset_sequence(self.seq)
        last = 0
        for task in self.tasks:
            a = task.arrival
            self._push(a.arrival_ns, ARRIVAL, "arrival", task)
            self._push(a.deadline_ns, DEADLINE, "deadline", task)
            self._push(a.deadline_ns + self.budget.grace_ns, DEADLINE, "grace", task)
            last = max(last, a.deadline_ns)
        self._push(last + self.budget.horizon_ns, DEADLINE, "horizon", None)
        self._write("library", {"key": "base", "library_version": 0,
                                "menu_version": self.menu.version,
                                "menu_digest": self.menu.digest()})
        if self.out is not None:
            info = {"spec": self.spec.__dict__, "run_id": self.run_id, "seq_id": self.seq,
                    "mode": self.mode, "budget": self.budget.__dict__,
                    "policy_version": self.router.policy_version,
                    "watermark_rule": WATERMARK_RULE}
            with open(Path(self.out.root) / "block.json", "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write(canonical_json(info) + "\n")
        if self.mode == "real":
            self._start_threads()
        try:
            while True:
                item = self._next_item()
                if item is None:
                    break
                self._handle(*item)
        finally:
            if self.mode == "real":
                self._stop_threads()
            for w in self._writers.values():
                w.close()
            if self.out is not None:
                for name in RECORD_FILES:   # every record file exists, empty if unused
                    if name not in self._writers and not self.light:
                        open(Path(self.out.root) / f"{name}.jsonl", "ab").close()
                with open(Path(self.out.root) / "processing.jsonl", "w", encoding="utf-8",
                          newline="\n") as fh:
                    lags = iter(self.lags)
                    for t, prio, kind in self.processing:
                        lag = next(lags, None) if self.mode == "real" and prio else None
                        fh.write(canonical_json({"t_ns": t, "prio": prio, "kind": kind,
                                                 "lag_ns": lag}) + "\n")
        outcomes = tuple(t.outcome for t in self.tasks if t.outcome is not None)
        hashes = {"events": S.events_hash(self.records["events"])}
        for name in RECORD_FILES[1:]:
            hashes[name] = S.records_hash(self.records[name])
        return BlockResult(self.spec, "complete", tuple(sorted(self.flags)), hashes, outcomes,
                           Path(self.out.root) if self.out is not None else None)

    def _next_item(self) -> Optional[Tuple[int, int, str, Any]]:
        if self.mode == "virtual":
            if not self._heap:
                return None
            t, prio, _, kind, data = heapq.heappop(self._heap)
            self.clock.advance_to(max(t, self.clock.now_ns()))
            return self._ordered(t, prio, kind, data)
        while True:
            self._drain(0)
            if not self._heap:
                if self._inflight == 0:
                    return None
                self._drain(None)
                continue
            t, prio, _, kind, data = self._heap[0]
            now = self.clock.now_ns()
            action, wait = select_next(t, prio, now, self.budget.watermark_ns)
            if action == "process":
                heapq.heappop(self._heap)
                if prio != COMPLETION:
                    self.lags.append(now - t)
                return self._ordered(t, prio, kind, data)
            self._drain(wait)

    def _ordered(self, t: int, prio: int, kind: str, data: Any) -> Tuple[int, int, str, Any]:
        self.processing.append((t, prio, kind))
        if (t, prio) < self._last_key:
            self.flags.add("ordering")
        else:
            self._last_key = (t, prio)
        return t, prio, kind, data

    def _drain(self, timeout_ns: Optional[int]) -> None:
        try:
            if timeout_ns == 0:
                item = self._done.get_nowait()
            else:
                item = self._done.get(timeout=None if timeout_ns is None else timeout_ns / 1e9)
        except queue.Empty:
            return
        while True:
            stamp, job, res, exc = item
            self._inflight -= 1
            self._push(stamp, COMPLETION, "done", (job, res, exc))
            try:
                item = self._done.get_nowait()
            except queue.Empty:
                return

    def _start_threads(self) -> None:
        for kind, worker in (("score", self.scorer), ("A", self.checkers["A"]),
                             ("B", self.checkers["B"])):
            q: "queue.Queue[Any]" = queue.Queue()
            self._inputs[kind] = q
            th = threading.Thread(target=self._work, args=(kind, worker, q), daemon=True)
            th.start()
            self._threads.append(th)

    def _stop_threads(self) -> None:
        for q in self._inputs.values():
            q.put(None)
        for th in self._threads:
            th.join()

    def _work(self, kind: str, worker: Any, q: "queue.Queue[Any]") -> None:
        while True:
            job = q.get()
            if job is None:
                return
            res, exc = None, None
            try:
                if kind == "score":
                    res = worker.score(job.request)
                else:
                    res = worker.check(replace(job.request, concurrent_jobs=job.concurrent))
            except BaseException as e:      # handed to the orchestrator thread
                exc = e
            self._done.put((self.clock.now_ns(), job, res, exc))

    def _start(self, job: _Job) -> None:
        now = self._now()
        job.started_ns = now
        if job.kind in ("A", "B"):
            other = "B" if job.kind == "A" else "A"
            job.concurrent = 1 if self._busy[other] is not None else 0
            self._busy[job.kind] = job
            check = self.checkers[job.kind]
            self._emit("validation_started", job.attempt.task.arrival.task_id, now, {
                "validation_id": job.job_id, "subject": "task_proof",
                "verifier_label": SESSION_LABEL, "started_ns": now,
                "artifact_hash": job.attempt.artifact.artifact_hash(),
                "subscribers": [job.attempt.attempt_id],
                "stage": "attempt_check" if job.kind == "A" else "delivery_recheck",
                "role": job.kind, "job_id": job.job_id, "queue_ns": now - job.submitted_ns},
                job.job_id, "start")
        if self.mode == "virtual":
            if job.kind == "score":
                res: Any = self.scorer.score(job.request)
            else:
                res = check.check(replace(job.request, concurrent_jobs=job.concurrent))
            self._push(now + int(res.service_ns), COMPLETION, "done", (job, res, None))
        else:
            self._inflight += 1
            self._inputs[job.kind].put(job)

    # -- handlers
    def _handle(self, t: int, prio: int, kind: str, data: Any) -> None:
        if kind == "arrival":
            self._on_arrival(data, t)
        elif kind == "deadline":
            self._on_deadline(data, t)
        elif kind == "grace":
            self._on_grace(data, t)
        elif kind == "horizon":
            self._on_horizon(t)
        elif kind == "dispatch":
            self._dispatch_pending = False
            self._dispatch()
        else:
            job, res, exc = data
            if exc is not None:
                raise exc
            self._on_done(job, res, t)
        self._request_dispatch()

    def _request_dispatch(self) -> None:
        if self._ended or self._dispatch_pending:
            return
        ready = (self._prover is None and self._fifo) or any(
            self._busy[k] is None and self._queues[k] for k in ("A", "B"))
        if ready:
            self._dispatch_pending = True
            self._push(self._now(), DISPATCH, "dispatch", None)

    def _dispatch(self) -> None:
        if self._ended:
            return
        now = self._now()
        if self._prover is None and self._fifo:
            att = self._fifo.pop(0)
            att.status, att.started_ns, att.wait_ns = "running", now, now - att.created_ns
            self._prover = att
            self._emit("attempt_started", att.task.arrival.task_id, now, {
                "attempt_id": att.attempt_id, "attempt_no": att.attempt_no, "started_ns": now,
                "wait_ns": att.wait_ns}, att.attempt_id)
            self._request_score(att)
        for k in ("A", "B"):
            if self._busy[k] is None and self._queues[k]:
                self._start(self._queues[k].pop(0))

    def _on_arrival(self, task: _Task, t: int) -> None:
        a, row = task.arrival, task.row
        self._emit("task_arrived", a.task_id, t, {
            "arrival_ns": a.arrival_ns, "deadline_ns": a.deadline_ns, "phase": a.phase,
            "split": row["split"], "family_id": row["family_id"],
            "source_group": row["source_group"], "template_group": row["template_group"],
            "operation_id": row["operation_id"], "variant_group": row["variant_group"],
            "theorem_fingerprint": row["theorem_fingerprint"]}, task.index)
        admitted = len(self._fifo) < self.budget.max_queue
        self._emit("admission_decision", a.task_id, t, {
            "admitted": admitted, "reason_code": "admitted" if admitted else "queue_full",
            "decision_ns": t, "decision_id": f"adm.{task.index:03d}"}, task.index)
        if not admitted:
            task.admitted = False
            self._close(task, t)
            return
        self._new_attempt(task, t)

    def _new_attempt(self, task: _Task, t: int) -> None:
        n = len(task.attempts) + 1
        att = _Attempt(f"{task.arrival.task_id}.{task.index:03d}.a{n}", task, n, t)
        task.attempts.append(att)
        self._fifo.append(att)

    def _request_score(self, att: _Attempt) -> None:
        from . import grammar as G
        from . import scorer as SC
        key = ("req", att.task.arrival.task_id, tuple(s.action_id for s in att.steps))
        req = self.cache.get(key)
        if req is None:
            state = G.state_after(self.menu, self.g, tuple(att.steps))
            req = self.cache[key] = SC.make_request(att.task.spec, att.task.view, self.menu,
                                                    self.g, state, tuple(att.steps))
        now = self._now()
        self._start(_Job("score", f"w.{att.attempt_id}.{len(att.decision_ids)}", att, req, now))

    def _on_done(self, job: _Job, res: Any, stamp: int) -> None:
        if job.kind == "score":
            self._on_score(job, res, stamp)
        else:
            self._busy[job.kind] = None
            o = replace(res, submitted_ns=job.submitted_ns, started_ns=job.started_ns,
                        finished_ns=max(stamp, job.started_ns))
            self._on_check(job, o, stamp)

    def _on_score(self, job: _Job, s: LiveScore, stamp: int) -> None:
        att, req = job.attempt, job.request
        discarded = att.status != "running" or self._prover is not att
        rec = LiveScoreRecord(
            request_id=req.request_id, task_id=req.task_id, attempt_id=att.attempt_id,
            step_index=len(att.decision_ids), state_kind=req.state_kind,
            prefix=tuple(x.action_id for x in req.prefix), template=req.template,
            options=tuple(x.action_id for x in req.options), n_tokens=tuple(s.n_tokens),
            sums=tuple(s.sums), means=tuple(s.means), bits_sha256=tuple(s.bits_sha256),
            request_bits_sha256=s.request_bits_sha256, ranking=tuple(s.ranking),
            margin=s.margin, submitted_ns=job.submitted_ns, started_ns=job.started_ns,
            finished_ns=max(stamp, job.started_ns), queue_ns=job.started_ns - job.submitted_ns,
            service_ns=s.service_ns, device_span_ns=s.device_span_ns, h2d_bytes=s.h2d_bytes,
            d2h_bytes=s.d2h_bytes, table_match=s.table_match, discarded=discarded)
        if not self.light:
            rec.validate()
            self._write("scores", rec.to_dict())
        if s.table_match is False:
            self.flags.add("nondeterministic_device")
        if discarded:
            return
        att.service_ns += s.service_ns
        self._decide(att, req, s)

    def _visible(self, now: int) -> List[Feedback]:
        return sorted((f for f in self._feedback if f.writeback and f.effective_ns <= now),
                      key=lambda f: (f.effective_ns, f.event_id))

    def _decide(self, att: _Attempt, req: LiveScoreRequest, s: LiveScore) -> None:
        from . import grammar as G
        from . import router as R
        task, now = att.task, self._now()
        a = task.arrival
        state, prefix = req.state_kind, tuple(att.steps)
        tid, ids = a.task_id, tuple(x.action_id for x in prefix)
        point_excl = self.cache.get(("pt", tid, state))
        if point_excl is None:
            point_excl = self.cache[("pt", tid, state)] = G.point_options(
                self.menu, self.g, task.view, state)[1]
        ekey = ("eng", tid, state, ids, frozenset(task.tried_failed))
        if ekey not in self.cache:
            self.cache[ekey] = G.engine_exclusions(self.menu, self.g, task.view, state, prefix,
                                                   req.options, frozenset(task.tried_failed))
        options, engine_excl = self.cache[ekey]
        excluded = {**dict(point_excl), **dict(engine_excl)}
        w_rank = {aid: k for k, aid in enumerate(s.ranking)}
        w_means = {o.action_id: s.means[k] for k, o in enumerate(req.options)}
        estimates = {o.action_id: self.estimates.estimate_ns(o, state) for o in options}
        ahead = len(self._queues["A"]) + (1 if self._busy["A"] is not None else 0)
        queue_wait = ahead * self.estimates.s_ns
        visible = self._visible(now)
        fb_decisions = tuple(self._decisions[d] for f in visible for d in f.decision_ids
                             if d in self._decisions)
        blamed = {f.event_id: self._blamed.get(f.event_id) for f in visible}
        if self.router.learns:
            for f in visible:
                if f.event_id in self._consumed:
                    continue
                self.router.observe(f, tuple(self._decisions[d] for d in f.decision_ids
                                             if d in self._decisions),
                                    decision_ns=now, blamed_decision_id=self._blamed.get(f.event_id))
                self._consumed.add(f.event_id)
                self._emit("feedback_consumed", f.task_id, now, {
                    "feedback_event_id": f.event_id, "consumer": self.spec.arm,
                    "decision_ns": now, "visible_ns": f.effective_ns,
                    "attempt_id": f.attempt_id, "reward": f.reward},
                    self.spec.arm, f.event_id)
        remaining = max(0, a.deadline_ns + self.budget.grace_ns - now)
        ctx = R.LiveDecisionContext(
            run_id=self.run_id, seq_id=self.seq, view=task.view, attempt_id=att.attempt_id,
            attempt_no=att.attempt_no, step_index=len(att.decision_ids), state_kind=state,
            prefix=prefix, now_ns=now, deadline_ns=a.deadline_ns, budget_remaining_ns=remaining,
            options=tuple(options), engine_excluded=excluded, w_rank=w_rank, w_means=w_means,
            estimates_ns=estimates, queue_wait_ns=queue_wait, feedback=tuple(visible),
            feedback_decisions=fb_decisions, blamed=blamed, phase=a.phase)
        t0 = time.perf_counter_ns()
        choice = self.router.choose(ctx)
        planning = time.perf_counter_ns() - t0 if self.mode == "real" else 0
        step_index = len(att.decision_ids)
        did = stable_id("dec", self.run_id, att.attempt_id, step_index)
        dec = Decision(
            decision_id=did, run_id=self.run_id, seq_id=self.seq, task_id=a.task_id,
            attempt_id=att.attempt_id, step_index=step_index, arm=self.spec.arm,
            policy_version=self.router.policy_version, library_version=0, bucket=choice.bucket,
            state_kind=state, menu=tuple(choice.menu),
            excluded={k: v for k, v in {**excluded, **dict(choice.excluded)}.items()
                      if k not in choice.menu},
            probabilities=choice.probability_strings(), chosen=choice.chosen,
            binding=choice.binding(), reason_code=choice.reason_code, used_macro_id=None,
            macro_certificate_id=None, visible_evidence_ids=tuple(choice.visible_evidence_ids),
            budget_remaining_ns=remaining, decision_ns=now, deadline_ns=a.deadline_ns,
            planning_ns=planning)
        if not self.light:
            dec.validate()
        self._decisions[did] = dec
        rec = dec.to_dict()
        rec["live"] = {"prefix": [x.action_id for x in prefix], "request_id": req.request_id,
                       "w_rank": w_rank, "w_means": w_means, "estimates_ns": estimates,
                       "queue_wait_ns": queue_wait, "variant": self.spec.variant,
                       "options": [o.action_id for o in options],
                       "engine_excluded": excluded,
                       "feedback_ids": [f.event_id for f in visible]}
        self._write("decisions", rec)
        att.decision_ids.append(did)
        att.decision_states.append(state)
        att.planning_ns += planning
        if choice.chosen == S.STOP_ACTION:
            task.stop = True
            self._prover = None
            self._end(att, "not_attempted" if step_index == 0 else "inapplicable", now,
                      reason=choice.reason_code, label=LIVE_ATTEMPT_LABEL)
            return
        att.steps.extend(choice.steps)
        att.decision_steps.append(len(choice.steps))
        if G.is_terminal(self.menu, self.g, att.steps[-1]):
            self._submit(att, now)
        elif len(att.decision_ids) >= self.budget.max_decisions:
            self._prover = None
            self._end(att, "inapplicable", now, reason="max_decisions", label=LIVE_ATTEMPT_LABEL)
        else:
            self._request_score(att)

    def _submit(self, att: _Attempt, now: int) -> None:
        task = att.task
        art = Artifact(task_id=task.arrival.task_id,
                       theorem_fingerprint=task.row["theorem_fingerprint"],
                       env_fingerprint=self.checkers["A"].env_fingerprint(),
                       steps=tuple(s.to_dict() for s in att.steps),
                       tactic_text=self.menu.render_steps(att.steps))
        att.artifact, att.status, att.claim = art, "pending", "closed"
        self._prover = None
        self._write("artifacts", {**art.to_dict(), "artifact_hash": art.artifact_hash()})
        self._emit("attempt_ended", task.arrival.task_id, now, {
            "attempt_id": att.attempt_id, "status": "pending", "ended_ns": now,
            "decision_ids": list(att.decision_ids), "sim_claim": "closed",
            "claim_label": LIVE_ATTEMPT_LABEL, "artifact_hash": art.artifact_hash(),
            "service_ns": att.service_ns, "planning_ns": att.planning_ns, "cold_ns": 0},
            att.attempt_id, "submit")
        trap = next((k for k, s in enumerate(att.steps) if self.menu.get(s.action_id).forbidden),
                    None)
        if trap is not None:      # refused by the lexical layer: no check job, service 0
            self._reject(att, "forbidden_token", trap, now, label=SESSION_LABEL)
            return
        job_id = f"chk.{att.attempt_id}"
        self._queues["A"].append(_Job("A", job_id, att, CheckRequest(
            job_id=job_id, role="A", artifact=art, submitted_ns=now), now))

    def _check_record(self, job: _Job, o: CheckOutcome, discarded: bool) -> Optional[Dict[str, Any]]:
        row = self.table.get(o.check_file_sha256)
        if self.light:
            return row
        processed = max(self._now(), o.finished_ns)
        rec = CheckRecord(
            job_id=job.job_id, role=job.kind, instance=o.instance, task_id=o.task_id,
            subscribers=(job.attempt.attempt_id,), artifact_hash=job.attempt.artifact.artifact_hash(),
            check_file_sha256=o.check_file_sha256, submitted_ns=o.submitted_ns,
            started_ns=o.started_ns, finished_ns=o.finished_ns, processed_ns=processed,
            service_ns=o.service_ns, cpu_ns=o.cpu_ns, peak_bytes=o.peak_bytes,
            verdict=o.verdict, reason=o.reason, first_error=o.first_error,
            blame_kind=o.blame_kind, failing_step=o.failing_step,
            messages_digest=o.messages_digest, axioms=tuple(o.axioms), replay=o.replay,
            type_hash=o.target_type_hash, restarted=o.restarted, discarded=discarded,
            table_verdict=row["verdict"] if row is not None else None)
        rec.validate()
        self._write("checks", rec.to_dict())
        return row

    def _on_check(self, job: _Job, o: CheckOutcome, stamp: int) -> None:
        att = job.attempt
        if not self.light:
            o.validate()
        discarded = att.status != "pending" or self._ended
        row = self._check_record(job, o, discarded)
        att.verifier_ns += o.service_ns
        self._emit("validation_finished", o.task_id, stamp, {
            "validation_id": job.job_id, "subject": "task_proof", "verdict": o.verdict,
            "reason_code": o.reason, "evidence_label": SESSION_LABEL, "finished_ns": stamp,
            "service_ns": o.service_ns, "certificate_id": None,
            "stage": "attempt_check" if job.kind == "A" else "delivery_recheck",
            "role": job.kind, "job_id": job.job_id,
            "recheck_label": SESSION_RECHECK_LABEL if job.kind == "B" else None,
            "queue_ns": job.started_ns - job.submitted_ns, "discarded": discarded},
            job.job_id, "finish")
        if o.restarted:
            self.flags.add("restart")
        if discarded:
            return
        mismatch = (o.check_file_sha256 is not None and (
            row is None or (row["verdict"], row["reason"], row["failing_step"])
            != (o.verdict, o.reason, o.failing_step)))
        if job.kind == "B":
            a = att.a_outcome
            if o.verdict != "accept" or a is None or o.check_file_sha256 != a.check_file_sha256:
                self._infra(att, "recheck_disagrees", stamp)
            elif mismatch:
                self._infra(att, "table_disagrees", stamp)
            else:
                self._proved(att, a, o, row, stamp)
            return
        if o.verdict == "infra_error":
            self._infra(att, o.reason or "lean_error", stamp)
        elif mismatch:
            self._infra(att, "table_disagrees", stamp)
        elif o.verdict == "accept":
            att.a_outcome = o
            job_id = f"rck.{att.attempt_id}"
            self._queues["B"].append(_Job("B", job_id, att, CheckRequest(
                job_id=job_id, role="B", artifact=att.artifact, submitted_ns=stamp), stamp))
        elif o.blame_kind == "outside":
            self._infra(att, "lean_error", stamp)
        else:
            self._reject(att, o.reason, o.failing_step, stamp, label=SESSION_LABEL)

    def _blamed_decision(self, att: _Attempt, step: Optional[int]) -> Optional[int]:
        if step is None:
            return None
        first = 0
        for k, n in enumerate(att.decision_steps):
            if first <= step < first + n:
                return k
            first += n
        return None

    def _reject(self, att: _Attempt, reason: str, failing_step: Optional[int], t: int, *,
                label: str) -> None:
        k = self._blamed_decision(att, failing_step)
        if k is not None:
            att.task.tried_failed.add((att.decision_states[k], att.steps[failing_step].action_id))
        self._end(att, "kernel_reject", t, reason=reason, label=label,
                  blamed=att.decision_ids[k] if k is not None else None)

    def _infra(self, att: _Attempt, reason: str, t: int) -> None:
        flag = {"recheck_disagrees": "recheck_disagrees", "table_disagrees": "table_disagrees",
                "replay_disagrees": "replay_disagrees", "lean_error": "lean_error"}
        self.flags.add(flag.get(reason, "infra_error"))
        self._end(att, "infra_error", t, reason=reason, label=SESSION_LABEL)

    def _proved(self, att: _Attempt, a: CheckOutcome, b: CheckOutcome, row: Mapping[str, Any],
                stamp: int) -> None:
        task, art = att.task, att.artifact
        fresh = [row["passes"].get(n) for n in ("fresh_p1", "fresh_p2")] \
            if isinstance(row.get("passes"), dict) else []
        fresh_ok = row["verdict"] == "accept" and all(
            f is None or f.get("verdict") == "accept" for f in fresh)
        cert = Certificate(
            certificate_id=stable_id("cert", self.run_id, att.attempt_id), subject="task_proof",
            task_id=task.arrival.task_id, artifact_hash=art.artifact_hash(),
            theorem_fingerprint=art.theorem_fingerprint, env_fingerprint=art.env_fingerprint,
            verifier_version=SESSION_VERSION, evidence_label=SESSION_LABEL,
            recheck_label=SESSION_RECHECK_LABEL, dependency_ids=(),
            diagnostic={"check_file_sha256": a.check_file_sha256, "a_service_ns": a.service_ns,
                        "b_service_ns": b.service_ns, "a_cpu_ns": a.cpu_ns,
                        "b_cpu_ns": b.cpu_ns, "table_verdict": row["verdict"],
                        "table_labels": ["lean_kernel", "lean_recheck"]},
            kernel_verdict="accept", reason_code=None, checked_ns=stamp,
            service_ns=a.service_ns + b.service_ns, simulated=False)
        if not self.light:
            cert.validate()
        self._write("certificates", {**cert.to_dict(), "cert_key": f"rck.{att.attempt_id}"})
        self._emit("evidence_committed", task.arrival.task_id, stamp, {
            "evidence_id": cert.certificate_id, "evidence_kind": "certificate",
            "commit_ns": stamp, "artifact_hash": art.artifact_hash(),
            "evidence_label": SESSION_LABEL}, cert.certificate_id)
        att.certificate_id, att.c_ns = cert.certificate_id, stamp
        att.timely = stamp <= task.arrival.deadline_ns and fresh_ok
        self._end(att, "proved", stamp, reason=None, label=SESSION_LABEL,
                  evidence_id=cert.certificate_id)

    def _end(self, att: _Attempt, status: str, t: int, *, reason: Optional[str], label: str,
             blamed: Optional[str] = None, evidence_id: Optional[str] = None) -> None:
        task, a = att.task, att.task.arrival
        att.status, att.ended_ns, att.reason = status, t, reason
        if status not in ("proved", "kernel_reject", "infra_error"):
            self._emit("attempt_ended", a.task_id, t, {
                "attempt_id": att.attempt_id, "status": status, "ended_ns": t,
                "decision_ids": list(att.decision_ids), "sim_claim": att.claim or "open",
                "claim_label": LIVE_ATTEMPT_LABEL, "artifact_hash": None,
                "service_ns": att.service_ns, "planning_ns": att.planning_ns, "cold_ns": 0,
                "reason_code": reason}, att.attempt_id, "end")
        if att.decision_ids or status in ("proved", "kernel_reject", "infra_error"):
            reward = self.router.reward_for(status, att.timely)
            if status in S.CENSORED_OUTCOMES and status != "timed_out":
                reward = None
            stage = "validation" if label == SESSION_LABEL else "attempt"
            fb = Feedback(
                event_id=stable_id("fb", self.run_id, att.attempt_id, stage, evidence_id),
                run_id=self.run_id, seq_id=self.seq, task_id=a.task_id,
                attempt_id=att.attempt_id, decision_ids=tuple(att.decision_ids),
                evidence_id=evidence_id, stage=stage, status=status, evidence_label=label,
                generated_ns=t, checked_ns=t if stage == "validation" else None,
                effective_ns=t, service_ns=att.service_ns + att.verifier_ns,
                wait_ns=att.wait_ns, censor_cap_ns=a.deadline_ns + self.budget.grace_ns,
                timely=att.timely if status == "proved" else None, reward=reward,
                writeback=a.phase == "train")
            self._commit_feedback(fb, blamed)
        self._next_or_close(task, t)

    def _commit_feedback(self, fb: Feedback, blamed: Optional[str]) -> None:
        """Write the feedback line (fsync on the real clock) and make it
        visible from its effective time: on the real clock the time measured
        after the evidence lines were written, on the virtual clock the
        completion time."""
        if self.mode == "real":
            for name in ("checks", "attempts", "certificates"):
                if name in self._writers:
                    self._writers[name].sync()
            fb = replace(fb, effective_ns=max(fb.effective_ns, self._now()))
        if not self.light:
            fb.validate()
        self._write("feedback", {**fb.to_dict(), "blamed_decision_id": blamed})
        self._feedback.append(fb)
        self._blamed[fb.event_id] = blamed

    def _next_or_close(self, task: _Task, t: int) -> None:
        if task.closed:
            return
        if any(x.status in ("pending", "queued", "created", "running") for x in task.attempts):
            return
        if (task.stop or any(x.status == "proved" for x in task.attempts)
                or task.grace_passed or self._ended
                or len(task.attempts) >= self.budget.max_attempts):
            self._close(task, t)
        else:
            self._new_attempt(task, t)

    def _on_deadline(self, task: _Task, t: int) -> None:
        status = task.outcome.outcome if task.outcome is not None else (
            "pending" if any(x.status == "pending" for x in task.attempts) else "open")
        self._emit("task_deadline", task.arrival.task_id, t, {
            "deadline_ns": task.arrival.deadline_ns, "status_at_deadline": status}, task.index)

    def _stop_attempts(self, task: _Task, t: int, running_to: str) -> None:
        for att in task.attempts:
            if att.status == "running":
                if self._prover is att:
                    self._prover = None
                self._end_quiet(att, running_to, t)
            elif att.status in ("queued", "created"):
                if att in self._fifo:
                    self._fifo.remove(att)
                self._end_quiet(att, "not_attempted", t)

    def _end_quiet(self, att: _Attempt, status: str, t: int) -> None:
        stop = att.task.stop
        att.task.stop = True                # no further attempt from a stop
        self._end(att, status, t, reason=None, label=LIVE_ATTEMPT_LABEL)
        att.task.stop = stop

    def _on_grace(self, task: _Task, t: int) -> None:
        if task.closed:
            return
        task.grace_passed = True
        self._stop_attempts(task, t, "timed_out")
        self._next_or_close(task, t)

    def _on_horizon(self, t: int) -> None:
        self._ended = True
        for task in self.tasks:
            if not task.closed:
                self._stop_attempts(task, t, "cancelled")
                self._close(task, t)

    def _close(self, task: _Task, t: int) -> None:
        if task.closed:
            return
        task.closed = True
        a, row = task.arrival, task.row
        if not task.admitted:
            outcome = "admission_reject"
        else:
            kinds = []
            for att in task.attempts:
                if att.status == "proved":
                    kinds.append("timely_checked" if att.timely else "late_checked")
                else:
                    kinds.append(_STATUS_OUTCOME.get(att.status, "not_attempted"))
            outcome = min(kinds, key=S.TASK_OUTCOMES.index) if kinds else "not_attempted"
        proved = [x for x in task.attempts if x.status == "proved"]
        c_ns = proved[0].c_ns if proved else None
        y = 1 if outcome == "timely_checked" else 0
        label = SESSION_LABEL if outcome in ("timely_checked", "late_checked", "kernel_reject",
                                             "infra_error") else None
        self._emit("task_closed", a.task_id, t, {
            "closed_ns": t, "outcome": outcome, "y": y, "c_ns": c_ns,
            "attempt_ids": [x.attempt_id for x in task.attempts], "label": "measured"
            if self.mode == "real" else "predicted"}, task.index)
        for att in ([] if self.light else task.attempts):
            rec = AttemptRecord(
                attempt_id=att.attempt_id, run_id=self.run_id, seq_id=self.seq,
                task_id=a.task_id, attempt_no=att.attempt_no, status=att.status,
                created_ns=att.created_ns, started_ns=att.started_ns, ended_ns=att.ended_ns,
                decision_ids=tuple(att.decision_ids),
                artifact_hash=att.artifact.artifact_hash() if att.artifact else None,
                sim_claim=att.claim, certificate_id=att.certificate_id, used_macro_id=None,
                service_ns=att.service_ns, wait_ns=att.wait_ns, planning_ns=att.planning_ns,
                cold_ns=0)
            rec.validate()
            self._write("attempts", {**rec.to_dict(), "reason": att.reason,
                                     "verifier_ns": att.verifier_ns})
        task.outcome = TaskOutcome(
            arm=self.spec.arm, seq_id=self.seq, task_id=a.task_id, split=row["split"],
            family_id=row["family_id"], source_group=row["source_group"],
            operation_id=row["operation_id"], outcome=outcome, y=y, c_ns=c_ns,
            arrival_ns=a.arrival_ns, deadline_ns=a.deadline_ns, evidence_label=label,
            used_macro_ids=(), costs={
                "queued_ns": sum(x.wait_ns for x in task.attempts),
                "prover_service_ns": sum(x.service_ns for x in task.attempts),
                "verifier_service_ns": sum(x.verifier_ns for x in task.attempts),
                "planning_ns": sum(x.planning_ns for x in task.attempts),
                "cold_ns": 0, "hot_ns": 0, "index_delay_ns": 0},
            phase=a.phase, closed_ns=t)


def select_next(t: int, prio: int, now: int, watermark_ns: int) -> Tuple[str, Optional[int]]:
    """watermark/0.1.0 for the head item (t, prio) of the heap: a completion
    is processed at once; a timed event only when now >= t + L, otherwise
    the core waits up to the remaining time for completions."""
    if prio == COMPLETION or now >= t + watermark_ns:
        return "process", None
    return "wait", t + watermark_ns - now


def processing_order_ok(items: Sequence[Tuple[int, int]]) -> bool:
    """True iff the processed (time, priority) keys never decrease."""
    return all(tuple(a) <= tuple(b) for a, b in zip(items, items[1:]))


# ---------------------------------------------------------------- blocks and schedule
def stage3_root(runs_root: Path, config: Mapping[str, Any]) -> Path:
    from .manifest import config_digest
    return Path(runs_root) / "stage3" / config_digest(config)[:12]


def schedule_blocks(config: Mapping[str, Any], *, size: int,
                    smoke: bool = False) -> List[BlockSpec]:
    """latin_square/0.1.0: units (seed set, sequence) in an order shuffled
    with the schedule seed; within unit i the arms in the cyclic order
    starting at arm i mod 3. Size 24: both seed sets and all sequences;
    size 6: both seed sets on the first sequence. Smoke: one A2 block on the
    first sequence with seed set ``smoke``."""
    seqs = list(config["sequences"]["ids"])
    if smoke:
        return [BlockSpec("A2", "smoke", seqs[0], 0, 0)]
    arms = list(config["arms"])
    if size == 24:
        units = [(ss, seq) for seq in seqs for ss in SEED_SETS]
    elif size == 6:
        units = [(ss, seqs[0]) for ss in SEED_SETS]
    else:
        raise ValueError("the schedule has 24 or 6 blocks")
    random.Random(int(config["schedule"]["seed"])).shuffle(units)
    out, pos = [], 0
    for i, (ss, seq) in enumerate(units):
        for j in range(len(arms)):
            out.append(BlockSpec(arms[(i + j) % len(arms)], ss, seq, 0, pos))
            pos += 1
    return out


def _next_block_dir(root: Path, spec: BlockSpec) -> Path:
    k = 0
    while (root / "blocks" / f"{spec.key()}-r{k}").exists():
        k += 1
    return root / "blocks" / f"{spec.key()}-r{k}"


def calibration_digest_of(cal: Mapping[str, Any]) -> str:
    from .pilot import calibration_digest
    return calibration_digest(cal) if cal else "0" * 64


def _write_json(path: Path, obj: Any) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(_plain(obj), indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def _start_pair(a: Checker, b: Checker) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Start checkers A and B at the same time (B on a helper thread); the
    first failure is raised after both have returned."""
    got: Dict[str, Any] = {}

    def start_b() -> None:
        try:
            got["B"] = b.start()
        except BaseException as exc:    # re-raised on the calling thread
            got["error"] = exc
    th = threading.Thread(target=start_b, daemon=True)
    th.start()
    try:
        fa = a.start()
    finally:
        th.join()
    if "error" in got:
        raise got["error"]
    return fa, got["B"]


def run_block(spec: BlockSpec, *, root: Path, config: Mapping[str, Any], repo_root: Path,
              make_workers: Callable[[BlockSpec], Tuple[Scorer, Checker, Checker]],
              guards: Callable[[], Optional[str]],
              env_check: Optional[Callable[[], Optional[str]]] = None,
              host: Optional[Callable[[], Dict[str, Any]]] = None,
              budget: Optional[Budget] = None,
              arrivals: Optional[Sequence[TaskArrival]] = None,
              estimates: Optional[EstimateTable] = None,
              block_root: Optional[Path] = None) -> BlockResult:
    """One live block on the real clock: guards (a failure starts nothing),
    the pilot artefacts, fresh workers, the core, the records, the manifest.
    A block is never resumed: an existing directory gets a new index."""
    from . import grammar as G
    from . import manifest as M
    from . import pilot as P
    from . import router as R
    from .events import RunDir
    from .scorer import read_w_table
    from .theorem import FixtureStore
    if spec.arm not in S.LIVE_ARMS:
        raise LiveRefused(f"arm {spec.arm} is not a live arm of this stage")
    problem = guards()
    if problem:
        raise LiveRefused(f"guard: {problem}")
    problem = env_check() if env_check is not None else None
    if problem:                     # checked before any checker starts
        raise LiveRefused(f"environment: {problem}")
    root = Path(root)
    pilot = root / "pilot"
    table = P.read_verdict_table(pilot / P.PILOT_FILES["table"])
    wt_path = pilot / f"wtable_{spec.model_role}.json"
    base = M.load_arrivals(Path(repo_root) / config["arrivals_path"])
    cal: Dict[str, Any] = {}
    if budget is None or arrivals is None or estimates is None:
        cal = P._read_json(pilot / P.PILOT_FILES["calibration"], "the calibration")
        est_raw = P._read_json(pilot / P.PILOT_FILES["estimates"], "the estimates")
        estimates = P.EstimateTable(est_raw["per_action"], w_ns=est_raw["w_ns"],
                                    s_ns=est_raw["s_ns"])
        budget = P.derive_budget(cal, config, deadline_units=spec.deadline_units,
                                 repo_root=repo_root)
        arrivals = P.scaled_arrivals({spec.seq_id: base[spec.seq_id]}, budget)[spec.seq_id]
    est = estimates
    store = FixtureStore(Path(repo_root) / config["fixtures_root"])
    menu = store.actions()
    g = G.grammar_from_config(config["grammar"])
    if clock_step_ns(RealClock()) > 1_000_000:
        raise LiveRefused("the clock resolves more coarsely than 1 ms")
    block_dir = _next_block_dir(Path(block_root) if block_root is not None else root, spec)
    block_dir.mkdir(parents=True)
    scorer, a, b = make_workers(spec)
    facts: Dict[str, Any] = {}
    status, flags, result = "complete", set(), None
    try:
        facts["scorer"] = scorer.start()
        scorer.reset()
        facts["A"], facts["B"] = _start_pair(a, b)
        seeds = config["seed_sets"].get(spec.seed_set, {"router": spec.position})
        router = R.make_live_router(spec.arm, menu, config, int(seeds["router"]))
        clock = RealClock()         # the block origin: after the workers are ready
        core = LiveCore(spec=spec, config=config, budget=budget, arrivals=arrivals, store=store,
                        menu=menu, grammar=g, router=router, scorer=scorer, checker_a=a,
                        checker_b=b, table=table, estimates=est, clock=clock, mode="real",
                        out=RunDir(block_dir))
        result = core.run()
        flags |= set(result.flags)
    except LiveRefused:
        raise
    except Exception as exc:        # the block is kept, marked crashed, rerun whole
        status = "crashed"
        facts["crash"] = type(exc).__name__
    finally:
        for w in (a, b):
            try:
                facts[f"{w.role}_close"] = w.close()
            except Exception as exc:
                facts[f"{w.role}_close"] = {"error": type(exc).__name__}
    if status == "complete" and env_check is not None:
        problem = env_check()
        if problem:
            status = "incomplete"
            flags.add("env_end_failed")
    hashes = dict(result.hashes) if result is not None else {}
    _write_json(block_dir / "hashes.json", hashes)
    _write_json(block_dir / "host.json", {"facts": facts, **(host() if host else {})})
    _write_json(block_dir / "sentinels.json", {"checks": [], "label": "measured"})
    _write_json(block_dir / "census.json", {"status": status, "flags": sorted(flags)})
    if result is not None and spec.seed_set in config["seed_sets"]:
        man = M.build_live_manifest(
            config, spec, budget=budget, calibration_digest=calibration_digest_of(cal),
            table_digests={"verdict_table": table.digest(),
                           "w_table": read_w_table(wt_path).digest() if wt_path.is_file()
                           else "0" * 64},
            model_record=scorer.record(), repo_root=repo_root, run_id=core.run_id,
            env_fingerprint=a.env_fingerprint(), arrivals=arrivals, base_arrivals=base)
        _write_json(block_dir / "manifest.json", man.to_dict())
        _write_json(block_dir / "config.json", dict(config))
    outcomes = result.outcomes if result is not None else ()
    return BlockResult(spec, status, tuple(sorted(flags)), hashes, outcomes, block_dir)


def run_schedule(root: Path, *, config: Mapping[str, Any], repo_root: Path,
                 max_blocks: Optional[int], cont: bool,
                 make_workers: Callable[[BlockSpec], Tuple[Scorer, Checker, Checker]],
                 guards: Callable[[], Optional[str]], smoke: bool = False,
                 arms: Optional[Sequence[str]] = None,
                 env_check: Optional[Callable[[], Optional[str]]] = None) -> Dict[str, Any]:
    """Run the blocks of the schedule that are not complete, in schedule
    order, at most ``max_blocks``. The schedule is fixed by the prediction's
    size rule the first time; a later call needs ``cont``. Every run of a
    block is listed in ``session.json``; the first complete run of each block
    is its analysis run."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    session_path = root / "session.json"
    session = json.loads(session_path.read_text(encoding="utf-8")) \
        if session_path.is_file() else {"blocks": {}}
    if smoke:
        specs = schedule_blocks(config, size=6, smoke=True)
    else:
        sched_path = root / "schedule.json"
        if sched_path.is_file():
            sched = json.loads(sched_path.read_text(encoding="utf-8"))
            if session["blocks"] and not cont:
                raise LiveRefused("the schedule has started; pass --continue")
        else:
            pred_path = root / "pilot" / "prediction.json"
            if not pred_path.is_file():
                raise LiveRefused("no prediction: run `rsi live predict` first")
            from .pilot import schedule_size
            size = schedule_size(json.loads(pred_path.read_text(encoding="utf-8")), config)
            sched = {"order": SCHEDULE_ORDER, "seed": config["schedule"]["seed"], "size": size,
                     "blocks": [s.__dict__ for s in schedule_blocks(config, size=size)]}
            _write_json(sched_path, sched)
        specs = [BlockSpec(**b) for b in sched["blocks"]]
    if arms is not None:
        specs = [s for s in specs if s.arm in arms]
    ran = []
    for spec in specs:
        entry = session["blocks"].setdefault(spec.key(), {"runs": []})
        if any(r["status"] == "complete" for r in entry["runs"]) and not smoke:
            continue
        if max_blocks is not None and len(ran) >= max_blocks:
            break
        res = run_block(spec, root=root, config=config, repo_root=repo_root,
                        make_workers=make_workers, guards=guards, env_check=env_check)
        entry["runs"].append({"status": res.status, "flags": list(res.flags),
                              "dir": res.block_dir.name if res.block_dir else None})
        _write_json(session_path, session)
        ran.append(res)
    return {"ran": [{"block": r.spec.key(), "status": r.status, "flags": list(r.flags),
                     "dir": r.block_dir.name if r.block_dir else None} for r in ran],
            "remaining": sum(1 for s in specs if not any(
                r["status"] == "complete" for r in session["blocks"].get(s.key(), {})
                .get("runs", []))),
            "ok": all(r.status == "complete" and not r.flags for r in ran)}
