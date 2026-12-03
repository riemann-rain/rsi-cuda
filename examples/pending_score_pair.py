"""Replay two native arrivals against one nonpreemptive scorer with archived host timings."""
import argparse
from collections import Counter, deque
from heapq import heappop, heappush
import json
from pathlib import Path

from examples.score_reuse_inputs import SCOPE
from examples.score_reuse_summary import CUTOFF_NS, verified_blocks


# At equality, publish and finish selection before expiry. An arrival can only
# join an unpublished service. Dispatch follows expiry, including queued expiry.
SCORED, PUBLISH, SELECTED, SUBMIT, READY, EXPIRE, DISPATCH = range(7)


def replay_pair(*, policy, arrivals, deadlines, keys, services, preparations=(0, 0),
                selections=(0, 0), joined_selection=None):
    """Use integer nanoseconds. Each completed physical call includes its owner's host selection."""
    if policy not in ("fifo", "coalesce"):
        raise ValueError("unknown scheduling policy")
    if any(len(pair) != 2 for pair in (arrivals, deadlines, keys, services, preparations, selections)):
        raise ValueError("exactly two requests required")
    times = (*arrivals, *services, *preparations, *selections,
             *(v for v in deadlines if v is not None))
    if joined_selection is not None:
        times += (joined_selection,)
    if any(type(v) is not int or v < 0 for v in times) or min(services) <= 0:
        raise ValueError("expected nonnegative integer times and positive scoring durations")
    if arrivals[0] > arrivals[1] or any(not key for key in keys):
        raise ValueError("chronological arrivals and scoped score keys are required")
    if any(d is not None and d < a for a, d in zip(arrivals, deadlines)):
        raise ValueError("subscriber deadline precedes submission")

    queue = deque()
    events = []
    trace = []
    rows = [dict(submitted_ns=a, ready_ns=None, deadline_ns=d, joined=False, joined_ns=None,
                 started_ns=None, service_started_ns=None, delivered_ns=None, expired=False,
                 dropped_before_dispatch=False, late_ignored=False) for a, d in zip(arrivals, deadlines)]
    for i, arrival in enumerate(arrivals):
        heappush(events, (arrival, SUBMIT, i))
        if deadlines[i] is not None:
            heappush(events, (deadlines[i], EXPIRE, i))
    starts = completions = service_ns = worker_busy_ns = empty_completions = 0
    owner = None
    subscribers = []

    def may_join(i, now):
        return (policy == "coalesce" and owner is not None and keys[i] == keys[owner]
                and (deadlines[i] is None or now < deadlines[i]))

    def record(action, i, now, physical_owner=None):
        item = dict(ns=now, event=action, subscriber=i)
        if physical_owner is not None:
            item["owner"] = physical_owner
        trace.append(item)

    def subscribe(i, now):
        rows[i].update(joined=True, joined_ns=now, service_started_ns=rows[owner]["started_ns"])
        subscribers.append(i)
        record("attach", i, now, owner)

    while events:
        now, event, i = heappop(events)
        if event == SUBMIT:
            record("submit", i, now)
            heappush(events, (now + preparations[i], READY, i))
        elif event == READY:
            if rows[i]["expired"]:
                continue
            rows[i]["ready_ns"] = now
            record("ready", i, now)
            if may_join(i, now):
                subscribe(i, now)
            else:
                queue.append(i)
                heappush(events, (now, DISPATCH, 0))
        elif event == DISPATCH:
            if owner is not None:
                continue
            while queue and rows[queue[0]]["expired"]:
                queue.popleft()
            if not queue:
                continue
            owner = queue.popleft()
            rows[owner].update(started_ns=now, service_started_ns=now)
            record("launch", owner, now, owner)
            subscribers = [owner]
            # Simultaneously ready requests are queued in source-then-target order.
            if queue and may_join(queue[0], now) and not rows[queue[0]]["expired"]:
                subscribe(queue.popleft(), now)
            occupancy = services[owner] + selections[owner]
            starts += 1
            service_ns += services[owner]
            worker_busy_ns += occupancy
            heappush(events, (now + services[owner], SCORED, owner))
            heappush(events, (now + occupancy, PUBLISH, owner))
        elif event == SCORED:
            record("score_complete", i, now, i)
        elif event == PUBLISH:
            completions += 1
            record("publish", i, now, i)
            empty_completions += all(rows[s]["expired"] for s in subscribers)
            for s in subscribers:
                if rows[s]["expired"]:
                    rows[s]["late_ignored"] = True
                    record("ignore", s, now, owner)
                    continue
                # The owner's choice is already paid; a joiner selects the published words once.
                tail = 0
                if s != owner:
                    record("select_shared", s, now, owner)
                    tail = selections[s] if joined_selection is None else joined_selection
                heappush(events, (now + tail, SELECTED, s))
            owner = None
            subscribers = []
            heappush(events, (now, DISPATCH, 0))
        elif event == SELECTED:
            if rows[i]["expired"]:
                rows[i]["late_ignored"] = True
                record("ignore", i, now)
            else:
                rows[i]["delivered_ns"] = now
                record("deliver", i, now)
        elif rows[i]["delivered_ns"] is None:
            rows[i]["expired"] = True
            record("expire", i, now)
            if rows[i]["service_started_ns"] is None:
                rows[i]["dropped_before_dispatch"] = True
                record("skip", i, now)
    return dict(starts=starts, completions=completions, service_ns=service_ns, worker_busy_ns=worker_busy_ns,
                empty_completions=empty_completions, rows=rows, events=trace)


