"""Types and protocols shared by the workers of stage ``fixed_library_online``.

The live core, the persistent and fresh-process checkers, the scorer and the
pilot exchange only the values defined here; the records they write are in
``rsi.schema`` (LiveManifest, CheckRecord, LiveScoreRecord). The module holds
no logic beyond validation: each ``validate`` method raises
``schema.SchemaError`` when a value breaks the contract stated in its
docstring and returns None otherwise. It starts no process, reads no file and
reads no clock.

Times are integer nanoseconds of one ``Clock``; exact fractions are strings
'n/d'; digests are 64 lowercase hexadecimal characters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, Optional, Protocol, Tuple, runtime_checkable

from .schema import (BLAME_KINDS, LIVE_SCHEMA, REPLAY_STATUSES, Artifact, SchemaError, Step,
                     _exact_fraction, check_hex64, check_id, check_in, check_live_verdict,
                     check_ns, check_score_rows, sha256_text)

LIVE_STAGE = "fixed_library_online"
SESSION_LABEL = "lean_session"
SESSION_RECHECK_LABEL = "lean_session_recheck"
LIVE_ATTEMPT_LABEL = "live_attempt"
TABLE_LABEL, TABLE_RECHECK_LABEL = "lean_kernel", "lean_recheck"
CHECK_ROLES = ("A", "B", "sentinel", "table")
EXTRA_REASONS = ("replay_disagrees", "table_disagrees", "not_allowlisted")
LIVE_CLOCK_DOMAINS = ("monotonic", "virtual")

__all__ = [
    "LIVE_STAGE", "LIVE_SCHEMA", "SESSION_LABEL", "SESSION_RECHECK_LABEL",
    "LIVE_ATTEMPT_LABEL", "TABLE_LABEL", "TABLE_RECHECK_LABEL", "CHECK_ROLES", "BLAME_KINDS",
    "EXTRA_REASONS", "REPLAY_STATUSES", "LIVE_CLOCK_DOMAINS", "CheckRequest", "CheckOutcome",
    "Checker", "LiveScoreRequest", "LiveScore", "Scorer", "Clock", "Budget",
]

_RULE_NAME = re.compile(r"^[a-z][a-z0-9_]*/[0-9]+\.[0-9]+\.[0-9]+$")


def _count(value: Any, name: str, *, positive: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < (1 if positive else 0):
        raise SchemaError(f"{name} must be a {'positive' if positive else 'non-negative'} "
                          "integer")


def _strings(value: Any, name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(v, str) for v in value):
        raise SchemaError(f"{name} must be a tuple of strings")


def _steps(value: Any, name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(s, Step) for s in value):
        raise SchemaError(f"{name} must be a tuple of schema.Step")
    for s in value:
        s.validate()


def _ordered(rec: Any, names: Tuple[str, ...]) -> None:
    """Integer nanosecond fields that never decrease in the order given."""
    for n in names:
        check_ns(getattr(rec, n), f"{type(rec).__name__}.{n}")
    values = [getattr(rec, n) for n in names]
    if values != sorted(values):
        raise SchemaError(f"{type(rec).__name__}: times must satisfy {' <= '.join(names)}")


@dataclass(frozen=True)
class CheckRequest:
    """One job for a checker: the artifact of a whole plan.

    ``artifact.tactic_text`` is the fixed-menu rendering of
    ``artifact.steps`` (``ActionMenu.render_steps``); a checker builds the
    check file from the task and that text and never receives file text.
    ``role`` is one of CHECK_ROLES. ``concurrent_jobs`` is set by the core and
    read only by table checkers (the overlap of the two checkers)."""

    job_id: str
    role: str
    artifact: Artifact
    submitted_ns: int
    concurrent_jobs: int = 0

    def validate(self) -> None:
        check_id(self.job_id, "job_id")
        check_in(self.role, CHECK_ROLES, "role")
        if not isinstance(self.artifact, Artifact):
            raise SchemaError("artifact must be a schema.Artifact")
        self.artifact.validate()
        check_ns(self.submitted_ns, "submitted_ns")
        _count(self.concurrent_jobs, "concurrent_jobs")


@dataclass(frozen=True)
class CheckOutcome:
    """A checker's answer to one CheckRequest.

    ``check_file_sha256`` is null when the request was refused before a check
    file was built. ``verdict`` is "accept", "reject" or "infra_error";
    ``reason`` is null for an accept and otherwise one of
    ``schema.REJECT_REASONS``, which include EXTRA_REASONS. The verdict
    fields follow ``schema.check_live_verdict``: ``failing_step`` (an index
    into ``artifact.steps``) is set exactly for the blame kinds in_step,
    nested_by and theorem_by; ``first_error`` is (line, column) in the check
    file; an accept of a persistent checker has ``replay`` "ok".
    ``messages_digest`` is the SHA-256 of ``message_lines`` joined by line
    feeds (checked for every role but "table", whose checker reports the
    digests of its two fresh processes); ``message_lines`` stay in memory and
    are never written to a block. ``finished_ns`` is stamped when the
    response line was read; ``submitted_ns <= started_ns <= finished_ns``.
    ``cpu_ns`` and ``peak_bytes`` are null where the platform gives no
    accounting. ``instance`` is an opaque index, never a process id."""

    job_id: str
    role: str
    task_id: str
    check_file_sha256: Optional[str]
    verdict: str
    reason: Optional[str]
    axioms: Tuple[str, ...]
    failing_step: Optional[int]
    blame_kind: str
    first_error: Optional[Tuple[int, int]]
    replay: str
    target_type_hash: Optional[str]
    messages_digest: Optional[str]
    message_lines: Tuple[str, ...]
    submitted_ns: int
    started_ns: int
    finished_ns: int
    service_ns: int
    cpu_ns: Optional[int]
    peak_bytes: Optional[int]
    restarted: bool
    instance: int

    def validate(self) -> None:
        check_id(self.job_id, "job_id")
        check_in(self.role, CHECK_ROLES, "role")
        check_id(self.task_id, "task_id")
        check_live_verdict(role=self.role, verdict=self.verdict, reason=self.reason,
                           blame_kind=self.blame_kind, failing_step=self.failing_step,
                           first_error=self.first_error, replay=self.replay,
                           check_file_sha256=self.check_file_sha256)
        _strings(self.axioms, "axioms")
        if self.target_type_hash is not None and (not isinstance(self.target_type_hash, str)
                                                  or not self.target_type_hash):
            raise SchemaError("target_type_hash must be a non-empty string or null")
        check_hex64(self.messages_digest, "messages_digest", allow_none=True)
        _strings(self.message_lines, "message_lines")
        if self.role != "table" and self.messages_digest is not None \
                and self.messages_digest != sha256_text("\n".join(self.message_lines)):
            raise SchemaError("messages_digest must be the SHA-256 of the message lines "
                              "joined by line feeds")
        _ordered(self, ("submitted_ns", "started_ns", "finished_ns"))
        check_ns(self.service_ns, "service_ns")
        check_ns(self.cpu_ns, "cpu_ns", allow_none=True)
        check_ns(self.peak_bytes, "peak_bytes", allow_none=True)
        if not isinstance(self.restarted, bool):
            raise SchemaError("restarted must be a boolean")
        _count(self.instance, "instance")


@runtime_checkable
class Checker(Protocol):
    """A Lean checker: persistent (roles A, B and sentinel) or fresh-process
    (role "table"). ``start`` returns readiness facts and ``close`` final
    memory and CPU facts, both without paths; ``env_fingerprint`` is the
    fingerprint that artifacts sent to this checker carry."""

    role: str

    def env_fingerprint(self) -> str: ...

    def start(self) -> Dict[str, Any]: ...

    def check(self, request: CheckRequest) -> CheckOutcome: ...

    def close(self) -> Dict[str, Any]: ...


@dataclass(frozen=True)
class LiveScoreRequest:
    """The scorer request of one decision point.

    ``request_id`` is derived from the content (task, state kind, prefix and
    template), so it is the same for every arm, attempt and run. ``options``
    is the full set of options that the grammar and the binder allow at the
    point, in ``ActionMenu.ids(state_kind)`` order, before any exclusion;
    ``template`` names the prompt template ("menu-score/0.2.0")."""

    request_id: str
    task_id: str
    state_kind: str
    prefix: Tuple[Step, ...]
    options: Tuple[Step, ...]
    template: str

    def validate(self) -> None:
        for n in ("request_id", "task_id", "state_kind"):
            check_id(getattr(self, n), n)
        _steps(self.prefix, "prefix")
        _steps(self.options, "options")
        if not self.options:
            raise SchemaError("a request needs at least one option")
        ids = [s.action_id for s in self.options]
        if len(set(ids)) != len(ids):
            raise SchemaError("the options of a request name distinct actions")
        if not isinstance(self.template, str) or not self.template:
            raise SchemaError("template must name the prompt template")


@dataclass(frozen=True)
class LiveScore:
    """The scorer's answer to one LiveScoreRequest.

    ``means``, ``sums``, ``n_tokens`` and ``bits_sha256`` are per option in
    request order; ``ranking`` lists action ids best first, ties to the lower
    request position; ``margin`` is the best mean minus the second best, null
    for one option (``schema.check_score_rows``). ``request_bits_sha256`` is
    the digest of all bit patterns of the request
    (``workload.Selection.bits_sha256``). ``table_match`` says whether the
    per-option digests equal the score table's row (null without a table)."""

    request_id: str
    ranking: Tuple[str, ...]
    means: Tuple[str, ...]
    sums: Tuple[str, ...]
    n_tokens: Tuple[int, ...]
    bits_sha256: Tuple[str, ...]
    request_bits_sha256: str
    margin: Optional[str]
    started_ns: int
    finished_ns: int
    service_ns: int
    device_span_ns: Optional[int]
    h2d_bytes: int
    d2h_bytes: int
    table_match: Optional[bool]

    def validate(self, request: Optional[LiveScoreRequest] = None) -> None:
        """With ``request``, also check that the score answers it: the same
        request id, and the ranking ordered over its options."""
        check_id(self.request_id, "request_id")
        options = None
        if request is not None:
            request.validate()
            if request.request_id != self.request_id:
                raise SchemaError("the score answers another request")
            options = tuple(s.action_id for s in request.options)
        check_score_rows(options=options, n_tokens=self.n_tokens, sums=self.sums,
                         means=self.means, bits_sha256=self.bits_sha256, ranking=self.ranking,
                         margin=self.margin)
        check_hex64(self.request_bits_sha256, "request_bits_sha256")
        _ordered(self, ("started_ns", "finished_ns"))
        check_ns(self.service_ns, "service_ns")
        check_ns(self.device_span_ns, "device_span_ns", allow_none=True)
        check_ns(self.h2d_bytes, "h2d_bytes")
        check_ns(self.d2h_bytes, "d2h_bytes")
        if self.table_match is not None and not isinstance(self.table_match, bool):
            raise SchemaError("table_match must be a boolean or null")


