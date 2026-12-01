"""Mask macro options at one A3 decision and execute the remaining trajectory.

python -B examples/macro_menu_control.py DECISION_ID NEW_OUTPUT_DIRECTORY

Uses stage1.json, fixed seeds and the native learned A3 selector. The separate
experiment record identifies the intervention; the two ordinary A3 manifests
intentionally share an ID so their derived seeds and decision IDs match.
"""
import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rsi import replay, router, schema
from rsi.events import read_jsonl


def snapshot(run, target):
    directory = run.run_dir
    audit = replay.replay_log(directory, repo_root=ROOT)
    if not (audit["ok"] and audit["hashes_match"]):
        raise ValueError(f"replay failed in {directory}")
    decisions = read_jsonl(directory / "decisions.jsonl")
    index, = (i for i, d in enumerate(decisions) if d["decision_id"] == target)
    pivot = decisions[index]
    if not pivot["attempt_id"]:
        raise ValueError("the intervention requires an action decision")
    seq, task = pivot["seq_id"], pivot["task_id"]
    closed, = (e["payload"] for e in read_jsonl(directory / "events.jsonl")
               if (e["seq_id"], e["task_id"], e["type"]) == (seq, task, "task_closed"))
    certs = {c["certificate_id"]: c for c in read_jsonl(directory / "certificates.jsonl")
             if c["seq_id"] == seq and c["task_id"] == task}
    artifacts = {a["artifact_hash"]: a for a in read_jsonl(directory / "artifacts.jsonl")}
    attempts = []
    for a in read_jsonl(directory / "attempts.jsonl"):
        if (a["seq_id"], a["task_id"]) != (seq, task):
            continue
        digest = a["artifact_hash"]
        steps = None
        if digest is not None:
            obj = dict(artifacts[digest])
            del obj["artifact_hash"]
            artifact = schema.Artifact.from_dict(obj)
            if artifact.artifact_hash() != digest:
                raise ValueError("artifact hash mismatch")
            steps = [[s["action_id"], s["binding"]] for s in artifact.steps]
        cert = certs[a["certificate_id"]] if a["certificate_id"] else None
        if cert and cert["artifact_hash"] != digest:
            raise ValueError("certificate and attempt disagree on the artifact")
        attempts.append({"status": a["status"], "artifact_hash": digest,
                         "steps": steps, "certificate": cert})
    return {"pivot": pivot, "preceding_decisions_hash": schema.records_hash(decisions[:index]),
            "closed": closed, "attempts": attempts, "hashes": run.hashes}


def experiment(target, out):
    out.mkdir(parents=True, exist_ok=False)
    config = ROOT / "configs/stage1.json"
    normal = replay.run_arm(config, "A3", repo_root=ROOT, runs_root=out / "normal")
    original = snapshot(normal, target)
    removed = []

    class PivotRouter(router.GrowLibraryRouter):
        def _macro_options(self, ctx):
            options, excluded, read = super()._macro_options(ctx)
            key = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id,
                                   ctx.attempt_no, ctx.step_index)
            if key == target:
                removed.append([option.option_id for option in options])
                return [], excluded, read
            return options, excluded, read

    def make_router(arm, *args, **kwargs):
        if arm != "A3":
            raise ValueError("expected A3")
        return PivotRouter(*args, **kwargs)

    deps = replay.SimDeps.default()
    deps.router = SimpleNamespace(make_router=make_router, DecisionContext=router.DecisionContext)
    masked = replay.run_arm(config, "A3", repo_root=ROOT, runs_root=out / "masked", deps=deps)
    alternative = snapshot(masked, target)
    before, after = original["pivot"], alternative["pivot"]
    if (len(removed) != 1 or normal.manifest_hash != masked.manifest_hash
            or original["preceding_decisions_hash"] != alternative["preceding_decisions_hash"]
            or any(before[k] != after[k] for k in ("decision_ns", "budget_remaining_ns",
                                                   "deadline_ns", "library_version", "state_kind"))
            or after["menu"] != [k for k in before["menu"] if k not in removed[0]]):
        raise ValueError("invalid paired intervention")
    if not removed[0] and normal.hashes != masked.hashes:
        raise ValueError("base-only control changed the trace")
    report = {"protocol": "single-decision-macro-menu/1", "number_status": "simulated",
              "selector": "native A3", "decision_id": target, "removed": removed[0],
              "manifest_hash": normal.manifest_hash, "normal": original, "masked": alternative}
    (out / "pair.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decision_id")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    experiment(args.decision_id, args.output)
    print(args.output / "pair.json")
