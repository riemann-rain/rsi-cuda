"""Identity verdict, layout contrasts and the summary of a session of stage
``physical_factorial``. Standard library only; exact arithmetic.

Everything here is a function of the files of a session directory. Nothing
is executed and no optional library is imported, so a summary can be
re-derived anywhere and compared with the stored one.

Identity comes first. The logical records of a session must be the same in
every pass of a cell (pass invariance) and in every cell (layout
invariance); only then do differences in time carry the label ``physical``.
A mismatch is a failure of the session: it is listed, never dropped, and no
request is ever left out of a statistic.

Contrasts compare two cells unit by unit. A unit is (regime, cycle,
sequence); the value of a cell in a unit is the mean of a block statistic
over its blocks of the unit. The same-layout control (a second run of one
layout under another cell name, in the same rotation) gives the floor: the
largest absolute control difference of the session. A contrast is labelled
``outside_noise`` only when its median exceeds that floor and nearly all
units agree in sign; otherwise it is inside the floor, which is the smallest
difference the session could have shown. There are no p-values and nothing
is pooled across sessions.

Every number keeps the status of its session: ``simulated`` (toy backend,
fake clock) or ``measured`` (one machine, one session). Components keep
their own names and units and are never added to each other; peaks are kept
apart from sums.
"""

from __future__ import annotations

import json
import re
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import manifest as M
from . import metrics
from . import schema as S
from . import workload as W
from .events import read_jsonl
from .resource import (CONTRACT_METRIC_SOURCES, LAYOUT_ARM_LABELS, PHYSICAL_COMPONENTS,
                       cell_layout)
from .schema import MetricValue, SchemaError

# Contrast -> (first cell, second cell); a difference is second minus first.
CONTRASTS: Dict[str, Tuple[str, str]] = {
    "reuse": ("recompute", "on_demand"), "prefetch": ("on_demand", "prefetch_deps"),
    "combined": ("recompute", "prefetch_deps"), "twin": ("on_demand", "on_demand-twin")}
# The same-layout control: its differences give the floor of the other three.
CONTROL_CONTRAST = "twin"
STATISTICS: Dict[str, Tuple[str, ...]] = {
    "asap": ("block_wall_ns", "path_ns", "off_path_ns", "event_path_ns", "steady_path_ns",
             "device_span_ns"),
    "paced": ("latency_ns", "event_latency_ns", "queue_wait_ns", "path_ns", "off_path_ns")}
# Statistic -> field of a block record, where the two names differ.
STATISTIC_FIELDS: Dict[str, str] = {"block_wall_ns": "wall_ns"}
MEASURED_REGIMES: Tuple[str, ...] = ("asap", "paced")
COLD_HOT_KEYS: Tuple[str, ...] = ("cold_loads", "hot_loads", "prefetch_loads", "prefetch_used",
                                  "prefetch_wasted", "prefetch_stale", "prefetch_timely",
                                  "prefetch_late", "evictions")
BLOCK_SUMS: Tuple[str, ...] = ("path_ns", "off_path_ns", "device_span_ns", "h2d_bytes",
                               "d2h_bytes", "h2d_calls", "d2h_calls", "forward_calls",
                               "positions")
CHUNK_SUMS: Tuple[str, ...] = ("pre_sync_ns", "prep_ns", "launch_ns", "wait_ns", "select_ns",
                               "dep_span_ns")
PEAKS: Tuple[str, ...] = ("hbm_allocated_peak_bytes", "hbm_allocated_start_bytes",
                          "hbm_reserved_bytes", "state_bytes_peak", "host_working_set_bytes")
OUTCOME_METRICS: Tuple[str, ...] = (
    "timely_independently_checked", "late_independently_checked", "admission_reject",
    "cancelled", "infra_error", "kernel_reject", "by_family", "paired_gains", "paired_losses")
# Files of a session directory that are outside its file hashes.
UNHASHED_FILES: Tuple[str, ...] = ("session.json", "host.json", "summary.json", "summary.md")
MAX_DIFFERENCES = 32
TAIL_QUANTILE = Fraction(9, 10)
PHYSICAL_NOT_CLAIMED: Tuple[str, ...] = metrics.DISALLOWED_CLAIMS + (
    "any change in the ability of the model or of a logic arm (the layouts change "
    "execution only)",
    "an end-to-end cost from arrival to a checked proof (no verifier runs here)",
    "an online co-located comparison (the layouts run one after another on one machine)",
    "any reference value for a device",
)
TOY_NOT_CLAIMED = ("any measured cost (toy backend: every cost is simulated; only byte counts "
                   "of files and arrival counts are measured)")
# The second sentence of summary.md, by number status.
STATUS_SENTENCES: Dict[str, str] = {
    "simulated": "Every cost below is simulated; byte counts of files and arrival counts "
                 "are measured.",
    "measured": "Every number below is measured.",
}
SUMMARY_NOTES: Tuple[str, ...] = (
    "The model scores a finite menu of fixed renderings and generates no text; with no "
    "decode loop these costs say nothing about cache growth during generation.",
    "Bit-identical records across layouts do not show that the cached computation is right, "
    "because every layout shares it; that is the job of the self-test of the backend.",
    "Equal check inputs are a pipeline check: nothing is sent to a verifier.",
    "The floor of a contrast is taken from on_demand blocks. Blocks of recompute are longer, "
    "so for the contrasts reuse and combined the floor can understate the noise.",
    "A difference inside the floor is reported as inside the same-layout floor; the floor is "
    "the smallest difference this session could have shown.",
    "In the paced regime a device may drop to a lower power state in idle windows, so the "
    "first work after a wait can take longer. Every cell has the same waits at steady "
    "positions; at event positions a prefetch pays that cost off the decision path.",
    "A device span runs from the first to the last timing mark of a chunk on the device "
    "timeline; it includes device idle and is not busy time.",
    "Byte counts cover the two transfer functions of this package; transfers inside the "
    "libraries or the driver are not counted.",
    "Memory figures cover the tensor allocator; the device context, memory owned by the "
    "libraries outside the allocator, and dedicated against shared device memory are not "
    "measured.",
    "The host memory peak is a figure of the whole process, setup included; it belongs to a "
    "layout only in a session that runs a single layout.",
    "Planning time is host work of the decision step (preparation and exact selection); it "
    "is not comparable with the planning constants of the simulator.",
    "Soak rows are recorded and enter no statistic. No number is corrected and no block is "
    "removed, with or without a flag.",
    "A session describes one machine, one model and one trace. Sessions are the replicate: "
    "they are listed one by one and never pooled.",
)
_WORDS = re.compile(r"\b(?:faster|slower|speed|gain|improv|better|worse)", re.I)
_SIGNED = re.compile(r"-?(?:0|[1-9][0-9]*)/[1-9][0-9]*")


class SessionError(SchemaError):
    """A session directory is incomplete or its files do not fit together."""


# ---------------------------------------------------------------- small helpers
def frac(value: Fraction) -> str:
    """Signed exact fraction 'n/d', reduced; zero is '0/1'."""
    return metrics.frac_str(Fraction(value))


def decimal(value: Fraction, places: int = 3) -> str:
    """Decimal display of an exact fraction (display only)."""
    return metrics.decimal_str(Fraction(value), places)


def parse(text: Any) -> Fraction:
    """The exact fraction written 'n/d' or '-n/d'."""
    if not isinstance(text, str) or not _SIGNED.fullmatch(text):
        raise SessionError("an exact fraction must be written 'n/d'")
    return Fraction(text)


def _ms(ns: Any) -> str:
    return decimal(Fraction(ns, 1_000_000), 3)


