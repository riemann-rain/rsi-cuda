"""Scripted stand-ins for the tests of the physical layer: an engine on a
fake clock with settable service times, an executor that follows the layout
switches without any model, a backend around the two, a tiny hand-written
workload, and helpers that run a session with them.

Everything produced here is synthetic. The clock is a counter, the "scores"
are bit patterns derived from a hash of the input ids, and the costs are
made-up integers; no number is a measurement and none describes a machine.
A backend that is told to call itself measured only relabels the same
counter, so that the code paths of a measured session can be exercised.
"""

import contextlib
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rsi import physical as P
from rsi import schema as S
from rsi import workload as W
from rsi.backend import BackendUnavailable, ChunkResult, ExecutionError
from rsi.resource import MEMORY_KEYS
from rsi.schema import SchemaError

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "configs" / "physical.json"
# Strings of the synthetic inventory. A session may keep them in host.json
# and nowhere else.
INVENTORY_MARKS = ("SCRIPTED-DEVICE-QX7", "scripted-driver-91.4", "SCRIPTED-HOST-ZK")


@dataclass
class Script:
    """Settings shared by the executors of one scripted session.

    Costs are additive (per pass and per position), so moving a dependency
    pass from a decision to a prefetch moves its cost and changes no total.
    ``flip`` plants a logical mismatch: {"cell": name, "block": n or None}
    flips one bit of the first decision of block number n of that cell
    (counting its blocks from 1, soak included), or of every block.
    ``stop`` ends a block early: {"cell", "block", "after", "error"} raises
    after that many decisions ('execution' or 'interrupt').
    ``extra_ns`` adds device time to chunks: keys are a chunk kind
    ('prefetch', 'sentinel') or ('decision', ordinal within the block)."""

    pass_ns: int = 2_000
    position_ns: int = 10
    launch_ns: int = 50
    prep_ns_per_id: int = 1
    select_ns_per_token: int = 1
    state_bytes_per_position: int = 64
    flip: Optional[Dict[str, Any]] = None
    stop: Optional[Dict[str, Any]] = None
    extra_ns: Dict[Any, int] = field(default_factory=dict)
    bits: Dict[str, Tuple[Tuple[int, ...], ...]] = field(default_factory=dict)
    calls: List[Tuple[str, str, int]] = field(default_factory=list)   # (cell, call, now)


class ScriptEngine:
    """The part of the engine interface that the session driver uses, on a
    counter. Executors advance the counter through ``advance``."""

    def __init__(self, script: Script, *, kind: str = "toy", number_status: str = "simulated",
                 clock: str = "fake", device_free_bytes: Optional[int] = None,
                 device_total_bytes: Optional[int] = None) -> None:
        self.script = script
        self.kind, self.number_status, self.clock = kind, number_status, clock
        self._now = 0
        self._counters = {"h2d_bytes": 0, "d2h_bytes": 0, "h2d_calls": 0, "d2h_calls": 0,
                          "forward_calls": 0, "positions": 0}
        self.allocated = 1_000_000
        self.peak = self.allocated
        self.device_free_bytes = device_free_bytes
        self.device_total_bytes = device_total_bytes
        self.sync_calls = 0
        self.peak_resets = 0

    def now_ns(self) -> int:
        return self._now

    def advance(self, ns: int) -> int:
        self._now += ns
        return self._now

    def wait_until(self, t_ns: int) -> int:
        self._now = max(self._now, t_ns)
        return self._now

    def host_work(self, tokens: int) -> None:
        self._now += tokens * self.script.select_ns_per_token

    def sync(self) -> None:
        self.sync_calls += 1

    def count(self, **amounts: int) -> None:
        for name, amount in amounts.items():
            self._counters[name] += amount

    def counters(self) -> Dict[str, int]:
        return dict(self._counters)

    def retain(self, state_bytes: int) -> None:
        self.allocated = 1_000_000 + state_bytes
        self.peak = max(self.peak, self.allocated)

    def memory(self) -> Dict[str, Optional[int]]:
        out: Dict[str, Optional[int]] = {name: None for name in MEMORY_KEYS}
        out.update({"allocated_bytes": self.allocated, "allocated_peak_bytes": self.peak,
                    "reserved_bytes": 2_000_000, "device_free_bytes": self.device_free_bytes,
                    "device_total_bytes": self.device_total_bytes})
        return out

    def reset_peaks(self) -> None:
        self.peak_resets += 1
        self.peak = self.allocated

    def host_sentinel_ns(self) -> Optional[int]:
        return 777 if self.number_status == "measured" else None

    def sensors(self) -> Optional[Dict[str, Optional[int]]]:
        return None


