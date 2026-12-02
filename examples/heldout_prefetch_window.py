"""Bound prefetch time using just the authenticated pre-arrival prover events."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from examples.heldout_retraction.pair import SEQ, TARGET, read_jsonl
from examples.retraction_latency import ARCHIVE, SHA256
from rsi.schema import sha256_hex


def idle_windows(prefix, start, end):
    running = {}
    busy = []
    for event in prefix:
        payload = event["payload"]
        if event["type"] == "attempt_started":
            running[payload["attempt_id"]] = payload["started_ns"]
        elif event["type"] == "attempt_ended":
            busy.append((running.pop(payload["attempt_id"]), payload["ended_ns"]))
    busy.extend((t, end) for t in running.values())
    cursor = start
    idle = []
    for lo, hi in sorted(busy):
        if lo >= end or hi <= start:
            continue
        lo, hi = max(lo, start), min(hi, end)
        if lo < cursor:
            raise ValueError("overlapping prover attempts on a single-slot prefix")
        idle.append((cursor, lo))
        cursor = hi
    idle.append((cursor, end))
    return idle


def measure(events_file):
    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise ValueError("wrong held-out archive")
    with ZipFile(ARCHIVE) as z:
        arm = json.loads(z.read("pair.json"))["masked"]
    layout = json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())
    if layout["archive_sha256"] != SHA256 or layout["request"]["request_id"] != arm["scores"][0]["decision_id"]:
        raise ValueError("layout measurement belongs to another request")
    cell, = [r for r in layout["cells"] if r["label"] == "B1"]
    macro, = [r["record"] for r in arm["library"] if r["record_type"] == "macro"]
    start, end = macro["visible_ns"], arm["arrival"]["arrival_ns"]
    events = [e for e in read_jsonl(events_file) if e["seq_id"] == SEQ]
    arrival, = [e for e in events if e["type"] == "task_arrived" and e["task_id"] == TARGET]
    prefix = [e for e in events if e["event_seq"] < arrival["event_seq"]]
    if sha256_hex(prefix) != arm["prefix_sha256"] or arrival["payload"] != arm["arrival"]:
        raise ValueError("replay prefix or arrival differs")

    idle = idle_windows(prefix, start, end)
    longest = max(idle, key=lambda pair: pair[1] - pair[0])
    prefetch = cell["prefetch_ns"]
    return dict(prefix_sha256=arm["prefix_sha256"], macro_id=macro["macro_id"],
                publication_ns=start, arrival_ns=end, measured_joint_prefetch_ns=prefetch,
                dedicated_worker_slack_ns=end-start-prefetch,
                longest_shared_idle_interval_ns=longest, longest_shared_idle_ns=longest[1]-longest[0],
                total_shared_idle_ns=sum(hi-lo for lo, hi in idle))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="events.jsonl from a #22 masked replay")
    print(json.dumps(measure(parser.parse_args().events), indent=2))
