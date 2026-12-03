"""Summarize the balanced serial and grouped CUDA measurements of one frozen request."""
import argparse
from itertools import permutations
import json
from pathlib import Path
from statistics import median

from examples.heldout_cuda_summary import summarize_differences
from rsi.workload import bits_to_fraction, select


MODES = ("serial", "grouped", "serial-twin")
FIELDS = ("prefetch_ns", "on_path_ns", "total_ns", "decision_device_ns", "peak_allocated_bytes")


def token_differences(menu, serial_scores, observed_scores):
    differences = []
    for option, baseline, observed in zip(menu, serial_scores, observed_scores):
        changes = [i for i in range(len(baseline)) if baseline[i] != observed[i]]
        first = None
        if changes:
            i = changes[0]
            first = dict(token_index=i, serial_bits=baseline[i], observed_bits=observed[i])
        errors = [abs(bits_to_fraction(baseline[i]) - bits_to_fraction(observed[i])) for i in changes]
        differences.append(dict(candidate=option, token_count=len(baseline), changed_tokens=len(changes),
                                first_difference=first, max_absolute_logprob_difference=float(max(errors, default=0))))
    return differences


def summarize(report):
    request = report["request"]
    menu, lengths = request["menu"], request["candidate_tokens"]
    scores = report["scores"]
    selections = {digest: select(words) for digest, words in scores.items()}
    for digest, selected in selections.items():
        if selected.bits_sha256 != digest or list(selected.n_tokens) != lengths or len(lengths) != len(menu):
            raise ValueError("score digest or candidate lengths differ from the request")

    blocks = {}
    for row in report["rows"]:
        selected = selections[row["bits_sha256"]]
        if row["chosen"] != menu[selected.choice_index] or row["ranking"] != list(selected.ranking):
            raise ValueError("stored choice or ranking differs from token scores")
        block = blocks.setdefault(row["block"], {})
        if row["position"] != len(block) or row["mode"] in block or row["label"] != "B1":
            raise ValueError("duplicate or out-of-order cell, or layout differs from B1")
        block[row["mode"]] = row
    if sorted(blocks) != list(range(6)) or {tuple(b) for b in blocks.values()} != set(permutations(MODES)):
        raise ValueError("expected six complete permutation blocks")
    paired = [blocks[i] for i in sorted(blocks)]
    cells, contrasts, score_pairs = {}, {}, {}
    for mode in MODES:
        rows = [b[mode] for b in paired]
        cells[mode] = dict(
            median={key: median(r[key] for r in rows) for key in FIELDS},
            median_counters={key: median(r["counters"][key] for r in rows) for key in rows[0]["counters"]},
            winners=sorted({r["chosen"] for r in rows}),
            rankings=sorted({tuple(r["ranking"]) for r in rows}),
            score_digests=sorted({r["bits_sha256"] for r in rows}),
            on_path_under_40ms=sum(r["on_path_ns"] < 40_000_000 for r in rows),
            on_path_by_40ms=sum(r["on_path_ns"] <= 40_000_000 for r in rows),
            same_winner_as_serial=sum(b[mode]["chosen"] == b["serial"]["chosen"] for b in paired),
            same_ranking_as_serial=sum(b[mode]["ranking"] == b["serial"]["ranking"] for b in paired),
            same_bits_as_serial=sum(b[mode]["bits_sha256"] == b["serial"]["bits_sha256"] for b in paired))
        if mode == "serial":
            continue
        for b in paired:
            serial, observed = b["serial"]["bits_sha256"], b[mode]["bits_sha256"]
            if (serial, observed) not in score_pairs:
                score_pairs[serial, observed] = dict(serial_digest=serial, observed_digest=observed,
                                                     candidates=token_differences(menu, scores[serial], scores[observed]))
    for key in FIELDS:
        twin = [b["serial-twin"][key] - b["serial"][key] for b in paired]
        contrasts[key] = dict(grouped_minus_serial=summarize_differences(
            [b["grouped"][key] - b["serial"][key] for b in paired]),
            twin_minus_serial=summarize_differences(twin), max_abs_twin_difference=max(map(abs, twin)))
    margins = {digest: str(selected.margin) if selected.margin is not None else None
               for digest, selected in selections.items()}
    return dict(input_digest=request["input_digest"], cells=cells, top_two_margin_by_digest=margins,
                paired_contrasts=contrasts, score_pairs=list(score_pairs.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    print(json.dumps(summarize(json.loads(parser.parse_args().measurement.read_bytes())), indent=2))
