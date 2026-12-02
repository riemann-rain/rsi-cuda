"""Trace natural rejection reuse through original router decisions and emitted steps."""
import argparse
from collections import Counter
import json
from pathlib import Path

from examples.native_verification_reuse import audit, read_jsonl
from rsi import schema


def attempt_path(att, decisions, artifacts):
    choices = []
    for did in att["decision_ids"]:
        d = decisions.get((att["seq_id"], did))
        if d is None or (d["task_id"], d["attempt_id"]) != (att["task_id"], att["attempt_id"]):
            raise ValueError(f"missing or mismatched decision {did}")
        choices.append(dict(id=did, chosen=d["chosen"], binding=d["binding"], at_ns=d["decision_ns"]))
    digest = att["artifact_hash"]
    steps = None
    if digest is not None:
        artifact = artifacts.get(digest)
        if artifact is None or artifact.artifact_hash() != digest or artifact.task_id != att["task_id"]:
            raise ValueError(f"missing or mismatched artifact {digest}")
        steps = artifact.steps
    return dict(attempt=att["attempt_id"], number=att["attempt_no"], status=att["status"],
                choices=choices, applied_steps=steps, artifact=digest, prover_service_ns=att["service_ns"])


def trace(root, *, summary=False):
    deliveries = {}
    counts = audit(root, deliveries=deliveries)
    if counts["unmatched_feedback"]:
        raise ValueError("unmatched validation feedback in source run")
    pair, = json.loads((root / "pair.json").read_text()).values()
    run = root / pair["run"]
    def rows(name):
        return read_jsonl(run / (name + ".jsonl"))

    events = rows("events")
    arrivals = {(e["seq_id"], e["task_id"]): e["payload"] for e in events if e["type"] == "task_arrived"}
    closed = {(e["seq_id"], e["task_id"]): e["payload"] for e in events if e["type"] == "task_closed"}
    attempts = {(a["seq_id"], a["attempt_id"]): a for a in rows("attempts")}
    decisions = {(d["seq_id"], d["decision_id"]): d for d in rows("decisions")}
    artifacts = {}
    for raw in rows("artifacts"):
        data = dict(raw)
        digest = data.pop("artifact_hash")
        artifacts[digest] = schema.Artifact.from_dict(data)
    groups = set()
    accepted = []
    sources = Counter()
    for (seq, aid), delivery in deliveries.items():
        f = delivery["feedback"]
        key = seq, f["task_id"]
        if delivery["kind"] == "completed_reuse" and f["status"] == "kernel_reject":
            groups.add(key)
            sources[arrivals[key]["source_group"]] += 1
        elif f["status"] == "proved" and arrivals[key]["split"] == "diag_same_source":
            accepted.append(key)

    def trajectory(key):
        seq, task = key
        paths = []
        for aid in closed[key]["attempt_ids"]:
            row = attempt_path(attempts[seq, aid], decisions, artifacts)
            delivery = deliveries.get((seq, aid))
            if delivery:
                f = delivery["feedback"]
                row.update(kind=delivery["kind"], reason=delivery["reason"], feedback=f["event_id"],
                           certificate=f["evidence_id"], checked_ns=f["checked_ns"],
                           verifier_service_ns=f["service_ns"], validation=delivery["validation"])
            paths.append(row)
        return dict(sequence=seq, task=task, source=arrivals[key]["source_group"],
                    outcome=closed[key]["outcome"], attempts=paths)

    paths = [trajectory(key) for key in sorted(groups)]
    repeats = [r for p in paths for r in p["attempts"] if r.get("kind") == "completed_reuse"]
    return dict(arrivals=len(paths), reused_deliveries=len(repeats),
                retry_prover_service_ns=sum(r["prover_service_ns"] for r in repeats),
                retry_verifier_service_ns=sum(r["verifier_service_ns"] for r in repeats),
                final_outcomes=dict(Counter(p["outcome"] for p in paths)),
                unique_tasks=len({task for seq, task in groups}), source_group_counts=dict(sources),
                distinct_rejected_artifacts=len({r["artifact"] for p in paths for r in p["attempts"]
                                                 if r["status"] == "kernel_reject"}),
                paths=paths[:1] if summary else paths, accepted_control=trajectory(min(accepted)) if accepted else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--summary", action="store_true", help="retain one repeated trajectory per arm")
    args = parser.parse_args()
    root = args.root
    print(json.dumps({arm: trace(root / arm, summary=args.summary) for arm in ("A2", "A3")}, indent=2))
