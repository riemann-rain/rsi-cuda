"""Observe strictly earlier completed base-step failures on the #44 retry menu."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from unittest.mock import patch

from examples import native_rejection_retry as retry
from examples.native_context_matrix import hashes
from examples.compare_rejection_retry import collect, load
from rsi import replay, schema


def record_completion(failures, sim, attempt_id, token):
    att = sim.sq.attempts[attempt_id]
    task = sim.sq.tasks[att.task_id]
    if (token == att.token and att.status == "running" and not att.stop_pending
            and task.arrival.phase == "eval" and att.segment_macro is None
            and len(att.segment) == 1 and retry.unchanged(sim, task, att)):
        step, outcome, _ = att.segment[0]
        if not outcome.applied and step.macro_id is None:
            key = (sim.arm, sim.sq.seq_id, att.task_id, sim.env, att.state)
            failures[key].append((att.attempt_no, sim.sq.now, step.to_dict(), att.decision_ids[-1]))


def earlier_matches(prior, bound, attempt_no, now):
    return [did for attempt, at, step, did in prior
            if attempt < attempt_no and at < now and step == bound]


def mask(menu, excluded, matches):
    for aid in matches:
        excluded[aid] = "completed_bound_failure"
    return [o for o in menu if o.option_id not in matches]


def observe(root, archive, original, control, *, intervene=False):
    complete = replay.Simulator._on_segment
    failures = defaultdict(list)
    rows = []
    def record(sim, attempt_id, token):
        record_completion(failures, sim, attempt_id, token)
        return complete(sim, attempt_id, token)

    def inspect(sim, ctx, menu, excluded, evidence):
        task = ctx.view.task_id
        key = (sim.arm, ctx.seq_id, task, sim.env, sim._graph(task).start)
        prior = failures.get(key, [])
        matches = {}
        for opt in menu:
            if len(opt.steps) == 1 and opt.steps[0].macro_id is None:
                ids = earlier_matches(prior, opt.steps[0].to_dict(), ctx.attempt_no, ctx.now_ns)
                if ids:
                    matches[opt.option_id] = ids
        did = schema.stable_id("dec", ctx.run_id, ctx.seq_id, task, ctx.attempt_no, ctx.step_index)
        rows.append(dict(arm=sim.arm, decision=did, task=task, menu=[o.option_id for o in menu], matches=matches))
        if intervene:
            upstream = {}
            base = sim.router.menu
            for aid in base.ids(ctx.state_kind):
                if excluded.get(aid) != "tried_failed":
                    continue
                spec = base.get(aid)
                binding = sim.router.binder(spec, ctx.view) if spec.slots else {}
                if binding is None:
                    raise ValueError("unresolvable option marked tried_failed")
                step = schema.Step(action_id=aid, binding=binding).to_dict()
                upstream[aid] = earlier_matches(prior, step, ctx.attempt_no, ctx.now_ns)
            rows[-1].update(upstream=upstream, source=sim.sq.tasks[task].meta.source_group)
            menu = mask(menu, excluded, matches)
        return menu, excluded, evidence

    with patch.object(replay.Simulator, "_on_segment", record):
        retry.run(root, archive, original, later=True, after_rejection=inspect)
    totals = {}
    for arm in ("A2", "A3"):
        data = load(root / arm)
        if not intervene and hashes(root / arm) != hashes(control / arm):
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
        if intervene:
            group = [r for r in rows if r["arm"] == arm]
            old = load(control / arm)
            cohort = {(r["seq_id"], r["task_id"]) for r in load(original / arm)["feedback"]
                      if r["status"] == "kernel_reject" and r["service_ns"] == 0 and not r["writeback"]}
            before, costs_before = collect(old, cohort)
            after, costs_after = collect(data, cohort)
            if before.keys() != after.keys():
                raise ValueError("unpaired task arrivals")
            steps_before = json.loads((control / arm / "retry_steps.json").read_text())
            steps_after = json.loads((root / arm / "retry_steps.json").read_text())
            totals[arm].update(
                upstream_options=sum(len(r["upstream"]) for r in group),
                exact_upstream_options=sum(bool(ids) for r in group for ids in r["upstream"].values()),
                decisions_with_overlap=sum(any(r["upstream"].values()) for r in group),
                tasks=sorted({r["task"] for r in group}), sources=sorted({r["source"] for r in group}),
                hashes=hashes(root / arm), control_hashes=hashes(control / arm),
                retry_steps_equal=steps_before == steps_after, retry_steps=len(steps_after),
                retry_applied=sum(r["applied"] for r in steps_after),
                costs_before=costs_before, costs_after=costs_after,
                changed_tasks=[list(k) for k in before if before[k] != after[k]])
    retry.queue.save(root / "candidate_failures.json", rows)
    retry.queue.save(root / "summary.json", totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "archive", "original", "control"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--intervene", action="store_true")
    args = parser.parse_args()
    observe(args.root.resolve(), args.archive, args.original, args.control, intervene=args.intervene)
