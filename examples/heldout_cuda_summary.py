"""Summarize paired CUDA measurements of two frozen first requests."""
import argparse
import json
from itertools import permutations
from pathlib import Path
from statistics import median


LABELS = ("B0", "B1", "B0-twin")
TIMINGS = ("prefetch_ns", "on_path_ns", "total_ns")
REFERENCES = {"A2": "heldout_a2_cpu.json", "A3": "heldout_available_cpu.json"}


def summarize_differences(deltas):
    return dict(by_block=deltas, median=median(deltas), negative=sum(d < 0 for d in deltas),
                zero=deltas.count(0), positive=sum(d > 0 for d in deltas))


def summarize_pairs(effect, twin):
    return {"B1_minus_B0": summarize_differences(effect),
            "twin_minus_B0": summarize_differences(twin),
            "max_abs_twin_difference": max(map(abs, twin))}


def summarize(report, references):
    out = {"arms": {}, "A3_minus_A2_paired_contrasts": {}}
    for arm, ref in references.items():
        data = report["arms"][arm]
        if data["request"] != ref["request"] or report["model"] != ref["model"]["model"]:
            raise ValueError(f"{arm} request or model differs from CPU reference")
        blocks = {}
        for row in data["trials"]:
            block = blocks.setdefault(row["block"], {})
            if row["label"] in block:
                raise ValueError(f"duplicate {arm} layout in block {row['block']}")
            block[row["label"]] = row
        if sorted(blocks) != list(range(6)) or (
                {tuple(b) for b in blocks.values()} != set(permutations(LABELS))):
            raise ValueError(f"incomplete {arm} balanced design")
        paired = [blocks[i] for i in sorted(blocks)]
        cells, contrasts = {}, {}
        cpu = {row["label"]: row for row in ref["cells"]}
        for label in LABELS:
            rows = [b[label] for b in paired]
            cells[label] = dict(
                median={k: median(r[k] for r in rows) for k in (*TIMINGS, "peak_allocated_bytes")},
                median_transfer={k: median(r["counters"][k] for r in rows)
                                 for k in ("h2d_bytes", "d2h_bytes")},
                trials=len(rows), winners=sorted({r["chosen"] for r in rows}),
                score_digests=sorted({r["bits_sha256"] for r in rows}),
                same_bits_as_paired_B0=sum(b[label]["bits"] == b["B0"]["bits"] for b in paired),
                same_winner_as_paired_B0=sum(b[label]["chosen"] == b["B0"]["chosen"] for b in paired),
                same_bits_as_CPU=sum(r["bits"] == cpu[label]["bits"] for r in rows),
                same_winner_as_CPU=sum(r["chosen"] == cpu[label]["chosen"] for r in rows))
        for key in TIMINGS:
            contrasts[key] = summarize_pairs(
                [b["B1"][key] - b["B0"][key] for b in paired],
                [b["B0-twin"][key] - b["B0"][key] for b in paired])
        out["arms"][arm] = {"cells": cells, "paired_contrasts": contrasts}

    for key in TIMINGS:
        contrasts = [out["arms"][arm]["paired_contrasts"][key] for arm in ("A2", "A3")]
        differences = []
        for comparison in ("B1_minus_B0", "twin_minus_B0"):
            a2, a3 = (arm[comparison]["by_block"] for arm in contrasts)
            differences.append([right - left for left, right in zip(a2, a3)])
        out["A3_minus_A2_paired_contrasts"][key] = summarize_pairs(*differences)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    args = parser.parse_args()
    results = Path(__file__).resolve().parent / "results"
    refs = {arm: json.loads((results / name).read_text(encoding="utf-8"))
            for arm, name in REFERENCES.items()}
    print(json.dumps(summarize(json.loads(args.measurement.read_text(encoding="utf-8")), refs), indent=2))
