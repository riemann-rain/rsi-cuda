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
)
SIMULATED_LABELS = frozenset({"sim_attempt", "sim_check", "sim_recheck"})
CERTIFICATE_LABELS: Dict[str, str] = {"sim_check": "sim_recheck", "lean_kernel": "lean_recheck"}
VERIFIER_VERSION_PREFIX: Dict[str, str] = {"sim_check": "sim-check/", "lean_kernel": "lean-verifier/"}
KERNEL_VERDICTS: Tuple[str, ...] = ("accept", "reject", "infra_error")
REJECT_REASONS: Tuple[str, ...] = (
    "wrong_goal", "missing_proof", "env_mismatch", "forbidden_token", "forbidden_axiom",
    "does_not_close", "inapplicable_step", "artifact_inconsistent", "not_allowlisted",
    "macro_not_visible", "macro_mismatch", "answer_reuse", "output_limit", "timeout",
    "memory_limit", "toolchain_missing", "lean_error", "recheck_disagrees", "env_changed",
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


__all__ = [n for n in dir() if not n.startswith("_")]
