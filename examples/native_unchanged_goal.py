"""Observe later decisions on the exact unchanged initial node under the #42 policy."""
import argparse
from collections import Counter
import json
from pathlib import Path
from unittest.mock import patch

from examples import native_rejection_retry as retry
from rsi import replay


def unchanged(sim, task, att):
    return (att.state == sim._graph(task.task_id).start and not att.applied
            and att.used_macro_id is None)


def measure(root, archive, baseline, reference):
    record = replay.Simulator._record_choice
    hits = []
    counts = Counter()

    def observe(sim, task, att, ctx, choice):
        result = record(sim, task, att, ctx, choice)
        if ctx.view.phase != "eval" or ctx.step_index == 0 or att.attempt_no < 2:
            return result
        if not unchanged(sim, task, att):
            counts[sim.arm, "changed_state_or_provenance"] += 1
            return result
        base, _ = sim.router._base_options(ctx)
        for option in base:
            if option.option_id not in choice.menu:
                continue
            prior = retry.matched_base_rejection(sim, ctx, option)
            if prior is not None:
                hits.append(dict(arm=sim.arm, sequence=ctx.seq_id, task=task.task_id, attempt=ctx.attempt_id,
                                 decision=att.decision_ids[-1], step=ctx.step_index, at_ns=ctx.now_ns,
                                 feedback=prior.event_id, effective_ns=prior.effective_ns, chosen=choice.chosen,
                                 rejected=option.option_id, remaining=[a for a in choice.menu if a != option.option_id]))
        return result

    with patch.object(replay.Simulator, "_record_choice", observe):
        retry.run(root, archive, baseline)
    report = {}
    for arm in ("A2", "A3"):
        def hashes(directory):
            pair, = json.loads((directory / arm / "pair.json").read_text()).values()
            return json.loads((directory / arm / pair["run"] / "hashes.json").read_text())
        if hashes(root) != hashes(reference):
            raise ValueError(f"observing later decisions changed {arm} replay")
        group = [h for h in hits if h["arm"] == arm]
        report[arm] = dict(matches=len(group), selected=sum(h["chosen"] == h["rejected"] for h in group),
                           no_remaining=sum(not h["remaining"] for h in group),
                           changed_state_or_provenance=counts[arm, "changed_state_or_provenance"],
                           witness=group[0] if group else None)
    retry.queue.save(root / "observations.json", hits)
    retry.queue.save(root / "eligibility.json", report)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("archive", type=Path)
    p.add_argument("baseline", type=Path)
    p.add_argument("reference", type=Path, help="#42 intervention output")
    args = p.parse_args()
    measure(args.root.resolve(), args.archive, args.baseline, args.reference)
