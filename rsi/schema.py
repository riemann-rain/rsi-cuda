"""Strict data contracts, event kinds, state machine and canonical hashing.

Every other module imports its constants and records from here. Nothing in
this module performs I/O.

Conventions enforced here:

* Times are integer nanoseconds (``int``, never ``bool`` or ``float``) read
  from one clock domain (``fake`` in stage ``fixture_fake_clock``).
* Identity-bearing hashes use canonical JSON (sorted keys, no spaces, UTF-8,
  floats rejected). Probabilities are exact fractions serialised as ``"n/d"``.
* Evidence labels separate simulator output from verifier output. A
  certificate may only carry a verifier label; simulator self-reports carry
  ``sim_attempt`` and are never counted as checked.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

SCHEMA_VERSION = "rsi-lean/0.1.0"
CONTRACT_VERSION = "0.1.0-draft"

# ---------------------------------------------------------------- stages / arms
STAGES: Tuple[str, ...] = (
    "fixture_fake_clock",
    "pinned_lean",
    "fixed_library_online",
    "verified_library_growth",
    "physical_factorial",
    "meta_rule_comparison",
)
IMPLEMENTED_STAGES: Tuple[str, ...] = ("fixture_fake_clock",)

IMPLEMENTED_ARMS: Tuple[str, ...] = ("A0", "A1", "A2", "A3")
# Extension points for later work; selecting one raises NotImplementedError.
RESERVED_ARMS: Tuple[str, ...] = ("A4", "B0", "B1", "M0", "M1")
ALL_ARMS: Tuple[str, ...] = IMPLEMENTED_ARMS + RESERVED_ARMS

SPLITS: Tuple[str, ...] = ("train", "dev", "heldout", "diag_same_source")
PHASES: Tuple[str, ...] = ("train", "eval")
# Task.lean_check: which checks the Lean workflow (stage pinned_lean) applies
# to a fixture task's reference proof. "verifier_and_direct": the reference is
# rendered from the fixed action menu and sent through LeanVerifier, and the
# hidden Solution.lean is compiled directly. "direct_only": the reference lies
# outside the fixed-menu path, so only the hidden Solution.lean is compiled
# directly. The value names a mechanism; it records no outcome of a run.
LEAN_CHECKS: Tuple[str, ...] = ("verifier_and_direct", "direct_only")

# ---------------------------------------------------------------- events
REQUIRED_EVENT_FIELDS: Tuple[str, ...] = (
    "schema_version",
    "event_id",
    "run_id",
    "seq_id",
    "event_seq",
    "type",
    "recorded_ns",
    "task_id",
)
EVENT_ENVELOPE_FIELDS: Tuple[str, ...] = REQUIRED_EVENT_FIELDS + (
    "idempotency_key",
    "clock_domain",
    "payload",
    "host_meta",
)
EVENT_KINDS: Tuple[str, ...] = (
    "task_arrived",
    "admission_decision",
    "attempt_started",
    "attempt_ended",
    "validation_started",
    "validation_finished",
    "evidence_committed",
    "index_version_visible",
    "feedback_consumed",
    "task_deadline",
    "task_closed",
)
# Required payload keys per event kind (extra keys are allowed).
EVENT_PAYLOAD_FIELDS: Dict[str, Tuple[str, ...]] = {
    "task_arrived": (
        "arrival_ns", "deadline_ns", "phase", "split", "family_id",
        "source_group", "template_group", "operation_id", "variant_group",
        "theorem_fingerprint",
    ),
    "admission_decision": ("admitted", "reason_code", "decision_ns", "decision_id"),
    "attempt_started": ("attempt_id", "attempt_no", "started_ns", "wait_ns"),
    "attempt_ended": (
        "attempt_id", "status", "ended_ns", "decision_ids", "sim_claim",
        "artifact_hash", "service_ns", "planning_ns", "cold_ns",
    ),
    "validation_started": (
        "validation_id", "subject", "verifier_label", "started_ns",
        "artifact_hash", "subscribers",
    ),
    "validation_finished": (
        "validation_id", "subject", "verdict", "reason_code", "evidence_label",
        "finished_ns", "service_ns", "certificate_id",
    ),
    "evidence_committed": (
        "evidence_id", "evidence_kind", "commit_ns", "artifact_hash", "evidence_label",
    ),
    "index_version_visible": ("index_version", "visible_ns", "added_ids", "removed_ids"),
    "feedback_consumed": (
        "feedback_event_id", "consumer", "decision_ns", "visible_ns", "attempt_id", "reward",
    ),
    "task_deadline": ("deadline_ns", "status_at_deadline"),
    "task_closed": ("closed_ns", "outcome", "y", "c_ns", "attempt_ids"),
}
# Kinds whose task_id may be null, keyed to the payload condition that allows it.
TASKLESS_KINDS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "index_version_visible": ("", ()),
    "validation_started": ("subject", ("macro_gate",)),
    "validation_finished": ("subject", ("macro_gate",)),
    "evidence_committed": ("evidence_kind", ("macro", "macro_gate")),
}
CLOCK_DOMAINS: Tuple[str, ...] = ("fake", "monotonic")

# ---------------------------------------------------------------- attempts
ATTEMPT_ACTIVE: Tuple[str, ...] = ("created", "queued", "running")
ATTEMPT_TERMINAL: Tuple[str, ...] = (
    "proved", "kernel_reject", "inapplicable", "timed_out", "cancelled", "infra_error",
)
ATTEMPT_UNOBSERVED: Tuple[str, ...] = ("not_attempted", "pending")
ATTEMPT_STOPPED: Tuple[str, ...] = ("cancelled", "timed_out")
ATTEMPT_STATES: Tuple[str, ...] = ATTEMPT_ACTIVE + ATTEMPT_UNOBSERVED + ATTEMPT_TERMINAL
ATTEMPT_TRANSITIONS: Dict[str, frozenset] = {
    "created": frozenset({"queued", "not_attempted", "cancelled"}),
    "queued": frozenset({"running", "not_attempted", "cancelled"}),
    # running -> pending: the attempt produced an artifact awaiting a verifier.
    "running": frozenset({
        "pending", "inapplicable", "timed_out", "cancelled", "infra_error",
    }),
    # only a verifier verdict moves pending to proved / kernel_reject.
    "pending": frozenset({"proved", "kernel_reject", "infra_error", "timed_out", "cancelled"}),
    "not_attempted": frozenset(),
}
for _s in ATTEMPT_TERMINAL:
    ATTEMPT_TRANSITIONS[_s] = frozenset()

# Task-level outcome, highest precedence first. Only "timely_checked" has y=1.
TASK_OUTCOMES: Tuple[str, ...] = (
    "timely_checked",
    "late_checked",
    "pending",
    "timed_out",
    "cancelled",
    "infra_error",
    "kernel_reject",
    "inapplicable",
    "not_attempted",
    "admission_reject",
)
# Outcomes whose correctness label is unknown (censored); never a negative
# beyond the task deadline.
CENSORED_OUTCOMES: Tuple[str, ...] = ("pending", "timed_out", "cancelled", "not_attempted")

# ---------------------------------------------------------------- evidence
EVIDENCE_LABELS: Tuple[str, ...] = (
    "sim_attempt",   # simulator's own claim about an attempt; never "checked"
    "sim_check",     # stage-1 independent checker over fixture ground truth
    "sim_recheck",   # fresh in-process checker instance re-checking the final artifact
    "lean_kernel",   # pinned Lean verifier, first process (stage 2)
    "lean_recheck",  # pinned Lean verifier, separate re-check process (stage 2)
    "lean_session",          # persistent Lean checker A, attempt checks (stage 3)
    "lean_session_recheck",  # separate persistent Lean checker B, final plans only (stage 3)
    "live_attempt",  # the live engine's own claim about an attempt; never "checked"
)
SIMULATED_LABELS = frozenset({"sim_attempt", "sim_check", "sim_recheck"})
CERTIFICATE_LABELS: Dict[str, str] = {"sim_check": "sim_recheck", "lean_kernel": "lean_recheck"}
VERIFIER_VERSION_PREFIX: Dict[str, str] = {"sim_check": "sim-check/", "lean_kernel": "lean-verifier/"}
CERTIFICATE_LABELS["lean_session"] = "lean_session_recheck"
VERIFIER_VERSION_PREFIX["lean_session"] = "lean-session/"
KERNEL_VERDICTS: Tuple[str, ...] = ("accept", "reject", "infra_error")
REJECT_REASONS: Tuple[str, ...] = (
    "wrong_goal", "missing_proof", "env_mismatch", "forbidden_token", "forbidden_axiom",
    "does_not_close", "inapplicable_step", "artifact_inconsistent", "not_allowlisted",
    "macro_not_visible", "macro_mismatch", "answer_reuse", "output_limit", "timeout",
    "memory_limit", "toolchain_missing", "lean_error", "recheck_disagrees", "env_changed",
    "replay_disagrees", "table_disagrees",
)
EVIDENCE_KINDS: Tuple[str, ...] = ("certificate", "macro_gate", "macro")
CANDIDATE_KINDS: Tuple[str, ...] = ("macro",)
CANDIDATE_STATUSES: Tuple[str, ...] = ("proposed", "gating", "admitted", "rejected")
CERT_SUBJECTS: Tuple[str, ...] = ("task_proof", "macro_gate")

# ---------------------------------------------------------------- manifest / metrics
MANIFEST_KEYS: Tuple[str, ...] = (
    "schema_version", "arm", "sequence_ids", "seeds", "arrival_manifest_hash",
    "family_split_hash", "toolchain_digest", "library_snapshot_hash",
    "verification_scope", "device_inventory", "resource_budget", "rule_digests",
)
REQUIRED_METRICS: Tuple[str, ...] = (
    "all_arrived", "timely_independently_checked", "late_independently_checked",
    "admission_reject", "cancelled", "infra_error", "kernel_reject", "by_family",
    "paired_gains", "paired_losses", "gpu_ms", "verifier_cpu_ms", "queued_ms",
    "bytes_h2d", "bytes_d2h", "storage_read_bytes", "storage_write_bytes",
    "peak_hbm_bytes", "peak_host_bytes", "planning_ms",
)
METRIC_STATUSES: Tuple[str, ...] = ("measured", "simulated", "not_measured")

STOP_ACTION = "STOP"
SIMULATED_BANNER = (
    "SIMULATED: fixture outcomes from a deterministic fake-clock simulator; "
    "not verified by Lean and not a project result."
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,127}$")
_FRACTION = re.compile(r"^(0|[1-9][0-9]*)/([1-9][0-9]*)$")


# ---------------------------------------------------------------- errors
class SchemaError(ValueError):
    """A record, event or manifest violates the data contract."""


class TransitionError(SchemaError):
    """An attempt state transition is not allowed by the state machine."""


class VisibilityViolation(SchemaError):
    """A decision consumed evidence whose visible_ns exceeds decision_ns."""


# ---------------------------------------------------------------- canonical form
def _reject_floats(obj: Any, path: str = "$") -> None:
    if isinstance(obj, float):
        raise SchemaError(f"float at {path}; identity-bearing data must not contain floats")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise SchemaError(f"non-string key at {path}")
            _reject_floats(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _reject_floats(v, f"{path}[{i}]")


def canonical_json(obj: Any, *, allow_float: bool = False) -> str:
    """Return the canonical JSON text of ``obj`` (sorted keys, no whitespace)."""
    if not allow_float:
        _reject_floats(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_hex(obj: Any) -> str:
    """SHA-256 of the canonical JSON of ``obj`` (floats rejected)."""
    return sha256_text(canonical_json(obj))


def stable_id(prefix: str, *parts: Any) -> str:
    """Deterministic identifier ``<prefix>-<24 hex>`` from canonical ``parts``."""
    if not re.match(r"^[a-z][a-z0-9_]{0,15}$", prefix):
        raise SchemaError(f"bad id prefix {prefix!r}")
    return f"{prefix}-{sha256_hex(list(parts))[:24]}"


def fraction_str(value: Fraction) -> str:
    if not isinstance(value, Fraction) or value < 0 or value > 1:
        raise SchemaError(f"probability must be a Fraction in [0, 1], got {value!r}")
    return f"{value.numerator}/{value.denominator}"


def parse_fraction(text: str) -> Fraction:
    m = _FRACTION.match(text) if isinstance(text, str) else None
    if not m:
        raise SchemaError(f"bad fraction {text!r}")
    value = Fraction(int(m.group(1)), int(m.group(2)))
    if value > 1 or fraction_str(value) != text:
        raise SchemaError(f"fraction {text!r} is not a reduced probability")
    return value


# ---------------------------------------------------------------- field checks
def check_ns(value: Any, name: str, *, allow_none: bool = False) -> Optional[int]:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SchemaError(f"{name} must be a non-negative integer nanosecond value, got {value!r}")
    return value


def check_hex64(value: Any, name: str, *, allow_none: bool = False) -> Optional[str]:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not _HEX64.match(value):
        raise SchemaError(f"{name} must be 64 lowercase hex characters, got {value!r}")
    return value


def check_id(value: Any, name: str, *, allow_none: bool = False) -> Optional[str]:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not _ID.match(value):
        raise SchemaError(f"{name} must be an identifier string, got {value!r}")
    return value


def check_in(value: Any, allowed: Iterable[Any], name: str) -> Any:
    allowed = tuple(allowed)
    if value not in allowed:
        raise SchemaError(f"{name}={value!r} not in {allowed}")
    return value


def check_attempt_transition(old: str, new: str) -> None:
    check_in(old, ATTEMPT_STATES, "attempt state")
    check_in(new, ATTEMPT_STATES, "attempt state")
    if new not in ATTEMPT_TRANSITIONS[old]:
        raise TransitionError(f"attempt transition {old} -> {new} is not allowed")


def assert_visible(visible_ns: int, decision_ns: int, what: str = "evidence") -> None:
    """Enforce the ordering rule: no action consumes evidence visible after decision_ns."""
    check_ns(visible_ns, "visible_ns")
    check_ns(decision_ns, "decision_ns")
    if visible_ns > decision_ns:
        raise VisibilityViolation(
            f"{what} visible at {visible_ns} ns consumed by a decision at {decision_ns} ns")


def assert_single_evidence_family(labels: Iterable[str]) -> str:
    """Return "simulated" or "real"; raise if simulated and real labels are mixed."""
    labels = set(labels)
    for lab in labels:
        check_in(lab, EVIDENCE_LABELS, "evidence_label")
    sim = labels & SIMULATED_LABELS
    real = labels - SIMULATED_LABELS
    if sim and real:
        raise SchemaError(f"simulated and real evidence labels mixed: {sorted(labels)}")
    return "real" if real else "simulated"


# ---------------------------------------------------------------- record base
def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return value.to_dict()
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


class Record:
    """Mixin: dict round-trip, validation and canonical hashing for dataclasses."""

    _tuple_fields: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: _plain(getattr(self, f.name)) for f in dataclasses.fields(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]):
        if not isinstance(data, Mapping):
            raise SchemaError(f"{cls.__name__}: expected an object")
        names = {f.name for f in dataclasses.fields(cls)}
        unknown = set(data) - names
        if unknown:
            raise SchemaError(f"{cls.__name__}: unknown fields {sorted(unknown)}")
        kwargs = {}
        for f in dataclasses.fields(cls):
            if f.name in data:
                v = data[f.name]
                if f.name in cls._tuple_fields and isinstance(v, list):
                    v = tuple(v)
                kwargs[f.name] = v
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise SchemaError(f"{cls.__name__}: missing field {f.name!r}")
        obj = cls(**kwargs)
        obj.validate()
        return obj

    def validate(self) -> None:  # overridden
        pass

    def content_hash(self) -> str:
        return sha256_hex(self.to_dict())


def _check_ns_fields(rec: Any, names: Iterable[str], allow_none: bool = False) -> None:
    for n in names:
        check_ns(getattr(rec, n), f"{type(rec).__name__}.{n}", allow_none=allow_none)


def _check_str_tuple(value: Any, name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(v, str) for v in value):
        raise SchemaError(f"{name} must be a tuple of strings")


# ---------------------------------------------------------------- records
@dataclass(frozen=True)
class RunManifest(Record):
    """Frozen description of one arm run. Pairs may differ only in run_id/arm/factors."""

    schema_version: str
    run_id: str
    stage: str
    arm: str
    sequence_ids: Tuple[str, ...]
    seeds: Dict[str, int]
    arrival_manifest_hash: str
    family_split_hash: str
    toolchain_digest: str
    library_snapshot_hash: str
    verification_scope: Dict[str, Any]
    device_inventory: Dict[str, Any]
    resource_budget: Dict[str, int]
    rule_digests: Dict[str, str]
    code_digest: str
    fixtures_digest: str
    config_digest: str
    env_fingerprint: str
    action_menu: Tuple[str, ...]
    model: Dict[str, Any]
    concurrency: Dict[str, int]
    factors: Dict[str, Any]
    _tuple_fields = ("sequence_ids", "action_menu")

    NON_FACTOR_EXEMPT = ("run_id", "arm", "factors")

    def validate(self) -> None:
        check_in(self.schema_version, (SCHEMA_VERSION,), "schema_version")
        check_id(self.run_id, "run_id")
        check_in(self.stage, STAGES, "stage")
        check_in(self.arm, ALL_ARMS, "arm")
        if self.stage == "fixture_fake_clock" and self.arm not in IMPLEMENTED_ARMS:
            raise SchemaError(f"arm {self.arm} is reserved for a later stage")
        _check_str_tuple(self.sequence_ids, "sequence_ids")
        if not self.sequence_ids:
            raise SchemaError("sequence_ids must not be empty")
        if not isinstance(self.seeds, dict) or not self.seeds:
            raise SchemaError("seeds must be a non-empty object")
        for k, v in self.seeds.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise SchemaError(f"seed {k} must be a non-negative int")
        for n in ("arrival_manifest_hash", "family_split_hash", "toolchain_digest",
                  "library_snapshot_hash", "code_digest", "fixtures_digest",
                  "config_digest", "env_fingerprint"):
            check_hex64(getattr(self, n), n)
        for k, v in self.rule_digests.items():
            check_hex64(v, f"rule_digests.{k}")
        for k, v in self.resource_budget.items():
            if k.endswith("_ns") or k.endswith("_bytes") or k.startswith("max_"):
                check_ns(v, f"resource_budget.{k}")
        for k, v in self.concurrency.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise SchemaError(f"concurrency.{k} must be a positive int")
        scope = self.verification_scope
        label = scope.get("evidence_label")
        check_in(label, tuple(CERTIFICATE_LABELS), "verification_scope.evidence_label")
        if (label in SIMULATED_LABELS) != (scope.get("simulated") is True):
            raise SchemaError("verification_scope.simulated must be true exactly for sim labels")
        if self.stage == "fixture_fake_clock" and label != "sim_check":
            raise SchemaError("stage fixture_fake_clock uses the sim_check evidence label")
        if self.model.get("kind") == "none" and self.model.get("sampling") is not None:
            raise SchemaError("model.kind none requires model.sampling null")
        _check_str_tuple(self.action_menu, "action_menu")
        _reject_floats(self.to_dict())

    def manifest_hash(self) -> str:
        return self.content_hash()

    def non_factor_diff(self, other: "RunManifest") -> Tuple[str, ...]:
        """Keys that differ between two manifests other than the declared factors."""
        a, b = self.to_dict(), other.to_dict()
        return tuple(sorted(k for k in a if k not in self.NON_FACTOR_EXEMPT and a[k] != b.get(k)))


@dataclass(frozen=True)
class Task(Record):
    """Fixture task metadata (catalog entry). Cluster labels are frozen before runs."""

    task_id: str
    split: str
    source_group: str
    template_group: str
    family_id: str
    operation_id: str
    variant_group: str
    statement_hash: str
    context_hash: str
    theorem_fingerprint: str
    skeleton_hash: str
    references_hidden: bool
    lean_check: str
    same_source_of: Optional[str] = None

    def validate(self) -> None:
        for n in ("task_id", "source_group", "template_group", "family_id",
                  "operation_id", "variant_group"):
            check_id(getattr(self, n), n)
        check_in(self.split, SPLITS, "split")
        for n in ("statement_hash", "context_hash", "theorem_fingerprint", "skeleton_hash"):
            check_hex64(getattr(self, n), n)
        if self.references_hidden is not True:
            raise SchemaError("references_hidden must be true for every fixture task")
        check_in(self.lean_check, LEAN_CHECKS, "lean_check")
        if self.split == "diag_same_source":
            check_id(self.same_source_of, "same_source_of")
        elif self.same_source_of is not None:
            raise SchemaError("same_source_of is only set on diag_same_source tasks")


@dataclass(frozen=True)
class TaskArrival(Record):
    seq_id: str
    task_id: str
    phase: str
    arrival_ns: int
    deadline_ns: int

    def validate(self) -> None:
        check_id(self.seq_id, "seq_id")
        check_id(self.task_id, "task_id")
        check_in(self.phase, PHASES, "phase")
        _check_ns_fields(self, ("arrival_ns", "deadline_ns"))
        if self.deadline_ns <= self.arrival_ns:
            raise SchemaError("deadline_ns must be after arrival_ns")


@dataclass(frozen=True)
class TaskView(Record):
    """What routers and proposers may see. No cluster labels, no references."""

    task_id: str
    phase: str
    statement_text: str
    theorem_fingerprint: str
    features: Tuple[str, ...]
    arrival_ns: int
    deadline_ns: int
    _tuple_fields = ("features",)

    def validate(self) -> None:
        check_id(self.task_id, "task_id")
        check_in(self.phase, PHASES, "phase")
        check_hex64(self.theorem_fingerprint, "theorem_fingerprint")
        _check_str_tuple(self.features, "features")
        _check_ns_fields(self, ("arrival_ns", "deadline_ns"))


@dataclass(frozen=True)
class Step(Record):
    """One proof step: a menu action with its binding (macro steps carry macro_id)."""

    action_id: str
    binding: Dict[str, Any]
    macro_id: Optional[str] = None
    macro_step_index: Optional[int] = None

    def validate(self) -> None:
        check_id(self.action_id, "action_id")
        _reject_floats(self.binding)
        if (self.macro_id is None) != (self.macro_step_index is None):
            raise SchemaError("macro_id and macro_step_index go together")


@dataclass(frozen=True)
class Artifact(Record):
    """A candidate proof: steps plus the rendered Lean tactic block."""

    task_id: str
    theorem_fingerprint: str
    env_fingerprint: str
    steps: Tuple[Dict[str, Any], ...]
    tactic_text: str
    used_macro_id: Optional[str] = None
    _tuple_fields = ("steps",)

    def validate(self) -> None:
        check_id(self.task_id, "task_id")
        check_hex64(self.theorem_fingerprint, "theorem_fingerprint")
        check_hex64(self.env_fingerprint, "env_fingerprint")
        for s in self.steps:
            Step.from_dict(s)
        if not isinstance(self.tactic_text, str):
            raise SchemaError("tactic_text must be a string")

    def artifact_hash(self) -> str:
        return self.content_hash()


@dataclass(frozen=True)
class Candidate(Record):
    """A proposed macro (I, T, O, C, S). Not routable until admitted."""

    candidate_id: str
    kind: str
    parent_trace_ids: Tuple[str, ...]
    source_groups: Tuple[str, ...]
    entry: Dict[str, Any]
    transform: Tuple[Dict[str, Any], ...]
    exit: Dict[str, Any]
    contract: Dict[str, Any]
    scope: Dict[str, Any]
    slots: Tuple[str, ...]
    rule_version: str
    dependency_ids: Tuple[str, ...]
    est_cost_ns: int
    created_ns: int
    status: str
    _tuple_fields = ("parent_trace_ids", "source_groups", "transform", "slots", "dependency_ids")

    def validate(self) -> None:
        check_id(self.candidate_id, "candidate_id")
        check_in(self.kind, CANDIDATE_KINDS, "kind")
        check_in(self.status, CANDIDATE_STATUSES, "status")
        for n in ("parent_trace_ids", "source_groups", "slots", "dependency_ids"):
            _check_str_tuple(getattr(self, n), n)
        if len(set(self.source_groups)) < 2:
            raise SchemaError("a macro needs verified traces from two different source groups")
        if len(self.transform) < 2:
            raise SchemaError("a macro transform needs at least two steps")
        if not self.slots:
            raise SchemaError("a macro needs at least one explicit parameter slot")
        for s in self.transform:
            Step.from_dict(s)
        _check_ns_fields(self, ("est_cost_ns", "created_ns"))
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class Certificate(Record):
    """Serialisable verdict of a verifier on one artifact; independently re-checkable."""

    certificate_id: str
    subject: str
    task_id: Optional[str]
    artifact_hash: str
    theorem_fingerprint: Optional[str]
    env_fingerprint: str
    verifier_version: str
    evidence_label: str
    recheck_label: Optional[str]
    dependency_ids: Tuple[str, ...]
    diagnostic: Dict[str, Any]
    kernel_verdict: str
    reason_code: Optional[str]
    checked_ns: int
    service_ns: int
    simulated: bool
    used_macro_id: Optional[str] = None
    macro_certificate_id: Optional[str] = None
    origin_trace_ids: Tuple[str, ...] = ()
    _tuple_fields = ("dependency_ids", "origin_trace_ids")

    def validate(self) -> None:
        check_id(self.certificate_id, "certificate_id")
        check_in(self.subject, CERT_SUBJECTS, "subject")
        if self.subject == "task_proof":
            check_id(self.task_id, "task_id")
            check_hex64(self.theorem_fingerprint, "theorem_fingerprint")
        check_hex64(self.artifact_hash, "artifact_hash")
        check_hex64(self.env_fingerprint, "env_fingerprint")
        check_in(self.evidence_label, tuple(CERTIFICATE_LABELS), "evidence_label")
        if not self.verifier_version.startswith(VERIFIER_VERSION_PREFIX[self.evidence_label]):
            raise SchemaError("verifier_version does not match the evidence label")
        if self.recheck_label is not None and \
                self.recheck_label != CERTIFICATE_LABELS[self.evidence_label]:
            raise SchemaError("recheck_label must pair with evidence_label")
        if self.simulated != (self.evidence_label in SIMULATED_LABELS):
            raise SchemaError("simulated flag must follow the evidence label")
        check_in(self.kernel_verdict, KERNEL_VERDICTS, "kernel_verdict")
        if self.kernel_verdict == "accept":
            if self.reason_code is not None:
                raise SchemaError("accepted certificate has no reason_code")
            if self.recheck_label is None:
                raise SchemaError("accepted certificate needs a re-check label")
        else:
            check_in(self.reason_code, REJECT_REASONS, "reason_code")
        if (self.used_macro_id is None) != (self.macro_certificate_id is None):
            raise SchemaError("used_macro_id requires macro_certificate_id")
        if self.used_macro_id is not None and not self.origin_trace_ids:
            raise SchemaError("macro use must carry origin_trace_ids")
        _check_str_tuple(self.dependency_ids, "dependency_ids")
        _check_ns_fields(self, ("checked_ns", "service_ns"))
        _reject_floats(self.to_dict())

    def is_valid_in(self, env_fingerprint: str) -> bool:
        """An accept is valid only in the environment it was checked in."""
        return self.kernel_verdict == "accept" and self.env_fingerprint == env_fingerprint


@dataclass(frozen=True)
class Decision(Record):
    """One router choice. Probabilities are exact fractions over the eligible menu."""

    decision_id: str
    run_id: str
    seq_id: str
    task_id: str
    attempt_id: Optional[str]
    step_index: int
    arm: str
    policy_version: str
    library_version: int
    bucket: str
    state_kind: str
    menu: Tuple[str, ...]
    excluded: Dict[str, str]
    probabilities: Dict[str, str]
    chosen: str
    binding: Dict[str, Any]
    reason_code: str
    used_macro_id: Optional[str]
    macro_certificate_id: Optional[str]
    visible_evidence_ids: Tuple[str, ...]
    # Live budget at the decision: time left to the grace horizon,
    # max(0, deadline_ns + late_grace_ns - decision_ns); not deadline_ns - decision_ns.
    budget_remaining_ns: int
    decision_ns: int
    deadline_ns: int
    planning_ns: int
    _tuple_fields = ("menu", "visible_evidence_ids")

    def validate(self) -> None:
        for n in ("decision_id", "run_id", "seq_id", "task_id"):
            check_id(getattr(self, n), n)
        check_in(self.arm, ALL_ARMS, "arm")
        _check_str_tuple(self.menu, "menu")
        _check_str_tuple(self.visible_evidence_ids, "visible_evidence_ids")
        if self.chosen != STOP_ACTION and self.chosen not in self.menu:
            raise SchemaError("chosen action must be in the eligible menu or STOP")
        if set(self.menu) & set(self.excluded):
            raise SchemaError("an action cannot be both eligible and excluded")
        if self.probabilities:
            total = Fraction(0)
            for a, p in self.probabilities.items():
                if a != STOP_ACTION and a not in self.menu:
                    raise SchemaError(f"probability for non-menu action {a}")
                total += parse_fraction(p)
            if total != 1:
                raise SchemaError("selection probabilities must sum to 1")
        if (self.used_macro_id is None) != (self.macro_certificate_id is None):
            raise SchemaError("used_macro_id requires macro_certificate_id")
        if self.step_index < 0 or self.library_version < 0:
            raise SchemaError("step_index and library_version must be non-negative")
        _check_ns_fields(self, ("budget_remaining_ns", "decision_ns", "deadline_ns", "planning_ns"))
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class Feedback(Record):
    """An outcome observation; counted exactly once per consumer by event_id."""

    event_id: str
    run_id: str
    seq_id: str
    task_id: str
    attempt_id: str
    decision_ids: Tuple[str, ...]
    evidence_id: Optional[str]
    stage: str
    status: str
    evidence_label: str
    generated_ns: int
    checked_ns: Optional[int]
    effective_ns: int
    service_ns: int
    wait_ns: int
    censor_cap_ns: int
    timely: Optional[bool]
    reward: Optional[int]
    writeback: bool
    _tuple_fields = ("decision_ids",)

    def validate(self) -> None:
        for n in ("event_id", "run_id", "seq_id", "task_id", "attempt_id"):
            check_id(getattr(self, n), n)
        check_in(self.stage, ("attempt", "validation"), "stage")
        check_in(self.status, ATTEMPT_STATES, "status")
        check_in(self.evidence_label, EVIDENCE_LABELS, "evidence_label")
        _check_ns_fields(self, ("generated_ns", "effective_ns", "service_ns", "wait_ns",
                                "censor_cap_ns"))
        check_ns(self.checked_ns, "checked_ns", allow_none=True)
        check_in(self.reward, (0, 1, None), "reward")
        if self.status in CENSORED_OUTCOMES and self.reward is not None and \
                self.status != "timed_out":
            raise SchemaError("censored feedback must not carry a reward")
        if self.reward == 1 and (self.status != "proved" or self.evidence_label == "sim_attempt"):
            raise SchemaError("a positive reward needs a verifier-labelled proved outcome")


@dataclass(frozen=True)
class PublishedMacro(Record):
    """An admitted macro with its persistence and visibility times."""

    macro_id: str
    candidate_id: str
    certificate_id: str
    evidence_ids: Tuple[str, ...]
    origin_trace_ids: Tuple[str, ...]
    source_groups: Tuple[str, ...]
    entry: Dict[str, Any]
    transform: Tuple[Dict[str, Any], ...]
    exit: Dict[str, Any]
    contract: Dict[str, Any]
    scope: Dict[str, Any]
    slots: Tuple[str, ...]
    index_version: int
    persist_ns: int
    visible_ns: int
    revoked_version: Optional[int]
    last_verified_ns: int
    env_fingerprint: str
    gate_summary: Dict[str, int]
    _tuple_fields = ("evidence_ids", "origin_trace_ids", "source_groups", "transform", "slots")

    def validate(self) -> None:
        for n in ("macro_id", "candidate_id", "certificate_id"):
            check_id(getattr(self, n), n)
        if len(set(self.source_groups)) < 2:
            raise SchemaError("published macro needs two source groups")
        if not self.origin_trace_ids:
            raise SchemaError("published macro needs origin traces")
        _check_ns_fields(self, ("persist_ns", "visible_ns", "last_verified_ns"))
        if self.visible_ns < self.persist_ns:
            raise SchemaError("a macro cannot be visible before it is persisted")
        check_hex64(self.env_fingerprint, "env_fingerprint")
        if self.index_version < 1:
            raise SchemaError("index_version starts at 1 for published macros")
        _reject_floats(self.to_dict())

    def usable_at(self, decision_ns: int, env_fingerprint: str, index_version: int) -> bool:
        return (self.visible_ns <= decision_ns and self.env_fingerprint == env_fingerprint
                and self.index_version <= index_version
                and (self.revoked_version is None or self.revoked_version > index_version))


@dataclass(frozen=True)
class AttemptRecord(Record):
    attempt_id: str
    run_id: str
    seq_id: str
    task_id: str
    attempt_no: int
    status: str
    created_ns: int
    started_ns: Optional[int]
    ended_ns: Optional[int]
    decision_ids: Tuple[str, ...]
    artifact_hash: Optional[str]
    sim_claim: Optional[str]
    certificate_id: Optional[str]
    used_macro_id: Optional[str]
    service_ns: int
    wait_ns: int
    planning_ns: int
    cold_ns: int
    _tuple_fields = ("decision_ids",)

    def validate(self) -> None:
        check_in(self.status, ATTEMPT_STATES, "status")
        check_in(self.sim_claim, ("closed", "open", None), "sim_claim")
        _check_ns_fields(self, ("created_ns", "service_ns", "wait_ns", "planning_ns", "cold_ns"))
        _check_ns_fields(self, ("started_ns", "ended_ns"), allow_none=True)
        check_hex64(self.artifact_hash, "artifact_hash", allow_none=True)
        if self.status == "proved" and self.certificate_id is None:
            raise SchemaError("proved requires a certificate")


@dataclass(frozen=True)
class MetricValue(Record):
    name: str
    status: str
    value: Any
    unit: str
    evidence_label: Optional[str]
    note: str = ""

    def validate(self) -> None:
        check_in(self.status, METRIC_STATUSES, "status")
        if self.status == "not_measured" and self.value is not None:
            raise SchemaError("not_measured metrics carry value null")
        if self.status == "simulated" and self.evidence_label not in SIMULATED_LABELS:
            raise SchemaError("simulated metrics carry a simulated evidence label")
        _reject_floats(self.value)


# ---------------------------------------------------------------- events
def validate_event(event: Mapping[str, Any]) -> None:
    """Validate one event envelope and its kind-specific payload."""
    if not isinstance(event, Mapping):
        raise SchemaError("event must be an object")
    missing = [k for k in EVENT_ENVELOPE_FIELDS if k not in event]
    if missing:
        raise SchemaError(f"event missing fields {missing}")
    extra = set(event) - set(EVENT_ENVELOPE_FIELDS)
    if extra:
        raise SchemaError(f"event has unknown fields {sorted(extra)}")
    check_in(event["schema_version"], (SCHEMA_VERSION,), "schema_version")
    check_id(event["event_id"], "event_id")
    check_id(event["run_id"], "run_id")
    check_id(event["seq_id"], "seq_id")
    if isinstance(event["event_seq"], bool) or not isinstance(event["event_seq"], int) \
            or event["event_seq"] < 0:
        raise SchemaError("event_seq must be a non-negative int")
    kind = check_in(event["type"], EVENT_KINDS, "type")
    check_ns(event["recorded_ns"], "recorded_ns")
    check_in(event["clock_domain"], CLOCK_DOMAINS, "clock_domain")
    if not isinstance(event["idempotency_key"], str) or not event["idempotency_key"]:
        raise SchemaError("idempotency_key must be a non-empty string")
    payload = event["payload"]
    if not isinstance(payload, Mapping):
        raise SchemaError("payload must be an object")
    if not isinstance(event["host_meta"], Mapping):
        raise SchemaError("host_meta must be an object")
    missing_p = [k for k in EVENT_PAYLOAD_FIELDS[kind] if k not in payload]
    if missing_p:
        raise SchemaError(f"{kind} payload missing {missing_p}")
    if event["task_id"] is None:
        if kind not in TASKLESS_KINDS:
            raise SchemaError(f"{kind} requires task_id")
        key, allowed = TASKLESS_KINDS[kind]
        if key and payload.get(key) not in allowed:
            raise SchemaError(f"{kind} without task_id requires {key} in {allowed}")
    else:
        check_id(event["task_id"], "task_id")
    _reject_floats(dict(event))
    for k, v in payload.items():
        if k.endswith("_ns"):
            check_ns(v, f"payload.{k}", allow_none=True)
    if kind == "attempt_ended":
        check_in(payload["status"], ATTEMPT_TERMINAL + ATTEMPT_UNOBSERVED, "attempt_ended.status")
    if kind == "validation_finished":
        check_in(payload["verdict"], KERNEL_VERDICTS, "verdict")
        if payload["evidence_label"] == "sim_attempt":
            # an outcome decided by the fake clock (verifier time limit): the
            # verifier did not run and no certificate exists
            if payload["certificate_id"] is not None or payload["verdict"] != "infra_error" \
                    or payload["reason_code"] != "timeout":
                raise SchemaError("a sim_attempt validation_finished is a certificate-free "
                                  "infra_error with reason timeout")
        else:
            check_in(payload["evidence_label"], tuple(CERTIFICATE_LABELS), "evidence_label")
    if kind == "evidence_committed":
        check_in(payload["evidence_kind"], EVIDENCE_KINDS, "evidence_kind")
        check_in(payload["evidence_label"], tuple(CERTIFICATE_LABELS), "evidence_label")
    if kind == "task_closed":
        check_in(payload["outcome"], TASK_OUTCOMES, "outcome")
        check_in(payload["y"], (0, 1), "y")
        if payload["y"] == 1 and payload["outcome"] != "timely_checked":
            raise SchemaError("y=1 only for timely_checked")
    if kind == "feedback_consumed":
        assert_visible(payload["visible_ns"], payload["decision_ns"], "feedback")


def event_content(event: Mapping[str, Any]) -> Dict[str, Any]:
    """The hash-relevant part of an event: everything except host_meta."""
    return {k: v for k, v in event.items() if k != "host_meta"}


def events_hash(events: Iterable[Mapping[str, Any]]) -> str:
    """Order-sensitive hash of events, excluding host metadata."""
    h = hashlib.sha256()
    for ev in events:
        h.update(canonical_json(event_content(ev)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def records_hash(records: Iterable[Mapping[str, Any]]) -> str:
    """Order-sensitive hash of plain records (decisions, feedback, certificates)."""
    h = hashlib.sha256()
    for rec in records:
        h.update(canonical_json({k: v for k, v in rec.items() if k != "host_meta"}).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


# ---------------------------------------------------------------- physical layer
# Stage ``physical_factorial``: one frozen scoring workload executed under
# several layouts. Every number of that stage is either simulated (toy
# backend, fake clock) or measured (one machine, one session). Each record
# says which, and the two are never combined.
PHYSICAL_STAGE = "physical_factorial"
PHYSICAL_SCHEMA = "rsi-lean-physical/0.1.0"
BACKEND_KINDS: Tuple[str, ...] = ("toy", "torch_cpu", "torch_cuda")
DEVICE_CLASSES: Tuple[str, ...] = ("toy", "cpu", "cuda")
PHYSICAL_REGIMES: Tuple[str, ...] = ("soak", "asap", "paced")
CHUNK_KINDS: Tuple[str, ...] = ("decision", "prefetch", "sentinel")
PHYSICAL_CLOCKS: Tuple[str, ...] = ("fake", "perf_counter_ns")
DEPENDENCY_EVENTS: Tuple[str, ...] = ("sequence_start", "library_change")
IDENTITY_LABELS: Tuple[str, ...] = ("physical", "logical_difference",
                                    "nondeterministic_device")
CONTRAST_LABELS: Tuple[str, ...] = ("outside_noise", "within_noise", "not_classified")
# Vocabularies of record fields.
NUMBER_STATUSES: Tuple[str, ...] = ("simulated", "measured")
DEPENDENCY_KINDS: Tuple[str, ...] = ("env", "lib")
DEPENDENCY_LOADS: Tuple[str, ...] = ("cold", "hot", "prefetch")
OPTION_KINDS: Tuple[str, ...] = ("base", "macro")
CELL_ROLES: Tuple[str, ...] = ("primary", "twin")
SIMULATED_PHYSICAL_BANNER = (
    "SIMULATED PHYSICAL: toy backend on a fake clock; no model and no device ran; "
    "every cost is simulated; only byte counts of files and arrival counts are measured; "
    "not a project result."
)
MEASURED_BANNER = (
    "MEASURED on one machine in one session: physical quantities of a frozen scoring "
    "workload; logic held fixed; no verdict produced; not reference values and not a "
    "project result."
)

_EXACT_FRACTION = re.compile(r"(-?)(0|[1-9][0-9]*)/([1-9][0-9]*)")
_CANDIDATE_KEYS: Tuple[str, ...] = ("option_id", "kind", "steps", "text", "text_sha256",
                                    "check_input_hash")
_CHUNK_PARTITION: Tuple[str, ...] = ("pre_sync_ns", "prep_ns", "launch_ns", "wait_ns",
                                     "select_ns")


# The checks below never repeat a number in their message: a number of this
# stage is printed only together with its label.
def _exact_fraction(value: Any, name: str) -> Fraction:
    """Parse a signed exact fraction in its one canonical form: 'n/d' or
    '-n/d', reduced, zero written as '0/1'."""
    m = _EXACT_FRACTION.fullmatch(value) if isinstance(value, str) else None
    if not m:
        raise SchemaError(f"{name} must be an exact fraction written 'n/d'")
    frac = Fraction(int(m.group(1) + m.group(2)), int(m.group(3)))
    if f"{frac.numerator}/{frac.denominator}" != value:
        raise SchemaError(f"{name} must be a reduced fraction")
    return frac


def _check_nonneg_fields(rec: Any, names: Iterable[str], allow_none: bool = False) -> None:
    """Nanoseconds, bytes and counts: integers (never bool or float) from zero up."""
    for n in names:
        v = getattr(rec, n)
        if v is None and allow_none:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise SchemaError(f"{type(rec).__name__}.{n} must be a non-negative integer")


def _check_segment(text: Any, digest: Any, name: str) -> None:
    """A prompt segment or a candidate rendering: text that ends with a line
    feed, with the SHA-256 of its UTF-8 bytes."""
    if not isinstance(text, str) or not text.endswith("\n"):
        raise SchemaError(f"{name}: the text must be a string that ends with a line feed")
    if check_hex64(digest, f"{name} sha256") != sha256_text(text):
        raise SchemaError(f"{name}: the sha256 does not match the text")


def _check_number_label(rec: Any) -> None:
    """A number read on the fake clock is simulated and a number read on the
    host clock is measured; no other pairing exists."""
    check_in(rec.status, NUMBER_STATUSES, "status")
    check_in(rec.clock, PHYSICAL_CLOCKS, "clock")
    if (rec.status == "simulated") != (rec.clock == "fake"):
        raise SchemaError(f"status {rec.status} does not go with clock {rec.clock}")


@dataclass(frozen=True)
class ScoreRequest(Record):
    """One request of the scoring workload: a logged router decision with a
    non-empty menu, as the task segment of its prompt and the fixed-menu
    renderings of its eligible options (the candidates, in menu order).

    Each candidate is ``{option_id, kind, steps, text, text_sha256,
    check_input_hash}``: a base option has one step of the action it names, a
    macro option the steps of its expansion. ``source_decision_id`` and
    ``logic_choice`` name the logged decision and its logged choice; both are
    null for a request that replays no logged decision (a warm-up request).
    ``event_before`` is the dependency event that directly precedes the
    request and ``event_logical_ns`` the logical time of that event."""

    request_id: str
    seq_id: str
    ordinal: int
    task_id: str
    attempt_no: int
    step_index: int
    state_kind: str
    source_decision_id: Optional[str]
    library_key: int
    theorem_fingerprint: str
    task_text: str
    task_sha256: str
    candidates: Tuple[Dict[str, Any], ...]
    logic_choice: Optional[str]
    logical_ns: int
    event_before: Optional[str]
    event_logical_ns: Optional[int]
    _tuple_fields = ("candidates",)

    def validate(self) -> None:
        for n in ("request_id", "seq_id", "task_id", "state_kind"):
            check_id(getattr(self, n), n)
        _check_nonneg_fields(self, ("ordinal", "attempt_no", "step_index", "library_key",
                                    "logical_ns"))
        check_hex64(self.theorem_fingerprint, "theorem_fingerprint")
        _check_segment(self.task_text, self.task_sha256, "task")
        if not isinstance(self.candidates, tuple) or not self.candidates:
            raise SchemaError("a request needs at least one candidate")
        option_ids = []
        for i, cand in enumerate(self.candidates):
            where = f"candidates[{i}]"
            if not isinstance(cand, Mapping) or set(cand) != set(_CANDIDATE_KEYS):
                raise SchemaError(f"{where} must have exactly the keys {list(_CANDIDATE_KEYS)}")
            option_id = check_id(cand["option_id"], f"{where}.option_id")
            check_in(cand["kind"], OPTION_KINDS, f"{where}.kind")
            if not isinstance(cand["steps"], (list, tuple)):
                raise SchemaError(f"{where}.steps must be a list of steps")
            steps = [Step.from_dict(s) for s in cand["steps"]]
            if cand["kind"] == "base":
                fits = len(steps) == 1 and steps[0].action_id == option_id \
                    and steps[0].macro_id is None
            else:
                fits = len(steps) >= 2 and all(s.macro_id == option_id for s in steps)
            if not fits:
                raise SchemaError(f"{where}: the steps do not fit a {cand['kind']} option")
            _check_segment(cand["text"], cand["text_sha256"], where)
            check_hex64(cand["check_input_hash"], f"{where}.check_input_hash")
            option_ids.append(option_id)
        if len(set(option_ids)) != len(option_ids):
            raise SchemaError("candidate option ids must be unique within a request")
        if (self.source_decision_id is None) != (self.logic_choice is None):
            raise SchemaError("source_decision_id and logic_choice are set or null together")
        if self.logic_choice is not None:
            check_id(self.source_decision_id, "source_decision_id")
            if self.logic_choice not in option_ids:
                raise SchemaError("logic_choice must be one of the candidate option ids")
        if self.event_before is None:
            if self.event_logical_ns is not None:
                raise SchemaError("event_logical_ns needs event_before")
        else:
            check_in(self.event_before, DEPENDENCY_EVENTS, "event_before")
            _check_nonneg_fields(self, ("event_logical_ns",))
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class ChoiceRecord(Record):
    """The logical output of one request: the exact sum of the per-token
    values of every candidate, the chosen position and the ranking.

    ``score_sum`` and ``margin`` are exact fractions written 'n/d'.
    ``ranking`` lists the candidate positions from the chosen one downwards.
    ``margin`` is the distance between the first two of the ranking, null for
    a request with one candidate. The record names no arm, layout, cell or
    pass, so the rows of every cell of a session compare equal."""

    request_id: str
    seq_id: str
    ordinal: int
    task_id: str
    attempt_no: int
    step_index: int
    option_ids: Tuple[str, ...]
    n_tokens: Tuple[int, ...]
    score_sum: Tuple[str, ...]
    choice_index: int
    choice_id: str
    ranking: Tuple[int, ...]
    margin: Optional[str]
    logprob_bits_sha256: str
    check_input_hash: str
    _tuple_fields = ("option_ids", "n_tokens", "score_sum", "ranking")

    def validate(self) -> None:
        for n in ("request_id", "seq_id", "task_id", "choice_id"):
            check_id(getattr(self, n), n)
        _check_nonneg_fields(self, ("ordinal", "attempt_no", "step_index", "choice_index"))
        _check_str_tuple(self.option_ids, "option_ids")
        n = len(self.option_ids)
        if n == 0 or len(set(self.option_ids)) != n:
            raise SchemaError("option_ids must be non-empty and unique")
        for name in ("n_tokens", "score_sum", "ranking"):
            value = getattr(self, name)
            if not isinstance(value, tuple) or len(value) != n:
                raise SchemaError(f"{name} must have one entry per option")
        for i, count in enumerate(self.n_tokens):
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise SchemaError(f"n_tokens[{i}] must be a positive integer")
        for i, text in enumerate(self.score_sum):
            _exact_fraction(text, f"score_sum[{i}]")
        if any(isinstance(r, bool) or not isinstance(r, int) for r in self.ranking) \
                or sorted(self.ranking) != list(range(n)):
            raise SchemaError("ranking must be a permutation of the candidate positions")
        if self.ranking[0] != self.choice_index:
            raise SchemaError("ranking must start with choice_index")
        if self.choice_id != self.option_ids[self.choice_index]:
            raise SchemaError("choice_id must be the option at choice_index")
        if (self.margin is None) != (n == 1):
            raise SchemaError("margin is null exactly for a request with one candidate")
        if self.margin is not None and _exact_fraction(self.margin, "margin") < 0:
            raise SchemaError("margin must not be negative")
        check_hex64(self.logprob_bits_sha256, "logprob_bits_sha256")
        check_hex64(self.check_input_hash, "check_input_hash")
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class ChunkRecord(Record):
    """The physical record of one chunk: a decision, a prefetch or a sentinel.

    ``start_ns`` to ``end_ns`` is the whole chunk, the selection of a
    decision included: ``service_ns`` is their difference, and ``pre_sync_ns``,
    ``prep_ns``, ``launch_ns``, ``wait_ns`` and ``select_ns`` partition it
    exactly. The three release fields exist only in the paced regime, where
    ``queue_wait_ns`` is ``start_ns`` minus ``release_ns``. ``deps`` lists
    [kind, load] pairs: how the chunk obtained each dependency."""

    block_no: int
    chunk_no: int
    regime: str
    cell: str
    layout: str
    seq_id: str
    kind: str
    request_id: Optional[str]
    event: Optional[str]
    event_position: bool
    clock: str
    status: str
    release_ns: Optional[int]
    queue_wait_ns: Optional[int]
    release_lag_ns: Optional[int]
    start_ns: int
    end_ns: int
    pre_sync_ns: int
    prep_ns: int
    launch_ns: int
    wait_ns: int
    select_ns: int
    service_ns: int
    device_span_ns: Optional[int]
    dep_span_ns: Optional[int]
    h2d_bytes: int
    d2h_bytes: int
    h2d_calls: int
    d2h_calls: int
    forward_calls: int
    positions: int
    deps: Tuple[Tuple[str, str], ...]
    state_bytes: int
    _tuple_fields = ("deps",)

    def validate(self) -> None:
        _check_nonneg_fields(self, (
            "block_no", "chunk_no", "start_ns", "end_ns", "service_ns", "h2d_bytes",
            "d2h_bytes", "h2d_calls", "d2h_calls", "forward_calls", "positions",
            "state_bytes") + _CHUNK_PARTITION)
        _check_nonneg_fields(self, ("release_ns", "queue_wait_ns", "release_lag_ns",
                                    "device_span_ns", "dep_span_ns"), allow_none=True)
        check_in(self.regime, PHYSICAL_REGIMES, "regime")
        check_in(self.kind, CHUNK_KINDS, "kind")
        for n in ("cell", "layout", "seq_id"):
            check_id(getattr(self, n), n)
        _check_number_label(self)
        if (self.request_id is not None) != (self.kind == "decision"):
            raise SchemaError("request_id is set exactly for a decision chunk")
        check_id(self.request_id, "request_id", allow_none=True)
        if self.event is not None:
            check_in(self.event, DEPENDENCY_EVENTS, "event")
        if not isinstance(self.event_position, bool):
            raise SchemaError("event_position must be a boolean")
        if self.kind == "prefetch" and self.event is None:
            raise SchemaError("a prefetch chunk names the dependency event it follows")
        if self.kind == "sentinel" and (self.event is not None or self.event_position):
            raise SchemaError("a sentinel chunk has no event and is no event position")
        if self.kind == "decision" and self.event is not None and not self.event_position:
            raise SchemaError("a decision that names an event is an event position")
        released = (self.release_ns, self.queue_wait_ns, self.release_lag_ns)
        if self.regime != "paced" and any(v is not None for v in released):
            raise SchemaError("release_ns, queue_wait_ns and release_lag_ns are null outside "
                              "the paced regime")
        if self.release_ns is None and any(v is not None for v in released):
            raise SchemaError("queue_wait_ns and release_lag_ns need release_ns")
        if self.queue_wait_ns is not None \
                and self.start_ns - self.release_ns != self.queue_wait_ns:
            raise SchemaError("queue_wait_ns must be start_ns minus release_ns")
        if self.regime == "paced" and self.kind == "decision" and self.queue_wait_ns is None:
            raise SchemaError("a paced decision needs release_ns and queue_wait_ns")
        if self.end_ns - self.start_ns != self.service_ns:
            raise SchemaError("service_ns must be end_ns minus start_ns")
        if sum(getattr(self, n) for n in _CHUNK_PARTITION) != self.service_ns:
            raise SchemaError(f"{', '.join(_CHUNK_PARTITION)} must add up to service_ns")
        if not isinstance(self.deps, tuple):
            raise SchemaError("deps must be a list of [kind, load] pairs")
        for pair in self.deps:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise SchemaError("deps must be a list of [kind, load] pairs")
            check_in(pair[0], DEPENDENCY_KINDS, "deps kind")
            check_in(pair[1], DEPENDENCY_LOADS, "deps load")
        if len({pair[0] for pair in self.deps}) != len(self.deps):
            raise SchemaError("deps names a dependency kind at most once")
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class BlockRecord(Record):
    """The physical record of one block: one pass over the items of one
    sequence in one cell.

    ``wall_ns`` is ``end_ns`` minus ``start_ns``. ``path_ns`` (decisions) is
    ``event_path_ns`` plus ``steady_path_ns``; with ``off_path_ns``
    (prefetches) it never exceeds ``wall_ns``. ``latency_ns``,
    ``event_latency_ns``, ``queue_wait_ns``, ``load`` (an exact fraction
    'n/d'), ``prefetch_timely`` and ``prefetch_late`` exist only in the paced
    regime. Maxima and states that a backend cannot read are null.
    ``logical_hash`` is the hash of the logical rows of this pass."""

    block_no: int
    regime: str
    cycle: int
    unit: int
    row: int
    position: int
    seq_id: str
    cell: str
    layout: str
    role: str
    clock: str
    status: str
    n_requests: int
    n_events: int
    n_prefetch: int
    start_ns: int
    end_ns: int
    wall_ns: int
    path_ns: int
    off_path_ns: int
    event_path_ns: int
    steady_path_ns: int
    device_span_ns: Optional[int]
    latency_ns: Optional[int]
    event_latency_ns: Optional[int]
    queue_wait_ns: Optional[int]
    load: Optional[str]
    sentinel_ns: int
    host_sentinel_ns: Optional[int]
    gap_overrun_ns: int
    cold_loads: int
    hot_loads: int
    prefetch_loads: int
    prefetch_used: int
    prefetch_wasted: int
    prefetch_stale: int
    prefetch_timely: Optional[int]
    prefetch_late: Optional[int]
    evictions: int
    h2d_bytes: int
    d2h_bytes: int
    h2d_calls: int
    d2h_calls: int
    forward_calls: int
    positions: int
    hbm_allocated_peak_bytes: Optional[int]
    hbm_allocated_start_bytes: Optional[int]
    hbm_reserved_bytes: Optional[int]
    state_bytes_peak: int
    device_free_start_bytes: Optional[int]
    device_free_end_bytes: Optional[int]
    device_total_bytes: Optional[int]
    allocator_events: Optional[Dict[str, Optional[int]]]
    host_working_set_bytes: Optional[int]
    host_cpu_ns: Optional[int]
    sensors: Optional[Dict[str, Optional[int]]]
    logical_hash: Optional[str]
    complete: bool

    def validate(self) -> None:
        _check_nonneg_fields(self, (
            "block_no", "cycle", "unit", "row", "position", "n_requests", "n_events",
            "n_prefetch", "start_ns", "end_ns", "wall_ns", "path_ns", "off_path_ns",
            "event_path_ns", "steady_path_ns", "sentinel_ns", "gap_overrun_ns", "cold_loads",
            "hot_loads", "prefetch_loads", "prefetch_used", "prefetch_wasted", "prefetch_stale",
            "evictions", "h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls", "forward_calls",
            "positions", "state_bytes_peak"))
        _check_nonneg_fields(self, (
            "device_span_ns", "latency_ns", "event_latency_ns", "queue_wait_ns",
            "host_sentinel_ns", "prefetch_timely", "prefetch_late", "hbm_allocated_peak_bytes",
            "hbm_allocated_start_bytes", "hbm_reserved_bytes", "device_free_start_bytes",
            "device_free_end_bytes", "device_total_bytes", "host_working_set_bytes",
            "host_cpu_ns"), allow_none=True)
        check_in(self.regime, PHYSICAL_REGIMES, "regime")
        for n in ("seq_id", "cell", "layout"):
            check_id(getattr(self, n), n)
        check_in(self.role, CELL_ROLES, "role")
        _check_number_label(self)
        if self.end_ns - self.start_ns != self.wall_ns:
            raise SchemaError("wall_ns must be end_ns minus start_ns")
        if self.event_path_ns + self.steady_path_ns != self.path_ns:
            raise SchemaError("event_path_ns and steady_path_ns must add up to path_ns")
        if self.path_ns + self.off_path_ns > self.wall_ns:
            raise SchemaError("path_ns and off_path_ns together must not exceed wall_ns")
        if self.n_requests == 0 and self.path_ns:
            raise SchemaError("a block without requests has no path_ns")
        if self.n_prefetch == 0 and (self.off_path_ns or self.prefetch_loads):
            raise SchemaError("a block without prefetch chunks has no off_path_ns and no "
                              "prefetch_loads")
        paced = {n: getattr(self, n) for n in ("latency_ns", "event_latency_ns", "queue_wait_ns",
                                               "load", "prefetch_timely", "prefetch_late")}
        if self.regime == "paced":
            if any(v is None for v in paced.values()):
                raise SchemaError(f"a paced block needs {', '.join(paced)}")
            if _exact_fraction(self.load, "load") < 0:
                raise SchemaError("load must not be negative")
        elif any(v is not None for v in paced.values()):
            raise SchemaError(f"{', '.join(paced)} are null outside the paced regime")
        for name, counts in (("allocator_events", True), ("sensors", False)):
            value = getattr(self, name)
            if value is None:
                continue
            if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
                raise SchemaError(f"{name} must be an object or null")
            for k, v in value.items():
                if v is not None and (isinstance(v, bool) or not isinstance(v, int)
                                      or (counts and v < 0)):
                    raise SchemaError(f"{name}.{k} must be an integer or null")
        if not isinstance(self.complete, bool):
            raise SchemaError("complete must be a boolean")
        check_hex64(self.logical_hash, "logical_hash", allow_none=not self.complete)
        _reject_floats(self.to_dict())


# ---------------------------------------------------------------- live stage
# Stage ``fixed_library_online``: a frozen scorer ranks the options of the
# fixed menu and persistent Lean checkers judge whole plans under real
# deadlines. Its records hold measured numbers (times, bytes, memory) and real
# outcomes (Lean verdicts, scorer bits); none of them is simulated. The types
# that the live workers exchange are in rsi/liveproto.py.
LIVE_STAGES: Tuple[str, ...] = ("fixed_library_online",)
LIVE_SCHEMA = "rsi-lean-live/0.1.0"
LIVE_ARMS: Tuple[str, ...] = ("A0", "A1", "A2")
# Roles of the checks of a live block: checker A (attempts), checker B
# (re-checks of final accepted plans) and sentinel checks. Rows of the verdict
# table carry the role "table" (rsi/liveproto.py, CHECK_ROLES).
LIVE_CHECK_ROLES: Tuple[str, ...] = ("A", "B", "sentinel")
# Where the first error of a check lies (rule first_error_step/0.2.0): inside
# the lines of a step, at a ``by`` nested in a step, at the theorem's ``by``
# (charged to the last top-level step), outside every step; or no error.
BLAME_KINDS: Tuple[str, ...] = ("in_step", "nested_by", "theorem_by", "outside", "none")
BLAMED_KINDS: Tuple[str, ...] = ("in_step", "nested_by", "theorem_by")
# Kernel replay in a persistent checker: ok, rejected by the kernel, skipped
# by the checker, or not run (no Lean process received the text).
REPLAY_STATUSES: Tuple[str, ...] = ("ok", "rejected", "skipped", "not_run")
LIVE_VERIFICATION_SCOPE: Dict[str, Any] = {
    "attempt": "lean_session", "recheck": "lean_session_recheck",
    "table": "lean_kernel", "table_recheck": "lean_recheck", "simulated": False,
}
LIVE_SEED_KEYS: Tuple[str, ...] = ("router", "bootstrap", "schedule", "predict")
LIVE_MODEL_KEYS: Tuple[str, ...] = ("kind", "record_digest", "template", "scoring_rule",
                                    "layout", "sampling")
LIVE_TABLE_KEYS: Tuple[str, ...] = ("verdict_table", "w_table")
LIVE_FACTOR_KEYS: Tuple[str, ...] = ("arm", "seed_set", "seq_id", "replicate", "position")
MEASURED_LIVE_BANNER = (
    "MEASURED on one machine: live arms with a frozen scorer and Lean checks under real "
    "deadlines; every check file was checked in the pilot, so live runs add timing, not new "
    "verdicts; not a result beyond these fixtures, this model and this machine."
)


def check_live_verdict(*, role: str, verdict: Any, reason: Any, blame_kind: Any,
                       failing_step: Any, first_error: Any, replay: Any,
                       check_file_sha256: Any) -> None:
    """The verdict fields of one check: a live CheckOutcome or a CheckRecord.

    An accept has no reason, no first error and no blamed step, names the
    check file it judged and, from a persistent checker (every role but
    "table"), has kernel replay "ok". Every other verdict has a reason of
    REJECT_REASONS. A step is blamed exactly for the kinds of BLAMED_KINDS;
    the kind "none" has no first error. ``first_error`` is (line, column) in
    the check file, lines counted from 1 and columns from 0."""
    check_in(verdict, KERNEL_VERDICTS, "verdict")
    if verdict == "accept":
        if reason is not None:
            raise SchemaError("an accept has no reason")
    else:
        check_in(reason, REJECT_REASONS, "reason")
    check_in(blame_kind, BLAME_KINDS, "blame_kind")
    if failing_step is not None and (isinstance(failing_step, bool)
                                     or not isinstance(failing_step, int) or failing_step < 0):
        raise SchemaError("failing_step must be a step index or null")
    if (failing_step is not None) != (blame_kind in BLAMED_KINDS):
        raise SchemaError(f"a step is blamed exactly for the kinds {BLAMED_KINDS}")
    if first_error is not None:
        if not isinstance(first_error, tuple) or len(first_error) != 2 \
                or any(isinstance(v, bool) or not isinstance(v, int) for v in first_error) \
                or first_error[0] < 1 or first_error[1] < 0:
            raise SchemaError("first_error must be (line, column), line >= 1, column >= 0")
        if blame_kind == "none":
            raise SchemaError("the blame kind none has no first error")
    check_in(replay, REPLAY_STATUSES, "replay")
    check_hex64(check_file_sha256, "check_file_sha256", allow_none=True)
    if verdict == "accept":
        if blame_kind != "none" or first_error is not None:
            raise SchemaError("an accept has no first error and no blamed step")
        if check_file_sha256 is None:
            raise SchemaError("an accept names the check file it judged")
        if role != "table" and replay != "ok":
            raise SchemaError("an accept of a persistent checker needs kernel replay ok")


def check_score_rows(*, options: Optional[Tuple[str, ...]], n_tokens: Any, sums: Any,
                     means: Any, bits_sha256: Any, ranking: Any, margin: Any) -> None:
    """The per-option rows of one scored decision point (rule
    mean_token_logprob/0.1.0). Each option has a positive token count, an
    exact sum and an exact mean ('n/d'; the mean is the sum over the token
    count) and the SHA-256 of its bit patterns. ``ranking`` lists the option
    ids best first: the larger mean first, ties to the lower position in
    ``options`` (checked when ``options`` is given). ``margin`` is the best
    mean minus the second best, null exactly for one option."""
    if not isinstance(n_tokens, tuple) or not n_tokens:
        raise SchemaError("a scored point needs at least one option")
    n = len(n_tokens)
    for name, value in (("sums", sums), ("means", means), ("bits_sha256", bits_sha256),
                        ("ranking", ranking)):
        if not isinstance(value, tuple) or len(value) != n:
            raise SchemaError(f"{name} must have one entry per option")
    values = []
    for i, count in enumerate(n_tokens):
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise SchemaError(f"n_tokens[{i}] must be a positive integer")
        mean = _exact_fraction(means[i], f"means[{i}]")
        if mean != _exact_fraction(sums[i], f"sums[{i}]") / count:
            raise SchemaError(f"means[{i}] must be sums[{i}] over n_tokens[{i}]")
        check_hex64(bits_sha256[i], f"bits_sha256[{i}]")
        values.append(mean)
    for i, action_id in enumerate(ranking):
        check_id(action_id, f"ranking[{i}]")
    if len(set(ranking)) != n:
        raise SchemaError("ranking must name every option once")
    if options is not None:
        if not isinstance(options, tuple) or len(options) != n or len(set(options)) != n:
            raise SchemaError("options must name one distinct option per row")
        order = sorted(range(n), key=lambda i: (-values[i], i))
        if tuple(options[i] for i in order) != ranking:
            raise SchemaError("ranking must order the options by mean, ties to the lower "
                              "position")
    top = sorted(values, reverse=True)
    if n == 1:
        if margin is not None:
            raise SchemaError("margin is null for one option")
    elif margin is None or _exact_fraction(margin, "margin") != top[0] - top[1]:
        raise SchemaError("margin must be the best mean minus the second best")


def _check_bool_fields(rec: Any, names: Iterable[str]) -> None:
    for n in names:
        if not isinstance(getattr(rec, n), bool):
            raise SchemaError(f"{type(rec).__name__}.{n} must be a boolean")


@dataclass(frozen=True)
class LiveManifest(Record):
    """Frozen description of one live block of stage fixed_library_online.

    It has the contract keys (MANIFEST_KEYS) and, beyond them: the hash of the
    scaled arrivals (``arrival_manifest_hash`` is the base arrival
    manifest's), the code, fixtures and config digests, the session env
    fingerprint, the action menu, the frozen-scorer record (``model``), the
    digests of the verdict table and the score table (``tables``) and the
    block's factors. Seeds are the router and bootstrap seeds of the block's
    seed set and the schedule and prediction seeds. The block runs one
    sequence, ``factors["seq_id"]``. ``device_inventory`` holds a digest
    only. Blocks of one schedule differ only in run_id, factors and the fields
    that the factors fix (arm, sequence_ids, seeds)."""

    schema_version: str
    run_id: str
    stage: str
    arm: str
    sequence_ids: Tuple[str, ...]
    seeds: Dict[str, int]
    arrival_manifest_hash: str
    scaled_arrivals_hash: str
    family_split_hash: str
    toolchain_digest: str
    library_snapshot_hash: str
    verification_scope: Dict[str, Any]
    device_inventory: Dict[str, Any]
    resource_budget: Dict[str, Any]
    rule_digests: Dict[str, str]
    code_digest: str
    fixtures_digest: str
    config_digest: str
    env_fingerprint: str
    action_menu: Tuple[str, ...]
    model: Dict[str, Any]
    tables: Dict[str, str]
    factors: Dict[str, Any]
    _tuple_fields = ("sequence_ids", "action_menu")

    NON_FACTOR_EXEMPT = ("run_id", "factors", "arm", "sequence_ids", "seeds")

    def validate(self) -> None:
        check_in(self.schema_version, (LIVE_SCHEMA,), "schema_version")
        check_id(self.run_id, "run_id")
        check_in(self.stage, LIVE_STAGES, "stage")
        check_in(self.arm, LIVE_ARMS, "arm")
        _check_str_tuple(self.sequence_ids, "sequence_ids")
        for seq in self.sequence_ids:
            check_id(seq, "sequence_ids")
        if not isinstance(self.seeds, dict) or set(self.seeds) != set(LIVE_SEED_KEYS):
            raise SchemaError(f"seeds must have exactly the keys {list(LIVE_SEED_KEYS)}")
        for k, v in self.seeds.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise SchemaError(f"seed {k} must be a non-negative int")
        for n in ("arrival_manifest_hash", "scaled_arrivals_hash", "family_split_hash",
                  "toolchain_digest", "library_snapshot_hash", "code_digest",
                  "fixtures_digest", "config_digest", "env_fingerprint"):
            check_hex64(getattr(self, n), n)
        if self.verification_scope != LIVE_VERIFICATION_SCOPE \
                or self.verification_scope["simulated"] is not False:
            raise SchemaError(f"verification_scope must be {LIVE_VERIFICATION_SCOPE}")
        if not isinstance(self.device_inventory, dict) or set(self.device_inventory) != {"digest"}:
            raise SchemaError("device_inventory holds a digest only")
        check_hex64(self.device_inventory["digest"], "device_inventory.digest")
        budget = self.resource_budget
        if not isinstance(budget, dict) or not {"deadline_ns", "grace_ns", "horizon_ns",
                                                "calibration_digest", "rule"} <= set(budget):
            raise SchemaError("resource_budget needs deadline_ns, grace_ns, horizon_ns, "
                              "calibration_digest and rule")
        for k, v in budget.items():
            if k.endswith("_ns") or k.endswith("_bytes") or k.startswith("max_"):
                check_ns(v, f"resource_budget.{k}")
        check_hex64(budget["calibration_digest"], "resource_budget.calibration_digest")
        if not isinstance(budget["rule"], str) or not budget["rule"]:
            raise SchemaError("resource_budget.rule must name the budget rule")
        if not isinstance(self.rule_digests, dict) or not self.rule_digests:
            raise SchemaError("rule_digests must be a non-empty object")
        for k, v in self.rule_digests.items():
            check_hex64(v, f"rule_digests.{k}")
        _check_str_tuple(self.action_menu, "action_menu")
        if not self.action_menu:
            raise SchemaError("action_menu must not be empty")
        model = self.model
        if not isinstance(model, dict) or set(model) != set(LIVE_MODEL_KEYS):
            raise SchemaError(f"model must have exactly the keys {list(LIVE_MODEL_KEYS)}")
        if model["kind"] != "frozen_scorer" or model["sampling"] is not None:
            raise SchemaError("model.kind is frozen_scorer and model.sampling is null")
        check_hex64(model["record_digest"], "model.record_digest")
        for k in ("template", "scoring_rule", "layout"):
            if not isinstance(model[k], str) or not model[k]:
                raise SchemaError(f"model.{k} must be a non-empty string")
        if not isinstance(self.tables, dict) or set(self.tables) != set(LIVE_TABLE_KEYS):
            raise SchemaError(f"tables must have exactly the keys {list(LIVE_TABLE_KEYS)}")
        for k, v in self.tables.items():
            check_hex64(v, f"tables.{k}")
        factors = self.factors
        if not isinstance(factors, dict) or not set(LIVE_FACTOR_KEYS) <= set(factors):
            raise SchemaError(f"factors needs the keys {list(LIVE_FACTOR_KEYS)}")
        if factors["arm"] != self.arm:
            raise SchemaError("factors.arm must equal arm")
        check_id(factors["seed_set"], "factors.seed_set")
        if self.sequence_ids != (check_id(factors["seq_id"], "factors.seq_id"),):
            raise SchemaError("a live block runs one sequence: sequence_ids = [factors.seq_id]")
        for k in ("replicate", "position"):
            if isinstance(factors[k], bool) or not isinstance(factors[k], int) or factors[k] < 0:
                raise SchemaError(f"factors.{k} must be a non-negative int")
        _reject_floats(self.to_dict())

    def manifest_hash(self) -> str:
        return self.content_hash()

    def non_factor_diff(self, other: "LiveManifest") -> Tuple[str, ...]:
        """Keys that differ between two block manifests other than the factors
        and the fields that the factors fix."""
        a, b = self.to_dict(), other.to_dict()
        return tuple(sorted(k for k in a if k not in self.NON_FACTOR_EXEMPT and a[k] != b.get(k)))


@dataclass(frozen=True)
class CheckRecord(Record):
    """One line of a live block's checks.jsonl: a job of checker A, a re-check
    by checker B, or a sentinel check.

    ``instance`` is an opaque index of the checker process within the block,
    never a process id or a path; ``subscribers`` are the ids of the attempts
    that wait on the job. Times, in this order: ``submitted_ns`` (job queued),
    ``started_ns`` (text sent), ``finished_ns`` (the stamp: the response line
    was read; it orders completions and decides timeliness) and
    ``processed_ns`` (the core took the completion). ``messages_digest`` is
    the SHA-256 of Lean's message lines joined by line feeds; their text is
    never written to a block. ``table_verdict`` is the verdict of the
    verdict-table row with the same ``check_file_sha256`` (null without one).
    ``restarted``: the checker was restarted after this job (time, CPU or
    output limit); ``discarded``: the job's attempt had been stopped, so the
    verdict was not used."""

    job_id: str
    role: str
    instance: int
    task_id: str
    subscribers: Tuple[str, ...]
    artifact_hash: str
    check_file_sha256: Optional[str]
    submitted_ns: int
    started_ns: int
    finished_ns: int
    processed_ns: int
    service_ns: int
    cpu_ns: Optional[int]
    peak_bytes: Optional[int]
    verdict: str
    reason: Optional[str]
    first_error: Optional[Tuple[int, int]]
    blame_kind: str
    failing_step: Optional[int]
    messages_digest: Optional[str]
    axioms: Tuple[str, ...]
    replay: str
    type_hash: Optional[str]
    restarted: bool
    discarded: bool
    table_verdict: Optional[str]
    _tuple_fields = ("subscribers", "first_error", "axioms")

    def validate(self) -> None:
        check_id(self.job_id, "job_id")
        check_in(self.role, LIVE_CHECK_ROLES, "role")
        check_id(self.task_id, "task_id")
        _check_nonneg_fields(self, ("instance", "submitted_ns", "started_ns", "finished_ns",
                                    "processed_ns", "service_ns"))
        _check_nonneg_fields(self, ("cpu_ns", "peak_bytes"), allow_none=True)
        _check_str_tuple(self.subscribers, "subscribers")
        for sub in self.subscribers:
            check_id(sub, "subscribers")
        check_hex64(self.artifact_hash, "artifact_hash")
        if not self.submitted_ns <= self.started_ns <= self.finished_ns <= self.processed_ns:
            raise SchemaError("times must satisfy submitted_ns <= started_ns <= finished_ns "
                              "<= processed_ns")
        check_live_verdict(role=self.role, verdict=self.verdict, reason=self.reason,
                           blame_kind=self.blame_kind, failing_step=self.failing_step,
                           first_error=self.first_error, replay=self.replay,
                           check_file_sha256=self.check_file_sha256)
        check_hex64(self.messages_digest, "messages_digest", allow_none=True)
        _check_str_tuple(self.axioms, "axioms")
        if self.type_hash is not None and (not isinstance(self.type_hash, str)
                                           or not self.type_hash):
            raise SchemaError("type_hash must be a non-empty string or null")
        _check_bool_fields(self, ("restarted", "discarded"))
        if self.table_verdict is not None:
            check_in(self.table_verdict, KERNEL_VERDICTS, "table_verdict")
        _reject_floats(self.to_dict())


@dataclass(frozen=True)
class LiveScoreRecord(Record):
    """One line of a live block's scores.jsonl: the scorer's answer at one
    decision point of an attempt.

    ``prefix`` and ``options`` are action ids, ``options`` in the order of
    the request (the menu order of the state kind); the per-option rows follow
    check_score_rows. Times, in this order: ``submitted_ns`` (request
    queued), ``started_ns`` and ``finished_ns`` (the stamp), with ``queue_ns``
    = ``started_ns`` - ``submitted_ns``. ``table_match``: the per-option bit
    digests equal the score table's row for the request (null without a
    table); ``discarded``: the request completed after its attempt had been
    stopped."""

    request_id: str
    task_id: str
    attempt_id: str
    step_index: int
    state_kind: str
    prefix: Tuple[str, ...]
    template: str
    options: Tuple[str, ...]
    n_tokens: Tuple[int, ...]
    sums: Tuple[str, ...]
    means: Tuple[str, ...]
    bits_sha256: Tuple[str, ...]
    request_bits_sha256: str
    ranking: Tuple[str, ...]
    margin: Optional[str]
    submitted_ns: int
    started_ns: int
    finished_ns: int
    queue_ns: int
    service_ns: int
    device_span_ns: Optional[int]
    h2d_bytes: int
    d2h_bytes: int
    table_match: Optional[bool]
    discarded: bool
    _tuple_fields = ("prefix", "options", "n_tokens", "sums", "means", "bits_sha256", "ranking")

    def validate(self) -> None:
        for n in ("request_id", "task_id", "attempt_id", "state_kind"):
            check_id(getattr(self, n), n)
        _check_nonneg_fields(self, ("step_index", "submitted_ns", "started_ns", "finished_ns",
                                    "queue_ns", "service_ns", "h2d_bytes", "d2h_bytes"))
        _check_nonneg_fields(self, ("device_span_ns",), allow_none=True)
        for name in ("prefix", "options"):
            _check_str_tuple(getattr(self, name), name)
            for action_id in getattr(self, name):
                check_id(action_id, name)
        if not isinstance(self.template, str) or not self.template:
            raise SchemaError("template must name the prompt template")
        check_score_rows(options=self.options, n_tokens=self.n_tokens, sums=self.sums,
                         means=self.means, bits_sha256=self.bits_sha256, ranking=self.ranking,
                         margin=self.margin)
        check_hex64(self.request_bits_sha256, "request_bits_sha256")
        if not self.submitted_ns <= self.started_ns <= self.finished_ns:
            raise SchemaError("times must satisfy submitted_ns <= started_ns <= finished_ns")
        if self.queue_ns != self.started_ns - self.submitted_ns:
            raise SchemaError("queue_ns must be started_ns minus submitted_ns")
        if self.table_match is not None and not isinstance(self.table_match, bool):
            raise SchemaError("table_match must be a boolean or null")
        _check_bool_fields(self, ("discarded",))
        _reject_floats(self.to_dict())


__all__ = [n for n in dir() if not n.startswith("_")]
