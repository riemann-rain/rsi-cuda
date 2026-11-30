"""Queues, simulated durations, cold/hot dependency costs and resource accounting.

All durations are integer nanoseconds on the fake clock. Nothing here sleeps
or reads the host clock. Jitter uses common random numbers: the same
(task_id, attempt_no, step_no) gets the same jitter in every arm.

Resource quantities are kept as vectors of separately named components with
their own units (nanoseconds of different kinds, bytes). Nothing in this
module adds components to each other or across units: there is no scalar
"total cost"; the budget vector is not summed.
"""

from __future__ import annotations

import enum
import hashlib
import random
import re
from dataclasses import dataclass, field, fields
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .schema import SchemaError, canonical_json, check_ns

_ZMOD = re.compile(r"ZMod\s*\(?\s*(\d+)")


def derive_seed(base: int, *labels: Any) -> int:
    """Deterministic 63-bit seed, the same formula as ``manifest.derive_seed``:
    int(sha256(canonical([base, *labels]))[:16], 16) >> 1.

    Kept here so the duration model does not depend on another module being
    importable; a unit test checks agreement with ``manifest.derive_seed``."""
    digest = hashlib.sha256(canonical_json([base, *labels]).encode("utf-8")).hexdigest()
    return int(digest[:16], 16) >> 1


class PhysicalLayout(enum.Enum):
    """Physical execution layout. Only changes timing, never logical content.

    Stage 1 uses ON_DEMAND. PREFETCH_DEPS exists only for T08; the B0/B1 arms
    are an extension point for a later stage."""

    ON_DEMAND = "on_demand"
    PREFETCH_DEPS = "prefetch_deps"


