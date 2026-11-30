"""Interface types of the physical layer. Standard library only.

Shared by the layout executor, the execution backends and the session driver:

* the reason codes and the two error types;
* the inputs and the result of one chunk (one unit of device work: a
  decision, a prefetch or a sentinel);
* ``Engine``, the pass-level interface that the layout executor drives, and
  ``Backend``, the session-level interface that the driver uses;
* ``make_backend``, which picks a backend by name.

A chunk is described by token ids, keys, counts and words of fixed
vocabularies. No type in this module has a field for prompt or candidate
text, and no error keeps the message of another exception. The optional
libraries are never imported here: ``make_backend`` imports the module of the
chosen backend inside the function, and that module imports them inside its
own functions.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

# Reasons for which nothing can be measured (exit code 3).
UNAVAILABLE_CODES: Tuple[str, ...] = (
    "backend_missing", "device_unavailable", "stack_unsupported", "clock_too_coarse",
    "environment_refused", "model_config_missing", "model_placeholder", "model_missing",
    "model_changed", "model_unexpected_file", "model_refused", "model_remote_code",
    "device_memory", "adapter_selftest", "workload_ceiling")
# Failures after measurement began (exit code 1).
EXECUTION_CODES: Tuple[str, ...] = ("device_memory", "device_error", "state_fault",
                                    "model_changed")


class BackendUnavailable(RuntimeError):
    """Nothing can be measured (exit 3). str() is the code alone.

    ``code`` is one of UNAVAILABLE_CODES; anything else is a ValueError whose
    message does not repeat the value. A printed traceback of this error does
    not show the exception that was being handled when it was raised."""

    def __init__(self, code: str) -> None:
        if not isinstance(code, str) or code not in UNAVAILABLE_CODES:
            raise ValueError("the reason code is not one of UNAVAILABLE_CODES")
        super().__init__(code)
        self.code: str = code
        self.__suppress_context__ = True


class ExecutionError(RuntimeError):
    """A failure after measurement began (exit 1). str() is 'code (ExceptionClass)';
    the message of the original exception is never kept.

    ``code`` is one of EXECUTION_CODES. ``cause`` is the class name of the
    exception that was converted, or empty (str() is then the code alone). A
    cause that is not a plain identifier is a ValueError whose message does
    not repeat the value, so no path and no figure from another message can
    travel in this error. A printed traceback of this error does not show the
    exception that was being handled when it was raised."""

    def __init__(self, code: str, cause: str = "") -> None:
        if not isinstance(code, str) or code not in EXECUTION_CODES:
            raise ValueError("the reason code is not one of EXECUTION_CODES")
        if not isinstance(cause, str) or (cause and not cause.isidentifier()):
            raise ValueError("the cause must be an exception class name or empty")
        super().__init__(f"{code} ({cause})" if cause else code)
        self.code: str = code
        self.cause: str = cause
        self.__suppress_context__ = True


@dataclass(frozen=True)
class DependencyInput:
    """A dependency segment: ids whose device state does not depend on the
    content of a request."""

    key: str                       # sha256 of the id sequence up to the end of this segment
    kind: str                      # "env" | "lib"
    parent: Optional[str]          # key it extends; None for "env"
    ids: Tuple[int, ...]           # ids of this segment only


@dataclass(frozen=True)
class DecisionInput:
    """The token ids of one request and the keys of the two dependencies it needs."""

    request_id: str
    env_key: str
    lib_key: str
    task_ids: Tuple[int, ...]
    candidate_ids: Tuple[Tuple[int, ...], ...]      # every candidate has at least one id


@dataclass(frozen=True)
class ChunkResult:
    """What one chunk returns: bit patterns, clock readings and counters.

    The four intervals partition ``end_ns - start_ns`` exactly. The harness
    appends the selection interval of a decision, which runs on the host
    after ``end_ns``."""

    kind: str                                       # "decision" | "prefetch" | "sentinel"
    request_id: Optional[str]
    logprob_bits: Tuple[Tuple[int, ...], ...]       # per candidate, per token; () for a prefetch
    start_ns: int                                   # t0
    end_ns: int                                     # t4; the harness adds the selection
    pre_sync_ns: int
    prep_ns: int
    launch_ns: int
    wait_ns: int
    device_span_ns: Optional[int]
    dep_span_ns: Optional[int]
    h2d_bytes: int
    d2h_bytes: int
    h2d_calls: int
    d2h_calls: int
    forward_calls: int
    positions: int
    deps: Tuple[Tuple[str, str], ...]               # (kind, "cold" | "hot" | "prefetch")
    state_bytes: int                                # retained bytes after the chunk


class Engine(Protocol):
    """The pass-level interface of a backend; the layout executor is its only caller.

    Every engine keeps these rules:

    * ``extend`` and ``score`` never write to ``state``. ``extend`` returns a
      new state whose position count is larger by the number of ids, and
      ``last``: whatever ``score`` needs to value the first token of a
      candidate. ``last`` is ``None`` when ``want_last`` is false.
    * ``score`` returns a device object that holds one 32-bit value per
      candidate token, in order. For a candidate of one token it runs no pass.
    * ``reference`` values the candidate in one pass from the empty state
      (self-test only).
    * A host object given where a device object is expected raises
      ``ExecutionError`` with the code ``state_fault``.
    * Only ``h2d`` and ``d2h_bits`` cross the boundary between host and
      device; only ``sync`` and ``d2h_bits`` wait for the device.
    """

    kind: str                                       # schema.BACKEND_KINDS
    number_status: str                              # "simulated" | "measured"
    clock: str                                      # "fake" | "perf_counter_ns"

    def now_ns(self) -> int: ...
    def wait_until(self, t_ns: int) -> int: ...     # returns now_ns() afterwards
    def host_work(self, tokens: int) -> None: ...   # toy: advance the fake clock; torch: nothing
    def sync(self) -> None: ...
    def mark(self) -> Any: ...                      # device-timeline marker, no synchronisation
    def span_ns(self, start: Any, end: Any) -> Optional[int]: ...   # call after a sync
    def host_ids(self, ids: Sequence[int]) -> Any: ...
    def h2d(self, host: Any) -> Any: ...            # the counted host-to-device transfer
    def view(self, dev_ids: Any, start: int, stop: int) -> Any: ...  # no copy
    def empty_state(self) -> Any: ...
    def extend(self, state: Any, dev_ids: Any, *, want_last: bool) -> Tuple[Any, Any]: ...
    def score(self, state: Any, last: Any, dev_candidate_ids: Any) -> Any: ...
    def reference(self, dev_prompt_ids: Any, dev_candidate_ids: Any) -> Any: ...
    def join(self, parts: Sequence[Any]) -> Any: ...
    def d2h_bits(self, dev_values: Any) -> Tuple[int, ...]: ...      # counted, blocking
    def state_positions(self, state: Any) -> int: ...
    def state_bytes(self, state: Any) -> int: ...
    def state_digest(self, state: Any) -> str: ...  # self-test only; synchronises
    def counters(self) -> Dict[str, int]: ...       # cumulative: h2d_bytes, d2h_bytes,
                                                    # h2d_calls, d2h_calls, forward_calls, positions
    def memory(self) -> Dict[str, Optional[int]]: ...   # keys resource.MEMORY_KEYS
    def reset_peaks(self) -> None: ...
    def host_sentinel_ns(self) -> Optional[int]: ...
    def sensors(self) -> Optional[Dict[str, Optional[int]]]: ...


class Backend(Protocol):
    """The session-level interface of a backend; the session driver is its caller.

    ``start`` is the first call that may import an optional library or touch
    a device. The three records are plain data without a path: the model
    record and the stack record enter digests, the inventory is kept apart
    with the other host facts."""

    kind: str                                       # "toy" | "torch_cpu" | "torch_cuda"
    number_status: str
    device_class: str                               # "toy" | "cpu" | "cuda"

    def start(self) -> None: ...                    # raises BackendUnavailable
    def encode(self, text: str) -> List[int]: ...
    def prepend_ids(self) -> List[int]: ...
    def max_positions(self) -> Optional[int]: ...
    def model_record(self) -> Dict[str, Any]: ...   # path-free, digests; manifest.model
    def stack_record(self) -> Dict[str, Any]: ...   # path-free; host.json, digest in manifest
    def inventory(self) -> Dict[str, Any]: ...      # host facts; host.json only
    def setup_record(self) -> Dict[str, Any]: ...   # setup components with a status each
    def engine(self) -> Engine: ...
    def self_test(self, probe: DecisionInput,
                  deps: Mapping[str, DependencyInput]) -> Dict[str, Any]: ...
    def floors(self) -> Dict[str, Any]: ...
    def sync_check(self, probe: DecisionInput,
                   deps: Mapping[str, DependencyInput]) -> Dict[str, Any]: ...
    def storage_read_bytes(self) -> int: ...
    def close(self) -> Dict[str, Any]: ...          # {"model_files_unchanged": bool, ...}


def make_backend(kind: str, *, device: str = "cuda", model_config: Optional[Path] = None,
                 execution: Mapping[str, Any], budget: Mapping[str, Any],
                 toy: Mapping[str, Any], repo_root: Path) -> Backend:
    """kind 'toy' -> toy_backend.ToyBackend; kind 'torch' -> torch_backend.TorchBackend,
    imported inside this function. Nothing optional is imported for 'toy'.

    'toy' builds ``ToyBackend(toy)`` and ignores the other arguments. 'torch'
    needs ``device`` 'cuda' or 'cpu' and a model pin file: when
    ``model_config`` is None or names no file, BackendUnavailable with the
    code ``model_config_missing`` is raised before any other module is
    imported; otherwise the pin is read with ``modelpin.load_model_pin`` and
    ``TorchBackend(pin, device=..., execution=..., budget=..., repo_root=...)``
    is returned. The returned backend is not started. Any other ``kind`` or
    ``device`` is a ValueError."""
    if kind == "toy":
        from .toy_backend import ToyBackend
        return ToyBackend(toy)
    if kind != "torch":
        raise ValueError("the backend kind must be 'toy' or 'torch'")
    if device not in ("cuda", "cpu"):
        raise ValueError("the device must be 'cuda' or 'cpu'")
    if model_config is None or not Path(model_config).is_file():
        raise BackendUnavailable("model_config_missing")
    from .modelpin import load_model_pin
    from .torch_backend import TorchBackend
    return TorchBackend(load_model_pin(Path(model_config)), device=device, execution=execution,
                        budget=budget, repo_root=Path(repo_root))
