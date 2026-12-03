"""Descriptive A2/A3 by B0/B1 interaction on two replayed physical sessions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import manifest as M
from . import physmetrics as PM
from . import schema as S


ARMS = ("A2", "A3")
B0, B1 = PM.CONTRASTS["prefetch"]
TWIN = PM.CONTRASTS["twin"][1]
DEVICE_BYTES = ("h2d_bytes", "d2h_bytes", "hbm_allocated_peak_bytes")
SCHEDULE_FIELDS = ("block_no", "regime", "cycle", "unit", "row", "position", "seq_id", "cell")


def _checked_session(path: Path, repo_root: Path) -> Dict[str, Any]:
    problems = PM.validate_session(path, repo_root=repo_root)
    if problems:
        raise PM.SessionError(f"{path.name}: " + "; ".join(problems))
    session = PM.read_session(path)
    meta = session["session"]
    config, host = session["config"], session["host"]
    if not isinstance(host, Mapping):
        raise PM.SessionError(f"{path.name}: missing host record")
    logic = M.read_manifest(session["logic_dir"] / "manifest.json")
    arm = session["physical"]["logic"]["arm"]
    if (arm not in ARMS or logic.arm != arm or meta["logic"] != session["workload"]["logic"]
            or meta["logic"]["arm"] != arm or meta["logic"]["run_id"] != logic.run_id):
        raise PM.SessionError(f"{path.name}: source trace and configured logic arm disagree")

    number_status = "simulated" if config["backend"] == "toy" else "measured"
    clock = "fake" if number_status == "simulated" else "perf_counter_ns"
    if (meta["number_status"] != number_status or meta["backend_kind"] != config["backend"]
            or meta["device_class"] != config["device_class"] or meta["clock"] != clock
            or meta["model_record_digest"] != S.sha256_hex(config["model"])
            or host["model"] != config["model"]
            or any(meta[k + "_digest"] != S.sha256_hex(host[k]) for k in ("stack", "inventory"))):
        raise PM.SessionError(f"{path.name}: backend, clock, model, stack or inventory mismatch")

    schedule = session["schedule"]
    for regime, plan in schedule["regimes"].items():
        if not {B0, B1, TWIN}.issubset(plan["cells"]):
            raise PM.SessionError(f"{path.name}: {regime} needs B0, B1 and the B0 twin")
    blocks = [block for block in session["blocks"] if block["regime"] != "soak"]
    if (len(blocks) != len(schedule["blocks"]) or
            any(not block["complete"] or block["clock"] != clock or block["status"] != number_status
                or any(block[k] != planned[k] for k in SCHEDULE_FIELDS)
                for block, planned in zip(blocks, schedule["blocks"]))):
        raise PM.SessionError(f"{path.name}: measured blocks do not match the complete schedule")
    identity = PM._identity(session)
    if (identity["label"] != "physical"
            or set(identity["cells"]) != {b["cell"] for b in blocks}
            or identity["n_requests"] != meta["workload"]["n_requests"]
            or identity["n_candidates"] != meta["workload"]["n_candidates"]):
        raise PM.SessionError(f"{path.name}: within-arm logical identity or workload counts failed")

    for cell in identity["cells"]:
        manifest = session["cells"][cell]["manifest"]
        if (manifest["arm"] != arm or manifest["model"] != config["model"]
                or manifest["factors"]["logic_source"]["run_id"] != logic.run_id
                or manifest["device_inventory"]["inventory_digest"] != meta["inventory_digest"]):
            raise PM.SessionError(f"{path.name}: {cell} manifest does not match the session")

    # The trace, its length, and the per-arm pilot pace may change with arm.
    # Every other experiment setting must agree, including the source logic manifest.
    physical = dict(session["physical"])
    physical["logic"] = {k: v for k, v in physical["logic"].items() if k != "arm"}
    settings = {k: meta[k] for k in ("session_index", "overrides", "seeds", "schedule_digest",
                                       "backend_kind", "device_class", "number_status", "clock",
                                       "model_record_digest", "stack_digest", "inventory_digest")}
    settings["physical"] = physical
    settings["host"] = {k: host[k] for k in ("python", "platform", "env")}
    settings["logic_manifest"] = {k: v for k, v in logic.to_dict().items()
                                  if k not in logic.NON_FACTOR_EXEMPT}
    return {
        "settings": settings, "arm": arm, "blocks": blocks, "schedule": schedule,
        "details": {"session": path.name, "logic_run_id": logic.run_id,
                    "effective_digest": meta["effective_digest"], **meta["workload"],
                    "identity": identity["label"], "pace": schedule["pace"],
                    "flags": meta["flags"]},
    }


def _row(sessions: Mapping[str, Any], regime: str, statistic: str) -> Dict[str, Any]:
    schedule = sessions["A2"]["schedule"]
    units = {(b["cycle"], b["seq_id"]): str(b["unit"])
             for b in schedule["blocks"] if b["regime"] == regime}
    byte_metric = statistic in DEVICE_BYTES
    field = PM.STATISTIC_FIELDS.get(statistic, statistic)
    values = {arm: PM.unit_block_means(sessions[arm]["blocks"], regime=regime, field=field)
              for arm in ARMS if not byte_metric or sessions[arm]["settings"]["device_class"] != "cpu"}
    rows: List[Dict[str, Any]] = []
    interactions = []
    controls: Dict[str, list] = {arm: [] for arm in ARMS}
    for (cycle, seq_id), unit in sorted(units.items()):
        data = {"cycle": cycle, "seq_id": seq_id}
        effects = {}
        for arm in ARMS:
            by_cell = values[arm][unit] if arm in values else {}
            layout = by_cell[B1] - by_cell[B0] if B0 in by_cell and B1 in by_cell else None
            twin = by_cell[TWIN] - by_cell[B0] if B0 in by_cell and TWIN in by_cell else None
            data[arm.lower() + "_layout_diff"] = PM.frac(layout) if layout is not None else None
            data[arm.lower() + "_twin_diff"] = PM.frac(twin) if twin is not None else None
            if layout is not None and twin is not None:
                effects[arm] = layout
            if twin is not None:
                controls[arm].append(abs(twin))
        data["interaction"] = None
        if len(effects) == len(ARMS):
            interaction = effects["A3"] - effects["A2"]
            interactions.append(interaction)
            data["interaction"] = PM.frac(interaction)
        rows.append(data)
    available = len(interactions) == len(rows)
    config = sessions["A2"]["settings"]["physical"]
    return {
        "regime": regime, "statistic": statistic, "unit": "bytes" if byte_metric else "ns", "units": rows,
        "primary": ["prefetch", regime, statistic] in config["analysis"]["primary"],
        "status": "available" if available else "unavailable",
        "n_units": len(interactions), "expected_units": len(rows),
        "median_interaction": PM.frac(PM.median(interactions)) if available else None,
        "max_abs_twin": {arm: PM.frac(max(vals)) if len(vals) == len(rows) else None
                         for arm, vals in controls.items()},
    }


def compare_factorial(session_dirs: Sequence[Path], *, repo_root: Path,
                      out_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Check one independent A2/A3 session pair and return exact paired cost contrasts."""
    if len(session_dirs) != 2:
        raise PM.SessionError("factorial needs one A2 and one A3 session")
    sessions = {}
    for directory in session_dirs:
        path = Path(directory)
        try:
            session = _checked_session(path, Path(repo_root))
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            raise PM.SessionError(f"{path.name}: malformed session ({type(exc).__name__})") from None
        sessions[session["arm"]] = session
    if set(sessions) != set(ARMS):
        raise PM.SessionError("factorial needs one A2 and one A3 session")
    left, right = (sessions[arm]["settings"] for arm in ARMS)
    different = [key for key in left if left[key] != right[key]]
    if different:
        raise PM.SessionError("incompatible factorial sessions: " + ", ".join(different))

    simulated = left["number_status"] == "simulated"
    rows = [_row(sessions, regime, statistic) for regime in PM.MEASURED_REGIMES
            if regime in sessions["A2"]["schedule"]["regimes"]
            for statistic in PM.STATISTICS[regime] + DEVICE_BYTES]
    report = {
        "schema": S.PHYSICAL_SCHEMA, "analysis": "paired_layout_interaction/0.2.0",
        "banner": (S.SIMULATED_PHYSICAL_BANNER if simulated else
                   "MEASURED physical replay costs for one matched A2/A3 session pair; "
                   "logic held fixed within each arm; no verdict produced."),
        "number_status": left["number_status"], "backend": left["backend_kind"],
        "device_class": left["device_class"], "session_index": left["session_index"],
        "schedule_digest": left["schedule_digest"], "overrides": left["overrides"],
        "model_record_digest": left["model_record_digest"], "stack_digest": left["stack_digest"],
        "inventory_digest": left["inventory_digest"],
        "sessions": {arm: sessions[arm]["details"] for arm in ARMS},
        "rows": rows,
        "estimator": "Median over matched (cycle, sequence) of (B1-B0) in A3 minus "
                     "(B1-B0) in A2, using mean block statistics within each layout.",
        "scope": "One pair of frozen traces. Each arm uses its own requests and pilot pace. "
                 "Twin differences describe within-arm variation. The arms run in separate "
                 "sessions, so drift between sessions may enter the interaction. "
                 "The contrast is descriptive and covers replay cost only.",
    }
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "factorial.json").write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8", newline="\n")
        (out / "factorial.md").write_text(render_factorial(report), encoding="utf-8", newline="\n")
    return report


