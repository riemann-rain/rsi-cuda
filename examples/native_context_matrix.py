"""Drive the preregistered #48 policies and replay their logs against #44 and #46."""
import argparse
import json
from pathlib import Path

from examples import native_positive_retry as positive
from examples.compare_rejection_retry import compare


def hashes(root):
    pair, = json.loads((root / "pair.json").read_text()).values()
    return json.loads((root / pair["run"] / "hashes.json").read_text())


def run(root, archive, original, negative, exact):
    report = {}
    control = json.loads((Path(__file__).parent / "results/native_positive_retry_intervention.json").read_text())
    for name, contextual, rebind in (("exact", False, False), ("context_exact", True, False),
                                     ("rebind", False, True), ("context_rebind", True, True)):
        driven = exact if name == "exact" else root / name
        if name != "exact":
            positive.intervene(driven, archive, original, contextual=contextual, rebind=rebind,
                               provenance=True)
        report[name] = {}
        for arm in ("A2", "A3"):
            metrics = compare(negative / arm, driven / arm, original=original / arm, positive=True)
            if name == "exact" and json.loads(json.dumps(metrics)) != control[arm]:
                raise ValueError("exact control differs from archived #46 comparison")
            trace = hashes(driven / arm)
            matches = [label for label, prior in (("#44", negative), ("#46", exact))
                       if trace == hashes(prior / arm)]
            report[name][arm] = dict(archived_control=name == "exact", hashes=trace,
                                     matching_controls=matches, comparison=metrics)
    positive.retry.queue.save(root / "matrix.json", report)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "archive", "original", "negative", "exact"):
        p.add_argument(field, type=Path)
    args = p.parse_args()
    run(args.root.resolve(), args.archive, args.original, args.negative, args.exact)
