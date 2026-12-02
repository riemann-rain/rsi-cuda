"""Observe source-deduplicated training support at the #44 rejection filter."""
import argparse
from collections import Counter
import json
from pathlib import Path
from unittest.mock import patch

from examples import native_rejection_retry as retry
from rsi import replay


def support(sim, ctx, menu):
    bound = {o.option_id: o.steps[0].to_dict() for o in sim.router._base_options(ctx)[0]
             if o.option_id in menu}
    timely = {f.evidence_id: f for f in ctx.history if f.seq_id == ctx.seq_id and f.writeback
              and f.timely and f.status == "proved" and f.effective_ns < ctx.now_ns}
    result = {}
    for trace in sim.sq.train_accepts:
        cert = trace.certificate
        if trace.visible_ns >= ctx.now_ns or cert.certificate_id not in timely:
            continue
        fb = timely[cert.certificate_id]
        art = trace.artifact
        source = sim.sq.tasks[trace.task_id].meta
        if (source.split != "train" or fb.task_id != trace.task_id or cert.subject != "task_proof"
                or cert.kernel_verdict != "accept" or cert.artifact_hash != art.artifact_hash()
                or art.env_fingerprint != sim.env or art.used_macro_id or len(art.steps) != 1):
            continue
        step, = art.steps
        action = step["action_id"]
        if step != bound.get(action):
            continue
        result.setdefault(action, {}).setdefault(source.source_group, dict(
            feedback=fb.event_id, effective_ns=fb.effective_ns, certificate=cert.certificate_id,
            task=trace.task_id, binding=step["binding"]))
    return result


def leaders(votes):
    maximum = max(map(len, votes.values()), default=0)
    return sorted(a for a, sources in votes.items() if len(sources) == maximum and maximum > 0)


def measure(root, archive, original, reference):
    rows = []
    record = replay.Simulator._record_choice

    def observe(sim, task, att, ctx, choice):
        result = record(sim, task, att, ctx, choice)
        if not {"prior_bound_rejection", "unchanged_goal_rejection"}.intersection(choice.excluded.values()):
            return result
        if ctx.view.phase != "eval" or not retry.unchanged(sim, task, att):
            raise ValueError("unexpected rejection-filter context")
        votes = support(sim, ctx, choice.menu)
        best = leaders(votes)
        rows.append(dict(arm=sim.arm, sequence=ctx.seq_id, task=task.task_id,
                         source=task.meta.source_group, decision=att.decision_ids[-1], decision_ns=ctx.now_ns,
                         chosen=choice.chosen, votes=votes, leaders=best))
        return result

    with patch.object(replay.Simulator, "_record_choice", observe):
        retry.run(root, archive, original, later=True)
    report = {}
    for arm in ("A2", "A3"):
        def hashes(directory):
            pair, = json.loads((directory / arm / "pair.json").read_text()).values()
            return json.loads((directory / arm / pair["run"] / "hashes.json").read_text())
        if hashes(root) != hashes(reference):
            raise ValueError(f"{arm} observer diverged from #44")
        group = [r for r in rows if r["arm"] == arm]
        counts = Counter()
        examples = {}
        for r in group:
            best = r["leaders"]
            if not best:
                kind = "no_match"
            elif len(best) > 1:
                kind = "tie"
            else:
                kind = "already_chosen" if best[0] == r["chosen"] else "different_unique_leader"
            counts[kind] += 1
            examples.setdefault(kind, r)
        report[arm] = dict(decisions=len(group), counts=dict(counts), examples=examples)
    retry.queue.save(root / "support.json", rows)
    retry.queue.save(root / "summary.json", report)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("archive", type=Path)
    p.add_argument("original", type=Path)
    p.add_argument("reference", type=Path, help="#44 treatment output")
    args = p.parse_args()
    measure(args.root.resolve(), args.archive, args.original, args.reference)
