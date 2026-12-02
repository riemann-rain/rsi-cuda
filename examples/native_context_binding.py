"""Compare four positive-memory eligibility rules on the same #44 native decisions."""
import argparse
from collections import Counter
import json
from pathlib import Path

from examples import native_positive_retry as positive
from rsi import schema


def observe(root, archive, original, reference, prior):
    rows = []
    exclusions = Counter()

    def menus(sim, ctx, menu, excluded, evidence):
        ids = [o.option_id for o in menu]
        cells = {}
        for name, contextual, rebind in (("exact", False, False), ("context_exact", True, False),
                                         ("rebind", False, True), ("context_rebind", True, True)):
            misses = Counter()
            votes = positive.support(sim, ctx, ids, contextual=contextual, rebind=rebind,
                                     provenance=True, excluded=misses)
            cells[name] = dict(votes=votes, leaders=positive.leaders(votes))
            for reason, count in misses.items():
                exclusions[(sim.arm, name, reason)] += count
        did = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id, ctx.attempt_no, ctx.step_index)
        rows.append(dict(arm=sim.arm, sequence=ctx.seq_id, task=ctx.view.task_id, decision=did,
                         bucket=sim.router.bucket(ctx.view), state=ctx.state_kind, cells=cells))
        return menu, excluded, evidence

    positive.retry.run(root, archive, original, later=True, after_rejection=menus)
    checkpoint = {(r["arm"], r["decision"]): r for r in json.loads((prior / "support.json").read_text())}
    if {(r["arm"], r["decision"]) for r in rows} != set(checkpoint) or len(rows) != len(checkpoint):
        raise ValueError("observer decisions differ from #46")
    report = {}
    for arm in ("A2", "A3"):
        def hashes(parent):
            p, = json.loads((parent / arm / "pair.json").read_text()).values()
            return json.loads((parent / arm / p["run"] / "hashes.json").read_text())
        if hashes(root) != hashes(reference):
            raise ValueError("observer changed the native run")
        counts = {}
        examples = {}
        for row in (r for r in rows if r["arm"] == arm):
            base = checkpoint[arm, row["decision"]]
            if row["cells"]["exact"]["leaders"] != base["leaders"]:
                raise ValueError("unrestricted exact leader differs from #46")
            for name, cell in row["cells"].items():
                best = cell["leaders"]
                kind = ("none" if not best else "tie" if len(best) > 1 else
                        "already_chosen" if best[0] == base["chosen"] else "different")
                counts.setdefault(name, Counter())[kind] += 1
                if best != base["leaders"]:
                    examples.setdefault(name, row)
        report[arm] = dict(counts=counts, changed_leader_examples=examples,
                           missing_or_ambiguous={name+"/"+k:n for (a,name,k),n in exclusions.items() if a == arm})
    positive.retry.queue.save(root / "cells.json", rows)
    positive.retry.queue.save(root / "summary.json", report)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "archive", "original", "reference", "prior"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    observe(args.root.resolve(), args.archive, args.original, args.reference, args.prior)
