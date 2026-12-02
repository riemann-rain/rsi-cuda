"""Observe the #36 target verification through slot release on a longer clock."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from unittest.mock import patch

from examples import heldout_verification_queue as queue

TAIL_NS = 6_000_000_000
PAIRED_FIELDS = ("prefix_sha256", "policy", "choices", "atomic", "native_hash",
                 "matched_history", "produced_ns", "started_ns", "charged_ns",
                 "scheduled_finish_ns", "at_deadline")


@contextmanager
def extended_window():
    run_sequence = queue.replay.Simulator.run_sequence

    def longer_target(sim, seq_id, arrivals):
        if seq_id != queue.SEQ:
            return run_sequence(sim, seq_id, arrivals)
        with patch.object(sim, "horizon_after_ns", TAIL_NS):
            return run_sequence(sim, seq_id, arrivals)

    with patch.object(queue.replay.Simulator, "run_sequence", longer_target):
        yield


def observe(root, archive, arm, measured, records, baseline):
    with extended_window():
        row = queue.run(root, archive, arm, measured, records, queue.race.CUTOFF_NS, "historical")
    for key in PAIRED_FIELDS:
        if row[key] != baseline[key]:
            raise ValueError(f"{arm} differs from #36 on {key}")

    pair, = json.loads((root / "pair.json").read_text()).values()
    rows = queue.read_jsonl(root / pair["run"] / "feedback.jsonl")
    row["validation_feedback"] = [f for f in rows if (f["seq_id"], f["task_id"], f["stage"]) ==
                                  (queue.SEQ, queue.TARGET, "validation")]
    row["original_window"] = {k: baseline[k] for k in ("observation_end_ns", "outcome", "delivery_ns")}
    return row


def measure(root, archive):
    records = queue.audit(archive)["records"]
    source = queue.race.ARCHIVE
    baseline = json.loads(source.with_name("heldout_verification_queue.json").read_text())
    root.mkdir(parents=True, exist_ok=False)
    report = {}
    for arm, file in (("A2", "heldout_a2_cpu.json"), ("A3", "heldout_available_cpu.json")):
        measured = json.loads(source.with_name(file).read_text())
        report[arm] = observe(root / arm, archive, arm, measured, records, baseline[arm]["fallback_historical"])
    queue.save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.archive)
