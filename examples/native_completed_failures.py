"""Observe strictly earlier completed base-step failures on the #44 retry menu."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from unittest.mock import patch

from examples import native_rejection_retry as retry
from examples.native_context_matrix import hashes
from examples.compare_rejection_retry import load
from rsi import replay, schema


def observe(root, archive, original, control):
    complete = replay.Simulator._on_segment
    failures = defaultdict(list)
    rows = []
    def record(sim, attempt_id, token):
        att = sim.sq.attempts[attempt_id]
        task = sim.sq.tasks[att.task_id]
        if (token == att.token and att.status == "running" and not att.stop_pending
                and task.arrival.phase == "eval" and att.segment_macro is None
                and len(att.segment) == 1 and retry.unchanged(sim, task, att)):
            step, outcome, _ = att.segment[0]
            if not outcome.applied and step.macro_id is None:
                key = (sim.arm, sim.sq.seq_id, att.task_id, sim.env, att.state)
                failures[key].append((att.attempt_no, sim.sq.now, step.to_dict(), att.decision_ids[-1]))
        return complete(sim, attempt_id, token)

    def inspect(sim, ctx, menu, excluded, evidence):
        task = ctx.view.task_id
        key = (sim.arm, ctx.seq_id, task, sim.env, sim._graph(task).start)
        prior = failures.get(key, [])
        matches = {}
        for opt in menu:
            if len(opt.steps) == 1 and opt.steps[0].macro_id is None:
                ids = [did for attempt, at, step, did in prior if attempt < ctx.attempt_no
                       and at < ctx.now_ns and step == opt.steps[0].to_dict()]
                if ids:
                    matches[opt.option_id] = ids
        did = schema.stable_id("dec", ctx.run_id, ctx.seq_id, task, ctx.attempt_no, ctx.step_index)
        rows.append(dict(arm=sim.arm, decision=did, task=task, menu=[o.option_id for o in menu], matches=matches))
        return menu, excluded, evidence

    with patch.object(replay.Simulator, "_on_segment", record):
        retry.run(root, archive, original, later=True, after_rejection=inspect)
    totals = {}
    for arm in ("A2", "A3"):
        data = load(root / arm)
        if hashes(root / arm) != hashes(control / arm):
            raise ValueError("observing completions changed native trajectory")
        chosen = {d["decision_id"]: d["chosen"] for d in data["decisions"]}
        counts = Counter()
        for row in (r for r in rows if r["arm"] == arm):
            row["chosen"] = chosen[row["decision"]]
            counts["decisions"] += 1
            counts["has_repeat"] += bool(row["matches"])
            counts["chosen_repeat"] += row["chosen"] in row["matches"]
            counts["newly_empty"] += bool(row["menu"]) and set(row["menu"]) == set(row["matches"])
        totals[arm] = dict(counts)
    retry.queue.save(root / "candidate_failures.json", rows)
    retry.queue.save(root / "summary.json", totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "archive", "original", "control"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    observe(args.root.resolve(), args.archive, args.original, args.control)
