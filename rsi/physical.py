"""Stage ``physical_factorial``: config, block order, pacing, the block
driver and the session. Standard library only.

One frozen scoring workload (``rsi.workload``) is executed under several
layouts. A layout decides when the dependency passes of a request run and
whether their state is kept; it never changes what is computed. A session
therefore asks two things: are the logical records bit-identical under every
layout, and do the layouts differ in physical cost by more than two runs of
the same layout do.

Protocol of a session (one process, never resumed):

* the logic trace is regenerated and replayed, the text workload is built,
  the backend is started, the workload is tokenised once;
* an unmeasured soak runs every cell of the first regime over every
  sequence; its rows carry the regime ``soak`` and enter no statistic;
* the block order is frozen and written before the first measured block;
* a block is one pass over the items of one sequence in one cell, from the
  block reset state, with one device sentinel in front of it; records are
  buffered during a block and written between blocks, and the driver waits
  out the same gap after every block;
* regime ``asap`` issues every item when the previous one has completed;
  regime ``paced`` replays the logged decision times, scaled, against one
  first-in-first-out server, and charges waiting to the request that waits.

Every number written here carries a status: ``simulated`` (toy backend, fake
clock) or ``measured`` (one machine, one session). The two never share a
file. Host and device facts go to ``host.json`` only.

The driver reads no clock on the scoring path: every candidate of every
request is scored in full under every layout, and clock readings only enter
records and the pacing of the paced regime.
"""

from __future__ import annotations

import copy
import gc
import json
import os
import platform
import random
import threading
import time
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import manifest as M
from . import physmetrics as PM
from . import replay as R
from . import schema as S
from . import workload as W
from .backend import (UNAVAILABLE_CODES, Backend, BackendUnavailable, DecisionInput,
                      DependencyInput, Engine, ExecutionError)
from .events import JsonlWriter
from .resource import LayoutSpec, cell_layout, layout_named
from .schema import SchemaError
from .theorem import FixtureStore
from .workload import Item, TextWorkload, TokenWorkload

PHYSICAL_CONFIG_KEYS: Tuple[str, ...] = (
    "schema_version", "stage", "logic", "workload", "cells", "schedule", "pace", "execution",
    "budget", "analysis", "toy")
SECTION_KEYS: Dict[str, Tuple[str, ...]] = {
    "logic": ("config", "arm", "seed_set"),
    "workload": ("prompt_template", "scoring_rule", "sequences") + W.CEILING_KEYS,
    "cells": ("asap", "paced"),
    "schedule": ("seed", "asap_cycles", "paced_cycles", "soak_min_rounds", "soak_max_rounds",
                 "soak_tolerance", "block_gap_ns", "gc"),
    "pace": ("target_load", "lead_requests"),
    "execution": ("dtype", "attention", "deterministic", "candidate_mode", "weights_mmap",
                  "num_threads", "device_index", "selftest_tolerance"),
    "budget": ("device_fraction_of_free", "min_cap_over_weights", "min_free_bytes"),
    "analysis": ("rule", "min_units", "sign_min", "sentinel_range_flag", "tail_factor",
                 "primary"),
    "toy": ("per_call_ns", "per_position_ns", "launch_ns_per_call", "prep_ns_per_token",
            "select_ns_per_token", "h2d_ns_per_byte", "d2h_ns_per_byte",
            "state_bytes_per_position", "weights_bytes", "device_total_bytes"),
}
ANALYSIS_RULE = "twin_envelope/0.1.0"
ATTENTION_KERNELS: Tuple[str, ...] = ("sdpa_math", "eager")
GC_MODES: Tuple[str, ...] = ("block_boundaries", "enabled")
# Values with a defined meaning and no implementation (NotImplementedError).
RESERVED_CANDIDATE_MODES: Tuple[str, ...] = ("batch",)
PILOT_CELL = "on_demand"
SMOKE_REQUESTS = 8
MISMATCH_ROWS = 8
SESSION_STATUSES: Tuple[str, ...] = ("complete", "incomplete", "refused")
HOST_KEYS: Tuple[str, ...] = (
    "note", "status", "session_index", "wall_start_ns", "wall_end_ns", "python", "platform",
    "clock", "env", "threads", "stack", "inventory", "model", "setup", "self_test", "floors",
    "sync_check", "memory_guard", "peak_host", "close")
# Environment variables recorded in host.json: (name, True when the value may
# be a path, which is then written as "set" or "unset" only).
HOST_ENV: Tuple[Tuple[str, bool], ...] = (
    ("HF_HUB_OFFLINE", False), ("HF_HUB_DISABLE_IMPLICIT_TOKEN", False),
    ("HF_HUB_DISABLE_TELEMETRY", False), ("TOKENIZERS_PARALLELISM", False),
    ("CUBLAS_WORKSPACE_CONFIG", False), ("CUDA_LAUNCH_BLOCKING", False),
    ("PYTORCH_CUDA_ALLOC_CONF", False), ("CUDA_VISIBLE_DEVICES", False),
    ("OMP_NUM_THREADS", False), ("MKL_NUM_THREADS", False), ("PYTHONHASHSEED", False),
    ("HF_HOME", True), ("HF_HUB_CACHE", True), ("PYTHONPATH", True))
NOT_RECORDED = "not_recorded"
_ALLOCATOR_COUNTERS: Tuple[str, ...] = ("num_device_alloc", "num_alloc_retries", "num_ooms",
                                        "num_sync_all_streams")
_CHUNK_SUMS: Tuple[str, ...] = ("h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls",
                                "forward_calls", "positions")
_STAT_KEYS: Tuple[str, ...] = ("cold_loads", "hot_loads", "prefetch_loads", "prefetch_used",
                               "prefetch_wasted", "prefetch_stale", "evictions")


class PhysicalError(SchemaError):
    """An invalid physical config or schedule, or an inconsistent session."""


class SessionDirError(PhysicalError):
    """The session directory or the runs root cannot be used (a usage error)."""


# ---------------------------------------------------------------- config
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def config_fraction(text: Any, name: str) -> Fraction:
    """A non-negative exact fraction of a config: 'n/d', reduced."""
    parts = text.split("/") if isinstance(text, str) else []
    if len(parts) != 2 or not all(p.isascii() and p.isdigit() for p in parts) \
            or int(parts[1]) == 0:
        raise PhysicalError(f"{name} must be an exact fraction written 'n/d'")
    value = Fraction(int(parts[0]), int(parts[1]))
    if f"{value.numerator}/{value.denominator}" != text:
        raise PhysicalError(f"{name} must be a reduced fraction")
    return value


def _looks_absolute(text: str) -> bool:
    return text.startswith(("/", "\\", "~")) or (len(text) > 1 and text[0].isalpha()
                                                 and text[1] == ":")


def _no_absolute_paths(obj: Any, where: str) -> None:
    if isinstance(obj, str):
        if _looks_absolute(obj):
            raise PhysicalError(f"{where} is an absolute path; configs hold relative paths only")
    elif isinstance(obj, Mapping):
        for key, value in obj.items():
            _no_absolute_paths(value, f"{where}.{key}")
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            _no_absolute_paths(value, f"{where}[{i}]")


