"""The layout executor: one chunk of device work at a time. Standard library only.

One implementation serves every backend: it drives an ``Engine`` and never
looks behind that interface. A request is always computed by the same passes
over the same shapes:

1. the ``env`` pass over the ids of the environment dependency;
2. the ``lib`` pass over the library ids, continuing ``env``;
3. the task pass, continuing ``lib``; it values the first token of every
   candidate;
4. one continuation pass per candidate with more than one token.

A layout decides only when passes 1 and 2 run and whether their result is
kept (``retain``), and whether they may run off the decision path
(``prefetch``). It never changes a shape or the order of a computation.

A chunk (a decision, a prefetch or a sentinel) starts with a synchronisation
on an idle device, makes one transfer to the device, launches its passes and
ends with exactly one blocking point: the one transfer back, or for a
prefetch an explicit synchronisation. Four clock readings partition it:

    pre_sync_ns  the idle guard
    prep_ns      host: dependency lookup and the one id buffer
    launch_ns    the transfer in, the launch of every pass, and the host-side
                 bookkeeping of the dependency store
    wait_ns      the blocking point

Clock readings go into the result and nowhere else: no branch of this module
depends on a clock value. No text is produced, stored or returned.
"""

from __future__ import annotations

import math
import struct
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .backend import ChunkResult, DecisionInput, DependencyInput, Engine, ExecutionError
from .resource import LayoutSpec
from .schema import SchemaError

STAT_KEYS: Tuple[str, ...] = ("cold_loads", "hot_loads", "prefetch_loads", "prefetch_used",
                              "prefetch_wasted", "prefetch_stale", "evictions")
_COUNTERS: Tuple[str, ...] = ("h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls",
                              "forward_calls", "positions")
_DEPENDENCY_KINDS: Tuple[str, ...] = ("env", "lib")


class _Slot:
    """A retained dependency state."""

    __slots__ = ("key", "state", "prefetched", "used", "nbytes")

    def __init__(self, key: str, state: Any, prefetched: bool, nbytes: int) -> None:
        self.key = key
        self.state = state
        self.prefetched = prefetched      # computed by a prefetch chunk
        self.used = not prefetched        # a prefetched state is unused until a decision takes it
        self.nbytes = nbytes


def dependency_inputs(deps: Mapping[str, DependencyInput], env_key: str,
                      lib_key: str) -> Tuple[DependencyInput, DependencyInput]:
    """The two dependency segments of a request: ``env`` and the ``lib`` that
    extends it. SchemaError when a key is unknown or the two do not fit."""
    env, lib = deps.get(env_key), deps.get(lib_key)
    if env is None or lib is None:
        raise SchemaError("a request names a dependency key that the workload does not hold")
    if env.kind != "env" or env.parent is not None or lib.kind != "lib" \
            or lib.parent != env_key or not env.ids or not lib.ids:
        raise SchemaError("a request needs an env dependency and a lib dependency that "
                          "extends it, each with at least one id")
    return env, lib


def _split(flat: Sequence[int], lengths: Sequence[int]) -> Tuple[Tuple[int, ...], ...]:
    if len(flat) != sum(lengths):
        raise ExecutionError("state_fault")
    out, start = [], 0
    for n in lengths:
        out.append(tuple(flat[start:start + n]))
        start += n
    return tuple(out)


def _check_request(request: DecisionInput) -> None:
    if not request.task_ids or not request.candidate_ids \
            or any(len(c) == 0 for c in request.candidate_ids):
        raise SchemaError("a request needs task ids and candidates with at least one id each")