def render_factorial(report: Mapping[str, Any]) -> str:
    lines = [report["banner"], "", "# A2/A3 by execution layout", "", report["estimator"],
             "", report["scope"], ""]
    if report["overrides"]["smoke"]:
        limit = report["overrides"]["request_limit"]
        lines.extend([f"Smoke run: at most {limit} requests per sequence, ASAP regime only.", ""])
    for arm in ARMS:
        detail = report["sessions"][arm]
        flags = ", ".join(name for name, value in sorted(detail["flags"].items()) if value)
        lines.append(f"- {arm}: `{detail['session']}`, {detail['n_requests']} scored requests. "
                     f"Active flags: {flags or 'none'}.")
    lines.extend(["", "| Regime | Statistic | Unit | Primary | Paired units | Median interaction "
                  "| A2 max abs twin | A3 max abs twin |",
                  "|---|---|---|---|---:|---:|---:|---:|"])
    for row in report["rows"]:
        twins = row["max_abs_twin"]
        lines.append("| " + " | ".join(str(v) if v is not None else "unavailable" for v in (
            row["regime"], row["statistic"], row["unit"], "yes" if row["primary"] else "",
            f"{row['n_units']}/{row['expected_units']}", row["median_interaction"],
            twins["A2"], twins["A3"])) + " |")
    return "\n".join(lines) + "\n"
