"""The torch engine: a frozen local causal language model that scores token ids.

This is the only module that imports the optional libraries (``torch``,
``transformers``, ``tokenizers``, ``safetensors``, ``huggingface_hub``), and
it imports them inside functions only: the module itself imports with the
standard library alone.

What the engine does. It computes, for candidate token ids that follow
prompt token ids, the logarithm of the probability of every candidate token,
and returns these 32-bit values as bit patterns. It never samples and never
produces text: the model is called for its logits and for nothing else.

How the model is held.

* The model directory is verified against its pin with the standard library
  before any optional library is imported (``rsi/modelpin.py``).
* The libraries are imported with their offline switches set. Weights are
  read from safetensors files without memory mapping, with code from the
  model directory switched off, and are moved to the device in one step.
* The module runs in evaluation mode, in inference mode, without gradients,
  with the attention kernel pinned.
* A retained state is an immutable tuple of per-layer (keys, values) tensors.
  Every pass builds a new cache object over those tensors and reads the
  grown tensors out of the returned cache into a new tuple; the library
  grows a layer by concatenation, which leaves the tensors of the old tuple
  as they were. The self-test checks that with digests of their bytes.

Host and device. Only ``_h2d`` and ``_d2h`` copy between host and device, and
only ``_place_model`` moves the model. Every exception that comes out of the
optional libraries is converted at this boundary into a fixed reason code and
the class name of the exception; its message, which can hold local
directories or memory figures, is dropped.

Numbers read here (clock intervals, device spans, byte counts, memory
figures) are measurements of one machine in one session. None of them is
written into this file, and none is a reference value.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import os
import time
import types
import warnings
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from .backend import BackendUnavailable, DecisionInput, DependencyInput, ExecutionError
from .modelpin import ModelPin, changed_since, config_value, stat_snapshot, verify_model_dir
from .resource import MEMORY_KEYS, LayoutSpec
from .schema import SchemaError, sha256_hex, sha256_text

ADAPTER_VERSION = "torch-adapter/0.1.0"
SUPPORTED_MAJORS: Dict[str, Tuple[int, ...]] = {"torch": (2,), "transformers": (5,),
                                                "tokenizers": (0,), "safetensors": (0,)}
# Set in the process environment before the first optional import: the offline
# switches of the hub client, no tokenizer thread pool, and the workspace
# setting that the deterministic mode of the device runtime asks for.
OFFLINE_ENV: Tuple[Tuple[str, str], ...] = (
    ("HF_HUB_OFFLINE", "1"), ("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1"),
    ("HF_HUB_DISABLE_TELEMETRY", "1"), ("TOKENIZERS_PARALLELISM", "false"),
    ("CUBLAS_WORKSPACE_CONFIG", ":4096:8"))
SYNCHRONOUS_LAUNCH_ENV = "CUDA_LAUNCH_BLOCKING"
EXECUTION_KEYS: Tuple[str, ...] = ("dtype", "attention", "deterministic", "candidate_mode",
                                   "weights_mmap", "num_threads", "device_index",
                                   "selftest_tolerance")
BUDGET_KEYS: Tuple[str, ...] = ("device_fraction_of_free", "min_cap_over_weights",
                                "min_free_bytes")
ATTENTION_KINDS: Tuple[str, ...] = ("sdpa_math", "eager")
MAX_CANDIDATE_GROUP = 4
MAX_CLOCK_STEP_NS = 1000
FLOOR_REPETITIONS = 50
HOST_SENTINEL_ITERATIONS = 20000
_SPIN_NS = 2_000_000
_DOUBLE_ENCODER = "utf8-bytes"


def _major(version: str) -> Optional[int]:
    head = version.split(".", 1)[0]
    return int(head) if head.isdigit() else None


def _deps(adapter: bool = True) -> Any:
    """Import the optional libraries and return them as one namespace.

    Sets the variables of OFFLINE_ENV first. With ``adapter`` false only
    ``torch`` is imported (enough for an engine over a model object that the
    caller built). Refusals: ``environment_refused`` when the synchronous
    launch mode of the device runtime is set or the hub client does not
    report offline mode; ``backend_missing`` when a library cannot be
    imported; ``stack_unsupported`` for a major version the adapter does not
    support."""
    if os.environ.get(SYNCHRONOUS_LAUNCH_ENV, "") not in ("", "0"):
        raise BackendUnavailable("environment_refused")
    for name, value in OFFLINE_ENV:
        os.environ[name] = value
    libs = types.SimpleNamespace(torch=None, transformers=None, tokenizers=None,
                                 safetensors=None, hub=None, versions={})
    try:
        import torch
        libs.torch = torch
        if adapter:
            import huggingface_hub
            import safetensors
            import tokenizers
            import transformers
            libs.hub, libs.safetensors = huggingface_hub, safetensors
            libs.tokenizers, libs.transformers = tokenizers, transformers
    except (ImportError, OSError):
        raise BackendUnavailable("backend_missing") from None
    for name, majors in SUPPORTED_MAJORS.items():
        module = getattr(libs, name)
        if module is None:
            continue
        libs.versions[name] = str(getattr(module, "__version__", ""))
        if _major(libs.versions[name]) not in majors:
            raise BackendUnavailable("stack_unsupported")
    if adapter:
        libs.versions["huggingface_hub"] = str(getattr(libs.hub, "__version__", ""))
        if not getattr(getattr(libs.hub, "constants", None), "HF_HUB_OFFLINE", False):
            raise BackendUnavailable("environment_refused")
    return libs


def observed_clock_step_ns(samples: int = 200) -> int:
    """The smallest step seen between two different readings of the host clock."""
    best = 0
    for _ in range(samples):
        first = time.perf_counter_ns()
        second = time.perf_counter_ns()
        while second == first:
            second = time.perf_counter_ns()
        if best == 0 or second - first < best:
            best = second - first
    return best


def _fraction(value: Any, name: str) -> Fraction:
    if not isinstance(value, str) or value.count("/") != 1 \
            or not all(part.isdigit() for part in value.split("/")) or value.endswith("/0"):
        raise SchemaError(f"{name} must be an exact fraction written 'n/d'")
    numerator, denominator = value.split("/")
    if int(denominator) == 0:
        raise SchemaError(f"{name} must be an exact fraction written 'n/d'")
    return Fraction(int(numerator), int(denominator))


def check_execution(execution: Mapping[str, Any]) -> Dict[str, Any]:
    """The held-fixed execution settings: exactly EXECUTION_KEYS with the
    accepted values. A reserved value is a NotImplementedError."""
    if not isinstance(execution, Mapping) or set(execution) != set(EXECUTION_KEYS):
        raise SchemaError(f"execution must be exactly {list(EXECUTION_KEYS)}")
    if execution["candidate_mode"] == "batch":
        raise NotImplementedError("candidate_mode batch is an extension point reserved for a "
                                  "later stage")
    if execution["dtype"] != "float16" or execution["attention"] not in ATTENTION_KINDS \
            or execution["deterministic"] != "warn" or execution["candidate_mode"] != "single" \
            or execution["weights_mmap"] is not False:
        raise SchemaError("execution accepts dtype float16, attention sdpa_math or eager, "
                          "deterministic warn, candidate_mode single and weights_mmap false")
    for name, low in (("num_threads", 1), ("device_index", 0)):
        value = execution[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            raise SchemaError(f"execution.{name} must be an integer from {low} up")
    _fraction(execution["selftest_tolerance"], "execution.selftest_tolerance")
    return dict(execution)


def check_budget(budget: Mapping[str, Any]) -> Dict[str, Any]:
    """The device memory budget: exactly BUDGET_KEYS."""
    if not isinstance(budget, Mapping) or set(budget) != set(BUDGET_KEYS):
        raise SchemaError(f"budget must be exactly {list(BUDGET_KEYS)}")
    share = _fraction(budget["device_fraction_of_free"], "budget.device_fraction_of_free")
    ratio = _fraction(budget["min_cap_over_weights"], "budget.min_cap_over_weights")
    floor = budget["min_free_bytes"]
    if not 0 < share <= 1 or ratio < 1 or isinstance(floor, bool) or not isinstance(floor, int) \
            or floor < 0:
        raise SchemaError("budget needs a share of free memory in (0, 1], a ratio of at least "
                          "1 and a non-negative min_free_bytes")
    return dict(budget)


@contextlib.contextmanager
def _refusing(code: str, *, call_forms: bool = False) -> Iterator[None]:
    """Before measurement: turn any other exception into a refusal with a
    fixed code. Exhausted device memory is always ``device_memory``; with
    ``call_forms``, an error of the kind a changed call form gives (an
    unknown argument or attribute) is ``stack_unsupported``."""
    try:
        yield
        return
    except (BackendUnavailable, NotImplementedError, SchemaError):
        raise
    except ExecutionError as exc:
        name, memory = exc.cause, exc.code == "device_memory"
    except Exception as exc:
        name = type(exc).__name__
        memory = name == "OutOfMemoryError"
    if memory:
        raise BackendUnavailable("device_memory")
    if call_forms and name in ("TypeError", "AttributeError"):
        raise BackendUnavailable("stack_unsupported")
    raise BackendUnavailable(code)


def _guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """After measurement began: turn an exception of the optional libraries
    into an ExecutionError that keeps the class name and drops the message."""
    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except (ExecutionError, BackendUnavailable):
            raise
        except Exception as exc:
            name = type(exc).__name__
            code = "device_memory" if name == "OutOfMemoryError" else "device_error"
            raise ExecutionError(code, name if name.isidentifier() else "") from None
    return wrapper


class _HostIds:
    """An id buffer in pageable host memory."""

    __slots__ = ("tensor",)

    def __init__(self, tensor: Any) -> None:
        self.tensor = tensor


class _DeviceIds:
    """An id buffer on the device, or a slice of one."""

    __slots__ = ("tensor",)

    def __init__(self, tensor: Any) -> None:
        self.tensor = tensor


class _State:
    """An immutable key/value state: per-layer (keys, values) and a position count."""

    __slots__ = ("pairs", "positions")

    def __init__(self, pairs: Optional[Tuple[Tuple[Any, Any], ...]], positions: int) -> None:
        self.pairs = pairs
        self.positions = positions


class _Last:
    """The log-probabilities of the token that follows a pass."""

    __slots__ = ("tensor",)

    def __init__(self, tensor: Any) -> None:
        self.tensor = tensor


class _Values:
    """32-bit per-token values on the device."""

    __slots__ = ("tensor",)

    def __init__(self, tensor: Any) -> None:
        self.tensor = tensor


class LibraryModel:
    """The one place for every call whose form depends on the version of the
    libraries: loading the weights, one pass with a key/value state, and the
    kind of cache that is accepted.

    Call forms, as resolved for the major versions of SUPPORTED_MAJORS:
    the loader takes ``dtype``, ``attn_implementation``, ``disable_mmap`` and
    ``output_loading_info``; a pass takes ``cache`` and returns ``.cache``,
    a list of layers with ``.keys`` and ``.values``; a cache is built from
    per-layer (keys, values) pairs as its first argument; ``logits_to_keep``
    limits the logits to the last positions. No attention mask is passed: an
    input without padding needs none, and the library reads a given mask on
    the device, which would make every pass wait for the device."""

    def __init__(self, libs: Any, model_dir: Path, *, dtype: str, attention: str) -> None:
        self._libs = libs
        self._model_dir = Path(model_dir)
        self._dtype = dtype
        self._attention = attention
        self.module: Any = None
        self.accepted: Optional[bool] = None    # the returned cache is of the accepted kind
        self._cache_class: Any = None
        self._layer_class: Any = None
        self._kernel: Any = None
        self._math: Any = None

    def call_forms(self) -> Dict[str, str]:
        return {"load": "from_pretrained(local_files_only, use_safetensors, token=False, "
                        "trust_remote_code=False, dtype, attn_implementation, disable_mmap, "
                        "output_loading_info)",
                "pass": "forward(input_ids, cache, use_cache, logits_to_keep), no mask",
                "state": "DynamicCache(pairs, config) over DynamicLayer",
                "kernel": "sdpa_kernel(MATH)" if self._attention == "sdpa_math" else "eager",
                "tokenizer": "Tokenizer.from_file, encode(add_special_tokens=False)"}

    def load(self) -> None:
        """Read the weights on the host. Refuses (``model_refused``) weights
        that do not fit the module exactly."""
        torch, transformers = self._libs.torch, self._libs.transformers
        transformers.utils.logging.disable_progress_bar()
        cache_utils = transformers.cache_utils
        self._cache_class, self._layer_class = cache_utils.DynamicCache, cache_utils.DynamicLayer
        if self._attention == "sdpa_math":
            self._kernel = torch.nn.attention.sdpa_kernel
            self._math = torch.nn.attention.SDPBackend.MATH
        module, info = transformers.AutoModelForCausalLM.from_pretrained(
            str(self._model_dir), local_files_only=True, use_safetensors=True, token=False,
            trust_remote_code=False, dtype=getattr(torch, self._dtype),
            attn_implementation="sdpa" if self._attention == "sdpa_math" else "eager",
            disable_mmap=True, output_loading_info=True)
        if any(info.get(name) for name in ("missing_keys", "unexpected_keys", "mismatched_keys",
                                            "error_msgs")):
            raise BackendUnavailable("model_refused")
        module.train(False)
        module.requires_grad_(False)
        if any(parameter.dtype != getattr(torch, self._dtype)
               for parameter in module.parameters()):
            raise BackendUnavailable("model_refused")
        self.module = module

    def tokenizer(self) -> Any:
        return self._libs.tokenizers.Tokenizer.from_file(str(self._model_dir / "tokenizer.json"))

    def run(self, input_ids: Any, state: Optional[Tuple[Tuple[Any, Any], ...]], *,
            logits_to_keep: int) -> Tuple[Any, Tuple[Tuple[Any, Any], ...]]:
        """One pass. ``input_ids``: [batch, n] on the device; ``state``: per-layer
        (keys, values) or ``None``. Returns the logits of the last
        ``logits_to_keep`` positions and the new state; the tensors of
        ``state`` are not written."""
        config = self.module.config
        cache = self._cache_class(config=config) if state is None \
            else self._cache_class(state, config=config)
        if self._kernel is None:
            out = self.module(input_ids=input_ids, cache=cache, use_cache=True,
                              logits_to_keep=logits_to_keep)
        else:
            with self._kernel(self._math):
                out = self.module(input_ids=input_ids, cache=cache, use_cache=True,
                                  logits_to_keep=logits_to_keep)
        returned = out.cache
        if self.accepted is None:
            self.accepted = type(returned) is self._cache_class and bool(returned.layers) \
                and all(type(layer) is self._layer_class for layer in returned.layers)
        return out.logits, tuple((layer.keys, layer.values) for layer in returned.layers)

    def dims(self) -> Dict[str, int]:
        config = self.module.config
        return {"layers": int(getattr(config, "num_hidden_layers", 0) or 0),
                "vocabulary": int(getattr(config, "vocab_size", 0) or 0),
                "max_positions": int(getattr(config, "max_position_embeddings", 0) or 0)}


class TorchEngine:
    """The pass-level interface on a device or on the host (``backend.Engine``).

    ``model`` is an object with ``run(input_ids, state, *, logits_to_keep)``
    and ``dims()``: the library adapter above, or a model object built by the
    caller."""

    number_status = "measured"
    clock = "perf_counter_ns"

    def __init__(self, libs: Any, model: Any, device: Any, execution: Mapping[str, Any]) -> None:
        self._torch = libs.torch
        self._model = model
        self._device = device
        self._execution = dict(execution)
        self._on_device = device.type == "cuda"
        self.kind = "torch_cuda" if self._on_device else "torch_cpu"
        self._origin = time.perf_counter_ns()
        self._counters = {"h2d_bytes": 0, "d2h_bytes": 0, "h2d_calls": 0, "d2h_calls": 0,
                          "forward_calls": 0, "positions": 0}
        self._sensors_readable: Optional[bool] = None

    # ------------------------------------------------------------ clock
    def now_ns(self) -> int:
        return time.perf_counter_ns() - self._origin

    def wait_until(self, t_ns: int) -> int:
        remaining = t_ns - self.now_ns()
        if remaining > _SPIN_NS:
            time.sleep((remaining - _SPIN_NS) / 1_000_000_000)
        while self.now_ns() < t_ns:
            pass
        return self.now_ns()

    def host_work(self, tokens: int) -> None:
        return None

    @_guarded
    def sync(self) -> None:
        if self._on_device:
            self._torch.cuda.synchronize(self._device)

    @_guarded
    def mark(self) -> Any:
        if not self._on_device:
            return None
        event = self._torch.cuda.Event(enable_timing=True)
        event.record()
        return event

    @_guarded
    def span_ns(self, start: Any, end: Any) -> Optional[int]:
        if not self._on_device:
            return None
        if start is None or end is None:
            raise ExecutionError("state_fault")
        return max(0, int(round(start.elapsed_time(end) * 1_000_000)))

    # ------------------------------------------------------------ transfers
    def _h2d(self, host_tensor: Any) -> Any:
        """The only copy from host to device: blocking, from pageable memory."""
        dev_tensor = host_tensor.to(self._device)
        self._counters["h2d_bytes"] += host_tensor.numel() * host_tensor.element_size()
        self._counters["h2d_calls"] += 1
        return dev_tensor

    def _d2h(self, dev_tensor: Any) -> List[int]:
        """The only copy from device to host: blocking; the elements come
        back as Python integers."""
        host_tensor = dev_tensor.cpu()
        self._counters["d2h_bytes"] += host_tensor.numel() * host_tensor.element_size()
        self._counters["d2h_calls"] += 1
        return host_tensor.tolist()

    @_guarded
    def host_ids(self, ids: Sequence[int]) -> Any:
        tensor = self._torch.as_tensor(ids, dtype=self._torch.int64)
        if tensor.dim() != 1 or tensor.device.type != "cpu":
            raise ExecutionError("state_fault")
        return _HostIds(tensor)

    @_guarded
    def h2d(self, host: Any) -> Any:
        self._check(host, _HostIds)
        return _DeviceIds(self._h2d(host.tensor))

    @_guarded
    def view(self, dev_ids: Any, start: int, stop: int) -> Any:
        self._check(dev_ids, _DeviceIds)
        if not 0 <= start <= stop <= dev_ids.tensor.shape[0]:
            raise ExecutionError("state_fault")
        return _DeviceIds(dev_ids.tensor[start:stop])

    @_guarded
    def d2h_bits(self, dev_values: Any) -> Tuple[int, ...]:
        self._check(dev_values, _Values)
        with self._torch.inference_mode():
            words = dev_values.tensor.view(self._torch.int32)
        return tuple(word & 0xFFFFFFFF for word in self._d2h(words))

    # ------------------------------------------------------------ passes
    def empty_state(self) -> Any:
        return _State(None, 0)

    @_guarded
    def extend(self, state: Any, dev_ids: Any, *, want_last: bool) -> Tuple[Any, Any]:
        self._check(state, _State)
        self._check(dev_ids, _DeviceIds)
        torch = self._torch
        count = dev_ids.tensor.shape[0]
        if count == 0:
            raise ExecutionError("state_fault")
        with torch.inference_mode():
            logits, pairs = self._model.run(dev_ids.tensor.unsqueeze(0), state.pairs,
                                            logits_to_keep=1)
            last = _Last(torch.log_softmax(logits[0, -1].float(), dim=-1)) if want_last else None
        self._counters["forward_calls"] += 1
        self._counters["positions"] += count
        return _State(tuple(pairs), state.positions + count), last

    @_guarded
    def score(self, state: Any, last: Any, dev_candidate_ids: Any) -> Any:
        self._check(state, _State)
        self._check(last, _Last)
        self._check(dev_candidate_ids, _DeviceIds)
        torch = self._torch
        ids = dev_candidate_ids.tensor
        count = ids.shape[0]
        if count == 0:
            raise ExecutionError("state_fault")
        with torch.inference_mode():
            first = last.tensor.gather(0, ids[:1])
            if count == 1:
                return _Values(first)
            logits, _ = self._model.run(ids[:-1].unsqueeze(0), state.pairs,
                                        logits_to_keep=count - 1)
            rest = torch.log_softmax(logits[0].float(), dim=-1).gather(
                1, ids[1:].unsqueeze(1)).squeeze(1)
            values = torch.cat((first, rest))
        self._counters["forward_calls"] += 1
        self._counters["positions"] += count - 1
        return _Values(values)

    @_guarded
    def score_group(self, state: Any, last: Any, candidate_views: Sequence[Any]) -> List[Any]:
        """Score equal-length continuations together and return them in menu order.

        Every row starts at the same position in the same retained prefix. Equal
        lengths avoid padding and allow the model's ordinary causal mask.
        """
        self._check(state, _State)
        self._check(last, _Last)
        by_length: Dict[int, List[int]] = {}
        for index, view in enumerate(candidate_views):
            self._check(view, _DeviceIds)
            length = view.tensor.shape[0]
            if length == 0:
                raise ExecutionError("state_fault")
            by_length.setdefault(length, []).append(index)

        values = [None] * len(candidate_views)
        for length, indices in by_length.items():
            for offset in range(0, len(indices), MAX_CANDIDATE_GROUP):
                group = indices[offset:offset + MAX_CANDIDATE_GROUP]
                if len(group) == 1 or length == 1:
                    for index in group:
                        values[index] = self.score(state, last, candidate_views[index])
                else:
                    rows = self._score_equal_length(state, last, [candidate_views[i] for i in group])
                    for index, row in zip(group, rows):
                        values[index] = _Values(row)
        return values

    def _score_equal_length(self, state: _State, last: _Last, views: Sequence[_DeviceIds]) -> Any:
        torch = self._torch
        batch = len(views)
        with torch.inference_mode():
            ids = torch.stack([view.tensor for view in views])
            positions = ids.shape[1] - 1
            pairs = None if state.pairs is None else tuple(
                (key.expand(batch, -1, -1, -1), value.expand(batch, -1, -1, -1))
                for key, value in state.pairs)
            logits, _ = self._model.run(ids[:, :-1], pairs, logits_to_keep=positions)
            if logits.shape[:2] != (batch, positions):
                raise ExecutionError("state_fault")
            first = last.tensor.gather(0, ids[:, 0]).unsqueeze(1)
            rest = torch.log_softmax(logits.float(), dim=-1).gather(2, ids[:, 1:].unsqueeze(2))
            rows = torch.cat((first, rest.squeeze(2)), dim=1)
        self._counters["forward_calls"] += 1
        self._counters["positions"] += batch * positions
        return rows

    @_guarded
    def reference(self, dev_prompt_ids: Any, dev_candidate_ids: Any) -> Any:
        self._check(dev_prompt_ids, _DeviceIds)
        self._check(dev_candidate_ids, _DeviceIds)
        torch = self._torch
        prompt, ids = dev_prompt_ids.tensor, dev_candidate_ids.tensor
        count = ids.shape[0]
        if count == 0 or prompt.shape[0] == 0:
            raise ExecutionError("state_fault")
        with torch.inference_mode():
            whole = torch.cat((prompt, ids[:-1])) if count > 1 else prompt
            logits, _ = self._model.run(whole.unsqueeze(0), None, logits_to_keep=count)
            values = torch.log_softmax(logits[0].float(), dim=-1).gather(
                1, ids.unsqueeze(1)).squeeze(1)
        self._counters["forward_calls"] += 1
        self._counters["positions"] += whole.shape[0]
        return _Values(values)

    @_guarded
    def join(self, parts: Sequence[Any]) -> Any:
        for part in parts:
            self._check(part, _Values)
        with self._torch.inference_mode():
            return _Values(self._torch.cat([part.tensor for part in parts]))

    # ------------------------------------------------------------ state facts
    def state_positions(self, state: Any) -> int:
        self._check(state, _State)
        return state.positions

    def state_bytes(self, state: Any) -> int:
        self._check(state, _State)
        if state.pairs is None:
            return 0
        return sum(keys.numel() * keys.element_size() + values.numel() * values.element_size()
                   for keys, values in state.pairs)

    @_guarded
    def state_digest(self, state: Any) -> str:
        self._check(state, _State)
        digest = hashlib.sha256(str(state.positions).encode("ascii"))
        with self._torch.inference_mode():
            for pair in state.pairs or ():
                for tensor in pair:
                    digest.update(str(tuple(tensor.shape)).encode("ascii"))
                    digest.update(bytes(self._d2h(tensor.reshape(-1).view(self._torch.uint8))))
        return digest.hexdigest()

    # ------------------------------------------------------------ counters
    def counters(self) -> Dict[str, int]:
        return dict(self._counters)

    @_guarded
    def memory(self) -> Dict[str, Optional[int]]:
        out: Dict[str, Optional[int]] = dict.fromkeys(MEMORY_KEYS)
        if not self._on_device:
            return out
        cuda, device = self._torch.cuda, self._device
        free, total = cuda.mem_get_info(device)
        stats = cuda.memory_stats(device)
        out.update(allocated_bytes=int(cuda.memory_allocated(device)),
                   allocated_peak_bytes=int(cuda.max_memory_allocated(device)),
                   reserved_bytes=int(cuda.memory_reserved(device)),
                   device_free_bytes=int(free), device_total_bytes=int(total))
        for name in ("num_device_alloc", "num_alloc_retries", "num_ooms", "num_sync_all_streams"):
            out[name] = int(stats[name]) if name in stats else None
        return out

    @_guarded
    def reset_peaks(self) -> None:
        if self._on_device:
            self._torch.cuda.reset_peak_memory_stats(self._device)

    def host_sentinel_ns(self) -> Optional[int]:
        """The time of a fixed pure-Python loop on the host clock."""
        start = time.perf_counter_ns()
        total = 0
        for index in range(HOST_SENTINEL_ITERATIONS):
            total += index * index
        return time.perf_counter_ns() - start

    def sensors(self) -> Optional[Dict[str, Optional[int]]]:
        """Device sensor readings through the runtime's own functions, when
        its management binding can be imported; ``None`` otherwise."""
        if not self._on_device or self._sensors_readable is False:
            return None
        cuda = self._torch.cuda
        out: Dict[str, Optional[int]] = {}
        for name, read in (("temperature_c", "temperature"), ("power_mw", "power_draw"),
                           ("clock_mhz", "clock_rate"), ("utilization_pct", "utilization")):
            try:
                out[name] = int(getattr(cuda, read)(self._device))
            except ImportError:
                self._sensors_readable = False
                return None
            except Exception:
                out[name] = None
        self._sensors_readable = True
        return out

    @staticmethod
    def _check(obj: Any, kind: type) -> None:
        if type(obj) is not kind:
            raise ExecutionError("state_fault")


def _measured(value: Optional[int], unit: str) -> Dict[str, Any]:
    return {"value": value, "unit": unit,
            "status": "measured" if value is not None else "not_recorded"}


def _median_and_max(samples: Sequence[int]) -> Dict[str, int]:
    ordered = sorted(samples)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) // 2
    return {"median": median, "max": ordered[-1]}


class TorchBackend:
    """The session-level interface of the torch engine (``backend.Backend``).

    Built from a model pin. ``model`` replaces the pinned model by an object
    with ``run()`` and ``dims()`` that the caller built (then ``pin`` is
    ``None``, ids are UTF-8 bytes and only ``torch`` is imported); it is the
    way to exercise the engine without model files."""

    number_status = "measured"

    def __init__(self, pin: Optional[ModelPin], *, device: str, execution: Mapping[str, Any],
                 budget: Mapping[str, Any], repo_root: Path, model: Any = None) -> None:
        if device not in ("cuda", "cpu"):
            raise ValueError("the device must be 'cuda' or 'cpu'")
        if (pin is None) == (model is None):
            raise SchemaError("a torch backend needs a model pin or a model object, not both")
        self.kind = "torch_" + device
        self.device_class = device
        self._pin = pin
        self._model = model
        self._execution = check_execution(execution)
        self._budget = check_budget(budget)
        self._repo_root = Path(repo_root)
        self._record: Optional[Dict[str, Any]] = None
        self._snapshot: Optional[Dict[str, Tuple[int, int]]] = None
        self._libs: Any = None
        self._device: Any = None
        self._engine: Optional[TorchEngine] = None
        self._tokenizer: Any = None
        self._times: Dict[str, Optional[int]] = {"hash_model_files_ns": None,
                                                 "import_libraries_ns": None,
                                                 "read_weights_ns": None,
                                                 "place_weights_ns": None}
        self._clock_step_ns: Optional[int] = None
        self._weights_bytes: Optional[int] = None
        self._guard: Dict[str, Any] = {"status": "not_recorded", "applied": False}
        self._deterministic_warnings = 0

    # ------------------------------------------------------------ before start
    def model_record(self) -> Dict[str, Any]:
        """The path-free model record. For a pinned model the directory is
        verified here, with the standard library, before anything else."""
        if self._record is None:
            if self._pin is not None:
                started = time.perf_counter_ns()
                self._record = verify_model_dir(self._pin, repo_root=self._repo_root)
                self._times["hash_model_files_ns"] = time.perf_counter_ns() - started
                self._snapshot = stat_snapshot(self._pin)
            else:
                dims = {name: int(value) for name, value in sorted(self._model.dims().items())}
                digest = sha256_hex({"model_object": dims})
                self._record = {"kind": "causal_lm", "sampling": None,
                                "decoding": "argmax_mean_logprob_over_menu", "format": "none",
                                "trust_remote_code": False, "files_digest": sha256_hex({}),
                                "weights_sha256": digest,
                                "tokenizer_sha256": sha256_text(_DOUBLE_ENCODER),
                                "config_sha256": digest, "dtype": "model_object",
                                "param_count": 0}
        return dict(self._record)

    def prepend_ids(self) -> List[int]:
        return [] if self._pin is None else list(self._pin.prepend_token_ids)

    def max_positions(self) -> Optional[int]:
        if self._pin is None:
            limit = self._model.dims().get("max_positions", 0)
        else:
            self.model_record()
            limit = config_value(self._pin, "max_position_embeddings")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            return None
        return limit

    def storage_read_bytes(self) -> int:
        return 0 if self._pin is None else sum(e["size"] for e in self._pin.files.values())

    # ------------------------------------------------------------ start
    def start(self) -> None:
        """Verify, import, refuse what cannot be measured, apply the memory
        cap, read the weights, move them to the device and run one first
        pass. Raises BackendUnavailable; nothing is measured before it
        returns."""
        if self._engine is not None:
            return
        self.model_record()
        started = time.perf_counter_ns()
        libs = _deps(adapter=self._pin is not None)
        self._times["import_libraries_ns"] = time.perf_counter_ns() - started
        torch = libs.torch
        for name, wanted in (self._pin.stack if self._pin is not None else {}).items():
            if libs.versions.get(name) != wanted:
                raise BackendUnavailable("stack_unsupported")
        self._clock_step_ns = observed_clock_step_ns()
        if self._clock_step_ns > MAX_CLOCK_STEP_NS:
            raise BackendUnavailable("clock_too_coarse")
        with _refusing("device_unavailable"):
            device = self._open_device(torch)
            torch.set_num_threads(self._execution["num_threads"])
            torch.use_deterministic_algorithms(True, warn_only=True)
        self._libs, self._device = libs, device
        with _refusing("model_refused"):
            if self._pin is not None:
                estimate = self._record["param_count"] * getattr(torch, self._pin.dtype).itemsize
            else:
                estimate = self._tensor_bytes(self._model)
        with _refusing("device_unavailable"):
            self._guard = self._memory_guard(torch, device, estimate)
        if self._pin is not None:
            with _refusing("model_refused", call_forms=True):
                started = time.perf_counter_ns()
                adapter = LibraryModel(libs, self._pin.model_dir, dtype=self._pin.dtype,
                                       attention=self._execution["attention"])
                adapter.load()
                self._tokenizer = adapter.tokenizer()
                self._times["read_weights_ns"] = time.perf_counter_ns() - started
            self._model = adapter
        with _refusing("device_unavailable"):
            started = time.perf_counter_ns()
            self._place_model()
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            self._times["place_weights_ns"] = time.perf_counter_ns() - started
            self._weights_bytes = self._tensor_bytes(self._model)
            engine = TorchEngine(libs, self._model, device, self._execution)
        with _refusing("device_unavailable", call_forms=True), \
                warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            first = engine.h2d(engine.host_ids([0]))
            engine.extend(engine.empty_state(), first, want_last=True)
            engine.sync()
        self._deterministic_warnings = self._count(caught, "deterministic")
        if getattr(self._model, "accepted", True) is not True:
            raise BackendUnavailable("model_refused")
        self._engine = engine

    def _open_device(self, torch: Any) -> Any:
        if self.device_class == "cpu":
            return torch.device("cpu")
        index = self._execution["device_index"]
        if not torch.cuda.is_available() or index >= torch.cuda.device_count():
            raise BackendUnavailable("device_unavailable")
        if torch.cuda.get_allocator_backend() != "native":
            raise BackendUnavailable("environment_refused")
        torch.cuda.init()
        return torch.device("cuda", index)

    def _memory_guard(self, torch: Any, device: Any, weights_estimate: int) -> Dict[str, Any]:
        """Cap the device memory of this process at a share of what is free,
        so that exhaustion raises. Refuses (``device_memory``) when the cap
        would not hold the weights with the configured margin."""
        if device.type != "cuda":
            return {"status": "not_applicable", "applied": False}
        free, total = (int(v) for v in torch.cuda.mem_get_info(device))
        share = _fraction(self._budget["device_fraction_of_free"], "device_fraction_of_free")
        ratio = _fraction(self._budget["min_cap_over_weights"], "min_cap_over_weights")
        cap = free * share.numerator // share.denominator
        if cap * ratio.denominator < weights_estimate * ratio.numerator or cap <= 0:
            raise BackendUnavailable("device_memory")
        torch.cuda.set_per_process_memory_fraction(min(1.0, cap / total), device)
        return {"status": "measured", "applied": True, "free_bytes": free, "total_bytes": total,
                "cap_bytes": cap, "weights_estimate_bytes": weights_estimate,
                "low_free": free < self._budget["min_free_bytes"]}

    def _place_model(self) -> None:
        """The only place where the model is moved."""
        target = getattr(self._model, "module", self._model)
        target.to(self._device)

    @staticmethod
    def _tensor_bytes(model: Any) -> int:
        target = getattr(model, "module", model)
        held = {}
        for tensor in list(target.parameters()) + list(target.buffers()):
            held[id(tensor)] = tensor.numel() * tensor.element_size()
        return sum(held.values())

    @staticmethod
    def _count(caught: Sequence[Any], phrase: str) -> int:
        return sum(1 for warning in caught if phrase in str(warning.message))

    # ------------------------------------------------------------ after start
    def engine(self) -> TorchEngine:
        if self._engine is None:
            raise SchemaError("the backend is not started")
        return self._engine

    def encode(self, text: str) -> List[int]:
        self.engine()
        if not isinstance(text, str):
            raise SchemaError("encode needs a string")
        if self._tokenizer is None:
            return list(text.encode("utf-8"))
        with _refusing("model_refused"):
            return [int(i) for i in self._tokenizer.encode(text, add_special_tokens=False).ids]

    def stack_record(self) -> Dict[str, Any]:
        """Versions, resolved call forms and the held-fixed settings; no path."""
        self.engine()
        torch = self._libs.torch
        forms = self._model.call_forms() if hasattr(self._model, "call_forms") \
            else {"model": "model_object"}
        return {"adapter": ADAPTER_VERSION, "libraries": dict(sorted(self._libs.versions.items())),
                "device_runtime": str(torch.version.cuda) if self.device_class == "cuda"
                and getattr(torch.version, "cuda", None) else "not_recorded",
                "allocator": "native" if self.device_class == "cuda" else "not_applicable",
                "call_forms": forms, "execution": dict(self._execution),
                "inference_mode": True, "gradients": False, "clock": "perf_counter_ns"}

    def inventory(self) -> Dict[str, Any]:
        """Host facts, for the host record only. Values that cannot be read
        from here are the string ``not_recorded``."""
        self.engine()
        torch = self._libs.torch
        out: Dict[str, Any] = {"kind": "recorded", "class": self.device_class, "count": 1,
                               "host_threads": int(torch.get_num_threads()),
                               "driver_version": "not_recorded", "power_source": "not_recorded",
                               "display_attached": "not_recorded",
                               "process_priority": "not_recorded"}
        if self.device_class == "cuda":
            with _refusing("device_unavailable"):
                device = self._device
                major, minor = torch.cuda.get_device_capability(device)
                out["devices"] = [{"index": int(device.index or 0),
                                   "name": str(torch.cuda.get_device_name(device)),
                                   "total_bytes": int(torch.cuda.mem_get_info(device)[1]),
                                   "capability": f"{major}.{minor}"}]
        else:
            out["devices"] = [{"index": 0, "name": "host"}]
        out["model"] = {name: int(value) for name, value in sorted(self._model.dims().items())}
        return out

    def setup_record(self) -> Dict[str, Any]:
        """Setup components, measured once; never attributed to a layout."""
        return {"status": "measured", "scope": "setup",
                "components": {name: _measured(value, "ns")
                               for name, value in self._times.items()},
                "weights_bytes": _measured(self._weights_bytes, "bytes"),
                "clock_step_ns": _measured(self._clock_step_ns, "ns"),
                "memory_guard": dict(self._guard),
                "deterministic_warnings": self._deterministic_warnings}

    def self_test(self, probe: DecisionInput,
                  deps: Mapping[str, DependencyInput]) -> Dict[str, Any]:
        """The hand-over checks on the loaded model. The segmented values
        must agree with one pass over the whole input within
        ``execution.selftest_tolerance``. That bound is a guard against gross
        errors such as a wrong position offset, not an equality check: the
        two computations take different kernels and need not agree in bits.
        The equality check is bit identity across layouts. A failed check
        raises BackendUnavailable with the code ``adapter_selftest`` and the
        record as its attribute ``record``."""
        from .executor import self_test_report
        engine = self.engine()
        with _refusing("adapter_selftest"):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                record = self_test_report(engine, probe, deps)
        tolerance = _fraction(self._execution["selftest_tolerance"], "selftest_tolerance")
        worst = record["max_abs_diff"]
        record.update({
            "status": "measured", "tolerance": self._execution["selftest_tolerance"],
            "within_tolerance": worst is not None and _fraction(worst, "difference") <= tolerance,
            "accepted_state_kind": getattr(self._model, "accepted", True) is True,
            "version_counters": "not_available_in_inference_mode",
            "deterministic_warnings": self._deterministic_warnings
            + self._count(caught, "deterministic")})
        record["passed"] = all(record[name] for name in (
            "retained_unchanged", "order_independent", "chunk_equal", "within_tolerance",
            "accepted_state_kind"))
        if not record["passed"]:
            error = BackendUnavailable("adapter_selftest")
            error.record = record
            raise error
        return record

    def floors(self) -> Dict[str, Any]:
        """Three floors on the host clock, FLOOR_REPETITIONS readings each:
        an empty synchronisation, one tiny device operation followed by a
        synchronisation, and a pass over one token followed by a
        synchronisation."""
        engine = self.engine()
        torch = self._libs.torch
        samples: Dict[str, List[int]] = {"sync_ns": [], "kernel_sync_ns": [],
                                         "one_token_pass_ns": []}
        with _refusing("device_unavailable"):
            one = engine.h2d(engine.host_ids([0]))
            engine.sync()
            for _ in range(FLOOR_REPETITIONS):
                started = time.perf_counter_ns()
                engine.sync()
                samples["sync_ns"].append(time.perf_counter_ns() - started)
            for _ in range(FLOOR_REPETITIONS):
                started = time.perf_counter_ns()
                with torch.inference_mode():
                    one.tensor.add(1)
                engine.sync()
                samples["kernel_sync_ns"].append(time.perf_counter_ns() - started)
            for _ in range(FLOOR_REPETITIONS):
                started = time.perf_counter_ns()
                engine.extend(engine.empty_state(), one, want_last=False)
                engine.sync()
                samples["one_token_pass_ns"].append(time.perf_counter_ns() - started)
        out: Dict[str, Any] = {"status": "measured", "repetitions": FLOOR_REPETITIONS}
        out.update({name: _median_and_max(values) for name, values in samples.items()})
        return out

    def sync_check(self, probe: DecisionInput,
                   deps: Mapping[str, DependencyInput]) -> Dict[str, Any]:
        """Run one scoring chunk with the synchronisation debug mode of the
        device runtime set to warn, and count the warnings. ``declared`` is
        the count for the three operations a chunk declares (the idle guard,
        the transfer in, the transfer out) without any pass; the rest is
        undeclared. The runtime documents this mode as experimental and as
        not covering every operation."""
        from .executor import LayoutExecutor
        engine = self.engine()
        if self.device_class != "cuda":
            return {"status": "not_applicable", "mode": "not_applicable", "warnings": None,
                    "declared_warnings": None, "undeclared_warnings": None}
        torch = self._libs.torch
        executor = LayoutExecutor(engine, LayoutSpec("recompute", "none", "off"), deps)

        def declared_only() -> None:
            engine.sync()
            engine.h2d(engine.host_ids([0]))
            with torch.inference_mode():
                value = _Values(torch.zeros(1, dtype=torch.float32, device=self._device))
            engine.d2h_bits(value)

        with _refusing("device_unavailable"):
            executor.sentinel(probe)                     # everything is warm before counting
            declared = self._sync_warnings(torch, declared_only)
            total = self._sync_warnings(torch, lambda: executor.sentinel(probe))
        return {"status": "measured", "mode": "warn", "warnings": total,
                "declared_warnings": declared, "undeclared_warnings": max(0, total - declared)}

    def _sync_warnings(self, torch: Any, action: Callable[[], Any]) -> int:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            torch.cuda.set_sync_debug_mode("warn")
            try:
                action()
            finally:
                torch.cuda.set_sync_debug_mode("default")
        return self._count(caught, "called a synchronizing")

    def close(self) -> Dict[str, Any]:
        """Synchronise, then compare size and modification time of every
        model file with the values at verification and hash them again."""
        if self._engine is not None:
            with contextlib.suppress(ExecutionError):
                self._engine.sync()
        changed: List[str] = []
        if self._pin is not None and self._snapshot is not None:
            changed = changed_since(self._pin, self._snapshot, rehash=True)
        return {"status": "measured", "model_files_unchanged": not changed, "changed": changed,
                "rehashed": self._pin is not None and self._snapshot is not None}
