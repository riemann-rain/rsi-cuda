"""Retrospective clock/identity controls for a task-local one-step retry policy."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from examples.native_rejection_paths import read_jsonl, trace


def classify(previous, decision_ns):
    if not previous:
        return "cold", None
    earlier = [f for f in previous if f["effective_ns"] < decision_ns]
    if earlier:
        return "eligible", max(earlier, key=lambda f: f["effective_ns"])
    if any(f["effective_ns"] == decision_ns for f in previous):
        return "tie_order_unresolved", None
    return "premature", None


def audit(root):
    paths = trace(root)["paths"]
    pair, = json.loads((root / "pair.json").read_text()).values()
    run = root / pair["run"]
    def rows(name):
        return read_jsonl(run / (name + ".jsonl"))
    feedback = {f["event_id"]: f for f in rows("feedback")}
    decisions = {d["decision_id"]: d for d in rows("decisions")}
    counts = Counter(dict.fromkeys(("cold", "eligible", "premature", "tie_order_unresolved", "outside_initial_step"), 0))
    witnesses = {}
    for path in paths:
        # Scope this ledger to one observed arrival. The artifact digest also
        # binds the native environment, task, goal, tactic and expanded steps.
        history = defaultdict(list)
        for attempt in path["attempts"]:
            steps = attempt["applied_steps"]
            if attempt.get("reason") != "forbidden_axiom" or len(steps or []) != 1 or steps[0]["macro_id"]:
                continue
            digest = attempt["artifact"]
            d = decisions[attempt["choices"][-1]["id"]]
            if (d["step_index"] != 0 or d["used_macro_id"] is not None or
                    (d["chosen"], d["binding"]) != (steps[0]["action_id"], steps[0]["binding"])):
                category, prior = "outside_initial_step", None
            else:
                category, prior = classify(history[digest], d["decision_ns"])
            counts[category] += 1
            witnesses.setdefault(category, dict(sequence=path["sequence"], task=path["task"], artifact=digest,
                decision=d["decision_id"], decision_ns=d["decision_ns"], chosen=d["chosen"],
                prior_feedback=prior["event_id"] if prior else None,
                prior_effective_ns=prior["effective_ns"] if prior else None))
            f = feedback[attempt["feedback"]]
            if not d["decision_ns"] <= f["checked_ns"] <= f["effective_ns"] or f["writeback"]:
                raise ValueError("invalid held-out feedback timing or writeback")
            history[digest].append(f)
    return dict(scope="Observed one-step forbidden_axiom proofs in repeat-reject arrivals", arrivals=len(paths),
                counts=dict(counts), witnesses=witnesses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print(json.dumps({arm: audit(args.root / arm) for arm in ("A2", "A3")}, indent=2))
