"""Measure the genuine fixed-menu A2 first request on the pinned CPU stack."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from examples.heldout_a2_request import capture
from examples.heldout_layout_cpu import measure_cells, save
from examples.retraction_latency import ARCHIVE


def measure(root, pin, tokenizer):
    root.mkdir(parents=True, exist_ok=False)
    req, deps, report = capture(root / "native", tokenizer)
    checkpoint = json.loads(ARCHIVE.with_name("heldout_a2_request.json").read_text())
    if report != checkpoint:
        raise ValueError("native A2 request diverged from checkpoint")
    with ZipFile(ARCHIVE) as z:
        model = json.loads(z.read("model.json"))
    cells = measure_cells(root / "cells", pin, req, deps, report, model)
    output = dict(model=model, request=report, cells=cells)
    save(root / "measurement.json", output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "pin", "tokenizer"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.pin, args.tokenizer)