def phases(row):
    """Split the recorded host wall with no overlap; for a source stop at its observed publication."""
    prepare = row["key_ns"] + row["lookup_ns"]
    score = row["score_path_ns"]
    end = row["published_after_start_ns"] if row["published_after_start_ns"] is not None else row["wall_ns"]
    tail = end - prepare - score
    if min(row["key_ns"], row["lookup_ns"], score, row["selection_ns"]) < 0 or tail < row["selection_ns"]:
        raise ValueError("timed key, score and selection stages exceed their measured envelope")
    return prepare, score, tail


def summarize(report, manifest, *, traces=None):
    """Return anonymous totals. Local callers can also collect each replay's events and subscriber rows."""
    blocks = verified_blocks(report, manifest)
    source, target = manifest["source"], manifest["target"]
    origin = source["decision_ns"]
    if (any(source[k] != target[k] for k in SCOPE) or source["phase"] != "eval" or
            source["deadline_ns"] != target["deadline_ns"] or source["deadline_ns"] < target["decision_ns"] or
            (origin, target["decision_ns"]) != (report["source_native_decision_ns"], report["target_native_decision_ns"])):
        raise ValueError("source and target are not the registered pair with a shared native deadline")
    if any(source[k] != target[k] for k in ("historical_bits_sha256", "historical_choice")):
        raise ValueError("identical scoped requests disagree on historical scores or winner")
    arrivals = (0, target["decision_ns"] - origin)
    regimes = dict(per_request_40ms=tuple(t + CUTOFF_NS for t in arrivals),
                   native_task=(source["deadline_ns"] - origin,) * 2, always_wait=(None, None))
    aggregates = {name: {p: Counter() for p in ("fifo", "coalesce")} for name in regimes}
    observed_keys = set()
    matching_history = 0
    for block_no, block in enumerate(blocks):
        # Full ordered words and their host winner are verified before replay. The scheduler only sees
        # a request's scoped key when that request's measured key construction and lookup finish.
        for pair in block.values():
            for row in pair["requests"]:
                member = manifest[row["role"]]
                if (row["bits_sha256"] != member["historical_bits_sha256"] or
                        row["chosen"] != member["historical_choice"] or not row["key"]):
                    raise ValueError("archived score or selected option disagrees with the native pair")
                observed_keys.add(row["key"])
                matching_history += 1
        if len(observed_keys) != 1:
            raise ValueError("source, target or a control has a different scoped score key")
        a, hit = block["cached"]["requests"]
        _, b = block["uncached"]["requests"]
        if not hit["cache_hit"] or not a["counters"]["forward_calls"] or not b["counters"]["forward_calls"]:
            raise ValueError("missing measured serial service or host-only hit")
        a_prepare, a_service, a_select = phases(a)
        hit_prepare, hit_path, hit_select = phases(hit)
        _, b_service, b_select = phases(b)
        for name, deadlines in regimes.items():
            for policy, total in aggregates[name].items():
                out = replay_pair(policy=policy, arrivals=arrivals, deadlines=deadlines,
                                  keys=(a["key"], b["key"]), services=(a_service, b_service),
                                  preparations=(a_prepare, hit_prepare), selections=(a_select, b_select),
                                  joined_selection=hit_path + hit_select)
                rows = out.pop("rows")
                events = out.pop("events")
                if traces is not None:
                    traces.append(dict(block=block_no, regime=name, policy=policy, rows=rows, events=events))
                total.update(out)
                total["target_joins"] += rows[1]["joined"]
                for role, r, arrival in zip(("source", "target"), rows, arrivals):
                    delivered = r["delivered_ns"] is not None
                    total[role + "_delivered"] += delivered
                    total[role + "_expired"] += r["expired"]
                    total[role + "_late_ignored"] += r["late_ignored"]
                    total[role + "_dropped_before_dispatch"] += r["dropped_before_dispatch"]
                    total[role + "_sum_delivery_latency_ns"] += r["delivered_ns"] - arrival if delivered else 0
                for row, measured in zip(rows, (a, b)):
                    if row["started_ns"] is not None:
                        for k in ("forward_calls", "h2d_bytes", "d2h_bytes"):
                            total[k] += measured["counters"][k]
    return dict(blocks=len(blocks), historical_score_and_winner_matches=matching_history,
                distinct_measured_scoped_keys=len(observed_keys),
                evidence="Deterministic single-worker projection of archived sequential CUDA timings.",
                admission="FIFO at lookup completion. Equal-time publication and selection precede expiry. "
                          "Only still-pending identical keys join; a completed result is never cached.",
                worker="Both policies reserve the same cached-source measured score path plus host selection "
                       "through publication. An independent target uses its uncached score path and host choice.",
                subscriber="Both target lookups use the same measured cached-target key and lookup times. "
                           "A joiner alone pays the cached-target post-lookup host tail after publication. "
                           "Host preparation and joined selection can overlap the worker.",
                scope="Score deliveries only. Asynchronous CUDA service, native fallback actions and proofs are unmeasured.",
                regimes=aggregates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurement", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.measurement.read_bytes()),
                               json.loads(args.manifest.read_bytes())), indent=2))
