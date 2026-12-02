"""Replay matched Lean service in the target verifier queue using the #34 routing race."""
import argparse
from contextlib import nullcontext
import json
from pathlib import Path
from unittest.mock import patch

from examples import heldout_budget_race as race
from examples.heldout_layout_cpu import save
from examples.heldout_lean_service import audit
from examples.heldout_retraction.pair import SEQ, TARGET, read_jsonl
from rsi import replay


def accepted_service(records, native_hash):
    matches = [r for r in records.values() if r["native_hash"] == native_hash and r["verdict"] == "accept"]
    if not native_hash or len(matches) != 1:
        raise ValueError("no matched accepted native artifact with measured service")
    return matches[0]["service_ns"]


def run(root, archive, arm, measured, records, cutoff, mode, *, synthetic_ns=None, layout="B1"):
    cell, = [c for c in measured["cells"] if c["label"] == layout]
    submit = replay.Simulator._submit_task_job
    finalize = replay.Simulator._finalize
    observed = []
    horizon = {}

    def scoped_submit(sim, att, task, artifact, ahash):
        if (sim.sq.seq_id, att.task_id) != (SEQ, TARGET):
            return submit(sim, att, task, artifact, ahash)
        if artifact.artifact_hash() != ahash:
            raise ValueError("submitted artifact hash differs")
        duration = accepted_service(records, ahash)
        if mode == "synthetic":
            duration = synthetic_ns
        override = (nullcontext() if mode == "fixture" else
                    patch.object(sim.verifier, "service_ns", return_value=duration))
        with override:
            submit(sim, att, task, artifact, ahash)
        job = sim.sq.vpool.get(att.job_key)
        observed.append((ahash, job, sim.sq.now))

    def finish_sequence(sim, end):
        finalize(sim, end)
        if sim.sq.seq_id == SEQ:
            horizon.update(end_ns=end, free_at_end=sim.sq.vpool.pool.free_count(end),
                           timeout_ns=sim.verifier_timeout_ns, cancel_when_unsubscribed=sim.cancel_when_unsubscribed,
                           cancel_after_ns=sim.cancel_after_ns)

    with patch.object(replay.Simulator, "_submit_task_job", scoped_submit), patch.object(
            replay.Simulator, "_finalize", finish_sequence):
        routed = race.run_case(root, arm, measured["request"], cell, cell["on_path_ns"], archive, cutoff)
    pair, = json.loads((root / "pair.json").read_text()).values()
    origin = pair["arrival"]["arrival_ns"]
    events = [e for e in read_jsonl(root / pair["run"] / "events.jsonl") if e["seq_id"] == SEQ and e["task_id"] == TARGET]
    (ahash, job, produced), = observed
    finished = [e for e in events if e["type"] == "validation_finished"]
    deadline, = [e for e in events if e["type"] == "task_deadline"]
    delivered = [a for a in pair["attempts"] if a["certificate_id"] is not None]
    return dict(mode=mode, layout=layout, cutoff_ns=cutoff, prefix_sha256=routed["prefix_sha256"],
                choices=routed["choices"], atomic=routed["atomic"], matched_history=routed["artifacts"],
                native_hash=ahash, outcome=pair["closed"]["outcome"], produced_ns=produced-origin,
                started_ns=job.started_ns-origin if job.started_ns is not None else None,
                at_deadline=deadline["payload"]["status_at_deadline"],
                charged_ns=job.service_ns, scheduled_finish_ns=job.started_ns+job.service_ns-origin
                if job.started_ns is not None else None,
                finished_ns=job.finished_ns-origin if job.finished_ns is not None else None,
                unsubscribed=[s.attempt_id for s in job.unsubscribed], subscribers_at_end=[s.attempt_id for s in job.subscribers],
                cancelled_ns=job.cancelled_ns-origin if job.cancelled_ns is not None else None,
                released_ns=(job.finished_ns or job.cancelled_ns)-origin if job.finished_ns or job.cancelled_ns else None,
                queue_verdict=[e["payload"]["verdict"] for e in finished],
                certificate_ids=[a["certificate_id"] for a in delivered],
                delivery_ns=routed["delivery_after_ns"],
                closed_ns=pair["closed"]["closed_ns"]-origin, observation_end_ns=horizon["end_ns"]-origin,
                free_verifier_slots_at_end=horizon["free_at_end"], policy={k: horizon[k] for k in
                ("timeout_ns", "cancel_when_unsubscribed", "cancel_after_ns")})


def measure(root, archive):
    records = audit(archive)["records"]
    root.mkdir(parents=True, exist_ok=False)
    result = {}
    for arm, file in (("A2", "heldout_a2_cpu.json"), ("A3", "heldout_available_cpu.json")):
        measured = json.loads(race.ARCHIVE.with_name(file).read_text())
        rows = {}
        for cutoff, name in ((0, "immediate"), (race.CUTOFF_NS, "fallback")):
            for mode in ("fixture", "historical"):
                key = name + "_" + mode
                rows[key] = run(root / (arm + key), archive, arm, measured, records, cutoff, mode)
        rows["fallback_historical_B0"] = run(root / (arm + "B0"), archive, arm, measured,
                                               records, race.CUTOFF_NS, "historical", layout="B0")
        for offset in (0, 1):
            key = "deadline_plus_" + str(offset)
            duration = 80_000_000 + offset - rows["fallback_fixture"]["started_ns"]
            rows[key] = run(root / (arm + key), archive, arm, measured, records, race.CUTOFF_NS,
                            "synthetic", synthetic_ns=duration)
        result[arm] = rows
    save(root / "report.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.archive)
