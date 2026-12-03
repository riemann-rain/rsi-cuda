"""Verify and aggregate one local asynchronous score-pair measurement."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from examples.async_score_pair import CUTOFF_NS, POLICIES, REGIMES
from examples.heldout_cuda_grouped import cuda_reference
from rsi.schema import sha256_hex


def distribution(values):
    return dict(count=len(values), min=min(values) if values else None,
                median=median(values) if values else None, max=max(values) if values else None)


def summarize(report, manifest):
    if report["model_files_unchanged"] is not True or report["input_manifest_sha256"] != sha256_hex(manifest):
        raise ValueError("unverified model files or pair manifest")
    reference = cuda_reference()
    if (report["model"] != reference["model"] or report["stack"] != reference["stack"] or
            report["device"]["devices"] != reference["device"]["devices"]):
        raise ValueError("model, stack or device differs from the frozen CUDA reference")
    source, target = manifest["source"], manifest["target"]
    native_gap = target["decision_ns"] - source["decision_ns"]
    native_deadline = source["deadline_ns"] - source["decision_ns"]
    if (report["native_gap_ns"] != native_gap or report["native_deadline_offset_ns"] != native_deadline
            or target["deadline_ns"] != source["deadline_ns"]):
        raise ValueError("measurement and registered native times differ")
    expected = {(block, regime, policy) for block in range(6)
                for regime in REGIMES for policy in POLICIES}
    observed = {(row["block"], row["regime"], row["policy"]) for row in report["blocks"]}
    if observed != expected or len(report["blocks"]) != len(expected):
        raise ValueError("expected six complete rotated blocks")
    for block in range(6):
        positions = [row["position"] for row in report["blocks"] if row["block"] == block]
        if sorted(positions) != list(range(6)):
            raise ValueError("rotated block positions are incomplete or duplicated")
    historical = {(member["historical_bits_sha256"], member["historical_choice"])
                  for member in (manifest["source"], manifest["target"])}
    if len(historical) != 1:
        raise ValueError("registered pair has different historical scores or winners")
    historical_bits, historical_choice = historical.pop()

    cells = {(regime, policy): Counter() for regime in REGIMES for policy in POLICIES}
    jitter = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    publish = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    selection = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    wall = {(regime, policy): [] for regime in REGIMES for policy in POLICIES}
    for row in report["blocks"]:
        key = row["regime"], row["policy"]
        total = cells[key]
        subscribers, jobs = row["subscribers"], row["jobs"]
        if row["gap_ns"] != native_gap or row["policy"] != key[1]:
            raise ValueError("cell timing or policy label differs")
        expected_deadlines = ((CUTOFF_NS, native_gap+CUTOFF_NS)
                              if key[0] == "per_request_40ms" else
                              (native_deadline, native_deadline) if key[0] == "native_task" else
                              (None, None))
        if tuple(row["deadline_offsets"]) != expected_deadlines:
            raise ValueError("cell subscriber deadlines differ")
        if len(subscribers) != 2 or subscribers[0]["role"] != "source" or subscribers[1]["role"] != "target":
            raise ValueError("invalid subscriber inventory")
        if [e["at_ns"] for e in row["events"]] != sorted(e["at_ns"] for e in row["events"]):
            raise ValueError("event trace is not chronological")
        if (type(row["finished_ns"]) is not int or row["finished_ns"] < row["origin_ns"] or
                any(event["at_ns"] > row["finished_ns"] for event in row["events"])):
            raise ValueError("pair wall-clock interval does not contain its event trace")
        wall[key].append(row["finished_ns"] - row["origin_ns"])
        total["physical_jobs"] += sum(job["launch_ns"] is not None for job in jobs)
        total["cancelled_before_launch"] += sum(job["launch_ns"] is None for job in jobs)
        for job in jobs:
            outcome = job["outcome"]
            if outcome is None:
                continue
            selected = outcome["selected"]
            if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                raise ValueError("physical score differs from the registered history")
            if not (job["launch_ns"] <= job["score_complete_ns"] <= job["selection_start_ns"] <=
                    job["selection_complete_ns"] <= job["published_ns"]):
                raise ValueError("score publication precedes physical service or owner selection")
            required_events = (("launch", job["launch_ns"]),
                               ("score_complete", job["score_complete_ns"]),
                               ("select_owner", job["selection_start_ns"]),
                               ("publish", job["published_ns"]))
            for event_name, at_ns in required_events:
                matches = [event for event in row["events"]
                           if event["event"] == event_name and event["role"] == job["owner"]
                           and event["at_ns"] == at_ns]
                if len(matches) != 1:
                    raise ValueError("physical service and owner-selection events differ from the job")
                if (event_name == "select_owner" and
                        matches[0].get("completed_ns") != job["selection_complete_ns"]):
                    raise ValueError("owner-selection completion differs from the job")
            publish[key].append(job["published_ns"] - job["launch_ns"])
            selection[key].append(job["selection_complete_ns"] - job["selection_start_ns"])
            total["physical_worker_busy_ns"] += job["published_ns"] - job["launch_ns"]
            for name in ("forward_calls", "h2d_bytes", "d2h_bytes"):
                total[name] += outcome["counters"][name]
        for subscriber in subscribers:
            role = subscriber["role"]
            scheduled = row["origin_ns"] + (0 if role == "source" else native_gap)
            if (subscriber["scheduled_arrival_ns"] != scheduled or
                    subscriber["arrived_ns"] < scheduled or
                    subscriber["key_ready_ns"] < subscriber["arrived_ns"]):
                raise ValueError("invalid observed arrival or key preparation time")
            deadline = subscriber["deadline_ns"]
            if ((subscriber["delivered_ns"] is not None and deadline is not None
                 and subscriber["delivered_ns"] > deadline) or
                    (subscriber["expired_ns"] is not None and deadline is not None
                     and subscriber["expired_ns"] < deadline)):
                raise ValueError("delivery or expiry contradicts the subscriber deadline")
            if row["policy"] == "fifo" and subscriber["joined"]:
                raise ValueError("FIFO subscriber cannot join a physical score")
            total[role+"_joined"] += subscriber["joined"]
            total[role+"_delivered"] += subscriber["delivered_ns"] is not None
            total[role+"_expired"] += subscriber["expired_ns"] is not None
            total[role+"_cancel_succeeded"] += subscriber["cancel_succeeded"]
            total[role+"_skipped_before_launch"] += subscriber["skipped_before_launch"]
            if subscriber["delivered_ns"] is not None:
                selected = subscriber["selected"]
                if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                    raise ValueError("delivered score differs from the registered history")
        jitter[key].append(subscribers[1]["arrival_jitter_ns"])
    return dict(blocks=6, scope="Real host arrivals and one physical scoring worker; score delivery only.",
                limits="No native atomic action, proof generation or proof checking is executed.",
                cells={regime: {policy: dict(cells[regime, policy],
                                             target_arrival_jitter_ns=distribution(jitter[regime, policy]),
                                             pair_wall_ns=distribution(wall[regime, policy]),
                                             owner_selection_ns=distribution(selection[regime, policy]),
                                             launched_job_publish_ns=distribution(publish[regime, policy]))
                                for policy in POLICIES} for regime in REGIMES})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.measurement.read_bytes()),
                               json.loads(args.manifest.read_bytes())), indent=2))