def _section(cfg: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    sec = cfg[name]
    if not isinstance(sec, Mapping) or sorted(sec) != sorted(SECTION_KEYS[name]):
        raise PhysicalError(f"{name} must have exactly the keys {list(SECTION_KEYS[name])}")
    return sec


def _ints(sec: Mapping[str, Any], where: str, names: Sequence[str], *, lo: int = 0) -> None:
    for name in names:
        if not _is_int(sec[name]) or sec[name] < lo:
            raise PhysicalError(f"{where}.{name} must be an integer of at least {lo}")


def _cell_list(value: Any, where: str) -> List[str]:
    if not isinstance(value, list) or len(set(value)) != len(value) \
            or not all(isinstance(v, str) for v in value):
        raise PhysicalError(f"{where} must be a list of distinct cell names")
    for cell in value:
        cell_layout(cell)
    return value


def _check_physical_config(cfg: Any) -> None:
    if not isinstance(cfg, Mapping):
        raise PhysicalError("the physical config must be a JSON object")
    unknown = sorted(set(cfg) - set(PHYSICAL_CONFIG_KEYS))
    missing = [k for k in PHYSICAL_CONFIG_KEYS if k not in cfg]
    if unknown or missing:
        raise PhysicalError(f"physical config: unknown keys {unknown}, missing keys {missing}")
    try:
        S.canonical_json(cfg)
    except SchemaError as exc:
        raise PhysicalError(f"physical config: {exc}") from None
    _no_absolute_paths(cfg, "config")
    if cfg["schema_version"] != S.PHYSICAL_SCHEMA:
        raise PhysicalError(f"schema_version must be {S.PHYSICAL_SCHEMA}")
    if cfg["stage"] != S.PHYSICAL_STAGE:
        raise PhysicalError(f"stage must be {S.PHYSICAL_STAGE}")

    logic = _section(cfg, "logic")
    rel = logic["config"]
    if not isinstance(rel, str) or not rel or ".." in Path(rel).parts or ":" in rel:
        raise PhysicalError("logic.config must be a repository-relative path without '..'")
    if logic["arm"] in S.RESERVED_ARMS:
        raise NotImplementedError(f"logic arm {logic['arm']} is an extension point reserved "
                                  "for a later stage")
    if logic["arm"] not in S.IMPLEMENTED_ARMS:
        raise PhysicalError(f"logic.arm must be one of {list(S.IMPLEMENTED_ARMS)}")
    S.check_id(logic["seed_set"], "logic.seed_set")

    work = _section(cfg, "workload")
    if work["prompt_template"] != W.PROMPT_TEMPLATE_VERSION:
        raise PhysicalError(f"workload.prompt_template must be {W.PROMPT_TEMPLATE_VERSION}")
    if work["scoring_rule"] != W.SCORING_RULE:
        raise PhysicalError(f"workload.scoring_rule must be {W.SCORING_RULE}")
    seqs = work["sequences"]
    if not isinstance(seqs, list) or not seqs or len(set(seqs)) != len(seqs):
        raise PhysicalError("workload.sequences must be a non-empty list of distinct ids")
    for seq_id in seqs:
        S.check_id(seq_id, "workload.sequences[]")
    _ints(work, "workload", W.CEILING_KEYS, lo=1)

    cells = _section(cfg, "cells")
    asap = _cell_list(cells["asap"], "cells.asap")
    paced = _cell_list(cells["paced"], "cells.paced")
    if not asap:
        raise PhysicalError("cells.asap must name at least one cell")
    if paced and PILOT_CELL not in asap:
        raise PhysicalError(f"the paced regime takes its pace from the cell {PILOT_CELL} of "
                            "the first regime; cells.asap must name it")

    sched = _section(cfg, "schedule")
    _ints(sched, "schedule", ("seed", "paced_cycles", "block_gap_ns"))
    _ints(sched, "schedule", ("asap_cycles", "soak_min_rounds", "soak_max_rounds"), lo=1)
    if sched["soak_max_rounds"] < sched["soak_min_rounds"]:
        raise PhysicalError("schedule.soak_max_rounds must not be below soak_min_rounds")
    config_fraction(sched["soak_tolerance"], "schedule.soak_tolerance")
    if sched["gc"] not in GC_MODES:
        raise PhysicalError(f"schedule.gc must be one of {list(GC_MODES)}")

    pace = _section(cfg, "pace")
    load = config_fraction(pace["target_load"], "pace.target_load")
    if not 0 < load <= 1:
        raise PhysicalError("pace.target_load must be above 0 and at most 1")
    _ints(pace, "pace", ("lead_requests",))

    execution = _section(cfg, "execution")
    if execution["candidate_mode"] in RESERVED_CANDIDATE_MODES:
        raise NotImplementedError(f"execution.candidate_mode {execution['candidate_mode']} is "
                                  "an extension point reserved for a later stage")
    for name, allowed in (("dtype", ("float16",)), ("attention", ATTENTION_KERNELS),
                          ("deterministic", ("warn",)), ("candidate_mode", ("single",)),
                          ("weights_mmap", (False,))):
        value = execution[name]
        if isinstance(value, bool) != isinstance(allowed[0], bool) or value not in allowed:
            raise PhysicalError(f"execution.{name} must be one of {list(allowed)}")
    _ints(execution, "execution", ("device_index",))
    _ints(execution, "execution", ("num_threads",), lo=1)
    config_fraction(execution["selftest_tolerance"], "execution.selftest_tolerance")

    budget = _section(cfg, "budget")
    share = config_fraction(budget["device_fraction_of_free"], "budget.device_fraction_of_free")
    if not 0 < share <= 1:
        raise PhysicalError("budget.device_fraction_of_free must be above 0 and at most 1")
    if config_fraction(budget["min_cap_over_weights"], "budget.min_cap_over_weights") < 1:
        raise PhysicalError("budget.min_cap_over_weights must be at least 1")
    _ints(budget, "budget", ("min_free_bytes",))

    analysis = _section(cfg, "analysis")
    if analysis["rule"] != ANALYSIS_RULE:
        raise PhysicalError(f"analysis.rule must be {ANALYSIS_RULE}")
    _ints(analysis, "analysis", ("min_units", "tail_factor"), lo=1)
    sign_min = config_fraction(analysis["sign_min"], "analysis.sign_min")
    if not Fraction(1, 2) < sign_min <= 1:
        raise PhysicalError("analysis.sign_min must be above 1/2 and at most 1")
    config_fraction(analysis["sentinel_range_flag"], "analysis.sentinel_range_flag")
    primary = analysis["primary"]
    if not isinstance(primary, list):
        raise PhysicalError("analysis.primary must be a list of [contrast, regime, statistic]")
    seen = set()
    for entry in primary:
        if not isinstance(entry, list) or len(entry) != 3 \
                or entry[0] not in PM.CONTRASTS or entry[0] == PM.CONTROL_CONTRAST \
                or entry[1] not in PM.STATISTICS or entry[2] not in PM.STATISTICS[entry[1]] \
                or tuple(entry) in seen:
            raise PhysicalError("analysis.primary must list distinct [contrast, regime, "
                                "statistic] triples of known names")
        seen.add(tuple(entry))

    _ints(_section(cfg, "toy"), "toy", SECTION_KEYS["toy"])


def load_physical_config(path: Path) -> Dict[str, Any]:
    """Read and validate a physical config (``configs/physical.json``).

    Integers, booleans, names and 'n/d' strings only: unknown keys, floats
    and absolute paths are refused (PhysicalError). A reserved value raises
    NotImplementedError. The stage-1 loader rejects this file, and this
    loader rejects a stage-1 config."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PhysicalError(f"cannot read the physical config {path.name}: "
                            f"{exc.strerror or type(exc).__name__}") from None
    if data.startswith(b"\xef\xbb\xbf"):
        raise PhysicalError(f"the physical config {path.name} starts with a byte-order mark")
    try:
        cfg = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PhysicalError(f"the physical config {path.name} is not valid UTF-8 JSON") from None
    _check_physical_config(cfg)
    return copy.deepcopy(cfg)


def physical_config_digest(config: Mapping[str, Any]) -> str:
    """Digest of a loaded physical config (canonical JSON, so the formatting
    of the file does not matter)."""
    return S.sha256_hex(config)


def effective_config(config: Mapping[str, Any], *, model_record: Mapping[str, Any],
                     backend_kind: str, device_class: str) -> Dict[str, Any]:
    """What a session executes: the committed config, the model record, the
    backend kind and the device class. Its digest names the session directory
    and the run ids, so two different executions never share either."""
    S.check_in(backend_kind, S.BACKEND_KINDS, "backend kind")
    S.check_in(device_class, S.DEVICE_CLASSES, "device class")
    return {"physical": copy.deepcopy(dict(config)), "model": copy.deepcopy(dict(model_record)),
            "backend": backend_kind, "device_class": device_class}


def session_cells(config: Mapping[str, Any],
                  layouts: Optional[Sequence[str]] = None) -> Dict[str, List[str]]:
    """The cells of each regime, optionally restricted to the cells of the
    named layouts. The paced regime takes its pace from the ``on_demand``
    blocks of the soak: without that cell in the first regime it has no
    cells."""
    asap = list(config["cells"]["asap"])
    paced = list(config["cells"]["paced"])
    if layouts is not None:
        names = [layout_named(name).name for name in layouts]
        if not names or len(set(names)) != len(names):
            raise PhysicalError("a layout restriction needs distinct layout names")
        asap = [c for c in asap if cell_layout(c)[0].name in names]
        paced = [c for c in paced if cell_layout(c)[0].name in names]
        if not asap:
            raise PhysicalError("no cell of the first regime has one of the named layouts")
    if PILOT_CELL not in asap:
        paced = []
    return {"asap": asap, "paced": paced}


# ---------------------------------------------------------------- block order
def williams_square(n: int) -> List[List[int]]:
    """A Latin square of order n by the Williams construction: the first row
    is 0, 1, n-1, 2, n-2, ...; every further row adds one modulo n. Every
    symbol appears once in every row and every position. For even n every
    symbol follows every other symbol exactly once; for odd n the square and
    its mirror image together balance the neighbours."""
    if not _is_int(n) or n < 1:
        raise PhysicalError("the order of a square must be a positive integer")
    first = [0]
    lo, hi = 1, n - 1
    while len(first) < n:
        first.append(lo)
        lo += 1
        if len(first) < n:
            first.append(hi)
            hi -= 1
    return [[(x + i) % n for x in first] for i in range(n)]


def build_schedule(config: Mapping[str, Any], sequences: Sequence[str], *,
                   cells: Optional[Mapping[str, Sequence[str]]] = None,
                   smoke: bool = False) -> Dict[str, Any]:
    """The frozen block order of the measured blocks (``schedule.json`` with
    ``pace`` null).

    A unit is (regime, cycle, sequence): its n cells run in n rows of n
    blocks, ordered by a Williams square, so that inside a unit every cell
    has the same mean block index. For odd n the square is mirrored in odd
    cycles. The order of the sequences within a cycle and the assignment of
    cells to the symbols of the square are drawn from ``schedule.seed``; the
    two cycles of a mirrored pair share one assignment. ``smoke`` gives one
    cycle of the first regime and no paced block. ``schedule_digest`` covers
    the fields in front of it; it depends on no machine."""
    sequences = list(sequences)
    if not sequences or len(set(sequences)) != len(sequences):
        raise PhysicalError("a schedule needs a non-empty list of distinct sequences")
    cells = session_cells(config) if cells is None else {k: list(v) for k, v in cells.items()}
    sched = config["schedule"]
    seed = sched["seed"]
    plan = [("asap", cells.get("asap") or [], 1 if smoke else sched["asap_cycles"])]
    if not smoke:
        plan.append(("paced", cells.get("paced") or [], sched["paced_cycles"]))
    regimes: Dict[str, Any] = {}
    blocks: List[Dict[str, Any]] = []
    for regime, names, cycles in plan:
        if not names or cycles < 1:
            continue
        if len(set(names)) != len(names):
            raise PhysicalError(f"the cells of regime {regime} must be distinct")
        for cell in names:
            cell_layout(cell)
        n = len(names)
        square = williams_square(n)
        regimes[regime] = {"cells": list(names), "cycles": cycles}
        unit = 0
        for cycle in range(cycles):
            order = list(sequences)
            random.Random(M.derive_seed(seed, "sequences", regime, cycle)).shuffle(order)
            mirrored = n % 2 == 1 and cycle % 2 == 1
            for seq_id in order:
                symbols = list(names)
                random.Random(M.derive_seed(seed, "cells", regime, cycle // 2,
                                            seq_id)).shuffle(symbols)
                for row, line in enumerate(square):
                    for position, symbol in enumerate(reversed(line) if mirrored else line):
                        blocks.append({"block_no": len(blocks), "regime": regime,
                                       "cycle": cycle, "unit": unit, "row": row,
                                       "position": position, "seq_id": seq_id,
                                       "cell": symbols[symbol]})
                unit += 1
    if not blocks:
        raise PhysicalError("the schedule has no block")
    schedule: Dict[str, Any] = {"schema": S.PHYSICAL_SCHEMA, "seed": seed, "regimes": regimes,
                                "block_gap_ns": sched["block_gap_ns"], "blocks": blocks}
    schedule["schedule_digest"] = S.sha256_hex(schedule)
    schedule["pace"] = None
    return schedule


def schedule_digest(schedule: Mapping[str, Any]) -> str:
    """Digest of the fields of a schedule in front of ``schedule_digest``."""
    return S.sha256_hex({k: schedule[k] for k in ("schema", "seed", "regimes", "block_gap_ns",
                                                  "blocks")})


# ---------------------------------------------------------------- pacing
def pace_parameters(config: Mapping[str, Any], *, pilot_path_ns: int, n_requests: int,
                    logical_span_ns: int) -> Dict[str, Any]:
    """The pace of the paced regime, from integers only.

    ``scale = pilot_path_ns / (target_load * logical_span_ns)`` turns logged
    decision times into release times: replaying the logical span then takes
    the path time of the pilot blocks divided by the target load.
    ``lead_ns = lead_requests * ceil(pilot_path_ns / n_requests)`` is the
    release of the first request. The rule is in the config; the values
    depend on the pilot blocks of the session."""
    for name, value, lo in (("pilot_path_ns", pilot_path_ns, 0), ("n_requests", n_requests, 1),
                            ("logical_span_ns", logical_span_ns, 0)):
        if not _is_int(value) or value < lo:
            raise PhysicalError(f"{name} must be an integer of at least {lo}")
    load = config_fraction(config["pace"]["target_load"], "pace.target_load")
    lead_requests = config["pace"]["lead_requests"]
    scale = Fraction(pilot_path_ns) / (load * logical_span_ns) if logical_span_ns else Fraction(0)
    return {"target_load": PM.frac(load), "lead_requests": lead_requests,
            "pilot_path_ns": pilot_path_ns, "n_requests": n_requests,
            "logical_span_ns": logical_span_ns, "scale": PM.frac(scale),
            "lead_ns": lead_requests * -(-pilot_path_ns // n_requests)}


def release_times(items: Sequence[Item], pace: Mapping[str, Any]) -> List[int]:
    """Release offsets of the items of one block, in nanoseconds from the
    block start, in logged order.

    A request is released at ``lead_ns + floor(scale * (its logged decision
    time - the logged decision time of the first request))``; a library
    change by the same formula with its logical time (the time the macro
    became visible); the sequence start at 0. The offsets never decrease in
    logged order (an offset below its predecessor is raised to it), so one
    first-in-first-out server serves the items in logged order and a
    dependency event is released no later than the request that needs it."""
    scale = config_fraction(pace["scale"], "pace.scale")
    lead = pace["lead_ns"]
    first = next((item.logical_ns for item in items if item.kind == "request"), 0)
    out: List[int] = []
    last = 0
    for item in items:
        if item.kind == "event" and item.event == "sequence_start":
            raw = 0
        else:
            raw = lead + (max(0, item.logical_ns - first) * scale.numerator) // scale.denominator
        last = max(last, raw)
        out.append(last)
    return out


# ---------------------------------------------------------------- one block
@dataclass
class BlockOutcome:
    """What one block returns: its block record, its chunk records and the
    logical rows of the pass, as plain dicts. The block and chunk records
    are validated; the rows are validated by whoever writes them. ``host``
    holds device-wide readings that are kept with the host facts. ``error``
    is the exception that ended the block early (the block record then says
    so)."""

    block: Dict[str, Any]                 # a BlockRecord dict
    chunks: List[Dict[str, Any]]          # ChunkRecord dicts
    rows: List[Dict[str, Any]]            # ChoiceRecord dicts of this pass
    host: Dict[str, Any] = field(default_factory=dict)
    error: Optional[BaseException] = None


def _process_memory() -> Dict[str, Any]:
    """Memory counters of this process (measured sessions only)."""
    from .hostmem import process_memory
    return process_memory()


def _prefetch_keys(item: Item, tokens: TokenWorkload) -> Tuple[str, ...]:
    """What a prefetch may prepare at a dependency event: the preamble state
    and the library in force after the event. Nothing of a task is used."""
    if item.event == "sequence_start":
        return (tokens.env_key(), tokens.lib_key(item.library_key))
    return (tokens.lib_key(item.library_key),)


def run_block(executor: Any, engine: Engine, items: Sequence[Item], tokens: TokenWorkload,
              sentinel: DecisionInput, *, regime: str, releases: Optional[Sequence[int]],
              meta: Mapping[str, Any], gc_mode: str) -> BlockOutcome:
    """Run one block: one pass over ``items`` in the cell ``meta['cell']``.

    ``executor`` is an object with ``sentinel``, ``reset``, ``prefetch``,
    ``decide`` and ``stats``. Order: the device sentinel and the host
    sentinel; the block reset (retained states dropped, the collector run
    and, for ``gc_mode`` 'block_boundaries', disabled, the device idle, peak
    statistics reset); the items; one closing synchronisation. In regime
    'paced' item i is not started before ``releases[i]`` nanoseconds after
    the block start.

    The exact selection of a decision runs on the host right after its
    chunk and is part of its service time. Records are built after the
    closing synchronisation; nothing is written here. ``meta`` gives
    block_no, cycle, unit, row, position, seq_id, cell and, optionally,
    gap_overrun_ns of the gap in front of the block."""
    S.check_in(regime, S.PHYSICAL_REGIMES, "regime")
    S.check_in(gc_mode, GC_MODES, "gc mode")
    paced = regime == "paced"
    if paced != (releases is not None) or (paced and len(releases) != len(items)):
        raise PhysicalError("the paced regime, and only it, needs one release per item")
    layout, role = cell_layout(meta["cell"])
    prefetching = layout.prefetch == "events"
    measured = engine.number_status == "measured"
    inputs = [tokens.decision_input(item.request) if item.kind == "request" else None
              for item in items]
    keys = [_prefetch_keys(item, tokens) if item.kind == "event" and prefetching else None
            for item in items]

    sentinel_result = executor.sentinel(sentinel)
    host_sentinel = engine.host_sentinel_ns()
    executor.reset()
    collector_on = gc.isenabled()
    if gc_mode == "block_boundaries":
        gc.collect()
        gc.disable()
    done: List[Tuple[int, Any, Any, int, int]] = []    # item, result, selection, end, idle from
    n_events = 0
    error: Optional[BaseException] = None
    end: Optional[int] = None
    try:
        engine.sync()
        engine.reset_peaks()
        memory_start = engine.memory()
        cpu_start = time.process_time_ns() if measured else None
        start = engine.now_ns()
        idle_from = start
        try:
            for i, item in enumerate(items):
                if item.kind == "event":
                    n_events += 1
                    if keys[i] is None:
                        continue
                    if paced:
                        engine.wait_until(start + releases[i])
                    result = executor.prefetch(keys[i])
                    done.append((i, result, None, result.end_ns, idle_from))
                    idle_from = result.end_ns
                else:
                    if paced:
                        engine.wait_until(start + releases[i])
                    result = executor.decide(inputs[i])
                    selection = W.select(result.logprob_bits)
                    engine.host_work(sum(selection.n_tokens))
                    finished = engine.now_ns()
                    done.append((i, result, selection, finished, idle_from))
                    idle_from = finished
            engine.sync()
            end = engine.now_ns()
        except (ExecutionError, KeyboardInterrupt) as exc:
            error = exc
    finally:
        if gc_mode == "block_boundaries" and collector_on:
            gc.enable()
    complete = error is None
    if complete:
        memory_end = engine.memory()
        sensors = engine.sensors()
        cpu_ns = time.process_time_ns() - cpu_start if measured else None
        working_set = _process_memory().get("working_set_bytes") if measured else None
        stats = executor.stats()
    else:
        end = idle_from
        memory_end, sensors, cpu_ns, working_set = {}, None, None, None
        stats = {}
    release = getattr(executor, "release", None)
    if release is not None:
        release()                   # no state of this cell outlives its block

    base = {"block_no": meta["block_no"], "regime": regime, "cell": meta["cell"],
            "layout": layout.name, "seq_id": meta["seq_id"], "clock": engine.clock,
            "status": engine.number_status}

    def chunk(chunk_no: int, kind: str, result: Any, *, end_ns: int, request_id: Optional[str],
              event: Optional[str], event_position: bool, release_ns: Optional[int],
              idle: Optional[int]) -> Dict[str, Any]:
        wait = None if release_ns is None else result.start_ns - release_ns
        record = dict(base)
        record.update({
            "chunk_no": chunk_no, "kind": kind, "request_id": request_id, "event": event,
            "event_position": event_position, "release_ns": release_ns, "queue_wait_ns": wait,
            "release_lag_ns": wait if release_ns is not None and idle <= release_ns else None,
            "start_ns": result.start_ns, "end_ns": end_ns, "pre_sync_ns": result.pre_sync_ns,
            "prep_ns": result.prep_ns, "launch_ns": result.launch_ns, "wait_ns": result.wait_ns,
            "select_ns": end_ns - result.end_ns, "service_ns": end_ns - result.start_ns,
            "device_span_ns": result.device_span_ns, "dep_span_ns": result.dep_span_ns,
            "h2d_bytes": result.h2d_bytes, "d2h_bytes": result.d2h_bytes,
            "h2d_calls": result.h2d_calls, "d2h_calls": result.d2h_calls,
            "forward_calls": result.forward_calls, "positions": result.positions,
            "deps": [list(pair) for pair in result.deps], "state_bytes": result.state_bytes})
        S.ChunkRecord.from_dict(record)       # validates; the plain dict is what is written
        return record

    chunks = [chunk(0, "sentinel", sentinel_result, end_ns=sentinel_result.end_ns,
                    request_id=None, event=None, event_position=False, release_ns=None,
                    idle=None)]
    rows: List[Dict[str, Any]] = []
    path = off_path = event_path = latency = event_latency = queue_wait = 0
    timely = late = 0
    for i, result, selection, finished, idle in done:
        item = items[i]
        release = start + releases[i] if paced else None
        if selection is None:
            chunks.append(chunk(len(chunks), "prefetch", result, end_ns=finished,
                                request_id=None, event=item.event, event_position=False,
                                release_ns=release, idle=idle))
            off_path += finished - result.start_ns
            if paced:
                needed = next(start + releases[j] for j in range(i + 1, len(items))
                              if items[j].kind == "request")
                timely += finished <= needed
                late += finished > needed
            continue
        if result.request_id != item.request.request_id:
            raise PhysicalError("a decision chunk answers another request than the one issued")
        at_event = item.event is not None
        chunks.append(chunk(len(chunks), "decision", result, end_ns=finished,
                            request_id=item.request.request_id, event=item.event,
                            event_position=at_event, release_ns=release, idle=idle))
        service = finished - result.start_ns
        path += service
        event_path += service if at_event else 0
        if paced:
            latency += finished - release
            event_latency += finished - release if at_event else 0
            queue_wait += result.start_ns - release
        rows.append(W.choice_record(item.request, selection).to_dict())
    work = chunks[1:]
    spans = [c["device_span_ns"] for c in work]
    span = end - (start + releases[0]) if paced and releases else 0
    allocator = {name: (memory_end[name] - memory_start[name]
                        if memory_end.get(name) is not None
                        and memory_start.get(name) is not None else None)
                 for name in _ALLOCATOR_COUNTERS}
    block = {
        "block_no": meta["block_no"], "regime": regime, "cycle": meta["cycle"],
        "unit": meta["unit"], "row": meta["row"], "position": meta["position"],
        "seq_id": meta["seq_id"], "cell": meta["cell"], "layout": layout.name, "role": role,
        "clock": engine.clock, "status": engine.number_status, "n_requests": len(rows),
        "n_events": n_events, "n_prefetch": sum(1 for c in work if c["kind"] == "prefetch"),
        "start_ns": start, "end_ns": end, "wall_ns": end - start, "path_ns": path,
        "off_path_ns": off_path, "event_path_ns": event_path,
        "steady_path_ns": path - event_path,
        "device_span_ns": None if any(v is None for v in spans) else sum(spans),
        "latency_ns": latency if paced else None,
        "event_latency_ns": event_latency if paced else None,
        "queue_wait_ns": queue_wait if paced else None,
        "load": (PM.frac(Fraction(path + off_path, span) if span > 0 else Fraction(0))
                 if paced else None),
        "sentinel_ns": chunks[0]["service_ns"], "host_sentinel_ns": host_sentinel,
        "gap_overrun_ns": meta.get("gap_overrun_ns", 0),
        "prefetch_timely": timely if paced else None, "prefetch_late": late if paced else None,
        "hbm_allocated_peak_bytes": memory_end.get("allocated_peak_bytes"),
        "hbm_allocated_start_bytes": memory_start.get("allocated_bytes"),
        "hbm_reserved_bytes": memory_end.get("reserved_bytes"),
        "state_bytes_peak": max([c["state_bytes"] for c in work], default=0),
        # device-wide memory is a device fact: the readings go to host.json
        "device_free_start_bytes": None, "device_free_end_bytes": None,
        "device_total_bytes": None,
        "allocator_events": None if all(v is None for v in allocator.values()) else allocator,
        "host_working_set_bytes": working_set, "host_cpu_ns": cpu_ns, "sensors": sensors,
        "logical_hash": S.records_hash(rows) if complete else None, "complete": complete,
    }
    for name in _CHUNK_SUMS:
        block[name] = sum(c[name] for c in work)
    for name in _STAT_KEYS:
        block[name] = stats.get(name, 0)
    host = {"device_free_start_bytes": memory_start.get("device_free_bytes"),
            "device_free_end_bytes": memory_end.get("device_free_bytes"),
            "device_total_bytes": memory_start.get("device_total_bytes")}
    S.BlockRecord.from_dict(block)
    return BlockOutcome(block=block, chunks=chunks, rows=rows, host=host, error=error)


# ---------------------------------------------------------------- session
@dataclass
class SessionResult:
    """Outcome of ``run_session``. ``status`` is 'complete', 'incomplete' or
    'refused'; ``reason`` is a reason code when it is not 'complete';
    ``label`` is the identity label of a complete session."""

    session_dir: Path
    status: str
    reason: Optional[str]
    label: Optional[str]


ExecutorFactory = Callable[[Engine, LayoutSpec, str, Mapping[str, DependencyInput]], Any]


def _default_executor(engine: Engine, layout: LayoutSpec, cell: str,
                      deps: Mapping[str, DependencyInput]) -> Any:
    from .executor import LayoutExecutor
    return LayoutExecutor(engine, layout, deps)


def refusal_code(exc: BaseException) -> Optional[str]:
    """The reason code when ``exc`` says that nothing can be measured: a
    BackendUnavailable, or a contract error that carries one of the codes
    (the refusal of a model pin). None for any other exception."""
    if isinstance(exc, BackendUnavailable):
        return exc.code
    code = getattr(exc, "code", None)
    return code if isinstance(exc, SchemaError) and code in UNAVAILABLE_CODES else None


def _write_json(path: Path, obj: Any, *, exact: bool = True) -> None:
    if exact:
        S.canonical_json(obj)             # refuses floats
    text = json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _write_rows(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    with JsonlWriter(path) as writer:
        writer.append_batch(rows)


def session_directory(runs_root: Path, repo_root: Path, effective_digest: str,
                      session_index: int) -> Path:
    """``<runs root>/physical/<12 hex of the effective digest>-s<index>``.

    SessionDirError when the index is not a non-negative integer, when the
    runs root lies inside the repository and not under ``runs/``, or when
    the directory exists and is not empty."""
    if not _is_int(session_index) or session_index < 0:
        raise SessionDirError("the session index must be a non-negative integer")
    repo_root = Path(repo_root).resolve()
    root = Path(runs_root)
    root = (root if root.is_absolute() else repo_root / root).resolve()
    if (root == repo_root or repo_root in root.parents) \
            and root != repo_root / "runs" and repo_root / "runs" not in root.parents:
        raise SessionDirError("a runs root inside the repository must lie under runs/")
    session_dir = root / "physical" / f"{effective_digest[:12]}-s{session_index}"
    if session_dir.exists() and (not session_dir.is_dir() or any(session_dir.iterdir())):
        raise SessionDirError(f"the session directory {session_dir.name} exists and is not "
                              "empty; a session is never resumed, use another session index")
    return session_dir


def _host_env() -> Dict[str, str]:
    out = {}
    for name, is_path in HOST_ENV:
        value = os.environ.get(name)
        if value is None:
            out[name] = "unset"
        elif is_path or "/" in value or "\\" in value:
            out[name] = "set"
        else:
            out[name] = value
    return out


def _clock_record(engine: Optional[Engine]) -> Dict[str, Any]:
    """Name, implementation and resolution of the session clock, and the
    smallest step seen between readings (measured clocks only)."""
    if engine is None or engine.clock != "perf_counter_ns":
        return {"name": "fake" if engine is not None else NOT_RECORDED,
                "implementation": "a counter advanced by the backend",
                "resolution": NOT_RECORDED, "observed_step_ns": None}
    info = time.get_clock_info("perf_counter")
    step: Optional[int] = None
    last = engine.now_ns()
    for _ in range(20000):
        now = engine.now_ns()
        if now != last:
            step = now - last if step is None else min(step, now - last)
            last = now
    return {"name": engine.clock, "implementation": str(info.implementation),
            "resolution": f"{round(info.resolution * 1_000_000_000)} ns",
            "observed_step_ns": step}


class _Passes:
    """Logical rows of the measured passes of every cell: the first pass of a
    cell over a sequence is kept, every later pass is compared with it."""

    def __init__(self, cells: Sequence[str], sequences: Sequence[str]) -> None:
        self.sequences = list(sequences)
        self.first: Dict[str, Dict[str, List[Dict[str, Any]]]] = {c: {} for c in cells}
        self.passes: Dict[str, List[Dict[str, Any]]] = {c: [] for c in cells}
        self.reference: Dict[str, Tuple[str, int, List[Dict[str, Any]]]] = {}
        self.written: Dict[str, bool] = {c: False for c in cells}

    @staticmethod
    def _differing(rows: Sequence[Mapping[str, Any]],
                   against: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
        out = [row for k, row in enumerate(rows) if k >= len(against) or row != against[k]]
        return out[:MISMATCH_ROWS]

    def add(self, block: Mapping[str, Any], rows: List[Dict[str, Any]]
            ) -> List[Dict[str, Any]]:
        """Record one measured pass; return the mismatch rows it produces."""
        cell, seq_id = block["cell"], block["seq_id"]
        out: List[Dict[str, Any]] = []
        first = self.first[cell].get(seq_id)
        if first is None:
            self.first[cell][seq_id] = rows
            ref = self.reference.setdefault(seq_id, (cell, block["block_no"], rows))
            if ref[2] != rows:
                out = [{"kind": "cell", "block_no": block["block_no"], "cell": cell,
                        "seq_id": seq_id, "against": {"cell": ref[0], "block_no": ref[1]},
                        "row": dict(row)} for row in self._differing(rows, ref[2])]
            equal = True
        else:
            equal = rows == first
            if not equal:
                head = self.passes[cell][[p["seq_id"] for p in self.passes[cell]].index(seq_id)]
                out = [{"kind": "pass", "block_no": block["block_no"], "cell": cell,
                        "seq_id": seq_id,
                        "against": {"cell": cell, "block_no": head["block_no"]},
                        "row": dict(row)} for row in self._differing(rows, first)]
        self.passes[cell].append({"block_no": block["block_no"], "seq_id": seq_id,
                                  "regime": block["regime"],
                                  "logical_hash": block["logical_hash"], "equal": equal})
        return out

    def ready(self, cell: str) -> bool:
        """True once, when the first pass of every sequence of ``cell`` exists."""
        if self.written[cell] or any(s not in self.first[cell] for s in self.sequences):
            return False
        self.written[cell] = True
        return True

    def choices(self, cell: str) -> List[Dict[str, Any]]:
        return [row for s in self.sequences for row in self.first[cell].get(s, [])]

    def hashes(self, cell: str) -> Dict[str, Any]:
        rows = self.choices(cell)
        return {"requests_hash": S.sha256_hex([row["request_id"] for row in rows]),
                "sequence_hashes": {s: S.records_hash(self.first[cell][s])
                                    for s in self.sequences if s in self.first[cell]},
                "logical_hash": S.records_hash(rows), "passes": list(self.passes[cell]),
                "pass_invariant": all(p["equal"] for p in self.passes[cell]),
                "n_passes": len(self.passes[cell])}


def run_session(config_path: Path, backend: Backend, *, repo_root: Path, runs_root: Path,
                session_index: int = 0, layouts: Optional[Sequence[str]] = None,
                smoke: bool = False, executor_factory: Optional[ExecutorFactory] = None,
                notify: Optional[Callable[[str], None]] = None,
                workload_transform: Optional[Callable[[TextWorkload], TextWorkload]] = None
                ) -> SessionResult:
    """Run one session and write its directory; then summarise it.

    ``layouts`` restricts the cells to those of the named layouts; ``smoke``
    runs the first requests of every sequence, one cycle of the first regime
    and no paced block. Both mark the session as not preregistered.
    ``notify`` receives two lines: the banner once the backend has started
    and passed its self-test (so a refusal prints none), and the expected
    duration of the measured blocks after the soak.
    ``executor_factory(engine, layout, cell, deps)`` and
    ``workload_transform`` are for tests only (scripted executors, planted
    faults, synthetic variants of the workload); the default executor is
    ``executor.LayoutExecutor``.

    A refusal before the session directory exists (an invalid config, a
    refused model pin, an existing directory, or a backend that cannot start:
    missing or unsupported libraries, no device, model files that fail their
    pin) raises and writes nothing; the backend starts before the directory
    is created. After that the result says what happened: 'refused' with a
    reason code when the backend cannot measure (a failed self-test,
    ``adapter_selftest``; a workload over a ceiling, ``workload_ceiling``),
    'incomplete' when an execution error or
    an interrupt ended the session, 'complete' otherwise. ``host.json`` is
    written in every case, with the status."""
    repo_root = Path(repo_root).resolve()
    config_path = Path(config_path)
    config_path = config_path if config_path.is_absolute() else repo_root / config_path
    config = load_physical_config(config_path)
    sequences = list(config["workload"]["sequences"])
    cells = session_cells(config, layouts)
    schedule = build_schedule(config, sequences, cells=cells, smoke=smoke)
    limit = SMOKE_REQUESTS if smoke else None
    overrides = {"layouts": None if layouts is None else list(layouts), "smoke": bool(smoke),
                 "request_limit": limit}
    S.check_in(backend.kind, S.BACKEND_KINDS, "backend kind")
    S.check_in(backend.number_status, S.NUMBER_STATUSES, "number status")
    model_record = backend.model_record()
    effective = effective_config(config, model_record=model_record, backend_kind=backend.kind,
                                 device_class=backend.device_class)
    effective_digest = S.sha256_hex(effective)
    session_dir = session_directory(Path(runs_root), repo_root, effective_digest, session_index)
    # The backend starts before the directory exists: a refusal here (libraries,
    # device, model files) raises and leaves nothing behind, so the same command
    # gives the same reason again.
    backend.start()
    session_dir.mkdir(parents=True, exist_ok=True)
    run = _Session(config=config, config_path=config_path, backend=backend, repo_root=repo_root,
                   session_dir=session_dir, session_index=session_index, cells=cells,
                   schedule=schedule, limit=limit, overrides=overrides,
                   model_record=model_record, effective=effective,
                   effective_digest=effective_digest,
                   executor_factory=executor_factory or _default_executor, notify=notify,
                   workload_transform=workload_transform)
    return run.run()


class _Session:
    """State of one session; ``run`` performs it and always writes host.json."""

    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)
        self.sequences: List[str] = list(self.config["workload"]["sequences"])
        self.all_cells: List[str] = list(self.cells["asap"]) + [
            c for c in self.cells["paced"] if c not in self.cells["asap"]]
        self.status, self.reason, self.label = "incomplete", "error", None
        self.engine: Optional[Engine] = None
        self.text: Optional[TextWorkload] = None
        self.tokens: Optional[TokenWorkload] = None
        self.logic_dir: Optional[Path] = None
        self.digests: Dict[str, Optional[str]] = {
            "text_digest": None, "token_digest": None, "stack_digest": None,
            "inventory_digest": None}
        self.cell_rows: List[Dict[str, Any]] = []
        self.soak = {"rounds": 0, "stable": False}
        self.flags = {"drift": False, "low_device_memory": False, "gap_overrun": False,
                      "overloaded": False}
        self.read_bytes = 0
        self.free_readings: List[List[Any]] = []
        self.device_total: Optional[int] = None
        self.measured_blocks: List[Dict[str, Any]] = []
        self.passes = _Passes(self.all_cells, self.sequences)
        self.writers: Dict[str, JsonlWriter] = {}
        self.gap_overrun = 0
        self.host: Dict[str, Any] = {
            "note": "host, device and model facts of one session; outside every hash",
            "status": self.status, "session_index": self.session_index,
            "wall_start_ns": time.time_ns(), "wall_end_ns": None,
            "python": {"version": platform.python_version(),
                       "implementation": platform.python_implementation()},
            "platform": {"system": platform.system(), "machine": platform.machine()},
            "clock": _clock_record(None), "env": _host_env(),
            "threads": {"configured": self.config["execution"]["num_threads"],
                        "cpu_count": os.cpu_count(),
                        "python_threads": threading.active_count()},
            "stack": NOT_RECORDED, "inventory": NOT_RECORDED, "model": self.model_record,
            "setup": NOT_RECORDED, "self_test": NOT_RECORDED, "floors": NOT_RECORDED,
            "sync_check": NOT_RECORDED,
            "memory_guard": {"budget": dict(self.config["budget"])},
            "peak_host": NOT_RECORDED, "close": NOT_RECORDED}

    # ------------------------------------------------------------ helpers
    def _say(self, text: str) -> None:
        if self.notify is not None:
            self.notify(text)

    def _writer(self, name: str) -> JsonlWriter:
        if name not in self.writers:
            path = self.session_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            self.writers[name] = JsonlWriter(path)
        return self.writers[name]

    def _items(self, seq_id: str) -> Tuple[Item, ...]:
        return self.items[seq_id]

    # ------------------------------------------------------------ phases
    def _logic(self) -> None:
        logic = self.config["logic"]
        logic_config = self.repo_root / logic["config"]
        result = R.run_arm(logic_config, logic["arm"], runs_root=self.session_dir / "logic",
                           repo_root=self.repo_root, seed_set=logic["seed_set"])
        report = R.replay_log(result.run_dir, repo_root=self.repo_root)
        if not (report["ok"] and report["hashes_match"]):
            raise PhysicalError("the regenerated logic trace does not replay")
        self.logic_dir = result.run_dir
        self.logic_manifest = M.read_manifest(result.run_dir / "manifest.json")
        stage1 = M.load_config(logic_config)
        store = FixtureStore(self.repo_root / stage1["fixtures_root"])
        text = W.build_text_workload(result.run_dir, store, self.sequences)
        if self.workload_transform is not None:
            text = self.workload_transform(text)
        self.text = text
        self.items = {s: text.items(s, limit=self.limit) for s in self.sequences}
        self.n_requests = sum(1 for s in self.sequences for item in self.items[s]
                              if item.kind == "request")
        self.n_candidates = sum(len(item.request.candidates) for s in self.sequences
                                for item in self.items[s] if item.kind == "request")
        header = W.workload_header(text)
        self.digests["text_digest"] = header["text_digest"]
        _write_json(self.session_dir / "workload.json", header)
        _write_rows(self.session_dir / "workload.text.jsonl",
                    [request.to_dict() for request in text.requests])
        report_file = result.run_dir / R.SIM_REPORT_FILE
        logic_read = json.loads(report_file.read_text(encoding="utf-8"))["totals"].get(
            "storage_read_bytes", 0) if report_file.is_file() else 0
        self.read_bytes = self.config_path.stat().st_size + logic_config.stat().st_size \
            + logic_read

    def _start(self) -> None:
        backend = self.backend
        backend.start()
        engine = self.engine = backend.engine()
        S.check_in(engine.clock, S.PHYSICAL_CLOCKS, "clock")
        if engine.number_status != backend.number_status \
                or (engine.number_status == "simulated") != (engine.clock == "fake"):
            raise PhysicalError("the engine and the backend disagree about the number status")
        work = self.config["workload"]
        ceilings = {name: work[name] for name in W.CEILING_KEYS}
        encoder = "toy-utf8" if self.model_record.get("kind") == "toy" \
            else str(self.model_record.get("tokenizer_sha256"))
        before = engine.now_ns()
        tokens = self.tokens = W.tokenize_workload(
            self.text, backend.encode, encoder=encoder, prepend_ids=backend.prepend_ids(),
            ceilings=ceilings, max_positions=backend.max_positions())
        tokenise_ns = engine.now_ns() - before
        header = W.token_header(self.text, tokens, ceilings)
        self.digests["token_digest"] = header["token_digest"]
        _write_json(self.session_dir / "tokens.json", header)
        _write_rows(self.session_dir / "workload.tokens.jsonl",
                    [W.token_row(tokens, request) for request in self.text.requests])
        self.deps = tokens.dependencies()
        self.sentinel = tokens.decision_input(self.text.warmup[0])
        try:
            self_test = backend.self_test(self.sentinel, self.deps)
        except BackendUnavailable as exc:
            self.host["self_test"] = getattr(exc, "record", NOT_RECORDED)
            raise
        self.host["self_test"] = self_test
        if isinstance(self_test, Mapping) and self_test.get("passed") is False:
            raise BackendUnavailable("adapter_selftest")
        self.host["floors"] = backend.floors()
        self.host["sync_check"] = backend.sync_check(self.sentinel, self.deps)
        setup = dict(backend.setup_record())
        components = dict(setup.get("components") or {})
        components["tokenise_workload_ns"] = {"value": tokenise_ns, "unit": "ns",
                                              "status": engine.number_status}
        setup["components"] = components
        self.host["setup"] = setup
        stack, inventory = backend.stack_record(), backend.inventory()
        self.host["stack"], self.host["inventory"] = stack, inventory
        self.host["clock"] = _clock_record(engine)
        self.digests["stack_digest"] = S.sha256_hex(stack)
        self.digests["inventory_digest"] = S.sha256_hex(inventory)
        self.read_bytes += backend.storage_read_bytes()

    def _manifests(self) -> None:
        for cell in self.all_cells:
            layout, role = cell_layout(cell)
            manifest = M.build_physical_manifest(
                self.config, self.logic_manifest, cell=cell, layout=layout, role=role,
                model_record=self.model_record, stack_digest=self.digests["stack_digest"],
                inventory_digest=self.digests["inventory_digest"],
                device_class=self.backend.device_class,
                simulated=self.backend.number_status == "simulated",
                effective_digest=self.effective_digest, n_requests=self.n_requests,
                repo_root=self.repo_root, preamble_sha256=S.sha256_text(self.text.preamble),
                workload_digests={"text_digest": self.digests["text_digest"],
                                  "token_digest": self.digests["token_digest"]})
            (self.session_dir / cell).mkdir(exist_ok=True)
            M.write_manifest(self.session_dir / cell, manifest)
            self.cell_rows.append({"cell": cell, "layout": layout.name, "role": role,
                                   "physical_arm": layout.physical_arm(),
                                   "run_id": manifest.run_id,
                                   "manifest_hash": manifest.manifest_hash()})
        self.executors = {cell: self.executor_factory(self.engine, cell_layout(cell)[0], cell,
                                                      self.deps) for cell in self.all_cells}

    def _block(self, meta: Dict[str, Any], regime: str,
               releases: Optional[Sequence[int]]) -> Dict[str, Any]:
        """Run one block, write its records, wait out the gap."""
        meta = dict(meta, gap_overrun_ns=self.gap_overrun)
        outcome = run_block(self.executors[meta["cell"]], self.engine,
                            self._items(meta["seq_id"]), self.tokens, self.sentinel,
                            regime=regime, releases=releases, meta=meta,
                            gc_mode=self.config["schedule"]["gc"])
        block = outcome.block
        self._writer("chunks.jsonl").append_batch(outcome.chunks)
        self._writer("blocks.jsonl").append_batch([block])
        self.free_readings.append([regime, block["block_no"],
                                   outcome.host.get("device_free_start_bytes"),
                                   outcome.host.get("device_free_end_bytes")])
        if outcome.host.get("device_total_bytes") is not None:
            self.device_total = outcome.host["device_total_bytes"]
        free = outcome.host.get("device_free_start_bytes")
        if free is not None and free < self.config["budget"]["min_free_bytes"]:
            self.flags["low_device_memory"] = True
        if regime != "soak" and outcome.error is None:
            self.measured_blocks.append(block)
            cell = block["cell"]
            mismatch = self.passes.add(block, outcome.rows)
            if mismatch:
                self._writer(f"{cell}/mismatch.jsonl").append_batch(mismatch)
            if self.passes.ready(cell):
                rows = self.passes.choices(cell)
                for row in rows:
                    S.ChoiceRecord.from_dict(row)
                self._writer(f"{cell}/choices.jsonl").append_batch(rows)
        if outcome.error is not None:
            raise outcome.error
        target = block["end_ns"] + self.config["schedule"]["block_gap_ns"]
        self.gap_overrun = max(0, self.engine.now_ns() - target)
        self.engine.wait_until(target)
        return block

    def _soak(self) -> List[Dict[str, Any]]:
        """Unmeasured rounds over every cell of the first regime and every
        sequence; returns the blocks of the last round."""
        sched = self.config["schedule"]
        tolerance = config_fraction(sched["soak_tolerance"], "schedule.soak_tolerance")
        readings: List[int] = []
        number = 0
        while True:
            last_round: List[Dict[str, Any]] = []
            for k, seq_id in enumerate(self.sequences):
                for position, cell in enumerate(self.cells["asap"]):
                    meta = {"block_no": number, "cycle": self.soak["rounds"],
                            "unit": self.soak["rounds"] * len(self.sequences) + k, "row": 0,
                            "position": position, "seq_id": seq_id, "cell": cell}
                    block = self._block(meta, "soak", None)
                    readings.append(block["sentinel_ns"])
                    last_round.append(block)
                    number += 1
            self.soak["rounds"] += 1
            if self.soak["rounds"] >= sched["soak_min_rounds"] and len(readings) >= 3:
                low, mid, high = sorted(readings[-3:])
                if (high - low) * tolerance.denominator <= tolerance.numerator * mid:
                    self.soak["stable"] = True
                    return last_round
            if self.soak["rounds"] >= sched["soak_max_rounds"]:
                return last_round

    def _freeze(self, pilot: Sequence[Mapping[str, Any]]) -> Dict[str, List[int]]:
        """Set the pace from the pilot blocks, write schedule.json, announce
        the expected duration. Returns the release offsets per sequence."""
        releases: Dict[str, List[int]] = {}
        if "paced" in self.schedule["regimes"]:
            blocks = [b for b in pilot if b["cell"] == PILOT_CELL]
            span = 0
            for seq_id in self.sequences:
                times = [item.logical_ns for item in self.items[seq_id]
                         if item.kind == "request"]
                span += times[-1] - times[0]
            pace = pace_parameters(self.config,
                                   pilot_path_ns=sum(b["path_ns"] for b in blocks),
                                   n_requests=sum(b["n_requests"] for b in blocks),
                                   logical_span_ns=span)
            self.schedule["pace"] = pace
            releases = {s: release_times(self.items[s], pace) for s in self.sequences}
        _write_json(self.session_dir / "schedule.json", self.schedule)
        walls = {(b["cell"], b["seq_id"]): b["wall_ns"] for b in pilot}
        per_seq = {s: max(w for (c, q), w in walls.items() if q == s) for s in self.sequences}
        gap = self.config["schedule"]["block_gap_ns"]
        extra = max(b["sentinel_ns"] for b in pilot) + gap
        total = 0
        for entry in self.schedule["blocks"]:
            seq_id = entry["seq_id"]
            if entry["regime"] == "paced":
                total += releases[seq_id][-1] + per_seq[seq_id] // max(
                    1, len(releases[seq_id]))
            else:
                total += walls.get((entry["cell"], seq_id), per_seq[seq_id])
            total += extra
        how = "simulated, on the fake clock" if self.engine.number_status == "simulated" \
            else "measured, from the soak of this session"
        self._say(f"expected duration of the measured blocks ({how}): "
                  f"{PM.decimal(Fraction(total, 1_000_000_000), 1)} s")
        return releases

    def _measure(self, releases: Mapping[str, Sequence[int]]) -> None:
        for entry in self.schedule["blocks"]:
            paced = entry["regime"] == "paced"
            self._block({k: entry[k] for k in ("block_no", "cycle", "unit", "row", "position",
                                              "seq_id", "cell")},
                        entry["regime"], releases[entry["seq_id"]] if paced else None)

    def _close(self) -> None:
        self.engine.sync()
        closing = self.backend.close()
        self.host["close"] = closing
        if isinstance(closing, Mapping) and closing.get("model_files_unchanged") is False:
            self.status, self.reason = "incomplete", "model_changed"
        else:
            self.status, self.reason = "complete", None

    # ------------------------------------------------------------ records
    def _finish_files(self) -> None:
        """Close the record files and write what the session knows: the
        hashes of every cell, the flags, session.json."""
        for writer in self.writers.values():
            writer.close()
        self.writers = {}
        for cell in self.all_cells:
            if self.passes.passes[cell] and (self.session_dir / cell).is_dir():
                _write_json(self.session_dir / cell / "hashes.json", self.passes.hashes(cell))
        if self.measured_blocks:
            derived = PM.block_flags(self.measured_blocks, self.config["analysis"])
            self.flags.update(derived)
        files = {}
        for path in sorted(self.session_dir.rglob("*")):
            rel = path.relative_to(self.session_dir).as_posix()
            if path.is_file() and not rel.startswith("logic/") \
                    and rel not in PM.UNHASHED_FILES:
                files[rel] = S.sha256_bytes(path.read_bytes())
        logic = dict(self.text.logic) if self.text is not None else None
        engine = self.engine
        session = {
            "schema": S.PHYSICAL_SCHEMA, "session_id": self.session_dir.name,
            "session_index": self.session_index, "stage": S.PHYSICAL_STAGE,
            "status": self.status, "reason": self.reason, "backend_kind": self.backend.kind,
            "device_class": self.backend.device_class,
            "number_status": self.backend.number_status,
            "clock": engine.clock if engine is not None else None,
            "config_digest": physical_config_digest(self.config),
            "effective_digest": self.effective_digest, "logic": logic,
            "workload": {"text_digest": self.digests["text_digest"],
                         "token_digest": self.digests["token_digest"],
                         "n_requests": getattr(self, "n_requests", None),
                         "n_candidates": getattr(self, "n_candidates", None)},
            "model_record_digest": S.sha256_hex(self.model_record),
            "stack_digest": self.digests["stack_digest"],
            "inventory_digest": self.digests["inventory_digest"], "cells": self.cell_rows,
            "schedule_digest": self.schedule["schedule_digest"],
            "seeds": dict(self.logic_manifest.seeds, schedule=self.config["schedule"]["seed"])
            if self.text is not None else None,
            "overrides": self.overrides,
            "preregistered": self.overrides["layouts"] is None and not self.overrides["smoke"],
            "soak": dict(self.soak), "flags": dict(self.flags),
            "storage": {"read_bytes": self.read_bytes}, "files": files}
        _write_json(self.session_dir / "session.json", session)

    def _finish_host(self) -> None:
        host = self.host
        host["status"] = self.status if self.reason is None else f"{self.status}: {self.reason}"
        host["wall_end_ns"] = time.time_ns()
        guard = host["memory_guard"]
        guard["device_total_bytes"] = self.device_total
        guard["device_free_bytes"] = [r for r in self.free_readings if r[2] is not None]
        guard["low_device_memory"] = self.flags["low_device_memory"]
        if self.engine is not None and self.engine.number_status == "measured":
            try:
                host["peak_host"] = _process_memory()
            except Exception as exc:          # host facts never fail a session
                host["peak_host"] = {"source": "not_available", "error": type(exc).__name__}
        _write_json(self.session_dir / "host.json", {k: host[k] for k in HOST_KEYS},
                    exact=False)

    # ------------------------------------------------------------ run
    def run(self) -> SessionResult:
        _write_json(self.session_dir / "config.json", self.effective)
        try:
            try:
                self._logic()
                self._start()
                self._manifests()
            except BaseException as exc:
                code = refusal_code(exc)
                if code is None:
                    raise
                self.status, self.reason = "refused", code
            else:
                self._say(S.SIMULATED_PHYSICAL_BANNER
                          if self.engine.number_status == "simulated" else S.MEASURED_BANNER)
                pilot = self._soak()
                releases = self._freeze(pilot)
                self._measure(releases)
                self._close()
        except ExecutionError as exc:
            self.status, self.reason = "incomplete", exc.code
        except KeyboardInterrupt:
            self.status, self.reason = "incomplete", "interrupted"
        finally:
            try:
                self._finish_files()
            finally:
                self._finish_host()
        if self.status == "complete":
            summary = PM.summarize_session(self.session_dir, repo_root=self.repo_root)
            self.label = summary["identity"]["label"]
        return SessionResult(session_dir=self.session_dir, status=self.status,
                             reason=self.reason, label=self.label)