@runtime_checkable
class Scorer(Protocol):
    """The frozen scorer. ``reset`` runs once per block; the model stays
    loaded. ``record`` returns the path-free model record digest, the
    template and the scoring rule."""

    def start(self) -> Dict[str, Any]: ...

    def reset(self) -> None: ...

    def score(self, request: LiveScoreRequest) -> LiveScore: ...

    def record(self) -> Dict[str, Any]: ...


@runtime_checkable
class Clock(Protocol):
    """One clock domain of a block: "monotonic" (a real clock, compared only
    within one block) or "virtual" (driven by the core)."""

    domain: str

    def now_ns(self) -> int: ...


@dataclass(frozen=True)
class Budget:
    """The budgets of the live blocks, fixed before any live run.

    ``unit_ns`` is u, ``deadline_ns`` D, ``grace_ns`` the late grace,
    ``horizon_ns`` the run horizon after the last deadline; ``scale`` is the
    exact factor 'n/d' of the stage-1 timeline (``deadline_ns`` over the
    stage-1 deadline). ``backstop_ns`` and ``cpu_cap_ns`` are the per-request
    wall and CPU limits of a persistent checker, ``watermark_ns`` the lag L of
    the watermark rule; ``max_attempts``, ``max_decisions`` and ``max_queue``
    are the attempt, decision and admission limits; ``rule`` names the budget
    rule ("budget_rule/0.2.0")."""

    unit_ns: int
    deadline_ns: int
    grace_ns: int
    horizon_ns: int
    scale: str
    backstop_ns: int
    cpu_cap_ns: int
    watermark_ns: int
    max_attempts: int
    max_decisions: int
    max_queue: int
    rule: str

    def validate(self, base_deadline_ns: Optional[int] = None) -> None:
        """With ``base_deadline_ns`` (the stage-1 deadline), also check that
        ``scale`` is exactly ``deadline_ns`` over it."""
        for n in ("unit_ns", "deadline_ns", "backstop_ns", "cpu_cap_ns", "max_attempts",
                  "max_decisions", "max_queue"):
            _count(getattr(self, n), n, positive=True)
        for n in ("grace_ns", "horizon_ns", "watermark_ns"):
            _count(getattr(self, n), n)
        scale = _exact_fraction(self.scale, "scale")
        if scale <= 0:
            raise SchemaError("scale must be positive")
        if base_deadline_ns is not None:
            _count(base_deadline_ns, "base_deadline_ns", positive=True)
            if scale != Fraction(self.deadline_ns, base_deadline_ns):
                raise SchemaError("scale must be deadline_ns over the stage-1 deadline")
        if not isinstance(self.rule, str) or not _RULE_NAME.match(self.rule):
            raise SchemaError("rule must be a versioned rule name 'name/x.y.z'")
