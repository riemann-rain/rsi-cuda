"""A toy engine on a fake clock. Standard library only.

It stands in for a model and a device so that the layout executor, the
session driver and the summary can be run and checked anywhere. Nothing here
is a measurement: every duration, byte count and memory figure is a modelled
cost computed from the constants of the config block ``toy``, and every
record it feeds is labelled simulated.

The toy model. A state is a 32-byte digest and a position count. A pass
folds each id into the digest together with its position (a chained
SHA-256). The value of a token is a negative dyadic number taken from the
digest that folding this token would give; it is exactly representable as a
32-bit float and is returned as its bit pattern. The value of a token
therefore depends on every earlier id and on every earlier position, so a
fault in the way state is handed from pass to pass changes bit patterns.

The toy timeline. There are two times: the host clock and the time at which
the device becomes free. A pass is enqueued when it is called (it starts at
the later of the two times) and the host is charged the launch cost; a
synchronisation and the two transfers move the host clock to the later of
the two. Costs are purely additive (per call, per position, per byte, per
token; there is no constant per chunk), so moving a pass from one chunk to
another moves its cost and changes no total.

The toy memory model. Every live state holds ``state_bytes_per_position``
per position on top of ``weights_bytes``; a state stops counting when nothing
refers to it any more. The reserved figure is the largest amount held up to
that time.
"""

from __future__ import annotations

import hashlib
import struct
import weakref
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .backend import BackendUnavailable, DecisionInput, DependencyInput, ExecutionError
from .schema import SchemaError, sha256_hex, sha256_text

TOY_VERSION = "toy-lm/0.1.0"
TOY_ENCODER = "toy-utf8"
TOY_COST_KEYS: Tuple[str, ...] = (
    "per_call_ns", "per_position_ns", "launch_ns_per_call", "prep_ns_per_token",
    "select_ns_per_token", "h2d_ns_per_byte", "d2h_ns_per_byte", "state_bytes_per_position",
    "weights_bytes", "device_total_bytes")
ID_BYTES = 8            # an id travels to the device as a 64-bit integer
VALUE_BYTES = 4         # a value travels back as a 32-bit pattern
_VALUE_SCALE = 1 << 20  # values are -(k + 1) / 2**20 with 0 <= k < 2**24
_SEED = hashlib.sha256(TOY_VERSION.encode("utf-8")).digest()
_PAIR = struct.Struct(">QQ")
_FLOAT = struct.Struct("<f")
_WORD = struct.Struct("<I")


class _HostIds:
    """An id buffer on the host."""

    __slots__ = ("ids",)

    def __init__(self, ids: Tuple[int, ...]) -> None:
        self.ids = ids


class _DeviceIds:
    """An id buffer on the device, or a part of one."""

    __slots__ = ("ids",)

    def __init__(self, ids: Tuple[int, ...]) -> None:
        self.ids = ids


class _State:
    """Device state after a number of positions. A pass updates the object it
    works on in place; the engine hands out copies, never the object of a
    caller."""

    __slots__ = ("digest", "positions", "__weakref__")

    def __init__(self, digest: bytes, positions: int) -> None:
        self.digest = digest
        self.positions = positions


class _Last:
    """What values the first token of a candidate: the state the task pass ended in."""

    __slots__ = ("digest", "positions")

    def __init__(self, digest: bytes, positions: int) -> None:
        self.digest = digest
        self.positions = positions


class _Values:
    """Per-token values on the device, as bit patterns."""

    __slots__ = ("bits",)

    def __init__(self, bits: Tuple[int, ...]) -> None:
        self.bits = bits


