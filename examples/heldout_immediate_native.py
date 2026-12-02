"""Reproduce both immediate-native controls and match emitted proofs to #18."""
import argparse
import json
from pathlib import Path

from examples.heldout_layout_cpu import save
from examples.heldout_retraction import pair
from examples.match_retraction_proofs import match
from rsi import manifest


def measure(root, archive):
    pair.prepare(root)
    pair.add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    arms = {name: pair.run(root, config, masked=False, arm=arm)
            for name, arm in (("A2", "A2"), ("available", "A3"))}
    save(root / "pair.json", arms)
    matched = match(root, archive)
    if arms["available"]["arrival"] != arms["A2"]["arrival"]:
        raise ValueError("unmatched native targets")
    report = {}
    for name, data in arms.items():
        decisions = [d for d in data["decisions"] if d["attempt_id"]]
        closed = data["closed"]
        report["A3" if name == "available" else name] = dict(
            prefix_sha256=data["prefix_sha256"], outcome=closed["outcome"],
            delivery_after_ns=closed["closed_ns"]-closed["arrival_ns"],
            choices=[d["chosen"] for d in decisions], atomic=data["atomic"],
            admission_certificates=[d["macro_certificate_id"] for d in decisions if d["used_macro_id"]],
            matched_artifacts=[row for row in matched if row["arm"] == name])
    save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.root.resolve(), args.archive), indent=2))