def _check_int(value: Any, name: str, *, lo: int = 0, hi: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaError(f"{name} must be an integer, got {value!r}")
    if value < lo or (hi is not None and value > hi):
        raise SchemaError(f"{name}={value} out of range [{lo}, {hi}]")
    return value


@dataclass(frozen=True)
class CostConfig:
    """Simulated cost parameters (configs/stage1.json "costs"); all integers."""

    inapplicable_ns: int
    planning_ns: Dict[str, int]       # per arm, per decision
    macro_match_ns: int               # A3 extra planning per decision with macros visible
    env_cold_ns: int                  # first attempt of a sequence loads the environment
    macro_cold_ns: int                # first use of a macro's dependencies in a sequence
    macro_hot_ns: int                 # later uses
    verify_base_ns: int
    verify_per_step_ns: int
    jitter_pct: int                   # 0..100
    feedback_delay_ns: int            # outcome -> feedback effective_ns
    index_delay_ns: int               # commit -> index visible_ns
    proposer_delay_ns: int            # A3 background proposal latency after a commit
    decide_card2_ns: int              # fixture generator: decide cost per |ZMod N|^2 (modeled)

    def __post_init__(self) -> None:
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name == "planning_ns":
                if not isinstance(v, Mapping):
                    raise SchemaError("costs.planning_ns must map arm -> int")
                for arm, ns in v.items():
                    _check_int(ns, f"costs.planning_ns.{arm}")
            elif f.name == "jitter_pct":
                _check_int(v, "costs.jitter_pct", hi=100)
            else:
                _check_int(v, f"costs.{f.name}")

    @classmethod
    def from_config(cls, costs: Mapping[str, Any]) -> "CostConfig":
        """Build from the config's ``costs`` object; unknown or missing keys fail."""
        names = {f.name for f in fields(cls)}
        unknown = set(costs) - names
        missing = names - set(costs)
        if unknown or missing:
            raise SchemaError(f"costs: unknown {sorted(unknown)}, missing {sorted(missing)}")
        kwargs = dict(costs)
        kwargs["planning_ns"] = dict(costs["planning_ns"])
        return cls(**kwargs)

    def planning_for(self, arm: str, *, macros_visible: bool) -> int:
        """Planning time of one decision of ``arm`` (on the task's critical path).
        A3 adds ``macro_match_ns`` when at least one macro is visible."""
        base = self.planning_ns.get(arm, 0)
        if arm == "A3" and macros_visible:
            base += self.macro_match_ns
        return base


class DurationModel:
    """step_ns = base + base * r // 100 with r = Random(derive_seed(sim_seed,
    task_id, attempt_no, step_no)).randrange(jitter_pct + 1)."""

    def __init__(self, sim_seed: int, jitter_pct: int) -> None:
        self.sim_seed = _check_int(sim_seed, "sim_seed")
        self.jitter_pct = _check_int(jitter_pct, "jitter_pct", hi=100)

    def jitter_r(self, task_id: str, attempt_no: int, step_no: int) -> int:
        rng = random.Random(derive_seed(self.sim_seed, task_id, attempt_no, step_no))
        return rng.randrange(self.jitter_pct + 1)

    def step_ns(self, base_ns: int, task_id: str, attempt_no: int, step_no: int) -> int:
        check_ns(base_ns, "base_ns")
        r = self.jitter_r(task_id, attempt_no, step_no)
        return base_ns + base_ns * r // 100


class ColdHotCache:
    """Per-sequence dependency cache. load() returns (cost_ns, 'cold'|'hot').
    PREFETCH_DEPS charges cold costs at sequence start (off the task path)."""

    def __init__(self, layout: PhysicalLayout) -> None:
        if not isinstance(layout, PhysicalLayout):
            raise SchemaError(f"unknown layout {layout!r}")
        self.layout = layout
        self._loaded: Dict[str, str] = {}      # dep_id -> 'on_path' | 'prefetch'
        self.cold_loads = 0
        self.hot_loads = 0
        self.cold_ns = 0                         # cold cost charged on task paths
        self.hot_ns = 0
        self.prefetch_ns = 0                     # cold cost charged off the task path

    def prefetch(self, dep_ids: Tuple[str, ...], cold_ns: int) -> int:
        """PREFETCH_DEPS: load not-yet-loaded deps off the task path and return the
        cold cost spent (reported as physical, never charged to a task).
        ON_DEMAND: no-op, returns 0."""
        check_ns(cold_ns, "cold_ns")
        if self.layout is not PhysicalLayout.PREFETCH_DEPS:
            return 0
        spent = 0
        for dep in dep_ids:
            if dep not in self._loaded:
                self._loaded[dep] = "prefetch"
                spent += cold_ns
        self.prefetch_ns += spent
        return spent

    def load(self, dep_id: str, *, cold_ns: int, hot_ns: int) -> Tuple[int, str]:
        """First load in this sequence pays cold_ns; every later load pays hot_ns.
        The cold path is never replaced by a cheaper local recomputation."""
        check_ns(cold_ns, "cold_ns")
        check_ns(hot_ns, "hot_ns")
        if dep_id in self._loaded:
            self.hot_loads += 1
            self.hot_ns += hot_ns
            return hot_ns, "hot"
        self._loaded[dep_id] = "on_path"
        self.cold_loads += 1
        self.cold_ns += cold_ns
        return cold_ns, "cold"

    def is_loaded(self, dep_id: str) -> bool:
        return dep_id in self._loaded

    def loaded(self) -> Tuple[str, ...]:
        return tuple(sorted(self._loaded))

    def stats(self) -> Dict[str, int]:
        return {"cold_loads": self.cold_loads, "hot_loads": self.hot_loads,
                "cold_ns": self.cold_ns, "hot_ns": self.hot_ns,
                "prefetch_ns": self.prefetch_ns}


def zmod_card(statement_text: str) -> int:
    """N of the first 'ZMod N' in the visible statement, else 0."""
    m = _ZMOD.search(statement_text or "")
    return int(m.group(1)) if m else 0


class CostModel:
    """Visible cost estimates for routers (the same table for A1, A2, A3).

    Base action: est_cost_ns + est_cost_per_card2_ns * N*N (N from 'ZMod N' in
    the visible statement, else 0). Macro: sum of its steps' estimates plus
    macro_cold_ns if its dependency is not loaded, else macro_hot_ns (T15: the
    cold dependency path is never replaced by the local step cost)."""

    def __init__(self, costs: CostConfig, actions: Mapping[str, Any]) -> None:
        """``actions`` maps action_id -> theorem.ActionSpec."""
        self.costs = costs
        self._actions = dict(actions)

    def _field(self, spec: Any, name: str) -> int:
        v = spec.get(name, 0) if isinstance(spec, Mapping) else getattr(spec, name, 0)
        return _check_int(v, name)

    def estimate_action(self, action_id: str, statement_text: str) -> int:
        if action_id not in self._actions:
            raise KeyError(f"unknown action {action_id!r}")
        spec = self._actions[action_id]
        n = zmod_card(statement_text)
        return self._field(spec, "est_cost_ns") + self._field(spec, "est_cost_per_card2_ns") * n * n

    def estimate_macro(self, step_action_ids: Tuple[str, ...], statement_text: str, *,
                       dep_loaded: bool) -> int:
        local = sum(self.estimate_action(a, statement_text) for a in step_action_ids)
        return self.estimate_dependency(local, cold_ns=self.costs.macro_cold_ns,
                                        hot_ns=self.costs.macro_hot_ns, dep_loaded=dep_loaded)

    def estimate_dependency(self, local_ns: int, *, cold_ns: int, hot_ns: int,
                            dep_loaded: bool) -> int:
        """local_ns + (hot_ns if dep_loaded else cold_ns)."""
        check_ns(local_ns, "local_ns")
        check_ns(cold_ns, "cold_ns")
        check_ns(hot_ns, "hot_ns")
        return local_ns + (hot_ns if dep_loaded else cold_ns)


@dataclass(frozen=True)
class Subscriber:
    task_id: str
    attempt_id: str
    deadline_ns: int

    def to_dict(self) -> Dict[str, Any]:
        return {"task_id": self.task_id, "attempt_id": self.attempt_id,
                "deadline_ns": self.deadline_ns}


@dataclass
class VerifyJob:
    job_key: str                      # artifact_hash + theorem_fingerprint (+ 'gate' tag)
    service_ns: int
    submitted_ns: int
    subscribers: List[Subscriber] = field(default_factory=list)
    started_ns: Optional[int] = None
    finished_ns: Optional[int] = None
    cancelled: bool = False
    # Subscribers that left before the verdict (their own deadline or a cancel
    # policy). Leaving never stops the job while other subscribers remain.
    unsubscribed: List[Subscriber] = field(default_factory=list)
    cancelled_ns: Optional[int] = None

    @property
    def state(self) -> str:
        if self.cancelled:
            return "cancelled"
        if self.finished_ns is not None:
            return "finished"
        if self.started_ns is not None:
            return "running"
        return "queued"


class WorkerPool:
    """FIFO pool with n identical slots (prover or verifier).

    Each slot holds the finish time of its current occupation; a slot is free
    at t when its finish time is <= t. Queue order is kept by the caller."""

    def __init__(self, name: str, slots: int) -> None:
        self.name = name
        self.slots = _check_int(slots, f"{name}.slots", lo=1)
        self._finish: List[int] = [0] * self.slots
        self.busy_ns = 0                          # occupied slot-time (simulated)

    def free_at(self, now_ns: int) -> bool:
        return any(f <= now_ns for f in self._finish)

    def free_count(self, now_ns: int) -> int:
        return sum(1 for f in self._finish if f <= now_ns)

    def occupy(self, now_ns: int, duration_ns: int) -> int:
        """Occupy the earliest free slot; return finish time."""
        check_ns(now_ns, "now_ns")
        check_ns(duration_ns, "duration_ns")
        idx = min(range(self.slots), key=lambda i: (self._finish[i], i))
        start = max(now_ns, self._finish[idx])
        if start != now_ns:
            raise SchemaError(f"{self.name}: no free slot at {now_ns} (earliest {start})")
        self._finish[idx] = start + duration_ns
        self.busy_ns += duration_ns
        return start + duration_ns

    def release_early(self, now_ns: int, finish_ns: int) -> None:
        """Free a slot whose job was stopped before finish_ns (cancel / timeout)."""
        for i, f in enumerate(self._finish):
            if f == finish_ns and f > now_ns:
                self.busy_ns -= finish_ns - now_ns
                self._finish[i] = now_ns
                return
        raise SchemaError(f"{self.name}: no slot finishing at {finish_ns} after {now_ns}")


class VerifierPool:
    """Shared verification queue with subscriber dedup (T02).

    submit(): a job with the same job_key that is queued or running gains a
    subscriber instead of a duplicate job. unsubscribe() at a subscriber's
    deadline never stops the job while other subscribers remain, and stops it
    only if ``cancel_when_unsubscribed`` and none remain."""

    def __init__(self, slots: int, *, cancel_when_unsubscribed: bool = False) -> None:
        self.pool = WorkerPool("verifier", slots)
        self.cancel_when_unsubscribed = bool(cancel_when_unsubscribed)
        self._active: Dict[str, VerifyJob] = {}          # queued or running
        self._finish_of: Dict[str, int] = {}             # running job -> slot finish time
        self.history: List[VerifyJob] = []               # finished and cancelled jobs

    def get(self, job_key: str) -> Optional[VerifyJob]:
        return self._active.get(job_key)

    def active(self) -> List[VerifyJob]:
        return list(self._active.values())

    def submit(self, job_key: str, subscriber: Optional[Subscriber], *, now_ns: int,
               service_ns: int) -> VerifyJob:
        check_ns(now_ns, "now_ns")
        check_ns(service_ns, "service_ns")
        job = self._active.get(job_key)
        if job is None:
            job = VerifyJob(job_key=job_key, service_ns=service_ns, submitted_ns=now_ns)
            self._active[job_key] = job
        if subscriber is not None and all(s.attempt_id != subscriber.attempt_id
                                          for s in job.subscribers):
            job.subscribers.append(subscriber)
        return job

    def unsubscribe(self, job_key: str, attempt_id: str, *, now_ns: int) -> bool:
        """Remove one subscriber. True if it was subscribed. The job keeps
        running for the others; it is cancelled only when no subscriber remains
        and cancel_when_unsubscribed is set."""
        job = self._active.get(job_key)
        if job is None:
            return False
        keep = [s for s in job.subscribers if s.attempt_id != attempt_id]
        if len(keep) == len(job.subscribers):
            return False
        job.unsubscribed.extend(s for s in job.subscribers if s.attempt_id == attempt_id)
        job.subscribers = keep
        if not keep and self.cancel_when_unsubscribed:
            self._cancel(job, now_ns)
        return True

    def _cancel(self, job: VerifyJob, now_ns: int) -> None:
        job.cancelled = True
        job.cancelled_ns = now_ns
        fin = self._finish_of.pop(job.job_key, None)
        if fin is not None and fin > now_ns:
            self.pool.release_early(now_ns, fin)
        del self._active[job.job_key]
        self.history.append(job)

    def start_ready(self, now_ns: int) -> List[VerifyJob]:
        """Start queued jobs on free slots (FIFO by submitted_ns, job_key)."""
        queued = sorted((j for j in self._active.values() if j.started_ns is None),
                        key=lambda j: (j.submitted_ns, j.job_key))
        started: List[VerifyJob] = []
        for job in queued:
            if not self.pool.free_at(now_ns):
                break
            self._finish_of[job.job_key] = self.pool.occupy(now_ns, job.service_ns)
            job.started_ns = now_ns
            started.append(job)
        return started

    def finish(self, job_key: str, now_ns: int) -> VerifyJob:
        job = self._active.get(job_key)
        if job is None or job.started_ns is None:
            raise SchemaError(f"verifier job {job_key!r} is not running")
        expected = job.started_ns + job.service_ns
        if now_ns != expected:
            raise SchemaError(f"verifier job {job_key!r} finishes at {expected}, not {now_ns}")
        job.finished_ns = now_ns
        self._finish_of.pop(job_key, None)
        del self._active[job_key]
        self.history.append(job)
        return job


# Component -> unit. Units are never mixed and components are never summed.
RESOURCE_COMPONENTS: Dict[str, str] = {
    "queued_ns": "ns",                # prover queue wait + verifier queue wait
    "prover_service_ns": "ns",        # simulated step durations on the prover slot
    "verifier_service_ns": "ns",      # simulated verifier service time
    "planning_ns": "ns",              # router planning time per decision
    "cold_ns": "ns",                  # cold dependency loads on the task path
    "hot_ns": "ns",                   # hot dependency loads on the task path
    "index_delay_ns": "ns",           # commit -> index visibility (not charged to deadlines)
    "storage_read_bytes": "bytes",    # harness-measured from file sizes
    "storage_write_bytes": "bytes",
}
RESOURCE_STATUS: Dict[str, str] = {
    "queued_ns": "simulated", "prover_service_ns": "simulated",
    "verifier_service_ns": "simulated", "planning_ns": "simulated", "cold_ns": "simulated",
    "hot_ns": "simulated", "index_delay_ns": "simulated",
    "storage_read_bytes": "measured", "storage_write_bytes": "measured",
}
NOT_MEASURED: Tuple[str, ...] = ("gpu_ms", "bytes_h2d", "bytes_d2h", "peak_hbm_bytes",
                                 "peak_host_bytes")


class ResourceMeter:
    """Accumulates simulated and harness-measured quantities per (seq_id, task_id, arm).

    Components: queued_ns, prover_service_ns, verifier_service_ns, planning_ns,
    cold_ns, hot_ns, index_delay_ns, storage_read_bytes, storage_write_bytes
    (harness-measured bytes of this run's own files). GPU, H2D/D2H, HBM and
    host peak memory are not measured in stage 1.

    Every quantity stays in its own component; totals() aggregates one
    component over tasks, never components with each other."""

    def __init__(self) -> None:
        self._by_task: Dict[Tuple[str, str], Dict[str, int]] = {}
        self._run: Dict[str, int] = {}          # quantities not attributable to a task

    def add(self, component: str, amount: int, *, seq_id: str, task_id: Optional[str]) -> None:
        if component not in RESOURCE_COMPONENTS:
            raise SchemaError(f"unknown resource component {component!r}")
        _check_int(amount, component)
        if task_id is None:
            self._run[component] = self._run.get(component, 0) + amount
            return
        vec = self._by_task.setdefault((seq_id, task_id), {})
        vec[component] = vec.get(component, 0) + amount

    def vector(self, seq_id: str, task_id: str) -> Dict[str, int]:
        """All components for one task (zeros included), unit-tagged by name."""
        vec = self._by_task.get((seq_id, task_id), {})
        return {c: vec.get(c, 0) for c in RESOURCE_COMPONENTS}

    def totals(self) -> Dict[str, int]:
        out = {c: self._run.get(c, 0) for c in RESOURCE_COMPONENTS}
        for vec in self._by_task.values():
            for c, v in vec.items():
                out[c] += v
        return out

    def totals_by_unit(self) -> Dict[str, Dict[str, int]]:
        """{unit: {component: total}}; grouping only, no cross-component sums."""
        out: Dict[str, Dict[str, int]] = {}
        for c, v in self.totals().items():
            out.setdefault(RESOURCE_COMPONENTS[c], {})[c] = v
        return out

    def by_task(self) -> Dict[Tuple[str, str], Dict[str, int]]:
        return {k: self.vector(*k) for k in sorted(self._by_task)}
