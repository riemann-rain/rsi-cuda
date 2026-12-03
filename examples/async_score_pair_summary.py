"""Verify and aggregate one local asynchronous score-pair measurement."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from examples.async_score_pair import POLICIES, REGIMES
from rsi.schema import sha256_hex


def distribution(values):
    return dict(min=min(values), median=median(values), max=max(values))


def summarize(report, manifest):
    if report["model_files_unchanged"] is not True or report["input_manifest_sha256"] != sha256_hex(manifest):
        raise ValueError("unverified model files or pair manifest")
    expected = {(block, regime, policy) for block in range(6)
                for regime in REGIMES for policy in POLICIES}
    observed = {(row["block"], row["regime"], row["policy"]) for row in report["blocks"]}
    if observed != expected or len(report["blocks"]) != len(expected):
        raise ValueError("expected six complete rotated blocks")
    historical = {(member["historical_bits_sha256"], member["historical_choice"])
                  for member in (manifest["source"], manifest["target"])}
    if len(historical) != 1:
        raise ValueError("registered pair has different historical scores or winners")
    historical_bits, historical_choice = historical.pop()

    cells = {(regime, policy): Counter() for regime in REGIMES for policy in POLICIES}
    jitter = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    publish = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    for row in report["blocks"]:
        key = row["regime"], row["policy"]
        total = cells[key]
        subscribers, jobs = row["subscribers"], row["jobs"]
        if len(subscribers) != 2 or subscribers[0]["role"] != "source" or subscribers[1]["role"] != "target":
            raise ValueError("invalid subscriber inventory")
        if [e["at_ns"] for e in row["events"]] != sorted(e["at_ns"] for e in row["events"]):
            raise ValueError("event trace is not chronological")
        total["physical_jobs"] += sum(job["launch_ns"] is not None for job in jobs)
        total["cancelled_before_launch"] += sum(job["launch_ns"] is None for job in jobs)
        for job in jobs:
            outcome = job["outcome"]
            if outcome is None:
                continue
            selected = outcome["selected"]
            if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                raise ValueError("physical score differs from the registered history")
            if not job["launch_ns"] <= job["score_complete_ns"] <= job["published_ns"]:
                raise ValueError("score publication precedes its physical service")
            publish[key].append(job["published_ns"] - job["launch_ns"])
            for name in ("forward_calls", "h2d_bytes", "d2h_bytes"):
                total[name] += outcome["counters"][name]
        for subscriber in subscribers:
            role = subscriber["role"]
            total[role+"_joined"] += subscriber["joined"]
            total[role+"_delivered"] += subscriber["delivered_ns"] is not None
            total[role+"_expired"] += subscriber["expired_ns"] is not None
            total[role+"_cancel_succeeded"] += subscriber["cancel_succeeded"]
            if subscriber["delivered_ns"] is not None:
                selected = subscriber["selected"]
                if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                    raise ValueError("delivered score differs from the registered history")
        jitter[key].append(subscribers[1]["arrival_jitter_ns"])
    return dict(blocks=6, scope="Real host arrivals and one physical scoring worker; score delivery only.",
                limits="No native atomic action, proof generation or proof checking is executed.",
                cells={regime: {policy: dict(cells[regime, policy],
                                             target_arrival_jitter_ns=distribution(jitter[regime, policy]),
                                             launched_job_publish_ns=distribution(publish[regime, policy]))
                                for policy in POLICIES} for regime in REGIMES})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.measurement.read_bytes()),
                               json.loads(args.manifest.read_bytes())), indent=2))