def check_costs(costs: Mapping[str, Any]) -> Dict[str, int]:
    """The constants of the toy cost model: exactly TOY_COST_KEYS, each a
    non-negative integer."""
    if not isinstance(costs, Mapping) or set(costs) != set(TOY_COST_KEYS):
        raise SchemaError(f"the toy costs must be exactly {list(TOY_COST_KEYS)}")
    for name in TOY_COST_KEYS:
        value = costs[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SchemaError(f"toy cost {name} must be a non-negative integer")
    return {name: costs[name] for name in TOY_COST_KEYS}


def _fold(digest: bytes, position: int, token: int) -> bytes:
    return hashlib.sha256(digest + _PAIR.pack(position, token)).digest()


def _bits_of(digest: bytes) -> int:
    value = -(int.from_bytes(digest[:3], "big") + 1) / _VALUE_SCALE
    return _WORD.unpack(_FLOAT.pack(value))[0]


class ToyEngine:
    """The pass-level interface on the fake clock (``backend.Engine``)."""

    kind = "toy"
    number_status = "simulated"
    clock = "fake"

    def __init__(self, costs: Mapping[str, int]) -> None:
        self._costs = check_costs(costs)
        self._host = 0                    # the fake host clock
        self._device_free = 0             # when the device has finished what is queued
        self._counters = {"h2d_bytes": 0, "d2h_bytes": 0, "h2d_calls": 0, "d2h_calls": 0,
                          "forward_calls": 0, "positions": 0}
        self._live: "weakref.WeakSet[_State]" = weakref.WeakSet()
        self._allocated_peak = self._costs["weights_bytes"]
        self._reserved = self._costs["weights_bytes"]
        self._device_allocs = 1           # the weights
        self._ooms = 0

    # ------------------------------------------------------------ clock
    def now_ns(self) -> int:
        return self._host

    def wait_until(self, t_ns: int) -> int:
        if isinstance(t_ns, bool) or not isinstance(t_ns, int) or t_ns < 0:
            raise SchemaError("wait_until needs a non-negative integer time")
        self._host = max(self._host, t_ns)
        return self._host

    def host_work(self, tokens: int) -> None:
        self._host += self._count(tokens) * self._costs["select_ns_per_token"]

    def sync(self) -> None:
        self._host = max(self._host, self._device_free)

    def mark(self) -> int:
        """The device-timeline position behind everything that is queued."""
        return max(self._host, self._device_free)

    def span_ns(self, start: Any, end: Any) -> Optional[int]:
        if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) \
                or not isinstance(end, int) or end < start:
            raise ExecutionError("state_fault")
        return end - start

    # ------------------------------------------------------------ transfers
    def host_ids(self, ids: Sequence[int]) -> Any:
        ids = tuple(ids)
        for token in ids:
            if isinstance(token, bool) or not isinstance(token, int) or not 0 <= token < 1 << 63:
                raise SchemaError("a token id must be a non-negative integer below 2**63")
        self._host += len(ids) * self._costs["prep_ns_per_token"]
        return _HostIds(ids)

    def h2d(self, host: Any) -> Any:
        if not isinstance(host, _HostIds):
            raise ExecutionError("state_fault")
        nbytes = len(host.ids) * ID_BYTES
        self._host = max(self._host, self._device_free) + nbytes * self._costs["h2d_ns_per_byte"]
        self._device_free = self._host
        self._counters["h2d_bytes"] += nbytes
        self._counters["h2d_calls"] += 1
        return _DeviceIds(host.ids)

    def view(self, dev_ids: Any, start: int, stop: int) -> Any:
        if not isinstance(dev_ids, _DeviceIds) or not 0 <= start <= stop <= len(dev_ids.ids):
            raise ExecutionError("state_fault")
        return _DeviceIds(dev_ids.ids[start:stop])

    def d2h_bits(self, dev_values: Any) -> Tuple[int, ...]:
        if not isinstance(dev_values, _Values):
            raise ExecutionError("state_fault")
        nbytes = len(dev_values.bits) * VALUE_BYTES
        self._host = max(self._host, self._device_free) + nbytes * self._costs["d2h_ns_per_byte"]
        self._device_free = self._host
        self._counters["d2h_bytes"] += nbytes
        self._counters["d2h_calls"] += 1
        return dev_values.bits

    # ------------------------------------------------------------ passes
    def empty_state(self) -> Any:
        return self._new_state(_SEED, 0)

    def extend(self, state: Any, dev_ids: Any, *, want_last: bool) -> Tuple[Any, Any]:
        self._check(state, _State)
        self._check(dev_ids, _DeviceIds)
        self._enqueue(len(dev_ids.ids))
        work = self._new_state(state.digest, state.positions)
        for token in dev_ids.ids:
            self._advance(work, token)
        self._account()
        return work, (_Last(work.digest, work.positions) if want_last else None)

    def score(self, state: Any, last: Any, dev_candidate_ids: Any) -> Any:
        self._check(state, _State)
        self._check(last, _Last)
        self._check(dev_candidate_ids, _DeviceIds)
        ids = dev_candidate_ids.ids
        if not ids:
            raise ExecutionError("state_fault")
        bits = [_bits_of(_fold(last.digest, last.positions, ids[0]))]
        if len(ids) > 1:
            self._enqueue(len(ids) - 1)
            work = self._new_state(state.digest, state.positions)
            for index in range(1, len(ids)):
                self._advance(work, ids[index - 1])
                bits.append(_bits_of(_fold(work.digest, work.positions, ids[index])))
            self._account()
        return _Values(tuple(bits))

    def reference(self, dev_prompt_ids: Any, dev_candidate_ids: Any) -> Any:
        self._check(dev_prompt_ids, _DeviceIds)
        self._check(dev_candidate_ids, _DeviceIds)
        ids = dev_candidate_ids.ids
        if not ids or not dev_prompt_ids.ids:
            raise ExecutionError("state_fault")
        self._enqueue(len(dev_prompt_ids.ids) + len(ids) - 1)
        work = self._new_state(_SEED, 0)
        for token in dev_prompt_ids.ids:
            self._advance(work, token)
        bits = []
        for index, token in enumerate(ids):
            bits.append(_bits_of(_fold(work.digest, work.positions, token)))
            if index + 1 < len(ids):
                self._advance(work, token)
        self._account()
        return _Values(tuple(bits))

    def join(self, parts: Sequence[Any]) -> Any:
        bits: List[int] = []
        for part in parts:
            self._check(part, _Values)
            bits.extend(part.bits)
        return _Values(tuple(bits))

    # ------------------------------------------------------------ state facts
    def state_positions(self, state: Any) -> int:
        self._check(state, _State)
        return state.positions

    def state_bytes(self, state: Any) -> int:
        self._check(state, _State)
        return state.positions * self._costs["state_bytes_per_position"]

    def state_digest(self, state: Any) -> str:
        self._check(state, _State)
        self.sync()
        return hashlib.sha256(state.digest + _PAIR.pack(state.positions, 0)).hexdigest()

    # ------------------------------------------------------------ counters
    def counters(self) -> Dict[str, int]:
        return dict(self._counters)

    def memory(self) -> Dict[str, Optional[int]]:
        total = self._costs["device_total_bytes"]
        return {"allocated_bytes": self._allocated(), "allocated_peak_bytes": self._allocated_peak,
                "reserved_bytes": self._reserved, "device_free_bytes": max(0, total - self._reserved),
                "device_total_bytes": total, "num_device_alloc": self._device_allocs,
                "num_alloc_retries": 0, "num_ooms": self._ooms, "num_sync_all_streams": 0}

    def reset_peaks(self) -> None:
        self._allocated_peak = self._allocated()

    def host_sentinel_ns(self) -> Optional[int]:
        return None

    def sensors(self) -> Optional[Dict[str, Optional[int]]]:
        return None

    # ------------------------------------------------------------ internals
    @staticmethod
    def _check(obj: Any, kind: type) -> None:
        if type(obj) is not kind:
            raise ExecutionError("state_fault")

    @staticmethod
    def _count(tokens: int) -> int:
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise SchemaError("a token count must be a non-negative integer")
        return tokens

    def _enqueue(self, positions: int) -> None:
        """Queue one pass: it starts when the device is free and the host has
        reached this call; the host pays the launch cost and goes on."""
        start = max(self._host, self._device_free)
        self._device_free = start + self._costs["per_call_ns"] \
            + positions * self._costs["per_position_ns"]
        self._host += self._costs["launch_ns_per_call"]
        self._counters["forward_calls"] += 1
        self._counters["positions"] += positions

    def _new_state(self, digest: bytes, positions: int) -> _State:
        state = _State(digest, positions)
        self._live.add(state)
        return state

    @staticmethod
    def _advance(state: _State, token: int) -> None:
        """Fold one id into a state, in place."""
        state.digest = _fold(state.digest, state.positions, token)
        state.positions += 1

    def _allocated(self) -> int:
        positions = sum(state.positions for state in self._live)
        return self._costs["weights_bytes"] + positions * self._costs["state_bytes_per_position"]

    def _account(self) -> None:
        """Book the memory held at the end of a pass."""
        held = self._allocated()
        if held > self._costs["device_total_bytes"]:
            self._ooms += 1
            raise ExecutionError("device_memory")
        self._allocated_peak = max(self._allocated_peak, held)
        if held > self._reserved:
            self._reserved = held
            self._device_allocs += 1