class LayoutExecutor:
    """Runs decisions, prefetches and sentinels on an engine under one layout.

    ``retain == "none"``: both dependency passes run in every decision and
    nothing is kept. ``retain == "sequence"``: a dependency state is kept
    from its first use until ``reset``; there is at most one ``env`` and one
    ``lib`` state, and a ``lib`` state with another key takes the place of
    the kept one. ``prefetch == "events"`` allows ``prefetch``.

    The methods ``_view``, ``_task_pass``, ``_score_candidates``, ``_claim``
    and ``_store`` are the places where state is handed over. They are kept
    apart so that a test can replace one of them with a faulty version and
    check that the fault changes the returned bit patterns."""

    def __init__(self, engine: Engine, layout: LayoutSpec,
                 deps: Mapping[str, DependencyInput]) -> None:
        if not isinstance(layout, LayoutSpec):
            raise SchemaError("layout must be a LayoutSpec")
        self.engine = engine
        self.layout: LayoutSpec = layout
        self._deps: Dict[str, DependencyInput] = dict(deps)
        self._retain = layout.retain == "sequence"
        self._prefetch = layout.prefetch == "events"
        self._slots: Dict[str, _Slot] = {}
        self._stats: Dict[str, int] = dict.fromkeys(STAT_KEYS, 0)

    # ------------------------------------------------------------ store
    def reset(self) -> None:
        """The block reset: drop every retained state and restart the statistics."""
        self._slots = {}
        self._stats = dict.fromkeys(STAT_KEYS, 0)

    def release(self) -> None:
        """Drop every retained state and keep the statistics. Called at the
        end of a block, so that no state of this cell is held while the
        blocks of other cells run."""
        self._slots = {}

    def stats(self) -> Dict[str, int]:
        """Counts since ``reset``.

        ``cold_loads``: dependency states computed by a decision.
        ``hot_loads``: dependency states a decision found at hand (the first
        use of a prefetched state included). ``prefetch_loads``: states
        computed by a prefetch. ``prefetch_used``: prefetched states that a
        decision took. ``prefetch_wasted``: prefetched states that no
        decision took, dropped or still held at the time of the call, so
        that ``prefetch_loads == prefetch_used + prefetch_wasted``.
        ``prefetch_stale``: decisions that needed another key than the one a
        prefetch had prepared. ``evictions``: states dropped because another
        key took their place."""
        out = dict(self._stats)
        out["prefetch_wasted"] += sum(1 for slot in self._slots.values()
                                      if slot.prefetched and not slot.used)
        return out

    def retained_keys(self) -> Tuple[str, ...]:
        return tuple(self._slots[kind].key for kind in _DEPENDENCY_KINDS if kind in self._slots)

    def retained_states(self) -> Tuple[Any, ...]:
        """The retained engine states, in the order of ``retained_keys``."""
        return tuple(self._slots[kind].state for kind in _DEPENDENCY_KINDS
                     if kind in self._slots)

    def _claim(self, kind: str, key: str, *, on_path: bool) -> Optional[_Slot]:
        """The kept state of this kind when it has this key. A kept state
        with another key is dropped; when a decision meets an unused
        prefetched state that way, the prefetch was stale."""
        slot = self._slots.get(kind)
        if slot is None or slot.key == key:
            return slot
        del self._slots[kind]
        self._stats["evictions"] += 1
        if slot.prefetched and not slot.used:
            self._stats["prefetch_wasted"] += 1
            if on_path:
                self._stats["prefetch_stale"] += 1
        return None

    def _store(self, kind: str, key: str, state: Any, *, prefetched: bool) -> None:
        self._slots[kind] = _Slot(key, state, prefetched, self.engine.state_bytes(state))

    def _retained_bytes(self) -> int:
        return sum(slot.nbytes for slot in self._slots.values())

    # ------------------------------------------------------------ hand-over points
    def _view(self, dev_ids: Any, start: int, stop: int) -> Any:
        return self.engine.view(dev_ids, start, stop)

    def _task_pass(self, lib_state: Any, task_view: Any) -> Tuple[Any, Any]:
        return self.engine.extend(lib_state, task_view, want_last=True)

    def _score_candidates(self, task_state: Any, last: Any,
                          candidate_views: Sequence[Any]) -> List[Any]:
        return [self.engine.score(task_state, last, view) for view in candidate_views]

    # ------------------------------------------------------------ chunks
    def decide(self, request: DecisionInput) -> ChunkResult:
        """One decision chunk: the per-token values of every candidate."""
        return self._scoring_chunk(request, "decision")

    def sentinel(self, request: DecisionInput) -> ChunkResult:
        """Score one request with private states that are dropped. The
        retained states and the statistics are not touched."""
        return self._scoring_chunk(request, "sentinel")

    def _scoring_chunk(self, request: DecisionInput, kind: str) -> ChunkResult:
        engine = self.engine
        counted = kind == "decision"         # a sentinel leaves the statistics alone
        keep = counted and self._retain      # and never touches the retained states
        t0 = engine.now_ns()
        engine.sync()
        t1 = engine.now_ns()
        before = engine.counters()
        _check_request(request)
        env_in, lib_in = dependency_inputs(self._deps, request.env_key, request.lib_key)
        env_slot = self._claim("env", env_in.key, on_path=True) if keep else None
        lib_slot = self._claim("lib", lib_in.key, on_path=True) if keep else None
        ids: List[int] = []
        cuts: List[Tuple[int, int]] = []
        segments = [env_in.ids if env_slot is None else (), lib_in.ids if lib_slot is None else (),
                    request.task_ids]
        segments.extend(request.candidate_ids)
        for segment in segments:
            cuts.append((len(ids), len(ids) + len(segment)))
            ids.extend(segment)
        host = engine.host_ids(ids)
        t2 = engine.now_ns()
        dev = engine.h2d(host)
        m0 = engine.mark()
        if env_slot is None:
            env_state, _ = engine.extend(engine.empty_state(), self._view(dev, *cuts[0]),
                                         want_last=False)
        else:
            env_state = env_slot.state
        if lib_slot is None:
            lib_state, _ = engine.extend(env_state, self._view(dev, *cuts[1]), want_last=False)
        else:
            lib_state = lib_slot.state
        m1 = engine.mark()
        task_state, last = self._task_pass(lib_state, self._view(dev, *cuts[2]))
        parts = self._score_candidates(task_state, last,
                                       [self._view(dev, a, b) for a, b in cuts[3:]])
        values = engine.join(parts)
        m2 = engine.mark()
        loads = []
        for dep_kind, dep_in, slot, state in (("env", env_in, env_slot, env_state),
                                              ("lib", lib_in, lib_slot, lib_state)):
            if slot is None:
                loads.append((dep_kind, "cold"))
                if counted:
                    self._stats["cold_loads"] += 1
                if keep:
                    self._store(dep_kind, dep_in.key, state, prefetched=False)
            elif not slot.used:
                loads.append((dep_kind, "prefetch"))
                slot.used = True
                self._stats["hot_loads"] += 1
                self._stats["prefetch_used"] += 1
            else:
                loads.append((dep_kind, "hot"))
                self._stats["hot_loads"] += 1
        retained = self._retained_bytes()
        t3 = engine.now_ns()
        flat = engine.d2h_bits(values)
        t4 = engine.now_ns()
        return self._result(kind, request.request_id if kind == "decision" else None,
                            _split(flat, [len(c) for c in request.candidate_ids]),
                            (t0, t1, t2, t3, t4), engine.span_ns(m0, m2), engine.span_ns(m0, m1),
                            before, tuple(loads), retained)

    def prefetch(self, keys: Sequence[str]) -> ChunkResult:
        """One prefetch chunk: compute the named dependency states off the
        decision path and keep them. A ``lib`` key brings the ``env`` state it
        extends along when that is not at hand. Only for a layout with
        ``prefetch == "events"``; SchemaError otherwise."""
        if not self._prefetch:
            raise SchemaError(f"layout {self.layout.name} has no prefetch")
        engine = self.engine
        t0 = engine.now_ns()
        engine.sync()
        t1 = engine.now_ns()
        before = engine.counters()
        wanted: Dict[str, DependencyInput] = {}
        for key in keys:
            dep = self._deps.get(key)
            if dep is None or dep.kind not in _DEPENDENCY_KINDS or not dep.ids \
                    or wanted.get(dep.kind, dep).key != dep.key:
                raise SchemaError("a prefetch names at most one known env key and one known "
                                  "lib key")
            wanted[dep.kind] = dep
        lib_in = wanted.get("lib")
        env_in = wanted.get("env")
        if lib_in is not None:
            parent = self._deps.get(lib_in.parent or "")
            if parent is None or parent.kind != "env" or not parent.ids \
                    or (env_in is not None and env_in.key != parent.key):
                raise SchemaError("a prefetched lib dependency must extend the env dependency "
                                  "of the same prefetch")
        lib_slot = None if lib_in is None else self._claim("lib", lib_in.key, on_path=False)
        need_lib = lib_in is not None and lib_slot is None
        if need_lib and env_in is None:
            env_in = parent
        env_slot = None if env_in is None else self._claim("env", env_in.key, on_path=False)
        need_env = env_in is not None and env_slot is None
        ids: List[int] = []
        cuts: List[Tuple[int, int]] = []
        for segment in (env_in.ids if need_env else (), lib_in.ids if need_lib else ()):
            cuts.append((len(ids), len(ids) + len(segment)))
            ids.extend(segment)
        host = engine.host_ids(ids) if ids else None
        t2 = engine.now_ns()
        dev = engine.h2d(host) if ids else None
        m0 = engine.mark()
        env_state = env_slot.state if env_slot is not None else None
        if need_env:
            env_state, _ = engine.extend(engine.empty_state(), self._view(dev, *cuts[0]),
                                         want_last=False)
        if need_lib:
            lib_state, _ = engine.extend(env_state, self._view(dev, *cuts[1]), want_last=False)
        m1 = engine.mark()
        loads = []
        if env_in is not None:
            loads.append(("env", "prefetch" if need_env else "hot"))
            if need_env:
                self._stats["prefetch_loads"] += 1
                self._store("env", env_in.key, env_state, prefetched=True)
        if lib_in is not None:
            loads.append(("lib", "prefetch" if need_lib else "hot"))
            if need_lib:
                self._stats["prefetch_loads"] += 1
                self._store("lib", lib_in.key, lib_state, prefetched=True)
        retained = self._retained_bytes()
        t3 = engine.now_ns()
        engine.sync()
        t4 = engine.now_ns()
        span = engine.span_ns(m0, m1)
        return self._result("prefetch", None, (), (t0, t1, t2, t3, t4), span, span, before,
                            tuple(loads), retained)

    def _result(self, kind: str, request_id: Optional[str],
                bits: Tuple[Tuple[int, ...], ...], times: Tuple[int, int, int, int, int],
                device_span_ns: Optional[int], dep_span_ns: Optional[int],
                before: Mapping[str, int], loads: Tuple[Tuple[str, str], ...],
                retained: int) -> ChunkResult:
        after = self.engine.counters()
        t0, t1, t2, t3, t4 = times
        delta = {name: after[name] - before[name] for name in _COUNTERS}
        return ChunkResult(kind=kind, request_id=request_id, logprob_bits=bits, start_ns=t0,
                           end_ns=t4, pre_sync_ns=t1 - t0, prep_ns=t2 - t1, launch_ns=t3 - t2,
                           wait_ns=t4 - t3, device_span_ns=device_span_ns,
                           dep_span_ns=dep_span_ns, deps=loads, state_bytes=retained, **delta)