def scripted_bits(script: Script, request: Any) -> Tuple[Tuple[int, ...], ...]:
    """Bit patterns of finite negative 32-bit values, a function of the ids
    of the request alone (so every layout and every pass gives the same)."""
    if request.request_id not in script.bits:
        base = hashlib.sha256(json.dumps([request.env_key, request.lib_key,
                                          list(request.task_ids)]).encode("utf-8")).digest()
        out = []
        for ids in request.candidate_ids:
            h = hashlib.sha256(base + json.dumps(list(ids)).encode("utf-8")).digest()
            out.append(tuple(0xBF000000 | ((h[j % 32] << 8 | ids[j] & 0xFF) + j) & 0x7FFFFF
                             for j in range(len(ids))))
        script.bits[request.request_id] = tuple(out)
    return script.bits[request.request_id]


class ScriptedExecutor:
    """An executor without a model: it keeps the dependency keys a layout
    would keep, charges the passes a layout would run to the scripted
    counter, and returns bit patterns that depend on the ids only."""

    def __init__(self, engine: ScriptEngine, layout: Any, cell: str, deps: Any,
                 script: Script) -> None:
        self.engine, self.layout, self.cell, self.deps, self.script = \
            engine, layout, cell, deps, script
        self.blocks = 0
        self.decisions = 0
        self.retained: Dict[str, str] = {}          # key -> 'path' | 'prefetch' | 'used'
        self._stats = self._zero()

    @staticmethod
    def _zero() -> Dict[str, int]:
        return {"cold_loads": 0, "hot_loads": 0, "prefetch_loads": 0, "prefetch_used": 0,
                "prefetch_wasted": 0, "prefetch_stale": 0, "evictions": 0}

    def stats(self) -> Dict[str, int]:
        out = dict(self._stats)
        out["prefetch_wasted"] += sum(1 for how in self.retained.values() if how == "prefetch")
        return out

    def retained_keys(self) -> Tuple[str, ...]:
        return tuple(sorted(self.retained))

    def reset(self) -> None:
        self.script.calls.append((self.cell, "reset", self.engine.now_ns()))
        self.blocks += 1
        self.decisions = 0
        self.retained = {}
        self._stats = self._zero()
        self.engine.retain(0)

    def _state_bytes(self) -> int:
        return sum(len(self.deps[k].ids) for k in self.retained) \
            * self.script.state_bytes_per_position

    def _drop(self, key: str) -> None:
        if self.retained.pop(key) == "prefetch":
            self._stats["prefetch_wasted"] += 1
        self._stats["evictions"] += 1

    def _keep(self, key: str, how: str) -> None:
        if self.deps[key].kind == "lib":
            for other in [k for k in self.retained if self.deps[k].kind == "lib" and k != key]:
                self._drop(other)
        self.retained[key] = how
        self.engine.retain(self._state_bytes())

    def _chunk(self, kind: str, request_id: Optional[str], bits: Any, dep_ids: int,
               other_ids: int, dep_passes: int, other_passes: int, out_tokens: int,
               loads: Any, extra: int) -> ChunkResult:
        s, e = self.script, self.engine
        start = e.now_ns()
        ids = dep_ids + other_ids
        prep = ids * s.prep_ns_per_id
        launch = (dep_passes + other_passes) * s.launch_ns
        dep_span = dep_passes * s.pass_ns + dep_ids * s.position_ns
        wait = dep_span + other_passes * s.pass_ns + other_ids * s.position_ns + extra
        end = e.advance(prep + launch + wait)
        e.count(h2d_bytes=8 * ids, d2h_bytes=4 * out_tokens, h2d_calls=1,
                d2h_calls=1 if out_tokens else 0, forward_calls=dep_passes + other_passes,
                positions=ids)
        return ChunkResult(
            kind=kind, request_id=request_id, logprob_bits=bits, start_ns=start, end_ns=end,
            pre_sync_ns=0, prep_ns=prep, launch_ns=launch, wait_ns=wait,
            device_span_ns=launch + wait if self.engine.kind != "torch_cpu" else None,
            dep_span_ns=dep_span if self.engine.kind != "torch_cpu" else None,
            h2d_bytes=8 * ids, d2h_bytes=4 * out_tokens, h2d_calls=1,
            d2h_calls=1 if out_tokens else 0, forward_calls=dep_passes + other_passes,
            positions=ids, deps=tuple(loads), state_bytes=self._state_bytes())

    def prefetch(self, keys: Any) -> ChunkResult:
        if self.layout.prefetch != "events":
            raise SchemaError("this layout has no prefetch")
        self.script.calls.append((self.cell, "prefetch", self.engine.now_ns()))
        loads, dep_ids, passes = [], 0, 0
        for key in keys:
            if key in self.retained:
                continue
            dep_ids += len(self.deps[key].ids)
            passes += 1
            self._stats["prefetch_loads"] += 1
            self._keep(key, "prefetch")
            loads.append((self.deps[key].kind, "prefetch"))
        return self._chunk("prefetch", None, (), dep_ids, 0, passes, 0, 0, loads,
                           self.script.extra_ns.get("prefetch", 0))

    def _score(self, request: Any, loads: Any, dep_ids: int, dep_passes: int, kind: str,
               extra: int, bits: Any) -> ChunkResult:
        other_ids = len(request.task_ids) + sum(len(c) for c in request.candidate_ids)
        passes = 1 + sum(1 for c in request.candidate_ids if len(c) > 1)
        return self._chunk(kind, request.request_id if kind == "decision" else None, bits,
                           dep_ids, other_ids, dep_passes, passes,
                           sum(len(c) for c in request.candidate_ids), loads, extra)

    def decide(self, request: Any) -> ChunkResult:
        s = self.script
        s.calls.append((self.cell, "decide", self.engine.now_ns()))
        stop = s.stop
        if stop and stop["cell"] == self.cell and stop["block"] == self.blocks \
                and stop["after"] == self.decisions:
            if stop["error"] == "interrupt":
                raise KeyboardInterrupt()
            raise ExecutionError("device_error", "RuntimeError")
        loads, dep_ids, dep_passes = [], 0, 0
        for key in (request.env_key, request.lib_key):
            kind = self.deps[key].kind
            state = self.retained.get(key)
            if state is None:
                if kind == "lib" and any(v == "prefetch" and self.deps[k].kind == "lib"
                                         for k, v in self.retained.items()):
                    self._stats["prefetch_stale"] += 1
                dep_ids += len(self.deps[key].ids)
                dep_passes += 1
                self._stats["cold_loads"] += 1
                loads.append((kind, "cold"))
                if self.layout.retain == "sequence":
                    self._keep(key, "used")
            elif state == "prefetch":
                self.retained[key] = "used"
                self._stats["prefetch_used"] += 1
                self._stats["hot_loads"] += 1
                loads.append((kind, "prefetch"))
            else:
                self._stats["hot_loads"] += 1
                loads.append((kind, "hot"))
        bits = scripted_bits(s, request)
        flip = s.flip
        if flip and flip["cell"] == self.cell and self.decisions == 0 \
                and flip.get("block") in (None, self.blocks):
            bits = ((bits[0][0] ^ 1,) + bits[0][1:],) + bits[1:]
        extra = s.extra_ns.get(("decision", self.decisions), 0)
        self.decisions += 1
        return self._score(request, loads, dep_ids, dep_passes, "decision", extra, bits)

    def sentinel(self, request: Any) -> ChunkResult:
        self.script.calls.append((self.cell, "sentinel", self.engine.now_ns()))
        keys = (request.env_key, request.lib_key)
        return self._score(request, [(self.deps[k].kind, "cold") for k in keys],
                           sum(len(self.deps[k].ids) for k in keys), 2, "sentinel",
                           self.script.extra_ns.get("sentinel", 0),
                           scripted_bits(self.script, request))


