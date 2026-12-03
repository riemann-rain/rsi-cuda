"""Read the archived cohort aggregate, or reproduce it from local CUDA measurements."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import permutations
import json
from pathlib import Path
from statistics import median

from examples.competitive_cuda_grouped import compare_history
from examples.competitive_cuda_request import INPUT, RESULTS, checked
from examples.heldout_cuda_grouped import cuda_reference
from examples.heldout_cuda_grouped_summary import FIELDS, MODES, summarize as summarize_request
from rsi.workload import select


REUSED_SHA = "18cf3f35bf9db01e5dc9ca9e667b5b8337c7eb7aca717e24c9a2660c4f4579c0"
CUTOFF_NS = 40_000_000
PUBLIC_REPORT = RESULTS / "cohort_cuda_public.json"


def historical_checks(report, occurrences):
    controls = [r for r in report["rows"] if r["mode"] != "grouped"]
    by_request = {}
    for old in occurrences:
        checks, _ = compare_history(report, old)
        by_request[old["request_id"]] = dict(
            historical_digest=old["logprob_bits_sha256"], historical_margin=old["margin"],
            checks_by_score_digest=checks,
            matching_serial_controls=sum(all(checks[r["bits_sha256"]].values()) for r in controls))
    return by_request


def audit(group, report, manifest_digest, reference):
    digest = group["input_digest"]
    occurrences = group["occurrences"]
    identities = [{k: row[k] for k in ("request_id", "task_id", "seq_id", "ordinal",
                                         "source_decision_id", "source_group", "family_id")}
                  for row in occurrences]
    out = dict(occurrences=identities, historical_checks={})
    if report is None:
        return dict(out, state="missing")
    request = report["request"]
    lengths = group["segment_lengths"]["candidates"]
    prefix = [group["segment_lengths"][key] for key in ("env", "lib", "task")]
    if (request["input_digest"] != digest or request["menu"] != group["menu"] or
            request["request_id"] != occurrences[0]["request_id"] or request["candidate_tokens"] != lengths or
            [request[k] for k in ("env_tokens", "library_tokens", "task_tokens")] != prefix or
            report["model_files_unchanged"] is not True or report["model"] != reference["model"] or
            report["stack"] != reference["stack"] or report["device"]["devices"] != reference["device"]["devices"]):
        raise ValueError(f"measurement differs from frozen input or model verification: {digest}")
    if digest != INPUT and (report["cohort_sha256"] != manifest_digest or report["occurrences"] != occurrences):
        raise ValueError(f"measurement differs from its cohort or historical occurrences: {digest}")
    expected = {(block, position): mode for block, order in enumerate(permutations(MODES))
                for position, mode in enumerate(order)}
    for row in report["rows"]:
        key = row["block"], row["position"]
        if expected.pop(key, None) != row["mode"] or row["label"] != "B1":
            raise ValueError(f"duplicate or mismatched trial: {digest}, {key}")
    if expected:
        missing = [dict(block=b, position=p, mode=m) for (b, p), m in expected.items()]
        return dict(out, state="incomplete_trials", missing_trials=missing)
    local = summarize_request(report)
    checks = historical_checks(report, occurrences)
    reproduced = all(entry["matching_serial_controls"] == 12 for entry in checks.values())
    buckets = Counter(n for n in lengths if n > 1)
    means = {key: select(bits).means for key, bits in report["scores"].items()}
    for row in report["rows"]:
        calls = sum((n + 3) // 4 for n in buckets.values()) if row["mode"] == "grouped" else sum(buckets.values())
        counters = dict(forward_calls=3 + calls, positions=sum(prefix) + sum(lengths) - len(lengths),
                        h2d_bytes=8 * (sum(prefix) + sum(lengths)), d2h_bytes=4 * sum(lengths), h2d_calls=2, d2h_calls=1)
        if (tuple(map(Fraction, row["means"])) != means[row["bits_sha256"]] or counters != row["counters"] or
                row["total_ns"] != row["prefetch_ns"] + row["on_path_ns"] or
                any(row[k] <= 0 for k in FIELDS)):
            raise ValueError(f"reported work or timing differs: {digest}")
    out.update(local, historical_checks=checks, state="measured" if reproduced else "unresolved_serial")
    serial = {r["block"]: r["bits_sha256"] for r in report["rows"] if r["mode"] == "serial"}
    margins = out["top_two_margin_by_digest"]
    for mode, cell in out["cells"].items():
        trials = [r for r in report["rows"] if r["mode"] == mode]
        cell["same_margin_as_serial"] = sum(
            margins[r["bits_sha256"]] == margins[serial[r["block"]]] for r in trials)
        times = [r["on_path_ns"] for r in trials]
        cell["cutoff_counts"] = dict(below=sum(t < CUTOFF_NS for t in times),
                                     equal=times.count(CUTOFF_NS), above=sum(t > CUTOFF_NS for t in times))
    return out


def aggregate(members):
    # Each member is one distinct input and its occurrence count in this subset.
    measured = [item for item, _ in members if item["state"] in ("measured", "unresolved_serial")]
    median_deltas = {}
    for field in FIELDS:
        effects = [r["paired_contrasts"][field]["grouped_minus_serial"]["median"] for r in measured]
        median_deltas[field] = median(effects) if effects else None
    cells = [r["cells"]["grouped"] for r in measured]
    return dict(unique_inputs=len(members), occurrences=sum(count for _, count in members),
                measured_inputs=len(measured), reproduced_inputs=sum(r["state"] == "measured" for r in measured),
                inputs_with_rank_change=sum(c["same_ranking_as_serial"] < 6 for c in cells),
                inputs_with_winner_change=sum(c["same_winner_as_serial"] < 6 for c in cells),
                inputs_with_bit_change=sum(c["same_bits_as_serial"] < 6 for c in cells),
                median_of_input_medians=median_deltas,
                on_path_by_40ms={mode: sum(r["cells"][mode]["on_path_by_40ms"] for r in measured) for mode in MODES},
                cutoff_counts={mode: {k: sum(r["cells"][mode]["cutoff_counts"][k] for r in measured)
                                      for k in ("below", "equal", "above")} for mode in MODES})


def summarize(manifest, reports):
    groups = {g["input_digest"]: g for g in manifest["groups"]}
    if len(groups) != len(manifest["groups"]) or set(reports) - set(groups):
        raise ValueError("duplicate or unregistered input digest")
    manifest_digest, reference = manifest["full_manifest_sha256"], cuda_reference()
    inputs = {digest: audit(group, reports.get(digest), manifest_digest, reference) for digest, group in groups.items()}
    out = dict(coverage=manifest["coverage"], inputs=inputs,
               cohort=aggregate([(r, len(r["occurrences"])) for r in inputs.values()]))
    for level, key in (("tasks", "task_id"), ("sources", "source_group"), ("families", "family_id")):
        buckets = defaultdict(list)
        for item in inputs.values():
            counts = defaultdict(int)
            for occurrence in item["occurrences"]:
                counts[occurrence[key]] += 1
            for name, count in counts.items():
                buckets[name].append((item, count))
        out[level] = {name: aggregate(members) for name, members in sorted(buckets.items())}
    return out


def load_measurements(directory, inputs_path=None):
    """Verify the local reports, retaining detailed audit data in memory."""
    from examples.cohort_cuda_inputs import load

    inputs_path = inputs_path or directory / "cohort_cuda_inputs.json"
    manifest = load(inputs_path)
    reports = {}
    for group in manifest["groups"]:
        digest = group["input_digest"]
        if digest == INPUT:
            original = directory / "competitive_cuda_grouped.json"
            if not original.exists():
                original = RESULTS / original.name
            reports[digest] = json.loads(checked(original.read_bytes(), REUSED_SHA))
        else:
            path = directory / f"cohort_cuda_{digest[:8]}.json"
            if path.exists():
                reports[digest] = json.loads(path.read_bytes())
    return summarize(manifest, reports)


def public_aggregate(detail):
    """Export cohort counts and equal-input medians without occurrence records or individual measurements."""
    cohort = detail["cohort"]
    items = list(detail["inputs"].values())
    measured = [item for item in items if item["state"] in ("measured", "unresolved_serial")]
    checks = [entry for item in measured for entry in item["historical_checks"].values()]
    counts = {k: cohort[k] for k in ("unique_inputs", "occurrences", "measured_inputs", "reproduced_inputs")}
    counts.update(tasks=len(detail["tasks"]), sources=len(detail["sources"]), families=len(detail["families"]),
                  inputs_missing=sum(item["state"] == "missing" for item in items),
                  inputs_with_incomplete_trials=sum(item["state"] == "incomplete_trials" for item in items),
                  inputs_with_divergent_serial=sum(item["state"] == "unresolved_serial" for item in items),
                  complete_blocks=6 * len(measured), measured_trials=18 * len(measured))
    modes = {}
    for mode in MODES:
        cells = [item["cells"][mode] for item in measured]
        modes[mode] = {field: sum(c[field] for c in cells) for field in (
            "same_winner_as_serial", "same_ranking_as_serial", "same_bits_as_serial", "same_margin_as_serial")}
    contrasts = {}
    for contrast in ("grouped_minus_serial", "twin_minus_serial"):
        contrasts[contrast] = {}
        for field in FIELDS:
            comparisons = [r["paired_contrasts"][field][contrast] for r in measured]
            contrasts[contrast][field] = dict(
                median_of_input_medians=median([c["median"] for c in comparisons]) if comparisons else None,
                **{sign: sum(c[sign] for c in comparisons) for sign in ("negative", "zero", "positive")})
    coverage = detail["coverage"]
    return {
        "scope": "Frozen-request scoring. Repeated historical occurrences share one measured input. "
                 "Forward-call coverage is derived from historical menus. Deadline counts compare measured "
                 "on-path time with the cutoff, including equality.",
        "design": counts,
        "historical_coverage": {k: coverage[k] for k in (
            "requests", "requests_reduced", "serial_candidate_forwards", "grouped_candidate_forwards")},
        "numerical": {
            "occurrences_checked": len(checks),
            "occurrences_reproduced": sum(e["matching_serial_controls"] == 12 for e in checks),
            "matching_serial_controls_by_occurrence": sum(e["matching_serial_controls"] for e in checks),
            "serial_controls_per_occurrence": 12,
            "trials_matching_paired_serial": modes,
            "inputs_with_grouped_bit_change": cohort["inputs_with_bit_change"],
            "inputs_with_grouped_ranking_change": cohort["inputs_with_rank_change"],
            "inputs_with_grouped_winner_change": cohort["inputs_with_winner_change"],
        },
        "paired_timing_and_memory": contrasts,
        "deadline": dict(on_path_cutoff_ns=CUTOFF_NS, on_path_by_40ms=cohort["on_path_by_40ms"],
                         counts=cohort["cutoff_counts"]),
    }


def archived_aggregate(path=PUBLIC_REPORT):
    """Read the published aggregate without accessing any private measurements."""
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, help="local verified cohort manifest")
    parser.add_argument("--reports", "--results-dir", "--results", type=Path,
                        help="local directory containing individual measurements and optionally the manifest")
    args = parser.parse_args()
    if args.inputs or args.reports:
        directory = args.reports or args.inputs.parent
        result = public_aggregate(load_measurements(directory, args.inputs))
        verification = "recomputed_from_local_measurements"
    else:
        result = archived_aggregate()
        verification = "archived_aggregate_only"
    print(json.dumps(dict(verification=verification, result=result), indent=2))


if __name__ == "__main__":
    main()
