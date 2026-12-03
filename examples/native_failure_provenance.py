"""Join #50 coarse exclusions to visible native completion events without changing selection."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from unittest.mock import patch

from examples import native_rejection_retry as retry
from examples.native_context_matrix import hashes
from examples.compare_rejection_retry import load
from rsi import replay, schema


def observe(root, archive, original, control, treatment):
    expected = {(r["arm"], r["decision"]): r for r in
                json.loads((treatment / "candidate_failures.json").read_text())}
    history = defaultdict(list)
    rows = []
    complete = replay.Simulator._on_segment

    def record(sim, attempt_id, token):
        sq = sim.sq
        att = sq.attempts[attempt_id]
        if (att.token == token and att.status == "running" and not att.stop_pending
                and sq.tasks[att.task_id].arrival.phase == "eval"):
            node = att.state
            for step, outcome, kind in att.segment:
                if not outcome.applied or outcome.kind == replay.STATE_STUCK:
                    key = (sim.arm, sq.seq_id, att.task_id, sim.env, kind, step.action_id)
                    history[key].append(dict(decision=att.decision_ids[-1], attempt=att.attempt_no,
                                             ns=sq.now, node=node, binding=step.binding,
                                             macro=att.segment_macro, applied=outcome.applied))
                if outcome.applied:
                    node = outcome.state
        return complete(sim, attempt_id, token)

    def inspect(sim, ctx, menu, excluded, evidence):
        task = ctx.view.task_id
        did = schema.stable_id("dec", ctx.run_id, ctx.seq_id, task, ctx.attempt_no, ctx.step_index)
        reference = expected.pop((sim.arm, did))
        base = sim.router.menu
        aids = [aid for aid in base.ids(ctx.state_kind) if excluded.get(aid) == "tried_failed"]
        if set(aids) != set(reference["upstream"]):
            raise ValueError("upstream exclusions differ from #50")
        for aid in aids:
            spec = base.get(aid)
            binding = sim.router.binder(spec, ctx.view) if spec.slots else {}
            prior = history[(sim.arm, ctx.seq_id, task, sim.env, ctx.state_kind, aid)]
            flags = set()
            exact_ids = set(reference["upstream"][aid])
            if not exact_ids.issubset({w["decision"] for w in prior}):
                raise ValueError("lost #50 completion witness")
            blockers = []
            for w in prior:
                if w["ns"] > ctx.now_ns:
                    raise ValueError("future completion")
                same = (w["node"] == sim._graph(task).start and w["binding"] == binding)
                tags = {tag for tag, active in (
                    ("same_attempt", w["attempt"] == ctx.attempt_no), ("same_time", w["ns"] == ctx.now_ns),
                    ("macro", w["macro"] is not None), ("applied_stuck", w["applied"]),
                    ("same_node_binding", same), ("later_attempt", w["attempt"] > ctx.attempt_no)) if active}
                flags.update(tags)
                blockers.extend(tags)
            rows.append(dict(arm=sim.arm, task=task, source=reference["source"], decision=did, action=aid,
                             exact50=bool(exact_ids), witnesses=list(prior), flags=sorted(flags),
                             missing=not prior, releasable=bool(prior) and not blockers))
        return menu, excluded, evidence

    with patch.object(replay.Simulator, "_on_segment", record):
        retry.run(root, archive, original, later=True, after_rejection=inspect)
    if expected:
        raise ValueError("missing #50 decisions")
    totals = {}
    for arm in ("A2", "A3"):
        load(root / arm)
        if hashes(root / arm) != hashes(control / arm):
            raise ValueError("observer changed native logs")
        group = [r for r in rows if r["arm"] == arm]
        outside = [r for r in group if not r["exact50"]]
        totals[arm] = dict(options=len(group), outside=len(outside), missing=sum(r["missing"] for r in group),
                           releasable=sum(r["releasable"] for r in group),
                           outside_flag_combinations=dict(Counter(",".join(r["flags"]) for r in outside)),
                           tasks=sorted({r["task"] for r in outside}), sources=sorted({r["source"] for r in outside}))
    retry.queue.save(root / "witnesses.json", rows)
    retry.queue.save(root / "summary.json", totals)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "archive", "original", "control", "treatment"):
        p.add_argument(field, type=Path)
    args = p.parse_args()
    observe(args.root.resolve(), args.archive, args.original, args.control, args.treatment)
