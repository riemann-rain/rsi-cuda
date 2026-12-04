"""Verify and aggregate one local asynchronous score-pair measurement."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from examples.async_score_pair import CUTOFF_NS, POLICIES, REGIMES, SCORING_COUNTERS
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
    warmups = report.get("warmups")
    if (type(warmups) is not list or len(warmups) != len(POLICIES) or
            [(row.get("position"), row.get("regime"), row.get("policy"))
             for row in warmups] != [(position, "warmup", policy)
                                     for position, policy in enumerate(POLICIES)]):
        raise ValueError("expected one ordered physical warmup per policy")
    historical = {(member["historical_bits_sha256"], member["historical_choice"])
                  for member in (manifest["source"], manifest["target"])}
    if len(historical) != 1:
        raise ValueError("registered pair has different historical scores or winners")
    historical_bits, historical_choice = historical.pop()

    regimes = ("warmup",) + REGIMES
    cells = {(regime, policy): Counter() for regime in regimes for policy in POLICIES}
    jitter = {(regime, policy): [] for regime in regimes for policy in POLICIES}
    publish = {(regime, policy): [] for regime in regimes for policy in POLICIES}
    selection = {(regime, policy): [] for regime in regimes for policy in POLICIES}
    wall = {(regime, policy): [] for regime in regimes for policy in POLICIES}
    for row in warmups + report["blocks"]:
        key = row["regime"], row["policy"]
        if key not in cells:
            raise ValueError("unknown measurement regime or policy")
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
        sequences = [event.get("sequence") for event in row["events"]]
        if (any(type(sequence) is not int for sequence in sequences) or
                sorted(sequences) != list(range(1, len(sequences) + 1)) or
                [(event["at_ns"], event["sequence"]) for event in row["events"]] !=
                sorted((event["at_ns"], event["sequence"]) for event in row["events"])):
            raise ValueError("event trace sequence is missing, duplicated or out of order")
        allowed_events = {"arrive", "key_ready", "attach", "launch", "skip", "expire",
                          "score_complete", "select_owner", "publish", "select_shared",
                          "deliver", "ignore"}
        if any(event.get("event") not in allowed_events for event in row["events"]):
            raise ValueError("event trace contains an unknown event kind")
        expected_counts = Counter()
        for role_index, subscriber in enumerate(subscribers):
            expected_counts["arrive"] += 1
            expected_counts["key_ready"] += 1
            for name, at_ns, scheduled_ns in (
                    ("arrive", subscriber["arrived_ns"], subscriber["scheduled_arrival_ns"]),
                    ("key_ready", subscriber["key_ready_ns"], None)):
                matches = [event for event in row["events"] if event["event"] == name and
                           event["role"] == role_index and event["at_ns"] == at_ns]
                if len(matches) != 1 or (name == "arrive" and
                        matches[0].get("scheduled_ns") != scheduled_ns):
                    raise ValueError("subscriber arrival or key-ready event differs from its record")
        if (type(row["finished_ns"]) is not int or row["finished_ns"] < row["origin_ns"] or
                any(event["at_ns"] > row["finished_ns"] for event in row["events"])):
            raise ValueError("pair wall-clock interval does not contain its event trace")
        wall[key].append(row["finished_ns"] - row["origin_ns"])
        total["physical_jobs"] += sum(job["launch_ns"] is not None for job in jobs)
        total["cancelled_before_launch"] += sum(job["launch_ns"] is None for job in jobs)
        for job_index, job in enumerate(jobs):
            expected_subscribers = [role for role, subscriber in enumerate(subscribers)
                                    if subscriber["job"] == job_index]
            if (sorted(job["subscribers"]) != expected_subscribers or
                    job["owner"] not in expected_subscribers):
                raise ValueError("physical job subscriber inventory differs from subscriber records")
            outcome = job["outcome"]
            if outcome is None:
                if any(job[name] is not None for name in ("launch_ns", "score_complete_ns",
                                                          "selection_start_ns", "selection_complete_ns",
                                                          "published_ns")):
                    raise ValueError("unlaunched job has physical timestamps")
                if (type(job["owner"]) is not int or job["owner"] not in (0, 1) or
                        job["subscribers"] != [job["owner"]]):
                    raise ValueError("unlaunched physical job has invalid ownership")
                owner_subscriber = subscribers[job["owner"]]
                skips = [event for event in row["events"] if event["event"] == "skip" and
                         event["role"] == job["owner"] and event.get("owner") == job["owner"]]
                if owner_subscriber["cancel_succeeded"]:
                    expected_counts["skip"] += 1
                    if (not owner_subscriber["expired_ns"] or len(skips) != 1 or
                            skips[0]["at_ns"] != owner_subscriber["expired_ns"] or
                            "scheduled_ns" in skips[0]):
                        raise ValueError("queued-job cancellation lacks its matching skip event")
                elif owner_subscriber["skipped_before_launch"]:
                    expected_counts["skip"] += 1
                    if (len(skips) != 1 or owner_subscriber["deadline_ns"] is None or
                            skips[0]["at_ns"] < owner_subscriber["deadline_ns"] or
                            skips[0].get("scheduled_ns") != owner_subscriber["deadline_ns"]):
                        raise ValueError("expired dispatch gate lacks its matching skip event")
                else:
                    raise ValueError("unlaunched physical job has no cancellation or deadline skip")
                continue
            expected_counts.update(("launch", "score_complete", "select_owner", "publish"))
            selected = outcome["selected"]
            if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                raise ValueError("physical score differs from the registered history")
            if not (job["launch_ns"] <= job["score_complete_ns"] <= job["selection_start_ns"] <=
                    job["selection_complete_ns"] <= job["published_ns"]):
                raise ValueError("score publication precedes physical service or owner selection")
            if (outcome["score_complete_ns"] != job["score_complete_ns"] or
                    outcome["selection_start_ns"] != job["selection_start_ns"] or
                    outcome["selection_complete_ns"] != job["selection_complete_ns"] or
                    outcome["published_ns"] != job["published_ns"] or
                    not job["launch_ns"] <= outcome["start_ns"] <= job["score_complete_ns"]):
                raise ValueError("physical outcome timestamps differ from the job")
            required_events = (("launch", job["launch_ns"]),
                               ("score_complete", job["score_complete_ns"]),
                               ("select_owner", job["selection_start_ns"]),
                               ("publish", job["published_ns"]))
            for event_name, at_ns in required_events:
                matches = [event for event in row["events"]
                           if event["event"] == event_name and event["role"] == job["owner"]
                           and event["at_ns"] == at_ns and event.get("owner") == job["owner"]]
                if len(matches) != 1:
                    raise ValueError("physical service and owner-selection events differ from the job")
                if (event_name == "select_owner" and
                        matches[0].get("completed_ns") != job["selection_complete_ns"]):
                    raise ValueError("owner-selection completion differs from the job")
            publish[key].append(job["published_ns"] - job["launch_ns"])
            selection[key].append(job["selection_complete_ns"] - job["selection_start_ns"])
            total["physical_worker_busy_ns"] += job["published_ns"] - job["launch_ns"]
            if type(outcome.get("counters")) is not dict or \
                    set(outcome["counters"]) != set(SCORING_COUNTERS):
                raise ValueError("physical work counter inventory differs")
            for name in SCORING_COUNTERS:
                if type(outcome["counters"][name]) is not int or outcome["counters"][name] < 0:
                    raise ValueError("physical work counters must be nonnegative integers")
                total[name] += outcome["counters"][name]
        for role_index, subscriber in enumerate(subscribers):
            role = subscriber["role"]
            job_index = subscriber["job"]
            if job_index is not None and (type(job_index) is not int or not 0 <= job_index < len(jobs)):
                raise ValueError("subscriber points outside the physical job inventory")
            scheduled = row["origin_ns"] + (0 if role_index == 0 else native_gap)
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
            if subscriber["joined"]:
                expected_counts["attach"] += 1
                if (role_index != 1 or job_index is None or job_index != subscribers[0]["job"] or
                        subscriber["joined_ns"] is None):
                    raise ValueError("invalid in-flight subscription")
                attach = [event for event in row["events"] if event["event"] == "attach" and
                          event["role"] == role_index and event["at_ns"] == subscriber["joined_ns"] and
                          event["owner"] == jobs[job_index]["owner"]]
                if len(attach) != 1:
                    raise ValueError("in-flight subscription event differs from subscriber record")
            elif subscriber["joined_ns"] is not None:
                raise ValueError("non-joined subscriber has an attachment time")
            delivered = subscriber["delivered_ns"]
            expired = subscriber["expired_ns"]
            if (delivered is None) == (expired is None):
                raise ValueError("subscriber must have exactly one delivered or expired terminal state")
            if delivered is not None:
                if (job_index is None or jobs[job_index]["published_ns"] is None or
                        delivered < jobs[job_index]["published_ns"] or subscriber["selected"] is None):
                    raise ValueError("delivery precedes publication or lacks a selected option")
                terminal = [event for event in row["events"] if event["event"] == "deliver" and
                            event["role"] == role_index and event["at_ns"] == delivered and
                            event["owner"] == jobs[job_index]["owner"]]
            else:
                if subscriber["selected"] is not None:
                    raise ValueError("expired subscriber has a selected option")
                terminal = [event for event in row["events"] if event["event"] in ("expire", "ignore") and
                            event["role"] == role_index and event["at_ns"] == expired]
            if len(terminal) != 1:
                raise ValueError("subscriber terminal event differs from its terminal state")
            expected_counts[terminal[0]["event"]] += 1
            if subscriber["cancel_succeeded"]:
                skipped = [event for event in row["events"] if event["event"] == "skip" and
                           event["role"] == role_index and event["at_ns"] == expired]
                if len(skipped) != 1:
                    raise ValueError("successful cancellation lacks its skip event")
            if subscriber["skipped_before_launch"] and not subscriber["cancel_succeeded"]:
                matching_skip = [event for event in row["events"] if event["event"] == "skip" and
                                 event["role"] == role_index and event.get("owner") == role_index]
                if len(matching_skip) != 1:
                    raise ValueError("skipped subscriber lacks exactly one dispatch-gate event")
            total[role+"_joined"] += subscriber["joined"]
            total[role+"_delivered"] += subscriber["delivered_ns"] is not None
            total[role+"_expired"] += subscriber["expired_ns"] is not None
            total[role+"_cancel_succeeded"] += subscriber["cancel_succeeded"]
            total[role+"_skipped_before_launch"] += subscriber["skipped_before_launch"]
            if subscriber["delivered_ns"] is not None:
                selected = subscriber["selected"]
                if (selected["bits_sha256"], selected["chosen"]) != (historical_bits, historical_choice):
                    raise ValueError("delivered score differs from the registered history")
            elif job_index is not None and jobs[job_index]["published_ns"] is not None:
                late_ignores = [event for event in row["events"]
                                if event["event"] == "ignore" and event["role"] == role_index]
                if any(event.get("owner") != jobs[job_index]["owner"]
                       for event in late_ignores):
                    raise ValueError("late result event names a different physical owner")
                if terminal[0]["event"] != "ignore":
                    expected_counts["ignore"] += 1
        for role_index, subscriber in enumerate(subscribers):
            if subscriber["joined"]:
                job = jobs[subscriber["job"]]
                selects = [event for event in row["events"] if event["event"] == "select_shared" and
                           event["role"] == role_index and event.get("owner") == job["owner"]]
                if len(selects) > 1 or any(event["at_ns"] < job["published_ns"] or
                                           (subscriber["deadline_ns"] is not None and
                                            event["at_ns"] > subscriber["deadline_ns"])
                                           for event in selects):
                    raise ValueError("shared selection event is duplicated or outside visibility window")
                if subscriber["delivered_ns"] is not None:
                    if (len(selects) != 1 or type(selects[0].get("completed_ns")) is not int or
                            selects[0]["completed_ns"] != subscriber["delivered_ns"] or
                            selects[0]["completed_ns"] < selects[0]["at_ns"]):
                        raise ValueError("delivered subscriber lacks its completed shared selection")
                elif selects:
                    completed = selects[0].get("completed_ns")
                    if (type(completed) is not int or completed < selects[0]["at_ns"] or
                            subscriber["deadline_ns"] is None or
                            completed <= subscriber["deadline_ns"] or
                            completed > subscriber["expired_ns"]):
                        raise ValueError("expired shared selection does not cross its deadline")
                expected_counts["select_shared"] += len(selects)
            elif any(event["event"] == "select_shared" and event["role"] == role_index
                     for event in row["events"]):
                raise ValueError("unsubscribed request has a shared-selection event")
        observed_counts = Counter(event["event"] for event in row["events"])
        if observed_counts != expected_counts:
            raise ValueError(f"event trace contains missing, duplicated or unbound events: "
                             f"observed={observed_counts}, expected={expected_counts}")
        jitter[key].append(subscribers[1]["arrival_jitter_ns"])
    def aggregate(regime, policy):
        return dict(cells[regime, policy],
                    target_arrival_jitter_ns=distribution(jitter[regime, policy]),
                    pair_wall_ns=distribution(wall[regime, policy]),
                    owner_selection_ns=distribution(selection[regime, policy]),
                    launched_job_publish_ns=distribution(publish[regime, policy]))

    physical_names = ("physical_jobs", "cancelled_before_launch", "physical_worker_busy_ns") + \
        SCORING_COUNTERS
    physical_totals = {name: sum(cells[key][name] for key in cells) for name in physical_names}
    counter_delta = report.get("scoring_counter_delta")
    if (type(counter_delta) is not dict or set(counter_delta) != set(SCORING_COUNTERS) or
            any(type(counter_delta[name]) is not int or counter_delta[name] < 0
                for name in SCORING_COUNTERS) or
            any(counter_delta[name] != physical_totals[name] for name in SCORING_COUNTERS)):
        raise ValueError("engine counter delta differs from the complete physical-job inventory")
    return dict(blocks=6, pair_runs=len(warmups)+len(report["blocks"]),
                scope="Real host arrivals and one physical scoring worker; score delivery only.",
                limits="No native atomic action, proof generation or proof checking is executed.",
                run_physical_totals=physical_totals,
                warmups={policy: aggregate("warmup", policy) for policy in POLICIES},
                cells={regime: {policy: aggregate(regime, policy) for policy in POLICIES}
                       for regime in REGIMES})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.measurement.read_bytes()),
                               json.loads(args.manifest.read_bytes())), indent=2))