def _simulated(value: Optional[int], unit: str) -> Dict[str, Any]:
    return {"value": value, "unit": unit, "status": "simulated"}


class ToyBackend:
    """The session-level interface of the toy engine (``backend.Backend``).

    ``inventory`` replaces the synthetic inventory record; it is plain data
    that the driver keeps with the other host facts."""

    kind = "toy"
    number_status = "simulated"
    device_class = "toy"

    def __init__(self, costs: Mapping[str, int], *,
                 inventory: Optional[Mapping[str, Any]] = None) -> None:
        self._costs = check_costs(costs)
        self._inventory = None if inventory is None else dict(inventory)
        self._engine: Optional[ToyEngine] = None

    def start(self) -> None:
        if self._engine is None:
            self._engine = ToyEngine(self._costs)

    def encode(self, text: str) -> List[int]:
        if not isinstance(text, str):
            raise SchemaError("encode needs a string")
        return list(text.encode("utf-8"))

    def prepend_ids(self) -> List[int]:
        return []

    def max_positions(self) -> Optional[int]:
        return None

    def model_record(self) -> Dict[str, Any]:
        version = sha256_text(TOY_VERSION)
        return {"kind": "toy", "sampling": None, "decoding": "argmax_mean_logprob_over_menu",
                "format": "none", "trust_remote_code": False, "files_digest": sha256_hex({}),
                "weights_sha256": version, "tokenizer_sha256": sha256_text(TOY_ENCODER),
                "config_sha256": version, "dtype": "float32", "param_count": 0}

    def stack_record(self) -> Dict[str, Any]:
        return {"adapter": TOY_VERSION, "encoder": TOY_ENCODER, "clock": "fake",
                "number_status": "simulated", "libraries": {}, "cost_model": "additive"}

    def inventory(self) -> Dict[str, Any]:
        if self._inventory is not None:
            return dict(self._inventory)
        return {"kind": "simulated", "class": "toy", "count": 1,
                "devices": [{"index": 0, "name": "toy-device",
                             "total_bytes": self._costs["device_total_bytes"]}]}

    def setup_record(self) -> Dict[str, Any]:
        return {"status": "simulated", "scope": "setup",
                "components": {name: _simulated(0, "ns") for name in (
                    "hash_model_files_ns", "import_libraries_ns", "read_weights_ns",
                    "place_weights_ns")},
                "weights_bytes": _simulated(self._costs["weights_bytes"], "bytes"),
                "clock_step_ns": _simulated(1, "ns"),
                "memory_guard": {"status": "simulated", "applied": False},
                "deterministic_warnings": 0}

    def engine(self) -> ToyEngine:
        if self._engine is None:
            raise SchemaError("the backend is not started")
        return self._engine

    def self_test(self, probe: DecisionInput,
                  deps: Mapping[str, DependencyInput]) -> Dict[str, Any]:
        """The hand-over checks on a private engine (the clock and the
        counters of the session's engine are not moved). The segmented bit
        patterns must equal the reference exactly; a failed check raises
        BackendUnavailable with the code ``adapter_selftest`` and the record
        as its attribute ``record``."""
        from .executor import self_test_report
        record = self_test_report(ToyEngine(self._costs), probe, deps)
        record.update({"status": "simulated", "tolerance": "0/1", "accepted_state_kind": True,
                       "version_counters": "not_applicable", "deterministic_warnings": 0})
        record["passed"] = all(record[name] for name in (
            "retained_unchanged", "order_independent", "chunk_equal", "reference_equal"))
        if not record["passed"]:
            error = BackendUnavailable("adapter_selftest")
            error.record = record
            raise error
        return record

    def floors(self) -> Dict[str, Any]:
        costs = self._costs
        one_pass = max(costs["per_call_ns"] + costs["per_position_ns"],
                       costs["launch_ns_per_call"])
        return {"status": "simulated", "repetitions": 0,
                "sync_ns": {"median": 0, "max": 0},
                "kernel_sync_ns": {"median": 0, "max": 0},
                "one_token_pass_ns": {"median": one_pass, "max": one_pass}}

    def sync_check(self, probe: DecisionInput,
                   deps: Mapping[str, DependencyInput]) -> Dict[str, Any]:
        return {"status": "simulated", "mode": "not_applicable", "warnings": 0,
                "declared_warnings": 0, "undeclared_warnings": 0}

    def storage_read_bytes(self) -> int:
        return 0

    def close(self) -> Dict[str, Any]:
        return {"status": "simulated", "model_files_unchanged": True, "changed": [],
                "rehashed": False}
