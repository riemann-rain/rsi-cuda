"""Count how often a frozen trace's scorer and router selected the same option.

Run from the producing checkout with
`python -X utf8 -B examples/router_agreement.py SESSION`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from rsi import physmetrics as PM
from rsi import schema as S


def _bound_steps(candidate: Mapping[str, Any]) -> list:
    # The same bound primitive can occur alone or carry macro provenance.
    return [(s["action_id"], s["binding"]) for s in candidate["steps"]]


def count_agreement(requests: Sequence[Mapping], choices: Sequence[Mapping]) -> dict:
    """Match one scored choice to each router decision, independently of row order."""
    scored = {c["request_id"]: c for c in choices}
    if len(scored) != len(choices):
        raise PM.SessionError("duplicate scored request id")
    counts = {name: {"n_requests": 0, "n_agree": 0}
              for name in ("overall", "forced", "multi_option", "mixed_base_macro")}
    mixed = counts["mixed_base_macro"]
    mixed.update(scorer_macro=0, router_macro=0, scorer_base_prefix_of_macro=0)
    seen_decisions = set()
    for request in requests:
        rid = request["request_id"]
        choice = scored.pop(rid, None)
        if choice is None:
            raise PM.SessionError(f"{rid}: repeated request or missing scorer choice")
        source = (request["seq_id"], request["source_decision_id"])
        if not source[1] or source in seen_decisions:
            raise PM.SessionError(f"{rid}: missing or repeated source decision")
        seen_decisions.add(source)
        for field in ("seq_id", "ordinal", "task_id", "attempt_no", "step_index"):
            if request.get(field) != choice.get(field):
                raise PM.SessionError(f"{rid}: {field} differs between request and choice")
        candidates = {c["option_id"]: c for c in request["candidates"]}
        if (len(candidates) != len(request["candidates"]) or
                list(candidates) != list(choice["option_ids"])):
            raise PM.SessionError(f"{rid}: the scored menu differs from the offered menu")
        kinds = {c["kind"] for c in candidates.values()}
        scorer, router = choice["choice_id"], request["logic_choice"]
        if not kinds <= {"base", "macro"} or scorer not in candidates or router not in candidates:
            raise PM.SessionError(f"{rid}: unknown candidate kind or choice outside the menu")
        selected = candidates[scorer]
        if selected.get("check_input_hash") != choice.get("check_input_hash"):
            raise PM.SessionError(f"{rid}: the scored check input differs from the offered option")
        groups = ["overall", "forced" if len(candidates) == 1 else "multi_option"]
        if kinds == {"base", "macro"}:
            groups.append("mixed_base_macro")
            mixed["scorer_macro"] += selected["kind"] == "macro"
            mixed["router_macro"] += candidates[router]["kind"] == "macro"
            if selected["kind"] == "base":
                base = _bound_steps(selected)
                macros = (_bound_steps(c) for c in candidates.values() if c["kind"] == "macro")
                mixed["scorer_base_prefix_of_macro"] += any(
                    0 < len(base) < len(m) and m[:len(base)] == base for m in macros)
        for name in groups:
            counts[name]["n_requests"] += 1
            counts[name]["n_agree"] += scorer == router
    if scored:
        raise PM.SessionError("scored choices have no matching request")
    return counts


def analyze_session(session_dir: Path, *, repo_root: Path) -> dict:
    problems = PM.validate_session(session_dir, repo_root=repo_root)
    if problems:
        raise PM.SessionError("; ".join(problems))
    session = PM.read_session(session_dir)
    meta, config = session["session"], session["config"]
    identity = PM._identity(session)
    planned = session["schedule"]["blocks"]
    measured = [b for b in session["blocks"] if b["regime"] in PM.MEASURED_REGIMES]
    keys = ("regime", "block_no", "seq_id", "cell")
    if (not planned or len(measured) != len(planned)
            or any(not b["complete"] or any(b[k] != p[k] for k in keys)
                   for b, p in zip(measured, planned))
            or identity["label"] != "physical"
            or set(identity["cells"]) != {p["cell"] for p in planned}):
        raise PM.SessionError("expected complete scheduled passes with identical logical choices")
    logic = session["workload"]["logic"]
    expected_status = "simulated" if config["backend"] == "toy" else "measured"
    if (meta["stage"] != S.PHYSICAL_STAGE or meta["logic"] != logic
            or logic["arm"] != config["physical"]["logic"]["arm"]
            or meta["session_id"] != Path(session_dir).name
            or meta["model_record_digest"] != S.sha256_hex(config["model"])
            or meta["backend_kind"] != config["backend"] or meta["number_status"] != expected_status):
        raise PM.SessionError("inconsistent session provenance")
    ref = identity["reference_cell"]
    requests = PM._session_requests(session)
    counts = count_agreement(requests, session["cells"][ref]["choices"])
    if (len(requests) != meta["workload"]["n_requests"]
            or identity["n_candidates"] != meta["workload"]["n_candidates"]):
        raise PM.SessionError("stored workload counts differ from scored requests")
    return {
        "analysis": "router_agreement/0.1.0", "session_id": meta["session_id"],
        "logic_arm": logic["arm"], "logic_run_id": logic["run_id"],
        "number_status": expected_status, "backend": config["backend"],
        "device_class": config["device_class"], "smoke": meta["overrides"]["smoke"],
        "banner": S.SIMULATED_PHYSICAL_BANNER if expected_status == "simulated" else S.MEASURED_BANNER,
        "model_record_digest": meta["model_record_digest"], "effective_digest": meta["effective_digest"],
        "text_digest": meta["workload"]["text_digest"], "token_digest": meta["workload"]["token_digest"],
        "reference_cell": ref, "counts": counts,
        "scope": "Open-loop replay. Each request counts once. The recorded router chose the "
                 "executed action; the scorer's choice did not change the trace.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    args = parser.parse_args()
    try:
        report = analyze_session(args.session, repo_root=REPO)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"cannot analyze session: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