class ScriptedBackend:
    """The session-level interface around a scripted engine."""

    def __init__(self, script: Optional[Script] = None, *, kind: str = "toy",
                 unavailable: Optional[str] = None, self_test_passed: bool = True,
                 files_unchanged: bool = True, device_free_bytes: Optional[int] = None,
                 device_total_bytes: Optional[int] = None) -> None:
        self.script = script if script is not None else Script()
        self.kind = kind
        self.number_status = "simulated" if kind == "toy" else "measured"
        self.device_class = {"toy": "toy", "torch_cpu": "cpu", "torch_cuda": "cuda"}[kind]
        self.unavailable = unavailable
        self.self_test_passed = self_test_passed
        self.files_unchanged = files_unchanged
        self.started = False
        self._engine = ScriptEngine(
            self.script, kind=kind, number_status=self.number_status,
            clock="fake" if kind == "toy" else "perf_counter_ns",
            device_free_bytes=device_free_bytes, device_total_bytes=device_total_bytes)

    def start(self) -> None:
        if self.unavailable is not None:
            raise BackendUnavailable(self.unavailable)
        self.started = True

    def encode(self, text: str) -> List[int]:
        return list(text.encode("utf-8"))

    def prepend_ids(self) -> List[int]:
        return []

    def max_positions(self) -> Optional[int]:
        return None

    def model_record(self) -> Dict[str, Any]:
        toy = self.kind == "toy"
        return {"kind": "toy" if toy else "causal_lm", "sampling": None,
                "decoding": "argmax_mean_logprob_over_menu",
                "format": "none" if toy else "safetensors", "trust_remote_code": False,
                "files_digest": S.sha256_text("scripted files"),
                "weights_sha256": S.sha256_text("scripted weights"),
                "tokenizer_sha256": S.sha256_text("scripted encoder"),
                "config_sha256": S.sha256_text("scripted config"), "dtype": "float16",
                "param_count": 1000}

    def stack_record(self) -> Dict[str, Any]:
        return {"adapter": "scripted/0.0.0", "libraries": {}, "flags": {"scripted": True}}

    def inventory(self) -> Dict[str, Any]:
        return {"device_name": INVENTORY_MARKS[0], "driver": INVENTORY_MARKS[1],
                "host": INVENTORY_MARKS[2], "memory_bytes": 123_456_789_012}

    def setup_record(self) -> Dict[str, Any]:
        return {"read_weights": {"ns": 0, "status": self.number_status, "scope": "setup"}}

    def engine(self) -> ScriptEngine:
        return self._engine

    def self_test(self, probe: Any, deps: Any) -> Dict[str, Any]:
        return {"passed": self.self_test_passed, "checks": 4}

    def floors(self) -> Dict[str, Any]:
        return {"empty_sync": {"median_ns": 0, "max_ns": 0, "status": self.number_status}}

    def sync_check(self, probe: Any, deps: Any) -> Dict[str, Any]:
        return {"warnings": 0}

    def storage_read_bytes(self) -> int:
        return 0

    def close(self) -> Dict[str, Any]:
        return {"model_files_unchanged": self.files_unchanged}


