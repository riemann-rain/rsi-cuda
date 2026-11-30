"""Append-only JSONL logs, idempotent event emission, feedback dedup, evidence index.

Invariants:
* files are append-only; each line is one canonical JSON object followed by
  LF; a torn final line (crash mid-write) is truncated on open, never repaired;
* ``event_id = stable_id("ev", run_id, seq_id, idempotency_key)``; emitting an
  existing id is a no-op when the stored content (every field except
  host_meta, including event_seq and recorded_ns) is identical, and raises
  ReplayDivergence otherwise;
* ``event_seq`` is contiguous from 0 per (run_id, seq_id); ``recorded_ns`` is
  non-decreasing per seq_id within one clock domain; no ordering is implied
  across clock domains;
* feedback is consumed at most once per (consumer, feedback event id), never
  keyed by proof text or artifact hash;
* evidence is usable by a decision only if its index visible_ns <= decision_ns.

Re-execution model (crash and resume): a resumed run re-executes
from t=0 with fresh in-memory objects over the existing files. Every append
whose key already exists is compared with the stored record and skipped, so
the files of a resumed run equal those of an uninterrupted run. In-memory
state that consumers rebuild by re-execution (feedback deliveries, index
versions, committed evidence) starts empty in each process; durable facts
(the log) are loaded on open and used for deduplication and counting.

event_seq of a re-emitted event: the caller never passes event_seq. A new
event gets the next number of its sequence. A re-emitted event keeps its
stored number; with ``strict_replay=True`` the log also checks that
re-emissions arrive in stored order and that no new event is appended to a
sequence before its stored prefix has been reproduced (both raise
ReplayDivergence).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .schema import (
    EVIDENCE_KINDS,
    SCHEMA_VERSION,
    CLOCK_DOMAINS,
    Feedback,
    SchemaError,
    assert_visible,
    canonical_json,
    check_id,
    check_ns,
    event_content,
    events_hash,
    records_hash,
    stable_id,
    validate_event,
)


class EventLogError(SchemaError):
    """Malformed log, illegal append or broken ordering."""


class ReplayDivergence(EventLogError):
    """A re-emitted record with an existing key has different content."""


RUN_FILES = {
    "manifest": "manifest.json",
    "events": "events.jsonl",
    "decisions": "decisions.jsonl",
    "attempts": "attempts.jsonl",
    "feedback": "feedback.jsonl",
    "certificates": "certificates.jsonl",
    "artifacts": "artifacts.jsonl",
    "library": "library.jsonl",
    "summary_json": "summary.json",
    "summary_md": "summary.md",
    "hashes": "hashes.json",
    "host": "host.json",
}

# Store key fields of the keyed JSONL files.
STORE_KEYS = {
    "decisions": "decision_id",
    "attempts": "attempt_id",
    "feedback": "event_id",
    # Keyed by the producing job (validation_id, or adm-... for a macro
    # admission): certificate_id carries no sequence, and one artifact may be
    # checked again in a later sequence of the same run (replay.STORE_KEYS).
    "certificates": "cert_key",
    "artifacts": "artifact_hash",
    "library": "key",
}

CONSUMED_KIND = "feedback_consumed"


def _normalize(obj: Any) -> Any:
    """Plain JSON form (tuples -> lists, floats rejected) for stable comparison."""
    return json.loads(canonical_json(obj))


def _line(record: Mapping[str, Any]) -> bytes:
    return (canonical_json(record) + "\n").encode("utf-8")


# ---------------------------------------------------------------- run directory
@dataclass(frozen=True)
class RunDir:
    """Paths of one run directory runs/<run_id>/ (see RUN_FILES).

    ``runs_root`` (optional) is the configured runs root; ``ensure`` creates
    missing parents only below it. Without it, the parent of ``root`` must
    already exist."""

    root: Path
    runs_root: Optional[Path] = None

    def path(self, name: str) -> Path:
        if name not in RUN_FILES:
            raise EventLogError(f"unknown run file {name!r}")
        return Path(self.root) / RUN_FILES[name]

    def ensure(self) -> "RunDir":
        """Create the directory (parents allowed only below the configured runs root)."""
        root = Path(self.root)
        if self.runs_root is None:
            if not root.parent.is_dir():
                raise EventLogError("parent of the run directory does not exist")
            root.mkdir(exist_ok=True)
            return self
        base = Path(self.runs_root).resolve()
        if not base.is_dir():
            raise EventLogError("runs root does not exist")
        target = root.resolve()
        if target == base or base not in target.parents:
            raise EventLogError("run directory must lie below the runs root")
        target.mkdir(parents=True, exist_ok=True)
        return self


# ---------------------------------------------------------------- raw JSONL
def recover_tail(path: Path) -> int:
    """Truncate an incomplete final line; return the number of bytes removed."""
    path = Path(path)
    if not path.exists():
        return 0
    data = path.read_bytes()
    if not data or data.endswith(b"\n"):
        return 0
    keep = data.rfind(b"\n") + 1  # 0 when there is no complete line
    removed = len(data) - keep
    with open(path, "r+b") as fh:
        fh.truncate(keep)
        fh.flush()
        os.fsync(fh.fileno())
    return removed


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """Read all complete lines; raise EventLogError on a malformed middle line.

    An incomplete final line (no LF) is ignored, not repaired. Every complete
    line must be one canonical JSON object."""
    path = Path(path)
    if not path.exists():
        return []
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        raise EventLogError(f"{path.name}: BOM at file start")
    lines = data.split(b"\n")
    lines = lines[:-1]  # the part after the last LF is empty or a torn tail
    out: List[Dict[str, Any]] = []
    for i, raw in enumerate(lines, start=1):
        try:
            text = raw.decode("utf-8")
            obj = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise EventLogError(f"{path.name}: malformed line {i}") from None
        if not isinstance(obj, dict):
            raise EventLogError(f"{path.name}: line {i} is not an object")
        try:
            canon = canonical_json(obj)
        except SchemaError as exc:
            raise EventLogError(f"{path.name}: line {i}: {exc}") from None
        if canon != text:
            raise EventLogError(f"{path.name}: line {i} is not canonical JSON")
        out.append(obj)
    return out


class JsonlWriter:
    """Append-only canonical JSONL file with batch fsync and torn-tail recovery.

    ``append`` writes one line and flushes it to the OS; ``append_batch``,
    ``sync`` and ``close`` also fsync (the durable commit points)."""

    def __init__(self, path: Path, *, fsync: bool = True) -> None:
        self.path = Path(path)
        if not self.path.parent.is_dir():
            raise EventLogError(f"directory of {self.path.name} does not exist")
        self.recovered_bytes = recover_tail(self.path)
        self._fsync = fsync
        self._fh = open(self.path, "ab")

    def _check_open(self) -> None:
        if self._fh is None or self._fh.closed:
            raise EventLogError(f"{self.path.name}: writer is closed")

    def append(self, record: Mapping[str, Any]) -> None:
        self._check_open()
        self._fh.write(_line(record))
        self._fh.flush()

    def append_batch(self, records: Iterable[Mapping[str, Any]]) -> None:
        """Write all lines then flush + os.fsync once."""
        self._check_open()
        data = b"".join(_line(r) for r in records)
        if data:
            self._fh.write(data)
        self.sync()

    def sync(self) -> None:
        self._check_open()
        self._fh.flush()
        if self._fsync:
            os.fsync(self._fh.fileno())

    def close(self) -> None:
        if self._fh is not None and not self._fh.closed:
            self.sync()
            self._fh.close()

    def __enter__(self) -> "JsonlWriter":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------- event log
def idempotency_key(kind: str, *parts: Any) -> str:
    """'<kind>|' + canonical_json(list(parts)). The simulator chooses the parts
    per kind (e.g. (seq_id, task_id) for task events, (attempt_id,) for
    attempt events)."""
    if not isinstance(kind, str) or not kind:
        raise EventLogError("event kind must be a non-empty string")
    return f"{kind}|{canonical_json(list(parts))}"


def event_id_for(run_id: str, seq_id: str, key: str) -> str:
    return stable_id("ev", run_id, seq_id, key)


def _diff_keys(a: Mapping[str, Any], b: Mapping[str, Any]) -> List[str]:
    out = []
    for k in sorted(set(a) | set(b)):
        if a.get(k) != b.get(k):
            if isinstance(a.get(k), dict) and isinstance(b.get(k), dict):
                out.extend(f"{k}.{s}" for s in _diff_keys(a[k], b[k]))
            else:
                out.append(k)
    return out


class EventLog:
    """Idempotent emitter for one run's events.jsonl (all sequences)."""

    def __init__(self, run_dir: RunDir, run_id: str, *, clock_domain: str = "fake",
                 host_meta: Optional[Callable[[], Dict[str, Any]]] = None,
                 strict_replay: bool = False, fsync: bool = True) -> None:
        """Open (and recover) the log; load existing ids and per-seq counters."""
        check_id(run_id, "run_id")
        if clock_domain not in CLOCK_DOMAINS:
            raise EventLogError(f"unknown clock domain {clock_domain!r}")
        self.run_dir = run_dir
        self.run_id = run_id
        self.clock_domain = clock_domain
        self.strict_replay = strict_replay
        self._host_meta = host_meta
        path = run_dir.path("events")
        if not path.parent.is_dir():
            raise EventLogError("run directory does not exist")
        self.recovered_bytes = recover_tail(path)
        self._events: List[Dict[str, Any]] = []
        self._by_id: Dict[str, int] = {}
        self._count: Dict[str, int] = {}
        self._last_ns: Dict[str, int] = {}
        self._cursor: Dict[str, int] = {}
        for i, ev in enumerate(read_jsonl(path), start=1):
            try:
                validate_event(ev)
            except SchemaError as exc:
                raise EventLogError(f"events.jsonl line {i}: {exc}") from None
            self._check_loaded(ev, i)
            self._add(ev)
        self._writer = JsonlWriter(path, fsync=fsync)  # opened only after a clean load

    # -- internal state
    def _check_loaded(self, ev: Mapping[str, Any], line: int) -> None:
        if ev["run_id"] != self.run_id:
            raise EventLogError(f"events.jsonl line {line}: belongs to another run")
        if ev["clock_domain"] != self.clock_domain:
            raise EventLogError(f"events.jsonl line {line}: clock domain differs")
        if ev["event_id"] in self._by_id:
            raise EventLogError(f"events.jsonl line {line}: duplicate event_id")
        if ev["event_id"] != event_id_for(ev["run_id"], ev["seq_id"], ev["idempotency_key"]):
            raise EventLogError(f"events.jsonl line {line}: event_id does not match its key")
        seq = ev["seq_id"]
        if ev["event_seq"] != self._count.get(seq, 0):
            raise EventLogError(f"events.jsonl line {line}: event_seq not contiguous in {seq}")
        if ev["recorded_ns"] < self._last_ns.get(seq, 0):
            raise EventLogError(f"events.jsonl line {line}: recorded_ns decreases in {seq}")

    def _add(self, ev: Dict[str, Any]) -> None:
        seq = ev["seq_id"]
        self._by_id[ev["event_id"]] = len(self._events)
        self._events.append(ev)
        self._count[seq] = self._count.get(seq, 0) + 1
        self._last_ns[seq] = ev["recorded_ns"]

    def _snapshot_state(self) -> Tuple[int, Dict[str, int], Dict[str, int], Dict[str, int]]:
        return (len(self._events), dict(self._count), dict(self._last_ns), dict(self._cursor))

    def _restore_state(self, st: Tuple[int, Dict[str, int], Dict[str, int], Dict[str, int]]) -> None:
        n, count, last, cursor = st
        for ev in self._events[n:]:
            del self._by_id[ev["event_id"]]
        del self._events[n:]
        self._count, self._last_ns, self._cursor = count, last, cursor

    def _prepare(self, kind: str, seq_id: str, task_id: Optional[str], recorded_ns: int,
                 payload: Mapping[str, Any], idem_parts: Tuple[Any, ...]
                 ) -> Tuple[Dict[str, Any], bool]:
        """Return (event, is_new) and update in-memory state (not the file)."""
        check_id(seq_id, "seq_id")
        check_ns(recorded_ns, "recorded_ns")
        if not isinstance(idem_parts, tuple) or not idem_parts:
            raise EventLogError("idem_parts must be a non-empty tuple")
        key = idempotency_key(kind, *idem_parts)
        eid = event_id_for(self.run_id, seq_id, key)
        meta = self._host_meta() if self._host_meta is not None else {}
        event = {
            "schema_version": SCHEMA_VERSION,
            "event_id": eid,
            "run_id": self.run_id,
            "seq_id": seq_id,
            "event_seq": None,
            "type": kind,
            "recorded_ns": recorded_ns,
            "task_id": task_id,
            "idempotency_key": key,
            "clock_domain": self.clock_domain,
            "payload": _normalize(dict(payload)),
            "host_meta": _normalize(dict(meta)),
        }
        cursor = self._cursor.get(seq_id, 0)
        if eid in self._by_id:
            stored = self._events[self._by_id[eid]]
            event["event_seq"] = stored["event_seq"]
            validate_event(event)
            a = {k: v for k, v in event_content(event).items() if k != "event_seq"}
            b = {k: v for k, v in event_content(stored).items() if k != "event_seq"}
            if a != b:
                raise ReplayDivergence(
                    f"event {eid} ({kind}) re-emitted with different content: "
                    f"{_diff_keys(a, b)}")
            if stored["event_seq"] == cursor:
                self._cursor[seq_id] = cursor + 1
            elif stored["event_seq"] > cursor and self.strict_replay:
                raise ReplayDivergence(
                    f"event {eid} ({kind}) re-emitted out of order in {seq_id}: "
                    f"stored at {stored['event_seq']}, replay position {cursor}")
            return stored, False
        count = self._count.get(seq_id, 0)
        if self.strict_replay and cursor < count:
            raise ReplayDivergence(
                f"new event {kind} in {seq_id} before the stored prefix was reproduced "
                f"(replay position {cursor} of {count})")
        event["event_seq"] = count
        validate_event(event)
        if recorded_ns < self._last_ns.get(seq_id, 0):
            raise EventLogError(
                f"recorded_ns {recorded_ns} decreases in {seq_id} "
                f"(last {self._last_ns[seq_id]})")
        self._add(event)
        self._cursor[seq_id] = count + 1
        return event, True

    # -- public API
    def emit(self, kind: str, *, seq_id: str, task_id: Optional[str], recorded_ns: int,
             payload: Mapping[str, Any], idem_parts: Tuple[Any, ...]) -> Dict[str, Any]:
        """Validate (schema.validate_event) and append; dedup by event id.

        Returns the stored event (the existing one on a duplicate)."""
        st = self._snapshot_state()
        try:
            event, is_new = self._prepare(kind, seq_id, task_id, recorded_ns, payload, idem_parts)
            if is_new:
                self._writer.append(event)
        except Exception:
            self._restore_state(st)
            raise
        return dict(event)

    def emit_batch(self, items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Emit several events then fsync once (one 'batch commit').

        Each item holds the keyword arguments of ``emit`` plus ``kind``. Nothing
        is written when any item fails."""
        st = self._snapshot_state()
        out: List[Dict[str, Any]] = []
        new: List[Dict[str, Any]] = []
        try:
            for it in items:
                it = dict(it)
                ev, is_new = self._prepare(it.pop("kind"), it.pop("seq_id"), it.pop("task_id"),
                                           it.pop("recorded_ns"), it.pop("payload"),
                                           it.pop("idem_parts"))
                if it:
                    raise EventLogError(f"unknown emit arguments {sorted(it)}")
                out.append(dict(ev))
                if is_new:
                    new.append(ev)
            self._writer.append_batch(new)
        except Exception:
            self._restore_state(st)
            raise
        return out

    def has(self, event_id: str) -> bool:
        return event_id in self._by_id

    def get(self, event_id: str) -> Optional[Dict[str, Any]]:
        i = self._by_id.get(event_id)
        return None if i is None else dict(self._events[i])

    def events(self, *, seq_id: Optional[str] = None, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        return [dict(e) for e in self._events
                if (seq_id is None or e["seq_id"] == seq_id) and (kind is None or e["type"] == kind)]

    def count(self, seq_id: str) -> int:
        """Number of stored events of one sequence."""
        return self._count.get(seq_id, 0)

    def replay_position(self, seq_id: str) -> int:
        """Events of this sequence emitted or re-confirmed in this process."""
        return self._cursor.get(seq_id, 0)

    def content_hash(self) -> str:
        """schema.events_hash over all events in file order (host_meta excluded)."""
        return events_hash(self._events)

    def sync(self) -> None:
        self._writer.sync()

    def close(self) -> None:
        self._writer.close()

    def __enter__(self) -> "EventLog":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------- keyed records
class RecordStore:
    """Append-only keyed JSONL store (decisions, attempts, feedback, certificates,
    artifacts, library). put() is idempotent by key.

    ``key_fn`` (optional) computes the key from a record instead of reading
    ``key_field``. Keys are strings or integers; one line per key."""

    def __init__(self, path: Path, key_field: str, *,
                 key_fn: Optional[Callable[[Mapping[str, Any]], Any]] = None,
                 fsync: bool = True) -> None:
        self.path = Path(path)
        self.key_field = key_field
        self._key_fn = key_fn
        if not self.path.parent.is_dir():
            raise EventLogError(f"directory of {self.path.name} does not exist")
        self.recovered_bytes = recover_tail(self.path)
        self._records: List[Dict[str, Any]] = []
        self._by_key: Dict[str, int] = {}
        for i, rec in enumerate(read_jsonl(self.path), start=1):
            k = self._key(rec)
            if k in self._by_key:
                raise EventLogError(f"{self.path.name} line {i}: duplicate key")
            self._by_key[k] = len(self._records)
            self._records.append(rec)
        self._writer = JsonlWriter(self.path, fsync=fsync)  # opened only after a clean load

    def _key(self, record: Mapping[str, Any]) -> str:
        k = self._key_fn(record) if self._key_fn is not None else record.get(self.key_field)
        if isinstance(k, bool) or not isinstance(k, (str, int)) or k == "":
            raise EventLogError(f"{self.path.name}: record has no usable key {self.key_field!r}")
        return canonical_json(k)

    def put(self, record: Mapping[str, Any]) -> bool:
        """True if appended; False if an identical record exists; ReplayDivergence if
        a different record has the same key."""
        rec = _normalize(dict(record))
        k = self._key(rec)
        i = self._by_key.get(k)
        if i is not None:
            if self._records[i] != rec:
                raise ReplayDivergence(
                    f"{self.path.name}: key {k} re-written with different content: "
                    f"{_diff_keys(rec, self._records[i])}")
            return False
        self._writer.append(rec)
        self._by_key[k] = len(self._records)
        self._records.append(rec)
        return True

    def get(self, key: Any) -> Optional[Dict[str, Any]]:
        if isinstance(key, bool) or not isinstance(key, (str, int)):
            return None
        i = self._by_key.get(canonical_json(key))
        return None if i is None else dict(self._records[i])

    def has(self, key: Any) -> bool:
        return self.get(key) is not None

    def values(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._records]

    def __len__(self) -> int:
        return len(self._records)

    def content_hash(self) -> str:
        return records_hash(self._records)

    def sync(self) -> None:
        self._writer.sync()

    def close(self) -> None:
        self._writer.close()


def open_store(run_dir: RunDir, name: str, *, fsync: bool = True) -> RecordStore:
    """RecordStore for one keyed run file (STORE_KEYS gives the key field)."""
    if name not in STORE_KEYS:
        raise EventLogError(f"{name!r} is not a keyed run file")
    return RecordStore(run_dir.path(name), STORE_KEYS[name], fsync=fsync)


# ---------------------------------------------------------------- feedback
class FeedbackLedger:
    """Exactly-once feedback consumption per consumer (T03, acceptance 'dupe ACK').

    Identity is the feedback event id (``Feedback.event_id`` =
    stable_id("fb", run_id, attempt_id, stage, evidence_id)); proof text and
    artifact hashes play no role, so two attempts with identical artifacts give
    two feedback rows that are both counted.

    Durable consumption: at most one ``feedback_consumed`` event per
    (consumer, feedback id) in events.jsonl; ``count`` counts these.
    Delivery: ``consume`` returns True the first time a pair is delivered in
    this process and False for any further call (a duplicate ACK). A process
    that re-executes the run after a crash or on resume therefore receives
    each consumption once more, to rebuild its in-memory learner state, while
    nothing is appended to the log; feedback rows and counts are unchanged.
    (With ``EventLog(strict_replay=True)`` the re-delivery re-emits the event,
    so a different decision_ns or reward raises ReplayDivergence.)"""

    def __init__(self, log: EventLog, store: RecordStore) -> None:
        self.log = log
        self.store = store
        self._rows: Dict[str, Feedback] = {}
        self._seqs: Set[str] = set()
        for rec in store.values():
            fb = Feedback.from_dict(rec)
            self._rows[fb.event_id] = fb
            self._seqs.add(fb.seq_id)
        self._persisted: Set[Tuple[str, str]] = set()
        for ev in log.events(kind=CONSUMED_KIND):
            p = ev["payload"]
            self._persisted.add((p["consumer"], p["feedback_event_id"]))
        self._delivered: Set[Tuple[str, str]] = set()

    def record(self, feedback: Feedback) -> bool:
        """Persist a Feedback (idempotent by feedback.event_id).

        Must be called no later (in simulated time) than feedback.effective_ns."""
        if not isinstance(feedback, Feedback):
            raise EventLogError("record() takes a schema.Feedback")
        feedback.validate()
        if feedback.run_id != self.log.run_id:
            raise EventLogError("feedback belongs to another run")
        appended = self.store.put(feedback.to_dict())
        self._rows[feedback.event_id] = feedback
        self._seqs.add(feedback.seq_id)
        return appended

    def _rows_for(self, seq_id: Optional[str]) -> List[Feedback]:
        if seq_id is None:
            if len(self._seqs) > 1:
                raise EventLogError("seq_id is required when feedback spans several sequences")
            rows = list(self._rows.values())
        else:
            rows = [f for f in self._rows.values() if f.seq_id == seq_id]
        return sorted(rows, key=lambda f: (f.effective_ns, f.event_id))

    def available(self, consumer: str, decision_ns: int, *,
                  seq_id: Optional[str] = None) -> List[Feedback]:
        """Feedback with effective_ns <= decision_ns, writeback true, not yet consumed
        by this consumer, in (effective_ns, event_id) order.

        "Consumed" means delivered in this process (see the class docstring).
        Pass ``seq_id`` (required once the ledger holds several sequences): the
        fake clock restarts per sequence, so times of different sequences are
        not comparable."""
        check_ns(decision_ns, "decision_ns")
        return [f for f in self._rows_for(seq_id)
                if f.writeback and f.effective_ns <= decision_ns
                and (consumer, f.event_id) not in self._delivered]

    def visible(self, decision_ns: int, *, seq_id: str) -> List[Feedback]:
        """All writeback feedback of this sequence with effective_ns <= decision_ns
        (read-only view used as A1's history; reading is not consumption)."""
        check_ns(decision_ns, "decision_ns")
        return [f for f in self._rows_for(seq_id)
                if f.writeback and f.effective_ns <= decision_ns]

    def consume(self, consumer: str, feedback: Feedback, *, seq_id: str, decision_ns: int) -> bool:
        """Emit feedback_consumed once; return False on a duplicate. Raises
        VisibilityViolation if feedback.effective_ns > decision_ns."""
        if not isinstance(consumer, str) or not consumer:
            raise EventLogError("consumer must be a non-empty string")
        stored = self.store.get(feedback.event_id)
        if stored is None or stored != _normalize(feedback.to_dict()):
            raise EventLogError(f"feedback {feedback.event_id} must be recorded before consumption")
        if feedback.seq_id != seq_id:
            raise EventLogError("feedback consumed in another sequence")
        if not feedback.writeback:
            raise EventLogError(f"feedback {feedback.event_id} has writeback false "
                                "(witness or eval-phase feedback is never consumed)")
        assert_visible(feedback.effective_ns, decision_ns, f"feedback {feedback.event_id}")
        pair = (consumer, feedback.event_id)
        if pair in self._delivered:
            return False
        # A pair already in the log is re-emitted only under strict replay,
        # where the log then checks content and position; otherwise skipped.
        if pair not in self._persisted or self.log.strict_replay:
            self.log.emit(
                CONSUMED_KIND, seq_id=seq_id, task_id=feedback.task_id, recorded_ns=decision_ns,
                payload={
                    "feedback_event_id": feedback.event_id,
                    "consumer": consumer,
                    "decision_ns": decision_ns,
                    "visible_ns": feedback.effective_ns,
                    "attempt_id": feedback.attempt_id,
                    "reward": feedback.reward,
                },
                idem_parts=(consumer, feedback.event_id))
            self._persisted.add(pair)
        self._delivered.add(pair)
        return True

    def is_consumed(self, consumer: str, feedback_event_id: str) -> bool:
        """True if a durable feedback_consumed exists for this pair."""
        return (consumer, feedback_event_id) in self._persisted

    def count(self, consumer: Optional[str] = None) -> int:
        """Durable consumptions (one per (consumer, feedback id))."""
        return sum(1 for c, _ in self._persisted if consumer is None or c == consumer)

    def delivered_count(self, consumer: Optional[str] = None) -> int:
        """Deliveries in this process."""
        return sum(1 for c, _ in self._delivered if consumer is None or c == consumer)


# ---------------------------------------------------------------- evidence index
@dataclass(frozen=True)
class IndexSnapshot:
    """The library index as seen by one decision."""

    index_version: int
    visible_ns: int
    evidence_ids: Tuple[str, ...]
    macro_ids: Tuple[str, ...]


@dataclass
class _Committed:
    evidence_id: str
    evidence_kind: str
    commit_ns: int
    subject_id: Optional[str]


@dataclass
class _SeqIndex:
    committed: Dict[str, _Committed] = field(default_factory=dict)
    subjects: Dict[str, str] = field(default_factory=dict)       # subject_id -> evidence_id
    versions: List[Tuple[int, int, Tuple[str, ...], Tuple[str, ...]]] = field(default_factory=list)
    members: Set[str] = field(default_factory=set)                # evidence ids in the newest version
    first_visible: Dict[str, int] = field(default_factory=dict)  # evidence id -> visible_ns


class EvidenceIndex:
    """Versioned visibility index over committed evidence (certificates, macros).

    commit() is the durable ACK (evidence_committed); publish() creates a new
    index version visible at a later time (index_version_visible). Persisted
    but unpublished evidence is invisible to decisions (T13).

    State is per sequence (the index resets at each sequence start: version 0
    is the base library). Queries take ``seq_id``; when it is omitted the
    active sequence is used (set by ``begin_sequence`` or the constructor), or
    the only sequence the index has seen; otherwise EventLogError is raised.
    In-memory state is rebuilt by re-execution (see the module docstring);
    events and library records are deduplicated against the files.

    A macro is committed with evidence_kind "macro", its admission
    certificate id as evidence_id and ``subject_id = macro_id``; publish() may
    name either id. Snapshots list certificate ids in ``evidence_ids`` and
    macro ids in ``macro_ids``."""

    def __init__(self, log: EventLog, store: RecordStore, *, seq_id: Optional[str] = None) -> None:
        self.log = log
        self.store = store
        self._seqs: Dict[str, _SeqIndex] = {}
        self._active: Optional[str] = None
        if seq_id is not None:
            self.begin_sequence(seq_id)

    def begin_sequence(self, seq_id: str) -> None:
        """Make seq_id the active sequence with an empty index (version 0)."""
        check_id(seq_id, "seq_id")
        self._seqs[seq_id] = _SeqIndex()
        self._active = seq_id

    def _seq(self, seq_id: Optional[str], create: bool = False) -> Optional[_SeqIndex]:
        if seq_id is None:
            if self._active is not None:
                seq_id = self._active
            elif len(self._seqs) == 1:
                seq_id = next(iter(self._seqs))
            elif not self._seqs:
                return None
            else:
                raise EventLogError("seq_id is required: the index holds several sequences")
        if seq_id not in self._seqs:
            if not create:
                return None
            check_id(seq_id, "seq_id")
            self._seqs[seq_id] = _SeqIndex()
        return self._seqs[seq_id]

    def commit(self, *, seq_id: str, task_id: Optional[str], evidence_id: str,
               evidence_kind: str, artifact_hash: str, evidence_label: str,
               commit_ns: int, subject_id: Optional[str] = None) -> bool:
        """Emit evidence_committed (the durable ACK). True if new in this
        process; False if this evidence was already committed (shared
        certificate): nothing is emitted then."""
        check_id(evidence_id, "evidence_id")
        if evidence_kind not in EVIDENCE_KINDS:
            raise EventLogError(f"unknown evidence kind {evidence_kind!r}")
        check_ns(commit_ns, "commit_ns")
        if subject_id is not None:
            check_id(subject_id, "subject_id")
            if evidence_kind != "macro":
                raise EventLogError("subject_id is only used for macro evidence")
        st = self._seq(seq_id, create=True)
        if evidence_id in st.committed:
            return False
        payload = {"evidence_id": evidence_id, "evidence_kind": evidence_kind,
                   "commit_ns": commit_ns, "artifact_hash": artifact_hash,
                   "evidence_label": evidence_label}
        if subject_id is not None:
            payload["subject_id"] = subject_id
        self.log.emit("evidence_committed", seq_id=seq_id, task_id=task_id,
                      recorded_ns=commit_ns, payload=payload, idem_parts=(evidence_id,))
        st.committed[evidence_id] = _Committed(evidence_id, evidence_kind, commit_ns, subject_id)
        if subject_id is not None:
            if subject_id in st.subjects and st.subjects[subject_id] != evidence_id:
                raise EventLogError(f"subject {subject_id} already bound to other evidence")
            st.subjects[subject_id] = evidence_id
        return True

    def _resolve(self, st: _SeqIndex, some_id: str) -> str:
        if some_id in st.committed:
            return some_id
        if some_id in st.subjects:
            return st.subjects[some_id]
        raise EventLogError(f"{some_id} was not committed (ACK) before publication")

    def publish(self, *, seq_id: str, added_ids: Tuple[str, ...], visible_ns: int,
                removed_ids: Tuple[str, ...] = ()) -> int:
        """Return the new index version (starts at 1; version 0 = empty base library).

        Emits index_version_visible with recorded_ns = visible_ns (call it when
        the fake clock reaches visible_ns) and a library record
        {"record_type": "index_version", "key": "idx:<seq_id>:<version>", ...}."""
        check_ns(visible_ns, "visible_ns")
        st = self._seq(seq_id, create=True)
        added = tuple(added_ids)
        removed = tuple(removed_ids)
        if not added and not removed:
            raise EventLogError("an index version must add or remove something")
        add_ev = [self._resolve(st, a) for a in added]
        rem_ev = [self._resolve(st, r) for r in removed]
        for a, e in zip(added, add_ev):
            if e in st.members:
                raise EventLogError(f"{a} is already in the index")
            if st.committed[e].commit_ns > visible_ns:
                raise EventLogError(f"{a} cannot be visible before it is persisted")
        for r, e in zip(removed, rem_ev):
            if e not in st.members:
                raise EventLogError(f"{r} is not in the index")
        if st.versions and visible_ns < st.versions[-1][1]:
            raise EventLogError("index versions must become visible in order")
        version = len(st.versions) + 1
        self.log.emit("index_version_visible", seq_id=seq_id, task_id=None,
                      recorded_ns=visible_ns,
                      payload={"index_version": version, "visible_ns": visible_ns,
                               "added_ids": list(added), "removed_ids": list(removed)},
                      idem_parts=(version,))
        self.store.put({"record_type": "index_version", "key": f"idx:{seq_id}:{version}",
                        "record": {"seq_id": seq_id, "index_version": version,
                                   "visible_ns": visible_ns, "added_ids": list(added),
                                   "removed_ids": list(removed)}})
        st.versions.append((version, visible_ns, tuple(add_ev), tuple(rem_ev)))
        for e in add_ev:
            st.members.add(e)
            st.first_visible.setdefault(e, visible_ns)
        for e in rem_ev:
            st.members.discard(e)
        return version

    def snapshot(self, decision_ns: int, *, seq_id: Optional[str] = None) -> IndexSnapshot:
        """Newest index version with visible_ns <= decision_ns (version 0 if none)."""
        check_ns(decision_ns, "decision_ns")
        st = self._seq(seq_id)
        if st is None:
            return IndexSnapshot(0, 0, (), ())
        members: Set[str] = set()
        version, vis = 0, 0
        for v, v_ns, add, rem in st.versions:
            if v_ns > decision_ns:
                break
            members.update(add)
            members.difference_update(rem)
            version, vis = v, v_ns
        ev_ids, mac_ids = [], []
        for e in sorted(members):
            c = st.committed[e]
            if c.evidence_kind == "macro":
                mac_ids.append(c.subject_id or e)
                if c.subject_id is not None:
                    ev_ids.append(e)
            else:
                ev_ids.append(e)
        return IndexSnapshot(version, vis, tuple(sorted(ev_ids)), tuple(sorted(mac_ids)))

    def visible_at(self, evidence_id: str, decision_ns: int, *,
                   seq_id: Optional[str] = None) -> bool:
        snap = self.snapshot(decision_ns, seq_id=seq_id)
        return evidence_id in snap.evidence_ids or evidence_id in snap.macro_ids

    def visible_ns_of(self, evidence_id: str, *, seq_id: Optional[str] = None) -> Optional[int]:
        """visible_ns of the index version that first added this evidence (or its
        macro id); None if never published."""
        st = self._seq(seq_id)
        if st is None:
            return None
        e = st.subjects.get(evidence_id, evidence_id)
        return st.first_visible.get(e)

    def assert_usable(self, evidence_id: str, decision_ns: int, *,
                      seq_id: Optional[str] = None) -> None:
        """Raise VisibilityViolation unless the evidence is visible at decision_ns."""
        v = self.visible_ns_of(evidence_id, seq_id=seq_id)
        if v is None:
            raise EventLogError(f"{evidence_id} is not in the index")
        assert_visible(v, decision_ns, f"evidence {evidence_id}")
        if not self.visible_at(evidence_id, decision_ns, seq_id=seq_id):
            raise EventLogError(f"{evidence_id} was removed from the index before {decision_ns}")

    def committed_ns(self, evidence_id: str, *, seq_id: Optional[str] = None) -> Optional[int]:
        st = self._seq(seq_id)
        if st is None:
            return None
        e = st.subjects.get(evidence_id, evidence_id)
        c = st.committed.get(e)
        return None if c is None else c.commit_ns
