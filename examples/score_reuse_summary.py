"""Compute anonymous six-block aggregates from a local score-reuse measurement."""
import argparse
from itertools import permutations
import json
from pathlib import Path
from statistics import median

from rsi.schema import sha256_hex
from rsi.workload import select


MODES = ("uncached", "cached", "uncached-twin")
COUNTERS = ("forward_calls", "h2d_bytes", "d2h_bytes")
CUTOFF_NS = 40_000_000


def distribution(values):
    return dict(min=min(values), median=median(values), max=max(values))


def verified_blocks(report, manifest=None):
    if report["model_files_unchanged"] is not True or report["native_gap_ns"] <= 0:
        raise ValueError("unverified model or native time window")
    if report["target_native_decision_ns"] - report["source_native_decision_ns"] != report["native_gap_ns"]:
        raise ValueError("native decision times disagree")
    if manifest is not None and sha256_hex(manifest) != report["input_manifest_sha256"]:
        raise ValueError("input manifest does not match the local measurement")
    selected = {key: select(words) for key, words in report["scores"].items()}
    blocks = {}
    for pair in report["blocks"]:
        block = blocks.setdefault(pair["block"], {})
        mode = pair["mode"]
        if mode in block or mode not in MODES or len(block) != pair["position"]:
            raise ValueError("duplicate or out-of-order mode")
        block[mode] = pair
        if [r["role"] for r in pair["requests"]] != ["source", "target"]:
            raise ValueError("incomplete request pair")
        source, target = pair["requests"]
        if source["cache_hit"] or source["host_end_offset_ns"] > target["host_start_offset_ns"]:
            raise ValueError("source or target out of order")
        for row in pair["requests"]:
            choice = selected[row["bits_sha256"]]
            if choice.bits_sha256 != row["bits_sha256"] or list(choice.ranking) != row["ranking"]:
                raise ValueError("score integrity check failed")
            if manifest is not None:
                member = manifest[row["role"]]
                if row["request_id"] != member["request_id"] or row["chosen"] != member["menu"][choice.choice_index]:
                    raise ValueError("measured selection disagrees with the reconstructed menu")
            if row["wall_ns"] <= 0 or row["wall_ns"] != row["host_end_offset_ns"] - row["host_start_offset_ns"]:
                raise ValueError("invalid host wall time")
        published = source["published_after_start_ns"]
        if ((published is not None) != (mode == "cached") or
                (published is not None and not 0 <= published <= source["wall_ns"])):
            raise ValueError("invalid publication")
        lookup_at = target["host_start_offset_ns"] + target["lookup_after_start_ns"]
        can_hit = (mode == "cached" and source["key"] == target["key"] and
                   source["host_start_offset_ns"] + published < lookup_at)
        if target["cache_hit"] != can_hit:
            raise ValueError("hit does not match the observed visibility")
        if can_hit and (target["bits_sha256"] != source["bits_sha256"] or any(target["counters"].values())
                        or target["decision_device_ns"] is not None):
            raise ValueError("hit changed scores or performed device work")
        ready = source["wall_ns"] if published is None else published
        if (pair["measured_pair_wall_ns"] != target["host_end_offset_ns"] - source["host_start_offset_ns"] or
                pair["sum_request_wall_ns"] != source["wall_ns"] + target["wall_ns"] or
                pair["source_ready_before_target"] != (ready < report["native_gap_ns"])):
            raise ValueError("pair time or native arrival comparison disagrees")
    if sorted(blocks) != list(range(6)) or {tuple(b) for b in blocks.values()} != set(permutations(MODES)):
        raise ValueError("expected six complete mode permutations")
    return [blocks[i] for i in sorted(blocks)]


def summarize(report, manifest=None):
    blocks = verified_blocks(report, manifest)
    modes, paired = {}, {}
    for mode in MODES:
        pairs = [b[mode] for b in blocks]
        sources, targets = zip(*(p["requests"] for p in pairs))
        counts = {name: sum(row["counters"][name] for p in pairs for row in p["requests"]) for name in COUNTERS}
        modes[mode] = dict(source_wall_ns=distribution([s["wall_ns"] for s in sources]),
                           target_wall_ns=distribution([t["wall_ns"] for t in targets]),
                           both_requests_wall_ns=distribution([p["sum_request_wall_ns"] for p in pairs]),
                           measured_pair_wall_ns=distribution([p["measured_pair_wall_ns"] for p in pairs]),
                           target_hits=sum(t["cache_hit"] for t in targets),
                           source_ready_at_native_arrival=sum(p["source_ready_before_target"] for p in pairs),
                           target_wall_within_40ms=sum(t["wall_ns"] <= CUTOFF_NS for t in targets),
                           ready_hit_within_40ms_at_native_arrival=sum(
                               p["source_ready_before_target"] and t["cache_hit"] and t["wall_ns"] <= CUTOFF_NS
                               for p, t in zip(pairs, targets)), **counts)
        if manifest is not None:
            rows = [row for p in pairs for row in p["requests"]]
            modes[mode]["same_bits_as_history"] = sum(
                r["bits_sha256"] == manifest[r["role"]]["historical_bits_sha256"] for r in rows)
            modes[mode]["same_winner_as_history"] = sum(
                r["chosen"] == manifest[r["role"]]["historical_choice"] for r in rows)
        if mode != "uncached":
            controls = [b["uncached"]["requests"][1] for b in blocks]
            wall = [t["wall_ns"] - c["wall_ns"] for t, c in zip(targets, controls)]
            total = [b[mode]["sum_request_wall_ns"] - b["uncached"]["sum_request_wall_ns"] for b in blocks]
            elapsed = [b[mode]["measured_pair_wall_ns"] - b["uncached"]["measured_pair_wall_ns"] for b in blocks]
            paired[mode] = dict(target_delta_ns=distribution(wall), both_requests_delta_ns=distribution(total),
                                measured_pair_delta_ns=distribution(elapsed), measured_pair_faster=sum(d < 0 for d in elapsed),
                                target_faster=sum(d < 0 for d in wall), both_requests_faster=sum(d < 0 for d in total),
                                target_same_bits=sum(t["bits_sha256"] == c["bits_sha256"] for t, c in zip(targets, controls)),
                                target_same_winner=sum(t["chosen"] == c["chosen"] for t, c in zip(targets, controls)),
                                **{name + "_saved": modes["uncached"][name] - counts[name] for name in COUNTERS})
    return dict(pair_blocks=len(blocks), modes=modes, paired=paired)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    parser.add_argument("--manifest", type=Path, help="check selected options and historical scores locally")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes()) if args.manifest else None
    print(json.dumps(summarize(json.loads(args.measurement.read_bytes()), manifest), indent=2))