def scripted_factory(script: Script):
    """An ``executor_factory`` for ``physical.run_session``."""
    def factory(engine: Any, layout: Any, cell: str, deps: Any) -> ScriptedExecutor:
        return ScriptedExecutor(engine, layout, cell, deps, script)
    return factory


# ---------------------------------------------------------------- tiny workload
def _tiny_request(seq_id: str, ordinal: int, library: int, texts: Tuple[str, ...], *,
                  logical_ns: int, event: Optional[str] = None,
                  event_ns: Optional[int] = None) -> S.ScoreRequest:
    task = f"theorem {W.NEUTRAL_THEOREM_NAME} (n : Nat) : n + {ordinal} = {ordinal} + n\n" \
           "State: open\nNext step:\n"
    candidates = []
    for k, text in enumerate(texts):
        step = S.Step(action_id=f"act_{k}", binding={})
        candidates.append({
            "option_id": f"act_{k}", "kind": "base", "steps": [step.to_dict()], "text": text,
            "text_sha256": S.sha256_text(text),
            "check_input_hash": W.check_input_hash(f"task_{seq_id}_{ordinal}", "0" * 64, [step],
                                                   text[:-1])})
    request = S.ScoreRequest(
        request_id=S.stable_id("req", "tiny", seq_id, ordinal), seq_id=seq_id, ordinal=ordinal,
        task_id=f"task_{seq_id}_{ordinal}", attempt_no=1, step_index=0, state_kind="open",
        source_decision_id=f"dec-{seq_id}-{ordinal}", library_key=library,
        theorem_fingerprint="0" * 64, task_text=task, task_sha256=S.sha256_text(task),
        candidates=tuple(candidates), logic_choice="act_0", logical_ns=logical_ns,
        event_before=event, event_logical_ns=event_ns)
    request.validate()
    return request