def reference_bits(engine: Engine, request: DecisionInput,
                   deps: Mapping[str, DependencyInput]) -> Tuple[Tuple[int, ...], ...]:
    """The per-token bit patterns of every candidate, each computed by one
    pass over the whole input from the empty state (no state is carried from
    one segment to the next). A check of the segmented computation, not a
    part of any chunk."""
    _check_request(request)
    env_in, lib_in = dependency_inputs(deps, request.env_key, request.lib_key)
    prompt = tuple(env_in.ids) + tuple(lib_in.ids) + tuple(request.task_ids)
    ids = list(prompt)
    for candidate in request.candidate_ids:
        ids.extend(candidate)
    engine.sync()
    dev = engine.h2d(engine.host_ids(ids))
    prompt_view = engine.view(dev, 0, len(prompt))
    parts, start = [], len(prompt)
    for candidate in request.candidate_ids:
        parts.append(engine.reference(prompt_view, engine.view(dev, start,
                                                               start + len(candidate))))
        start += len(candidate)
    flat = engine.d2h_bits(engine.join(parts))
    return _split(flat, [len(c) for c in request.candidate_ids])


def bits_to_value(bits: int) -> Optional[Fraction]:
    """The exact value of a 32-bit float given as its bit pattern (an integer
    from 0 to 2**32 - 1); ``None`` for a pattern that is not a finite number."""
    if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits < 1 << 32:
        return None
    value = struct.unpack("<f", struct.pack("<I", bits))[0]
    return Fraction(value) if math.isfinite(value) else None


