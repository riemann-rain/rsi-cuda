"""Replay the measured A2 request on its own native prefix; reuse #30 for A3."""
import argparse
import json
from pathlib import Path

from examples.heldout_layout_cpu import save
from examples.heldout_prefetch_window import idle_windows
from examples.heldout_retraction.pair import SEQ, TARGET, read_jsonl
from examples.retraction_latency import ARCHIVE, scenario
from rsi.schema import sha256_hex
from rsi.workload import select


def replay_measurement(root, measurement, native_dir):
    measured = json.loads(measurement.read_text())
    checkpoint = json.loads(ARCHIVE.with_name("heldout_a2_request.json").read_text())
    if measured["request"] != checkpoint:
        raise ValueError("A2 measurement differs from registered input")
    events = [e for e in read_jsonl(native_dir / "events.jsonl") if e["seq_id"] == SEQ]
    arrival, = [e for e in events if e["type"] == "task_arrived" and e["task_id"] == TARGET]
    prefix = [e for e in events if e["event_seq"] < arrival["event_seq"]]
    end = arrival["recorded_ns"]
    library = [r for r in read_jsonl(native_dir / "library.jsonl") if r["seq_id"] == SEQ]
    versions = [e["payload"] for e in prefix if e["type"] == "index_version_visible"]
    if (sha256_hex(prefix) != checkpoint["prefix_sha256"] or checkpoint["macro_ids"]
            or any(r["record_type"] != "index_version" for r in library)
            or versions != [r["record"] for r in library if r["record"]["visible_ns"] <= end]
            or versions[-1]["index_version"] != checkpoint["library_version"]):
        raise ValueError("A2 empty-library history or prefix differs")
    decisions = [d for d in read_jsonl(native_dir / "decisions.jsonl") if d["seq_id"] == SEQ and d["task_id"] == TARGET]
    first = next(d for d in decisions if d["attempt_id"])
    if (first["decision_id"], first["menu"]) != (checkpoint["request_id"], checkpoint["menu"]):
        raise ValueError("A2 first decision differs")
    archive = dict(prefix_sha256=checkpoint["prefix_sha256"], arrival=arrival["payload"],
                   library=[r for r in library if r["record"]["visible_ns"] <= end], decisions=decisions)
    start = prefix[0]["recorded_ns"]
    idle = idle_windows(prefix, start, end)
    longest = max(hi-lo for lo, hi in idle)
    a3 = json.loads(ARCHIVE.with_name("heldout_available_cpu.json").read_text())
    if measured["model"] != a3["model"]:
        raise ValueError("model or stack differs between logic arms")
    root.mkdir(parents=True, exist_ok=False)
    cells = {c["label"]: c for c in measured["cells"]}
    duration = cells["B1"]["prefetch_ns"]
    eligible = dict(dedicated=end-start >= duration, shared=longest >= duration)
    cases = {}
    for label in ("B0", "B1"):
        cell = cells[label]
        scores = select(cell["bits"])
        if cell["bits_sha256"] != scores.bits_sha256 or cell["chosen"] != first["menu"][scores.choice_index]:
            raise ValueError("A2 score record differs")
        if label == "B1" and not eligible["dedicated"]:
            cases[label] = {"infeasible": "prefetch cannot finish before arrival even on a dedicated worker"}
            continue
        cases[label] = scenario(root / label, archive, cell["on_path_ns"], masked=False,
                                logic_arm="A2", first_winner=cell["chosen"])
    report = dict(prefix_sha256=checkpoint["prefix_sha256"], sequence_start_ns=start, arrival_ns=end,
                  visible_versions=[v["index_version"] for v in versions], longest_idle_ns=longest,
                  prefetch_ns=duration, eligible=eligible, A2=cases,
                  A2_effective_layout={k: "B1" if ok else "B0" for k, ok in eligible.items()},
                  A3_source="heldout_available_cpu.json", A3=a3["cases"])
    save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "measurement", "native_run"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    replay_measurement(args.root.resolve(), args.measurement, args.native_run)