def tiny_workload() -> W.TextWorkload:
    """A hand-written text workload: two sequences of three requests. The
    first sequence changes its library before its third request; the second
    starts with another library. Synthetic text, no fixture is read."""
    libraries = (W.library_text(()), "Library macros:\n- macro 1: act_0 ; act_1 | slots: x\n",
                 "Library macros:\n- macro 1: act_2 ; act_0 | slots: y, z\n")
    a = [_tiny_request("seq_a", 0, 0, ("ring\n", "simp\n"), logical_ns=1_000,
                       event="sequence_start", event_ns=0),
         _tiny_request("seq_a", 1, 0, ("omega\n",), logical_ns=5_000),
         _tiny_request("seq_a", 2, 1, ("intro x\nring\n", "simp\n", "decide\n"),
                       logical_ns=9_000, event="library_change", event_ns=7_000)]
    b = [_tiny_request("seq_b", 0, 2, ("simp\n", "ring\n"), logical_ns=2_000,
                       event="sequence_start", event_ns=0),
         _tiny_request("seq_b", 1, 2, ("norm_num\n", "omega\n"), logical_ns=2_000),
         _tiny_request("seq_b", 2, 2, ("decide\n",), logical_ns=12_000)]
    warm = S.ScoreRequest.from_dict(dict(
        _tiny_request(W.WARMUP_SEQ_ID, 0, 0, ("ring\n", "simp\n"), logical_ns=0).to_dict(),
        source_decision_id=None, logic_choice=None, attempt_no=0))
    return W.TextWorkload(
        preamble="Task: synthetic.\nBase actions (id: template):\n- act_0: \"ring\"\n",
        libraries=libraries, requests=tuple(a + b), warmup=(warm,),
        counts={"requests": 6, "candidates": 11, "per_sequence": {"seq_a": 3, "seq_b": 3},
                "skipped_admission": 0, "skipped_empty_menu": 0,
                "events": {"sequence_start": 2, "library_change": 1}},
        logic={"arm": "A3", "seed_set": "fixed", "config_digest": "0" * 64,
               "run_id": "A3-fixed-000000000000",
               "record_hashes": {"decisions": "0" * 64, "events": "0" * 64,
                                 "library": "0" * 64}})


CEILINGS = {"max_prefix_tokens": 2048, "max_task_tokens": 1024, "max_candidate_tokens": 512,
            "max_candidates": 16}


def tiny_tokens(w: Optional[W.TextWorkload] = None) -> W.TokenWorkload:
    """The byte-level token workload of ``tiny_workload``."""
    return W.tokenize_workload(w if w is not None else tiny_workload(),
                               lambda text: list(text.encode("utf-8")), encoder="toy-utf8",
                               prepend_ids=(), ceilings=CEILINGS, max_positions=None)


# ---------------------------------------------------------------- sessions
def write_config(root: Path, **sections: Any) -> Path:
    """A physical config in ``root``: the committed one with whole sections,
    or keys of sections, replaced (``schedule={"asap_cycles": 1}``)."""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    for name, value in sections.items():
        if isinstance(cfg.get(name), dict) and isinstance(value, dict):
            cfg[name].update(value)
        else:
            cfg[name] = value
    root.mkdir(parents=True, exist_ok=True)
    path = root / "physical.json"
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(cfg, indent=2) + "\n")
    return path


# A config that runs the whole protocol (both regimes, the twin, eight units
# per regime) on two sequences in little time.
SMALL = {"workload": {"sequences": ["seq_02", "seq_03"]},
         "schedule": {"asap_cycles": 4, "paced_cycles": 4, "block_gap_ns": 1_000}}


def write_session(root: Path, *, config: Optional[Path] = None, script: Optional[Script] = None,
                  backend: Optional[ScriptedBackend] = None, session_index: int = 0,
                  smoke: bool = False, layouts: Any = None, notify: Any = None,
                  workload_transform: Any = None) -> P.SessionResult:
    """Run one scripted session below ``root`` (runs root ``root/runs``)."""
    script = script if script is not None else (backend.script if backend else Script())
    backend = backend if backend is not None else ScriptedBackend(script)
    return P.run_session(config if config is not None else CONFIG, backend, repo_root=REPO,
                         runs_root=root / "runs", session_index=session_index, smoke=smoke,
                         layouts=layouts, executor_factory=scripted_factory(script),
                         notify=notify, workload_transform=workload_transform)


def session_files(session_dir: Path) -> Dict[str, bytes]:
    """Relative name -> bytes of every file of a session directory."""
    return {p.relative_to(session_dir).as_posix(): p.read_bytes()
            for p in sorted(session_dir.rglob("*")) if p.is_file()}


def jsonl(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").split("\n")
            if line]


@contextlib.contextmanager
def patched_memory(value: Optional[Dict[str, Any]] = None):
    """Replace the process memory reader of the driver (the real one is used
    by measured sessions only) with fixed synthetic counters."""
    from unittest import mock
    fixed = value if value is not None else {
        "working_set_bytes": 50_000_000, "peak_working_set_bytes": 60_000_000,
        "commit_bytes": 70_000_000, "source": "synthetic"}
    with mock.patch.object(P, "_process_memory", lambda: dict(fixed)):
        yield fixed