def max_abs_difference(a: Sequence[Sequence[int]],
                       b: Sequence[Sequence[int]]) -> Optional[Fraction]:
    """The largest absolute difference between two sets of per-token values
    given as bit patterns; ``None`` when the shapes differ or a value is not
    finite."""
    if len(a) != len(b) or any(len(x) != len(y) for x, y in zip(a, b)):
        return None
    worst = Fraction(0)
    for row_a, row_b in zip(a, b):
        for bits_a, bits_b in zip(row_a, row_b):
            value_a, value_b = bits_to_value(bits_a), bits_to_value(bits_b)
            if value_a is None or value_b is None:
                return None
            worst = max(worst, abs(value_a - value_b))
    return worst


def self_test_report(engine: Engine, probe: DecisionInput,
                     deps: Mapping[str, DependencyInput]) -> Dict[str, Any]:
    """Checks of the state hand-over on one request, through the engine
    interface alone. Returns booleans, counts and one exact fraction:

    ``retained_unchanged``: the digests of the dependency states are the same
    before and after the task pass, and those of all three states the same
    after every candidate pass. ``order_independent``: every candidate has
    the same bit patterns when the candidates are scored in menu order and in
    reverse order. ``chunk_equal``: a sentinel chunk of the executor returns
    those bit patterns. ``reference_equal`` and ``max_abs_diff`` ('n/d', or
    ``None`` when a value is not finite): the segmented values against one
    pass per candidate over the whole input; a backend compares
    ``max_abs_diff`` with a tolerance that guards against gross errors only
    (bit identity across layouts is the equality check)."""
    _check_request(probe)
    env_in, lib_in = dependency_inputs(deps, probe.env_key, probe.lib_key)
    ids: List[int] = []
    cuts: List[Tuple[int, int]] = []
    for segment in (env_in.ids, lib_in.ids, probe.task_ids) + tuple(probe.candidate_ids):
        cuts.append((len(ids), len(ids) + len(segment)))
        ids.extend(segment)
    engine.sync()
    dev = engine.h2d(engine.host_ids(ids))
    env_state, _ = engine.extend(engine.empty_state(), engine.view(dev, *cuts[0]),
                                 want_last=False)
    lib_state, _ = engine.extend(env_state, engine.view(dev, *cuts[1]), want_last=False)
    kept = (engine.state_digest(env_state), engine.state_digest(lib_state))
    task_state, last = engine.extend(lib_state, engine.view(dev, *cuts[2]), want_last=True)
    after_task = (engine.state_digest(env_state), engine.state_digest(lib_state))
    task_digest = engine.state_digest(task_state)
    views = [engine.view(dev, a, b) for a, b in cuts[3:]]
    in_order = tuple(engine.d2h_bits(engine.score(task_state, last, view)) for view in views)
    after_candidates = (engine.state_digest(env_state), engine.state_digest(lib_state),
                        engine.state_digest(task_state))
    reverse = tuple(engine.d2h_bits(engine.score(task_state, last, view))
                    for view in reversed(views))[::-1]
    chunk = LayoutExecutor(engine, LayoutSpec("recompute", "none", "off"), deps).sentinel(probe)
    reference = reference_bits(engine, probe, deps)
    worst = max_abs_difference(in_order, reference)
    return {"candidates": len(in_order), "tokens": sum(len(row) for row in in_order),
            "prompt_positions": cuts[2][1],
            "retained_unchanged": after_task == kept and after_candidates == kept + (task_digest,),
            "order_independent": in_order == reverse,
            "chunk_equal": chunk.logprob_bits == in_order,
            "reference_equal": reference == in_order,
            "finite": worst is not None,
            "max_abs_diff": None if worst is None else f"{worst.numerator}/{worst.denominator}"}