def median(values: Sequence[Fraction]) -> Fraction:
    """The middle value, or the mean of the two middle values; exact."""
    if not values:
        raise SessionError("a median needs at least one value")
    ordered = sorted(Fraction(v) for v in values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def quantile(values: Sequence[int], q: Fraction) -> int:
    """The order statistic of rank ceil(q * n): always one of the values."""
    q = Fraction(q)
    if not values or not 0 < q <= 1:
        raise SessionError("a quantile needs values and a level above 0 and at most 1")
    ordered = sorted(values)
    rank = -(-(q.numerator * len(ordered)) // q.denominator)
    return ordered[max(1, rank) - 1]


def _read_json(path: Path) -> Any:
    try:
        text = Path(path).read_bytes().decode("utf-8")
        return json.loads(text, parse_float=_no_float)
    except OSError as exc:
        raise SessionError(f"cannot read {Path(path).name}: "
                           f"{exc.strerror or type(exc).__name__}") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SessionError(f"{Path(path).name} is not valid UTF-8 JSON") from None


def _no_float(text: str) -> Any:
    raise SessionError("a session file holds a float")


def _optional_json(path: Path) -> Any:
    return _read_json(path) if Path(path).is_file() else None


def _rows(path: Path) -> List[Dict[str, Any]]:
    """The complete lines of a JSONL file as objects (a missing file has
    none). Floats are refused; that every line is canonical JSON is checked
    by ``validate_session``."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        lines = path.read_bytes().decode("utf-8").split("\n")[:-1]
        return [json.loads(line, parse_float=_no_float) for line in lines]
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SessionError(f"{path.name} is not valid UTF-8 JSONL") from None


# ---------------------------------------------------------------- reading
def read_session(session_dir: Path) -> Dict[str, Any]:
    """The files of a session directory as plain data.

    ``session`` and ``config`` are required; a file that an incomplete
    session never wrote is None (or an empty list for row files). ``cells``
    maps each cell with a directory to its manifest, its choices rows, its
    hashes and its mismatch rows."""
    root = Path(session_dir)
    if not (root / "session.json").is_file():
        raise SessionError(f"{root.name} is not a session directory (no session.json)")
    session = _read_json(root / "session.json")
    config = _read_json(root / "config.json")
    if not isinstance(session, Mapping) or not isinstance(config, Mapping) \
            or "physical" not in config:
        raise SessionError(f"{root.name}: session.json or config.json is malformed")
    cells: Dict[str, Dict[str, Any]] = {}
    for row in session.get("cells") or []:
        cell = row["cell"]
        base = root / cell
        cells[cell] = {"manifest": _optional_json(base / "manifest.json"),
                       "choices": _rows(base / "choices.jsonl"),
                       "hashes": _optional_json(base / "hashes.json"),
                       "mismatch": _rows(base / "mismatch.jsonl")}
    logic = session.get("logic")
    return {
        "dir": root, "session": session, "config": config, "physical": config["physical"],
        "schedule": _optional_json(root / "schedule.json"),
        "workload": _optional_json(root / "workload.json"),
        "requests": _rows(root / "workload.text.jsonl"),
        "tokens": _optional_json(root / "tokens.json"),
        "token_rows": _rows(root / "workload.tokens.jsonl"),
        "blocks": _rows(root / "blocks.jsonl"),
        "chunks": _rows(root / "chunks.jsonl"),
        "cells": cells, "host": _optional_json(root / "host.json"),
        "logic_dir": root / "logic" / f"{logic['run_id']}-r0" if logic else None,
    }


def _measured(session: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """Complete blocks of the measured regimes, in block order. Soak rows are
    excluded here, which is the one rule that keeps them out of every
    statistic."""
    return [b for b in session["blocks"] if b["regime"] in MEASURED_REGIMES and b["complete"]]


def _cells(session: Mapping[str, Any]) -> List[str]:
    return [row["cell"] for row in session["session"].get("cells") or []]


# ---------------------------------------------------------------- identity
def _row_fields(a: Mapping[str, Any], b: Mapping[str, Any]) -> Dict[str, List[Any]]:
    return {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def _identity(session: Mapping[str, Any]) -> Dict[str, Any]:
    cells = [c for c in _cells(session) if session["cells"][c]["choices"]]
    blocks = _measured(session)
    pass_invariant: Dict[str, bool] = {}
    mismatched: List[str] = []
    differences: List[Dict[str, Any]] = []
    n_differences = 0
    for cell in _cells(session):
        hashes: Dict[str, set] = {}
        for b in blocks:
            if b["cell"] == cell:
                hashes.setdefault(b["seq_id"], set()).add(b["logical_hash"])
        if not hashes:
            continue
        choices = session["cells"][cell]["choices"]
        by_seq: Dict[str, List[Mapping[str, Any]]] = {}
        for row in choices:
            by_seq.setdefault(row["seq_id"], []).append(row)
        # the choices file holds the first pass of every sequence, or nothing
        same = all(len(v) == 1 for v in hashes.values()) and (not choices or all(
            seq in by_seq and S.records_hash(by_seq[seq]) in hashes[seq] for seq in hashes))
        pass_invariant[cell] = same
        if not same:
            mismatched.append(f"pass:{cell}")
            by_id = {row["request_id"]: row for row in choices}
            for extra in session["cells"][cell]["mismatch"]:
                if extra.get("kind") != "pass":
                    continue
                n_differences += 1
                if len(differences) < MAX_DIFFERENCES:
                    row = extra["row"]
                    differences.append({
                        "kind": "pass", "cell": cell, "request_id": row["request_id"],
                        "block_no": extra["block_no"],
                        "against_block_no": extra["against"]["block_no"],
                        "fields": _row_fields(by_id.get(row["request_id"], {}), row)})
    reference = cells[0] if cells else None
    ref_rows = session["cells"][reference]["choices"] if reference else []
    for cell in cells[1:]:
        rows = session["cells"][cell]["choices"]
        if rows == ref_rows:
            continue
        mismatched.append(f"cell:{cell}")
        for k in range(max(len(rows), len(ref_rows))):
            a = ref_rows[k] if k < len(ref_rows) else {}
            b = rows[k] if k < len(rows) else {}
            if a == b:
                continue
            n_differences += 1
            if len(differences) < MAX_DIFFERENCES:
                differences.append({
                    "kind": "cell", "cell": cell, "reference_cell": reference,
                    "request_id": b.get("request_id", a.get("request_id")),
                    "fields": _row_fields(a, b)})
    if any(not ok for ok in pass_invariant.values()):
        label = "nondeterministic_device"
    elif any(name.startswith("cell:") for name in mismatched):
        label = "logical_difference"
    else:
        label = "physical"
    check = [[row["request_id"], row["check_input_hash"]] for row in ref_rows]
    return {
        "logical_identical": not mismatched, "mismatched": mismatched,
        "n_requests": len(ref_rows),
        "n_candidates": sum(len(row["option_ids"]) for row in ref_rows), "label": label,
        "reference_cell": reference, "cells": cells, "pass_invariant": pass_invariant,
        "check_inputs_identical": all(
            [[row["request_id"], row["check_input_hash"]]
             for row in session["cells"][cell]["choices"]] == check for cell in cells),
        "n_differences": n_differences, "differences": differences,
    }


def identity_report(session_dir: Path) -> Dict[str, Any]:
    """The identity verdict of a session, from its files alone.

    ``label`` is 'physical' when every measured pass of every cell has the
    records of the cell's first pass and all cells have the same records;
    'nondeterministic_device' when two passes of one cell differ;
    'logical_difference' when the passes agree and two cells differ. The
    differing request ids, fields and both values are listed (up to a cap;
    ``n_differences`` counts all). The keys ``logical_identical``,
    ``mismatched``, ``n_requests`` and ``label`` have the meaning they have
    in ``metrics.physical_vs_logical``."""
    return _identity(read_session(session_dir))


# ---------------------------------------------------------------- contrasts
def unit_values(blocks: Sequence[Mapping[str, Any]], *, regime: str,
                statistic: str) -> Dict[str, Dict[str, Fraction]]:
    """unit -> cell -> mean of ``statistic`` over the cell's complete blocks
    of the unit, exact. A cell without the statistic in one of its blocks
    (a backend that cannot read it) has no value in that unit."""
    if regime not in STATISTICS or statistic not in STATISTICS[regime]:
        raise SessionError(f"{statistic} is not a statistic of regime {regime}")
    return unit_block_means(blocks, regime=regime, field=STATISTIC_FIELDS.get(statistic, statistic))


def unit_block_means(blocks: Sequence[Mapping[str, Any]], *, regime: str,
                     field: str) -> Dict[str, Dict[str, Fraction]]:
    """Mean of complete block values by unit and cell; a missing reading stays missing."""
    seen: Dict[str, Dict[str, List[Any]]] = {}
    for block in blocks:
        if block["regime"] == regime and block.get("complete", True):
            seen.setdefault(str(block["unit"]), {}).setdefault(block["cell"], []).append(
                block.get(field))
    return {unit: {cell: Fraction(sum(values), len(values))
                   for cell, values in by_cell.items() if all(v is not None for v in values)}
            for unit, by_cell in seen.items()}


def classify(diffs: Sequence[Fraction], floor_diffs: Sequence[Fraction], *, min_units: int,
             sign_min: Fraction) -> Dict[str, Any]:
    """Apply the rule ``twin_envelope/0.1.0`` to the unit differences of one
    contrast and of the same-layout control.

    The floor is the largest absolute control difference. 'not_classified':
    fewer than ``min_units`` differences, or no control. 'outside_noise':
    the median is not zero, at least ceil(sign_min * n) differences have its
    sign, and its absolute value exceeds the floor. 'within_noise'
    otherwise. Returns exact values: n_units, median, min, max, sign_count,
    floor, label."""
    diffs = [Fraction(d) for d in diffs]
    out: Dict[str, Any] = {"n_units": len(diffs), "median": None, "min": None, "max": None,
                           "sign_count": None, "floor": None, "label": "not_classified"}
    if diffs:
        mid = median(diffs)
        out.update({"median": mid, "min": min(diffs), "max": max(diffs),
                    "sign_count": sum(1 for d in diffs if d != 0 and (d > 0) == (mid > 0))
                    if mid != 0 else 0})
    if floor_diffs:
        out["floor"] = max(abs(Fraction(d)) for d in floor_diffs)
    if len(diffs) < min_units or out["floor"] is None:
        return out
    sign_min = Fraction(sign_min)
    need = -(-(sign_min.numerator * len(diffs)) // sign_min.denominator)
    outside = out["median"] != 0 and out["sign_count"] >= need \
        and abs(out["median"]) > out["floor"]
    out["label"] = "outside_noise" if outside else "within_noise"
    return out


def _contrast_rows(session: Mapping[str, Any], identity: Mapping[str, Any]
                   ) -> List[Dict[str, Any]]:
    analysis = session["physical"]["analysis"]
    primaries = {tuple(p) for p in analysis["primary"]}
    blocks = _measured(session)
    status = session["session"]["number_status"]
    usable = session["session"]["status"] == "complete" and identity["label"] == "physical"
    present = {regime: {b["cell"] for b in blocks if b["regime"] == regime}
               for regime in MEASURED_REGIMES}
    rows: List[Dict[str, Any]] = []
    for regime in MEASURED_REGIMES:
        for statistic in STATISTICS[regime]:
            values = unit_values(blocks, regime=regime, statistic=statistic)

            def diffs_of(pair: Tuple[str, str]) -> Dict[str, Dict[str, Fraction]]:
                return {unit: {"a": by_cell[pair[0]], "b": by_cell[pair[1]],
                               "diff": by_cell[pair[1]] - by_cell[pair[0]]}
                        for unit, by_cell in sorted(values.items(), key=lambda kv: int(kv[0]))
                        if pair[0] in by_cell and pair[1] in by_cell}

            control = [u["diff"] for u in diffs_of(CONTRASTS[CONTROL_CONTRAST]).values()]
            for name, pair in CONTRASTS.items():
                if not set(pair) <= present[regime]:
                    continue
                units = diffs_of(pair)
                result = classify([u["diff"] for u in units.values()], control,
                                  min_units=analysis["min_units"],
                                  sign_min=parse(analysis["sign_min"]))
                rows.append({
                    "contrast": name, "pair": list(pair), "regime": regime,
                    "statistic": statistic, "unit": "ns", "status": status,
                    "units": {unit: {k: frac(v) for k, v in u.items()}
                              for unit, u in units.items()},
                    "median": None if result["median"] is None else frac(result["median"]),
                    "min": None if result["min"] is None else frac(result["min"]),
                    "max": None if result["max"] is None else frac(result["max"]),
                    "sign_count": result["sign_count"], "n_units": result["n_units"],
                    "floor": None if result["floor"] is None else frac(result["floor"]),
                    "label": result["label"] if usable else "not_classified",
                    "primary": (name, regime, statistic) in primaries,
                    "control": name == CONTROL_CONTRAST,
                    "timing_label": "physical" if usable else None})
    return rows


def contrast_rows(session: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """One row per (contrast, regime, statistic) whose two cells ran in the
    regime: the unit values of both cells and their difference (second minus
    first, exact), median, range, sign count, the floor and the label.

    The label is 'not_classified' unless the session is complete and its
    identity label is 'physical'; only then does ``timing_label`` say
    'physical'. ``session`` is the result of ``read_session``."""
    return _contrast_rows(session, _identity(session))


# ---------------------------------------------------------------- tables
def _by_cell_regime(session: Mapping[str, Any]) -> Dict[str, Dict[str, List[Mapping[str, Any]]]]:
    """cell -> regime -> measured blocks, cells in session order."""
    blocks = _measured(session)
    out: Dict[str, Dict[str, List[Mapping[str, Any]]]] = {}
    for cell in _cells(session):
        for regime in MEASURED_REGIMES:
            found = [b for b in blocks if b["cell"] == cell and b["regime"] == regime]
            if found:
                out.setdefault(cell, {})[regime] = found
    return out


def _sum(values: Iterable[Any]) -> Optional[int]:
    values = list(values)
    return None if any(v is None for v in values) else sum(values)


def _peak(values: Iterable[Any]) -> Optional[int]:
    values = [v for v in values if v is not None]
    return max(values) if values else None


def _tables(session: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(cold_hot, resources), each per cell and regime."""
    status = session["session"]["number_status"]
    factor = session["physical"]["analysis"]["tail_factor"]
    chunk_groups: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    for chunk in session["chunks"]:
        if chunk["regime"] in MEASURED_REGIMES and chunk["kind"] != "sentinel":
            chunk_groups.setdefault((chunk["cell"], chunk["regime"]), []).append(chunk)
    cold_hot: Dict[str, Any] = {}
    resources: Dict[str, Any] = {}
    for cell, by_regime in _by_cell_regime(session).items():
        for regime, blocks in by_regime.items():
            cold_hot.setdefault(cell, {})[regime] = dict(
                {key: _sum(b[key] for b in blocks) for key in COLD_HOT_KEYS}, status=status)
            chunks = chunk_groups.get((cell, regime), [])
            decisions = [c["service_ns"] for c in chunks if c["kind"] == "decision"]
            means = {}
            for statistic in STATISTICS[regime]:
                values = [b[STATISTIC_FIELDS.get(statistic, statistic)] for b in blocks]
                means[statistic] = None if any(v is None for v in values) \
                    else frac(Fraction(sum(values), len(values)))
            sums = {key: _sum(b[key] for b in blocks) for key in BLOCK_SUMS}
            sums.update({key: _sum(c[key] for c in chunks) for key in CHUNK_SUMS})
            sums["queue_wait_ns"] = _sum(b["queue_wait_ns"] for b in blocks)
            mid = median([Fraction(v) for v in decisions]) if decisions else None
            resources.setdefault(cell, {})[regime] = {
                "status": status, "n_blocks": len(blocks), "block_means": means,
                "component_sums": sums,
                "component_units": {key: PHYSICAL_COMPONENTS.get(key, "ns") for key in sums},
                "peaks": {key: _peak(b[key] for b in blocks) for key in PEAKS},
                "tails": {
                    "statistic": "service_ns", "count": len(decisions),
                    "median": None if mid is None else frac(mid),
                    "p90": quantile(decisions, TAIL_QUANTILE) if decisions else None,
                    "max": max(decisions) if decisions else None,
                    "above_factor": sum(1 for v in decisions if v > factor * mid)
                    if decisions else None, "factor": factor}}
    return cold_hot, resources


def _sentinel_range(values: Sequence[int], threshold: Fraction) -> Optional[Dict[str, Any]]:
    if not values:
        return None
    mid = median([Fraction(v) for v in values])
    spread = Fraction(max(values) - min(values)) / mid if mid else None
    return {"n": len(values), "min": min(values), "max": max(values), "median": frac(mid),
            "range_over_median": None if spread is None else frac(spread),
            "flag_above": frac(threshold),
            "flagged": spread is not None and spread > threshold}


def block_flags(blocks: Sequence[Mapping[str, Any]],
                analysis: Mapping[str, Any]) -> Dict[str, bool]:
    """Session flags that follow from the measured block records: ``drift``
    (the range of the device sentinel over its median exceeds
    ``analysis.sentinel_range_flag``), ``gap_overrun`` (a gap between two
    blocks was longer than scheduled) and ``overloaded`` (a paced block of
    layout on_demand reached load 1). A flag never changes a number."""
    blocks = [b for b in blocks if b["regime"] in MEASURED_REGIMES and b["complete"]]
    device = _sentinel_range([b["sentinel_ns"] for b in blocks],
                             parse(analysis["sentinel_range_flag"]))
    return {"drift": bool(device and device["flagged"]),
            "gap_overrun": any(b["gap_overrun_ns"] > 0 for b in blocks),
            "overloaded": any(b["regime"] == "paced" and b["layout"] == "on_demand"
                              and parse(b["load"]) >= 1 for b in blocks)}


def _sentinels(session: Mapping[str, Any]) -> Dict[str, Any]:
    blocks = _measured(session)
    threshold = parse(session["physical"]["analysis"]["sentinel_range_flag"])
    host = [b["host_sentinel_ns"] for b in blocks if b["host_sentinel_ns"] is not None]
    return {"status": session["session"]["number_status"], "unit": "ns",
            "device": _sentinel_range([b["sentinel_ns"] for b in blocks], threshold),
            "host": _sentinel_range(host, threshold)}


# ---------------------------------------------------------------- contract metrics
def _dtype_bytes(dtype: Any) -> Optional[int]:
    return {"float16": 2, "float32": 4}.get(dtype)


def required_metrics_physical(session: Mapping[str, Any], cell: str) -> Dict[str, MetricValue]:
    """Every name of ``schema.REQUIRED_METRICS`` for one cell of a session.

    A value is an object with ``method``, ``scope`` and ``device_class``
    next to its numbers. Simulated values carry the evidence label
    ``sim_attempt``. A quantity the backend of the session cannot read is
    'not_measured': a device span or a transfer on the cpu device, the host
    memory peak on the toy backend, queue time outside the paced regime.
    Outcome metrics are 'not_measured': the logic is held fixed and no
    verdict is produced. Storage and arrival counts are session-wide."""
    meta = session["session"]
    status, device = meta["number_status"], meta["device_class"]
    label = "sim_attempt" if status == "simulated" else None
    by_regime = _by_cell_regime(session).get(cell, {})
    blocks = [b for regime in MEASURED_REGIMES for b in by_regime.get(regime, [])]
    chunks = [c for c in session["chunks"] if c["cell"] == cell
              and c["regime"] in MEASURED_REGIMES and c["kind"] == "decision"]
    scope = "decision and prefetch chunks of the measured blocks of this cell"
    out: Dict[str, MetricValue] = {}

    def put(name: str, state: str, value: Any, unit: str, note: str = "") -> None:
        if state != "not_measured":
            value = dict(value, device_class=device)
        mv = MetricValue(name=name, status=state, value=None if state == "not_measured"
                         else value, unit=unit, evidence_label=label
                         if state == "simulated" else None, note=note)
        mv.validate()
        out[name] = mv

    def per_regime(field: str, scale: int = 1) -> Tuple[Optional[Dict[str, Any]], Any]:
        parts = {regime: _sum(b[field] for b in by_regime[regime])
                 for regime in MEASURED_REGIMES if regime in by_regime}
        if not parts or any(v is None for v in parts.values()):
            return None, None
        if scale == 1:
            return parts, sum(parts.values())
        return ({k: frac(Fraction(v, scale)) for k, v in parts.items()},
                frac(Fraction(sum(parts.values()), scale)))

    on_device = device != "cpu"
    parts, total = per_regime("device_span_ns", 1_000_000)
    if on_device and parts is not None:
        put("gpu_ms", status, {
            "total_ms": total, "by_regime_ms": parts, "scope": scope,
            "method": "sum of the device-timeline spans of the chunks; a span includes "
                      "device idle and is not busy time"}, "ms")
    else:
        put("gpu_ms", "not_measured", None, "ms", "no device timeline on this device class")
    weights = None
    model = (session["config"].get("model") or {})
    if isinstance(model.get("param_count"), int) and _dtype_bytes(model.get("dtype")):
        weights = model["param_count"] * _dtype_bytes(model["dtype"])
    for name, field in (("bytes_h2d", "h2d_bytes"), ("bytes_d2h", "d2h_bytes")):
        parts, total = per_regime(field)
        if on_device and parts is not None:
            value = {"total_bytes": total, "by_regime_bytes": parts, "scope": scope,
                     "method": "payload bytes (element count times element size) of the "
                               "tensors copied in the two transfer functions of this "
                               "package; transfers inside the libraries or the driver are "
                               "not counted"}
            if name == "bytes_h2d":
                value["setup_weights_bytes"] = weights
                value["setup_scope"] = "setup: the weights, once, from parameter sizes"
            put(name, status, value, "bytes")
        else:
            put(name, "not_measured", None, "bytes", "no host-to-device boundary on this "
                                                     "device class")
    peak = _peak(b["hbm_allocated_peak_bytes"] for b in blocks)
    if on_device and peak is not None:
        put("peak_hbm_bytes", status, {
            "allocated_peak": peak,
            "reserved": _peak(b["hbm_reserved_bytes"] for b in blocks),
            "scope": "largest block peak of this cell; reserved bytes of the session pool",
            "method": "allocator statistics, reset at block start and read at block end; "
                      "the two figures are never merged"}, "bytes")
    else:
        put("peak_hbm_bytes", "not_measured", None, "bytes",
            "no device allocator figure on this backend")
    host_peak = ((session.get("host") or {}).get("peak_host") or {})
    host_peak = host_peak.get("peak_working_set_bytes") if isinstance(host_peak, Mapping) \
        else None
    if status == "measured" and isinstance(host_peak, int):
        put("peak_host_bytes", "measured", {
            "peak_working_set_bytes": host_peak,
            "scope": "the whole process, setup included; it belongs to a layout only in a "
                     "session that runs a single layout",
            "method": "peak working set of the process, read from the operating system"},
            "bytes")
    else:
        put("peak_host_bytes", "not_measured", None, "bytes",
            "host memory is read in measured sessions only")
    planning = {regime: sum(c["prep_ns"] + c["select_ns"] for c in chunks
                            if c["regime"] == regime)
                for regime in MEASURED_REGIMES if regime in by_regime}
    put("planning_ms", status, {
        "total_ms": frac(Fraction(sum(planning.values()), 1_000_000)),
        "by_regime_ms": {k: frac(Fraction(v, 1_000_000)) for k, v in planning.items()},
        "scope": "decision chunks of the measured blocks of this cell",
        "method": "host work of the decision step: preparation plus exact selection ("
                  + " + ".join(CONTRACT_METRIC_SOURCES["planning_ms"]) + "); not comparable "
                  "with the planning constants of the simulator"}, "ms")
    if "paced" in by_regime:
        put("queued_ms", status, {
            "total_ms": frac(Fraction(sum(b["queue_wait_ns"] for b in by_regime["paced"]),
                                      1_000_000)),
            "scope": "requests of the paced blocks of this cell",
            "method": "start of processing minus scheduled release, summed"}, "ms")
    else:
        put("queued_ms", "not_measured", None, "ms",
            "no queue exists in the as-soon-as-possible regime")
    put("verifier_cpu_ms", "not_measured", None, "ms", "no verifier runs")
    read = (meta.get("storage") or {}).get("read_bytes")
    put("storage_read_bytes", "measured", {
        "total_bytes": read, "scope": "session",
        "method": "sizes of the files read: configs, arrival manifest, fixture files of "
                  "the workload, model files"}, "bytes")
    written = sum((session["dir"] / name).stat().st_size
                  for name in sorted(meta.get("files") or {})
                  if (session["dir"] / name).is_file())
    put("storage_write_bytes", "measured", {
        "total_bytes": written, "scope": "session",
        "method": "sizes of the record files of the session directory"}, "bytes")
    arrived = session["all_arrived"] if "all_arrived" in session else _arrivals(session, None)
    if arrived is None:
        put("all_arrived", "not_measured", None, "tasks",
            "the logic run of the session is not available")
    else:
        put("all_arrived", "measured", {
            "count": arrived, "scope": "the replayed logic run",
            "method": "arrival count per split from the frozen arrival manifest"}, "tasks")
    for name in OUTCOME_METRICS:
        put(name, "not_measured", None, "pairs" if name.startswith("paired_") else "tasks",
            "logic is held fixed and no verdict is produced")
    missing = [n for n in S.REQUIRED_METRICS if n not in out]
    if missing:
        raise SessionError(f"required metrics not produced: {missing}")
    return {n: out[n] for n in S.REQUIRED_METRICS}


# ---------------------------------------------------------------- summary
def _arrivals(session: Mapping[str, Any],
              repo_root: Optional[Path]) -> Optional[Dict[str, Any]]:
    """Arrival counts of the logic run of a session (None when it is absent)."""
    logic_dir = session.get("logic_dir")
    if logic_dir is None or not (Path(logic_dir) / "manifest.json").is_file():
        return None
    return metrics.required_metrics(Path(logic_dir), repo_root=repo_root)["all_arrived"].value


def _summary(session: Mapping[str, Any], repo_root: Path) -> Dict[str, Any]:
    meta = session["session"]
    simulated = meta["number_status"] == "simulated"
    session = dict(session, all_arrived=_arrivals(session, repo_root))
    identity = _identity(session)
    cold_hot, resources = _tables(session)
    header = session["workload"] or {}
    limit = (meta.get("overrides") or {}).get("request_limit")
    events = {name: 0 for name in S.DEPENDENCY_EVENTS}
    taken: Dict[str, int] = {}
    for row in session["requests"]:
        taken[row["seq_id"]] = taken.get(row["seq_id"], 0) + 1
        if (limit is None or taken[row["seq_id"]] <= limit) and row["event_before"]:
            events[row["event_before"]] += 1
    not_claimed = list(PHYSICAL_NOT_CLAIMED) + ([TOY_NOT_CLAIMED] if simulated else [])
    summary = {
        "banner": S.SIMULATED_PHYSICAL_BANNER if simulated else S.MEASURED_BANNER,
        "schema": S.PHYSICAL_SCHEMA,
        "session": {key: meta.get(key) for key in (
            "backend_kind", "device_class", "number_status", "clock", "config_digest",
            "effective_digest", "model_record_digest", "stack_digest", "inventory_digest",
            "schedule_digest", "preregistered", "overrides", "flags", "status", "reason")},
        "identity": identity,
        "workload": {
            "counts": header.get("counts"), "logic": header.get("logic"),
            "text_digest": (meta.get("workload") or {}).get("text_digest"),
            "token_digest": (meta.get("workload") or {}).get("token_digest"),
            "session_requests": (meta.get("workload") or {}).get("n_requests"),
            "session_candidates": (meta.get("workload") or {}).get("n_candidates"),
            "events": events,
            "note": "counts of the replayed logic trace are simulated trace values"},
        "cold_hot": cold_hot, "resources": resources,
        "contrasts": _contrast_rows(session, identity),
        "sentinels": _sentinels(session), "soak": meta.get("soak"),
        "pace": (session["schedule"] or {}).get("pace"),
        "setup": {"scope": "setup", "attributed_to_layout": False, "file": "host.json",
                  "sections": ["setup", "self_test", "floors", "sync_check", "memory_guard"],
                  "note": "setup components, floors and self-checks are taken once per "
                          "session and are never attributed to a layout"},
        "required_metrics": {
            cell: {name: value.to_dict()
                   for name, value in required_metrics_physical(session, cell).items()}
            for cell in _cells(session)},
        "notes": list(SUMMARY_NOTES), "not_claimed": not_claimed,
    }
    S.canonical_json(summary)              # refuses floats
    return summary


def summarize_session(session_dir: Path, *, repo_root: Path, write: bool = True
                      ) -> Dict[str, Any]:
    """The summary of one session, derived from its files and from the
    arrival count of its logic run; with ``write``, also ``summary.json`` and
    ``summary.md`` in the session directory. The summary holds no session
    index, no path and no device fact."""
    session = read_session(session_dir)
    summary = _summary(session, Path(repo_root))
    if write:
        root = Path(session_dir)
        with open(root / "summary.json", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        with open(root / "summary.md", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_markdown(summary))
    return summary


# ---------------------------------------------------------------- markdown
def _row(cells: Sequence[Any]) -> str:
    return "| " + " | ".join("-" if c is None else str(c) for c in cells) + " |"


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    return [_row(head), _row(["---"] * len(head))] + [_row(r) for r in rows]


def _show(text: Optional[str], places: int = 3, scale: int = 1_000_000) -> Optional[str]:
    return None if text is None else decimal(parse(text) / scale, places)


def render_markdown(summary: Mapping[str, Any]) -> str:
    """``summary.md``: the banner first, then identity, workload and tables.
    Every table row has a status cell; the not-claimed list closes the file."""
    meta, identity = summary["session"], summary["identity"]
    status = meta["number_status"]
    physical = identity["label"] == "physical" and meta["status"] == "complete"
    L: List[str] = [summary["banner"], ""]
    L.append(f"# Physical layouts, one session ({status})")
    L.append("")
    L.append(f"Backend {meta['backend_kind']}, device class {meta['device_class']}, clock "
             f"{meta['clock']}. {STATUS_SENTENCES[status]} Session status: "
             f"{meta['status']}; preregistered: {str(bool(meta['preregistered'])).lower()}.")
    flags = [name for name, on in sorted((meta.get("flags") or {}).items()) if on]
    L.append("Flags: " + (", ".join(flags) if flags else "none")
             + ". A flag marks the session; no number is corrected and no block is removed.")
    L.append("")
    L.append("## Identity")
    L.append("")
    L.append(f"- label: {identity['label']}")
    L.append(f"- requests compared: {identity['n_requests']} "
             f"({identity['n_candidates']} candidates), cells: "
             + (", ".join(identity["cells"]) or "none"))
    L.append("- pass invariance per cell: "
             + (", ".join(f"{c} {str(ok).lower()}"
                          for c, ok in identity["pass_invariant"].items()) or "none"))
    L.append(f"- check inputs identical: {str(identity['check_inputs_identical']).lower()}")
    if identity["mismatched"]:
        L.append(f"- mismatched: {', '.join(identity['mismatched'])} "
                 f"({identity['n_differences']} differing rows; the first are listed in "
                 "summary.json)")
        L.append("- the session failed its identity check: differences in time carry no "
                 "label and no contrast is classified")
    else:
        L.append("- the logical records are bit-identical in every pass and every cell; "
                 "differences in time are labelled physical")
    L.append("")
    L.append("## Workload")
    L.append("")
    work = summary["workload"]
    counts = work.get("counts") or {}
    L.append(f"- requests per pass in this session: {work['session_requests']} "
             f"({work['session_candidates']} candidates)")
    L.append(f"- replayed logic trace (simulated trace values): {counts.get('requests')} "
             f"requests, {counts.get('candidates')} candidates, "
             f"{counts.get('skipped_admission')} admission decisions and "
             f"{counts.get('skipped_empty_menu')} empty-menu decisions skipped")
    L.append("- dependency events per pass: "
             + ", ".join(f"{k} {v}" for k, v in work["events"].items()))
    L.append(f"- text digest {str(work['text_digest'])[:16]}, token digest "
             f"{str(work['token_digest'])[:16]}")
    L.append("")
    L.append("## Contrasts (second cell minus first, per unit)")
    L.append("")
    L.append("A unit is (regime, cycle, sequence). The floor is the largest absolute "
             "difference of the same-layout control (the cell on_demand-twin) in the "
             "session. within_noise means inside the same-layout floor, which is the "
             "smallest difference this session could have shown.")
    L.append("")
    rows = []
    for c in summary["contrasts"]:
        rows.append([f"{c['contrast']}{' (control)' if c['control'] else ''}",
                     f"{c['pair'][1]} minus {c['pair'][0]}", c["regime"], c["statistic"],
                     c["n_units"], _show(c["median"]), _show(c["min"]), _show(c["max"]),
                     c["sign_count"], _show(c["floor"]), c["label"],
                     "physical" if c["timing_label"] else "none",
                     "yes" if c["primary"] else "", c["status"]])
    L += _table(["contrast", "difference", "regime", "statistic", "units", "median ms",
                 "min ms", "max ms", "same sign", "floor ms", "label", "time label",
                 "primary", "status"], rows)
    L.append("")
    L.append("The contrast combined is the sum of reuse and prefetch in every unit.")
    L.append("")
    L.append("## Block statistics (means over the blocks of a cell)")
    L.append("")
    rows = []
    for cell, by_regime in summary["resources"].items():
        for regime, r in by_regime.items():
            for statistic, value in r["block_means"].items():
                rows.append([cell, regime, statistic, r["n_blocks"], _show(value),
                             r["status"]])
    L += _table(["cell", "regime", "statistic", "blocks", "mean ms", "status"], rows)
    L.append("")
    L.append("## Components (sums over the measured blocks; never added to each other)")
    L.append("")
    rows = []
    for cell, by_regime in summary["resources"].items():
        for regime, r in by_regime.items():
            for name, value in r["component_sums"].items():
                rows.append([cell, regime, name, r["component_units"][name], value,
                             "not_measured" if value is None else r["status"]])
    L += _table(["cell", "regime", "component", "unit", "sum", "status"], rows)
    L.append("")
    L.append("## Peaks and states (maxima over the measured blocks; not sums)")
    L.append("")
    rows = []
    for cell, by_regime in summary["resources"].items():
        for regime, r in by_regime.items():
            for name, value in r["peaks"].items():
                rows.append([cell, regime, name, value,
                             "not_measured" if value is None else r["status"]])
    L += _table(["cell", "regime", "peak", "bytes", "status"], rows)
    L.append("")
    L.append("## Service time per request (order statistics)")
    L.append("")
    rows = []
    for cell, by_regime in summary["resources"].items():
        for regime, r in by_regime.items():
            t = r["tails"]
            rows.append([cell, regime, t["count"], _show(t["median"]),
                         None if t["p90"] is None else _ms(t["p90"]),
                         None if t["max"] is None else _ms(t["max"]),
                         f"{t['above_factor']} above {t['factor']} x median", r["status"]])
    L += _table(["cell", "regime", "requests", "median ms", "p90 ms", "max ms", "tail",
                 "status"], rows)
    L.append("")
    L.append("## Dependency loads (counts over the measured blocks)")
    L.append("")
    rows = []
    for cell, by_regime in summary["cold_hot"].items():
        for regime, r in by_regime.items():
            rows.append([cell, regime] + [r[key] for key in COLD_HOT_KEYS] + [r["status"]])
    L += _table(["cell", "regime"] + [k.replace("_", " ") for k in COLD_HOT_KEYS]
                + ["status"], rows)
    L.append("")
    L.append("Prefetch time is shown next to path time: a prefetch relocates work, it "
             "cannot lower total work.")
    L.append("")
    L.append("## Sentinels, soak and pace")
    L.append("")
    rows = []
    for name in ("device", "host"):
        s = summary["sentinels"].get(name)
        if s is None:
            rows.append([name, None, None, None, None, None, "not_measured"])
        else:
            rows.append([name, s["n"], _ms(s["min"]), _ms(s["max"]), _show(s["median"]),
                         None if s["range_over_median"] is None
                         else decimal(parse(s["range_over_median"]), 4),
                         summary["sentinels"]["status"]])
    L += _table(["sentinel", "blocks", "min ms", "max ms", "median ms", "range / median",
                 "status"], rows)
    L.append("")
    soak = summary.get("soak") or {}
    L.append(f"Soak: {soak.get('rounds')} round(s), stable: "
             f"{str(bool(soak.get('stable'))).lower()}; soak rows enter no statistic.")
    pace = summary.get("pace")
    if pace:
        L.append(f"Pace ({status}): target load {pace['target_load']}, pilot path "
                 f"{_ms(pace['pilot_path_ns'])} ms over {pace['n_requests']} requests, "
                 f"lead {_ms(pace['lead_ns'])} ms. The release schedule is a declared input "
                 "taken from a simulated trace; waits against it carry the status of the "
                 "session.")
    else:
        L.append("Pace: no paced block in this session.")
    L.append("Setup components, floors and self-checks are in host.json and are never "
             "attributed to a layout.")
    L.append("")
    L.append("## Required metrics")
    L.append("")
    rows = []
    for cell, values in summary["required_metrics"].items():
        for name, mv in values.items():
            value = mv["value"] or {}
            if "total_ms" in value:
                shown = decimal(parse(value["total_ms"]), 3)
            elif "count" in value:
                shown = ", ".join(f"{k} {v}" for k, v in sorted(value["count"].items()))
            else:
                shown = next((value[k] for k in ("total_bytes", "allocated_peak",
                                                 "peak_working_set_bytes") if k in value),
                             None)
            rows.append([cell, name, mv["unit"], shown, mv["status"]])
    L += _table(["cell", "metric", "unit", "value", "status"], rows)
    L.append("")
    L.append("## Limits")
    L.append("")
    for note in summary["notes"]:
        L.append(f"- {note}")
    if not physical:
        L.append("- This session carries no physical label: see Identity.")
    L.append("")
    L.append("## Not claimed")
    L.append("")
    for claim in summary["not_claimed"]:
        L.append(f"- not claimed: {claim}")
    L.append("")
    return "\n".join(L)


def lint_physical_summary_text(text: str) -> List[str]:
    """Problems in a ``summary.md``: one of the two banners first; every
    not-claimed line present and closing the file; a status cell in every
    table row; and the words faster, slower, speed, gain, improv..., better
    and worse only on lines that also say 'physical' or 'not claimed'."""
    problems: List[str] = []
    lines = text.split("\n")
    banners = (S.SIMULATED_PHYSICAL_BANNER, S.MEASURED_BANNER)
    if not lines or lines[0] not in banners:
        problems.append("first line is not a banner of the physical stage")
    claims = list(PHYSICAL_NOT_CLAIMED)
    if lines and lines[0] == S.SIMULATED_PHYSICAL_BANNER:
        claims.append(TOY_NOT_CLAIMED)
    for claim in claims:
        if f"- not claimed: {claim}" not in lines:
            problems.append(f"missing not-claimed line: {claim}")
    body = [line for line in lines if line.strip()]
    if not body or not body[-1].startswith("- not claimed: "):
        problems.append("the not-claimed list does not close the file")
    head: Optional[List[str]] = None
    for i, line in enumerate(lines):
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if head is None:
                head = cells
                if "status" not in head:
                    problems.append(f"line {i + 1}: a table has no status column")
            elif set(cells) != {"---"} and "status" in head:
                at = head.index("status")
                if len(cells) != len(head) or cells[at] not in S.METRIC_STATUSES:
                    problems.append(f"line {i + 1}: table row without a status cell")
        else:
            head = None
        low = line.lower()
        if _WORDS.search(low) and "physical" not in low and "not claimed" not in low:
            problems.append(f"line {i + 1} uses a comparison word without 'physical'")
    return problems


# ---------------------------------------------------------------- validation
def _find_config(repo_root: Path, digest: str) -> Optional[Path]:
    from . import physical
    cfg_dir = Path(repo_root) / "configs"
    if not cfg_dir.is_dir():
        return None
    for path in sorted(cfg_dir.glob("*.json")):
        try:
            if physical.physical_config_digest(physical.load_physical_config(path)) == digest:
                return path
        except (SchemaError, NotImplementedError):
            continue
    return None


def _session_requests(session: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """The request rows a pass of this session issues, in workload order."""
    limit = (session["session"].get("overrides") or {}).get("request_limit")
    taken: Dict[str, int] = {}
    out = []
    for row in session["requests"]:
        taken[row["seq_id"]] = taken.get(row["seq_id"], 0) + 1
        if limit is None or taken[row["seq_id"]] <= limit:
            out.append(row)
    return out


def validate_session(session_dir: Path, *, repo_root: Path,
                     config_path: Optional[Path] = None) -> List[str]:
    """Re-validate what needs no device; returns a list of problems (empty
    means valid).

    Checked: the status; the frozen config against the digests and against
    the config file (``config_path`` when given, otherwise the file under
    configs/ with that digest); the hash of every record file; the schedule
    digest and the block order rebuilt from the config; the text digest,
    from the files and from a rebuild out of the logic run; the token
    digest; every record against its schema; code and fixtures digests of
    the manifests; manifests equal outside the factors; the hash of every
    pass; block totals against chunk rows."""
    from . import physical
    from . import replay
    from .theorem import FixtureStore
    repo_root = Path(repo_root)
    problems: List[str] = []
    try:
        session = read_session(session_dir)
    except SchemaError as exc:
        return [f"session: {exc}"]
    meta, root = session["session"], session["dir"]
    if meta.get("status") != "complete":
        problems.append(f"status: the session is {meta.get('status')} "
                        f"({meta.get('reason')})")

    # config
    config = session["physical"]
    try:
        physical._check_physical_config(config)
    except (SchemaError, NotImplementedError) as exc:
        return problems + [f"config: {exc}"]
    digest = physical.physical_config_digest(config)
    if digest != meta.get("config_digest"):
        problems.append("config_digest: the frozen config differs from the recorded digest")
    if S.sha256_hex(session["config"]) != meta.get("effective_digest") \
            or root.name != f"{str(meta.get('effective_digest'))[:12]}-s" \
                            f"{meta.get('session_index')}":
        problems.append("effective_digest: the frozen config, the recorded digest and the "
                        "directory name do not agree")
    if config_path is not None:
        try:
            given = physical.load_physical_config(Path(config_path))
        except (SchemaError, NotImplementedError) as exc:
            return problems + [f"config: {exc}"]
        if physical.physical_config_digest(given) != digest:
            problems.append("config_digest: the session ran another config than the given one")
    elif _find_config(repo_root, digest) is None:
        problems.append("config_digest: no config under configs/ has this digest")

    # file hashes; every JSONL line is canonical JSON
    for name, recorded in sorted((meta.get("files") or {}).items()):
        path = root / name
        if not path.is_file():
            problems.append(f"files: {name} is missing")
            continue
        if S.sha256_bytes(path.read_bytes()) != recorded:
            problems.append(f"files: {name} differs from its recorded hash")
        if name.endswith(".jsonl"):
            try:
                read_jsonl(path)
            except SchemaError as exc:
                problems.append(f"files: {exc}")

    # schedule
    schedule = session["schedule"]
    overrides = meta.get("overrides") or {}
    if schedule is None:
        problems.append("schedule: schedule.json is missing")
    else:
        if physical.schedule_digest(schedule) != schedule.get("schedule_digest") \
                or schedule.get("schedule_digest") != meta.get("schedule_digest"):
            problems.append("schedule_digest: recorded value differs from recomputation")
        try:
            cells = physical.session_cells(config, overrides.get("layouts"))
            rebuilt = physical.build_schedule(config, config["workload"]["sequences"],
                                              cells=cells, smoke=bool(overrides.get("smoke")))
            if rebuilt["blocks"] != schedule.get("blocks"):
                problems.append("schedule: the block order differs from the order the config "
                                "and its seed give")
        except SchemaError as exc:
            problems.append(f"schedule: {exc}")

    # workload
    header = session["workload"]
    work = meta.get("workload") or {}
    requests: List[S.ScoreRequest] = []
    try:
        requests = [S.ScoreRequest.from_dict(row) for row in session["requests"]]
        warmup = [S.ScoreRequest.from_dict(row) for row in (header or {}).get("warmup", [])]
    except SchemaError as exc:
        problems.append(f"workload: {exc}")
        header = None
    if header is None:
        problems.append("workload: the text workload cannot be checked")
    else:
        stated = header.get("text_digest")
        body = {k: v for k, v in header.items() if k != "text_digest"}
        again = S.sha256_hex({"header": body,
                              "requests": S.records_hash(session["requests"])})
        if again != stated or stated != work.get("text_digest"):
            problems.append("text_digest: recorded value differs from recomputation")
        logic_dir = session["logic_dir"]
        if logic_dir is None or not (logic_dir / "manifest.json").is_file():
            problems.append("logic: the logic run of the session is missing")
        else:
            report = replay.replay_log(logic_dir, repo_root=repo_root)
            if not (report["ok"] and report["hashes_match"]):
                problems.append("logic: the logic run of the session does not replay")
            try:
                stage1 = json.loads((logic_dir / replay.CONFIG_COPY_FILE).read_text(
                    encoding="utf-8"))
                store = FixtureStore(repo_root / stage1.get("fixtures_root", "fixtures"))
                rebuilt_text = W.text_digest(W.build_text_workload(
                    logic_dir, store, config["workload"]["sequences"]))
                if rebuilt_text != stated:
                    problems.append("text_digest: the text workload differs from the one "
                                    "the logic run and the fixtures give")
            except (OSError, ValueError) as exc:
                problems.append(f"logic: {type(exc).__name__}: the text workload cannot be "
                                "rebuilt")
        tokens = session["tokens"]
        if tokens is None:
            problems.append("tokens: tokens.json is missing")
        else:
            try:
                rows = session["token_rows"] + tokens.get("warmup", [])
                t = W.TokenWorkload(
                    encoder=tokens["encoder"], prepend_ids=tuple(tokens["prepend_token_ids"]),
                    preamble_ids=tuple(tokens["preamble_ids"]),
                    library_ids=tuple(tuple(ids) for ids in tokens["library_ids"]),
                    task_ids={r["request_id"]: tuple(r["task_ids"]) for r in rows},
                    candidate_ids={r["request_id"]: tuple(tuple(c) for c in r["candidate_ids"])
                                   for r in rows})
                order = [r.request_id for r in requests + warmup]
                if [r["request_id"] for r in rows] != order:
                    problems.append("tokens: the token rows do not follow the requests")
                if W.token_digest(t) != tokens.get("token_digest") \
                        or tokens.get("token_digest") != work.get("token_digest"):
                    problems.append("token_digest: recorded value differs from recomputation")
            except (KeyError, TypeError, SchemaError):
                problems.append("tokens: the token files are malformed")

    # manifests
    manifests: Dict[str, S.RunManifest] = {}
    code = M.code_digest(repo_root / "rsi")
    for row in meta.get("cells") or []:
        cell = row["cell"]
        raw = session["cells"][cell]["manifest"]
        try:
            man = S.RunManifest.from_dict(raw)
        except SchemaError as exc:
            problems.append(f"manifest {cell}: {exc}")
            continue
        manifests[cell] = man
        if (root / cell / "manifest.json").read_bytes() != M.manifest_text(man).encode("utf-8"):
            problems.append(f"manifest {cell}: not canonical JSON + LF")
        if man.manifest_hash() != row.get("manifest_hash") or man.run_id != row.get("run_id"):
            problems.append(f"manifest {cell}: differs from the session record")
        if man.stage != S.PHYSICAL_STAGE or man.config_digest != meta.get("effective_digest"):
            problems.append(f"manifest {cell}: stage or config digest is not the session's")
        if man.code_digest != code:
            problems.append(f"manifest {cell}: code_digest differs from this checkout")
        if man.rule_digests.get("text_digest") != work.get("text_digest") \
                or man.rule_digests.get("token_digest") != work.get("token_digest"):
            problems.append(f"manifest {cell}: workload digests differ from the session's")
        layout, role = cell_layout(cell)
        factors = man.factors
        if factors.get("layout") != layout.name or factors.get("role") != role \
                or factors.get("physical_arm") != LAYOUT_ARM_LABELS.get(layout.name) \
                or factors.get("switches") != layout.switches():
            problems.append(f"manifest {cell}: factors do not describe the cell")
    names = list(manifests)
    for cell in names[1:]:
        diff = manifests[names[0]].non_factor_diff(manifests[cell])
        if diff:
            problems.append(f"manifest {cell}: differs from {names[0]} outside the factors "
                            f"in {list(diff)}")
    if manifests and session["logic_dir"] is not None \
            and (session["logic_dir"] / replay.CONFIG_COPY_FILE).is_file():
        try:
            stage1 = json.loads((session["logic_dir"] / replay.CONFIG_COPY_FILE).read_text(
                encoding="utf-8"))
            fixtures = M.fixtures_digest(repo_root / stage1.get("fixtures_root", "fixtures"))
            if manifests[names[0]].fixtures_digest != fixtures:
                problems.append("fixtures_digest: recorded value differs from this checkout")
        except (OSError, ValueError, SchemaError) as exc:
            problems.append(f"fixtures_digest: {type(exc).__name__}")

    # records
    for name, record in (("chunks", S.ChunkRecord), ("blocks", S.BlockRecord)):
        for i, row in enumerate(session[name]):
            try:
                record.from_dict(row)
            except SchemaError as exc:
                problems.append(f"{name}.jsonl line {i + 1}: {exc}")
                break
    expected_ids = [row["request_id"] for row in _session_requests(session)]
    for cell in _cells(session):
        data = session["cells"][cell]
        try:
            for row in data["choices"]:
                S.ChoiceRecord.from_dict(row)
        except SchemaError as exc:
            problems.append(f"{cell}/choices.jsonl: {exc}")
            continue
        by_seq: Dict[str, List[Mapping[str, Any]]] = {}
        for row in data["choices"]:
            by_seq.setdefault(row["seq_id"], []).append(row)
        passes = [b for b in _measured(session) if b["cell"] == cell]
        if not passes:
            continue
        if [row["request_id"] for row in data["choices"]] != expected_ids:
            problems.append(f"{cell}/choices.jsonl: the rows are not the requests of the "
                            "workload in order")
        hashes = data["hashes"] or {}
        first: Dict[str, str] = {}
        listed = []
        for b in passes:
            head = first.setdefault(b["seq_id"], b["logical_hash"])
            listed.append({"block_no": b["block_no"], "seq_id": b["seq_id"],
                           "regime": b["regime"], "logical_hash": b["logical_hash"],
                           "equal": b["logical_hash"] == head})
        for seq_id, head in first.items():
            if S.records_hash(by_seq.get(seq_id, [])) != head:
                problems.append(f"{cell}: the hash of the first pass over {seq_id} differs "
                                "from its choices rows")
        if hashes.get("passes") != listed \
                or hashes.get("logical_hash") != S.records_hash(data["choices"]) \
                or hashes.get("sequence_hashes") != {s: S.records_hash(r)
                                                     for s, r in by_seq.items()} \
                or hashes.get("pass_invariant") != all(p["equal"] for p in listed) \
                or hashes.get("n_passes") != len(listed) \
                or hashes.get("requests_hash") != S.sha256_hex(
                    [row["request_id"] for row in data["choices"]]):
            problems.append(f"{cell}/hashes.json: differs from recomputation")

    # block totals against chunk rows
    groups: Dict[Tuple[str, int], List[Mapping[str, Any]]] = {}
    for chunk in session["chunks"]:
        groups.setdefault(("soak" if chunk["regime"] == "soak" else "run", chunk["block_no"]),
                          []).append(chunk)
    for block in session["blocks"]:
        chunks = groups.get(("soak" if block["regime"] == "soak" else "run",
                             block["block_no"]), [])
        decisions = [c for c in chunks if c["kind"] == "decision"]
        prefetches = [c for c in chunks if c["kind"] == "prefetch"]
        if len(decisions) != block["n_requests"] or len(prefetches) != block["n_prefetch"] \
                or sum(c["service_ns"] for c in decisions) != block["path_ns"] \
                or sum(c["service_ns"] for c in prefetches) != block["off_path_ns"] \
                or any(sum(c[k] for c in decisions + prefetches) != block[k]
                       for k in ("h2d_bytes", "d2h_bytes", "forward_calls", "positions")):
            problems.append(f"blocks.jsonl: block {block['block_no']} ({block['regime']}) "
                            "does not add up from its chunk rows")
            break
    flags = block_flags(session["blocks"], config["analysis"]) if session["blocks"] else {}
    for name, value in flags.items():
        if (meta.get("flags") or {}).get(name) != value:
            problems.append(f"flags: {name} differs from recomputation")
    return problems


def compare_sessions(session_dirs: Sequence[Path], *, repo_root: Path,
                     out_dir: Optional[Path] = None,
                     config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Re-derive verdict and summary of each session and list the sessions
    one by one; nothing is pooled.

    Per session: status, identity label, the problems of
    ``validate_session``, whether the stored summary equals its
    re-derivation, and its contrast rows. ``ranges`` gives, per contrast row,
    the smallest and the largest session median. ``ok`` is true when every
    session is complete, valid, labelled 'physical' and its stored summary
    equals the re-derivation. With ``out_dir``, ``compare.json`` and
    ``compare.md`` are written there. Sessions of different number status
    (simulated and measured) are refused: they are never listed together."""
    if not session_dirs:
        raise SessionError("compare needs at least one session directory")
    entries: List[Dict[str, Any]] = []
    statuses = set()
    for session_dir in session_dirs:
        session_dir = Path(session_dir)
        problems = validate_session(session_dir, repo_root=repo_root, config_path=config_path)
        entry: Dict[str, Any] = {"session": session_dir.name, "status": None, "reason": None,
                                 "number_status": None, "preregistered": None,
                                 "identity": None, "summary_equal": False, "contrasts": [],
                                 "problems": problems}
        try:
            session = read_session(session_dir)
        except SchemaError:
            entries.append(entry)
            continue
        meta = session["session"]
        statuses.add(meta.get("number_status"))
        entry.update({"status": meta.get("status"), "reason": meta.get("reason"),
                      "number_status": meta.get("number_status"),
                      "preregistered": meta.get("preregistered")})
        if meta.get("status") == "complete":
            try:
                summary = _summary(session, Path(repo_root))
            except (SchemaError, KeyError, TypeError, ValueError) as exc:
                problems.append(f"summary: cannot be derived ({type(exc).__name__})")
                entries.append(entry)
                continue
            stored = _optional_json(session_dir / "summary.json")
            entry["summary_equal"] = stored == json.loads(json.dumps(summary))
            if not entry["summary_equal"]:
                problems.append("summary: the stored summary.json differs from its "
                                "re-derivation")
            md = session_dir / "summary.md"
            if not md.is_file() or md.read_text(encoding="utf-8") != render_markdown(summary):
                problems.append("summary: the stored summary.md differs from its "
                                "re-derivation")
            entry["identity"] = summary["identity"]["label"]
            entry["contrasts"] = [
                {k: row[k] for k in ("contrast", "regime", "statistic", "unit", "n_units",
                                     "median", "floor", "label", "primary", "control",
                                     "timing_label")} for row in summary["contrasts"]]
        entries.append(entry)
    if not statuses:
        raise SessionError("none of the given directories is a session directory")
    if len(statuses) > 1:
        raise SessionError("simulated and measured sessions are never listed together")
    ranges: List[Dict[str, Any]] = []
    keys: List[Tuple[str, str, str]] = []
    for entry in entries:
        for row in entry["contrasts"]:
            key = (row["contrast"], row["regime"], row["statistic"])
            if key not in keys:
                keys.append(key)
    for key in keys:
        found = [row for entry in entries for row in entry["contrasts"]
                 if (row["contrast"], row["regime"], row["statistic"]) == key]
        medians = [parse(row["median"]) for row in found if row["median"] is not None]
        ranges.append({"contrast": key[0], "regime": key[1], "statistic": key[2], "unit": "ns",
                       "n_sessions": len(found),
                       "median_min": frac(min(medians)) if medians else None,
                       "median_max": frac(max(medians)) if medians else None,
                       "labels": [row["label"] for row in found],
                       "primary": any(row["primary"] for row in found)})
    simulated = statuses == {"simulated"}
    report = {
        "banner": S.SIMULATED_PHYSICAL_BANNER if simulated else S.MEASURED_BANNER,
        "schema": S.PHYSICAL_SCHEMA,
        "number_status": "simulated" if simulated else "measured",
        "ok": all(e["status"] == "complete" and e["identity"] == "physical"
                  and e["summary_equal"] and not e["problems"] for e in entries),
        "sessions": entries, "ranges": ranges,
        "note": "sessions are listed one by one; nothing is pooled across sessions",
        "not_claimed": list(PHYSICAL_NOT_CLAIMED) + ([TOY_NOT_CLAIMED] if simulated else []),
    }
    S.canonical_json(report)
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "compare.json", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        with open(out / "compare.md", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_compare(report))
    return report


def render_compare(report: Mapping[str, Any]) -> str:
    """``compare.md``: the banner, one line per session, the range of the
    session medians per contrast row, the not-claimed list."""
    status = report["number_status"]
    L: List[str] = [report["banner"], ""]
    L.append(f"# Sessions, one by one ({status}; nothing is pooled)")
    L.append("")
    rows = [[e["session"], e["status"], e["identity"], str(bool(e["preregistered"])).lower(),
             str(e["summary_equal"]).lower(), len(e["problems"]),
             status if e["status"] == "complete" else "not_measured"]
            for e in report["sessions"]]
    L += _table(["session", "session status", "identity", "preregistered",
                 "summary re-derived", "problems", "status"], rows)
    for e in report["sessions"]:
        for problem in e["problems"]:
            L.append("")
            L.append(f"- {e['session']}: {problem}")
    L.append("")
    L.append("## Range of the session medians (second cell minus first)")
    L.append("")
    rows = [[r["contrast"], r["regime"], r["statistic"], r["n_sessions"],
             _show(r["median_min"]), _show(r["median_max"]), ", ".join(r["labels"]),
             "yes" if r["primary"] else "", status] for r in report["ranges"]]
    L += _table(["contrast", "regime", "statistic", "sessions", "smallest median ms",
                 "largest median ms", "labels", "primary", "status"], rows)
    L.append("")
    L.append("## Not claimed")
    L.append("")
    for claim in report["not_claimed"]:
        L.append(f"- not claimed: {claim}")
    L.append("")
    return "\n".join(L)
