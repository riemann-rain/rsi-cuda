"""Probe a second verifier subscriber with a copy of the original native artifact."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

from examples import heldout_late_verification as late
from examples import heldout_verification_queue as queue
from rsi import replay, schema


def run(root, archive, arm, measured, records, baseline, mode):
    """Inject a verification-only attempt; the router never generates its proof."""
    started = replay.Simulator._on_job_started
    handle = replay.Simulator._handle
    submit = replay.Simulator._submit_task_job
    probe = {}

    def start(sim, job):
        started(sim, job)
        meta = sim.sq.job_meta[job.job_key]
        if (sim.sq.seq_id, meta.task_id, meta.subject) != (queue.SEQ, queue.TARGET, "task_proof"):
            return
        delay = job.service_ns + 1 if mode == "completed" else 1
        sim._push(sim.sq.now + delay, replay.PRIORITY_COMPLETION, ("subscriber_probe", job.job_key))

    def dispatch(sim, item):
        if item[0] != "subscriber_probe":
            return handle(sim, item)
        sq = sim.sq
        key = item[1]
        task = sq.tasks[queue.TARGET]
        meta = sq.job_meta[key]
        artifact = meta.artifact
        probe_id = schema.stable_id("probe", sim.run_id, sq.seq_id, key, mode)
        att = replay._Attempt(probe_id, task.task_id, 2, sq.now, state="closed",
                              status="queued", queued_ns=sq.now, ended_ns=sq.now,
                              artifact=artifact, artifact_hash=artifact.artifact_hash(), sim_claim="closed")
        # The probe subscribes outside the router's attempt budget, including
        # after task closure. Keep it out of task.attempt_ids and decision logs.
        sq.attempts[probe_id] = att
        sim._mark_running(att)
        att.set("pending")
        sim._emit("attempt_ended", task.task_id, {
            "attempt_id": probe_id, "status": "pending", "ended_ns": sq.now,
            "decision_ids": [], "sim_claim": "closed", "sim_claim_label": "sim_attempt",
            "artifact_hash": att.artifact_hash, "service_ns": 0, "planning_ns": 0,
            "cold_ns": 0, "hot_ns": 0,
        }, (probe_id,))
        probe.update(attempt_id=probe_id, join_after_ns=sq.now-task.arrival.arrival_ns,
                     committed_on_join=key in sq.finished_jobs, task_closed_on_join=task.closed,
                     visible_ids=sq.index.snapshot(sq.now).evidence_ids)
        if mode == "completed":
            probe["mismatch_refusals"] = {}
            for field, value in (("theorem_fingerprint", "0"*64), ("env_fingerprint", "0"*64),
                                 ("tactic_text", artifact.tactic_text + " ")):
                changed = replace(artifact, **{field: value})
                digest = changed.artifact_hash()
                different_key = f"{digest}:{changed.theorem_fingerprint}"
                if different_key in sq.finished_jobs:
                    raise ValueError("mismatched artifact hit a committed job")
                try:
                    sim._submit_task_job(att, task, changed, digest)
                except ValueError as exc:
                    if "no matched accepted native artifact" not in str(exc):
                        raise
                    probe["mismatch_refusals"][field] = str(exc)
                else:
                    raise ValueError("mismatched artifact admitted to measured queue")
        submit(sim, att, task, artifact, artifact.artifact_hash())
        if mode == "unsubscribe":
            if not sq.vpool.unsubscribe(key, probe_id, now_ns=sq.now):
                raise ValueError("probe was not subscribed")
            att.set("cancelled")
            sim._write_attempt(att)

    with late.extended_window(), patch.object(replay.Simulator, "_on_job_started", start), \
            patch.object(replay.Simulator, "_handle", dispatch):
        row = queue.run(root, archive, arm, measured, records, queue.race.CUTOFF_NS, "historical")
    for field in late.PAIRED_FIELDS:
        actual = row[field]
        if field == "matched_history":
            actual = [m for m in actual if m["attempt"] == 1]
        if actual != baseline[field]:
            raise ValueError(f"original replay changed on {field}")

    pair, = json.loads((root / "pair.json").read_text()).values()
    rebuilt = replay.replay_log(root / pair["run"], repo_root=root)
    if not rebuilt["ok"]:
        raise ValueError(f"unreplayable subscriber probe: {rebuilt['violations']}")
    def target_rows(name):
        return [r for r in queue.read_jsonl(root / pair["run"] / (name + ".jsonl"))
                if (r.get("seq_id"), r.get("task_id")) == (queue.SEQ, queue.TARGET)]

    events = target_rows("events")
    starts = [e for e in events if e["type"] == "validation_started"]
    finishes = [e for e in events if e["type"] == "validation_finished"]
    certificate, = {e["payload"]["certificate_id"] for e in finishes}
    probe["certificate_index_visible_on_join"] = certificate in probe.pop("visible_ids")
    origin = pair["arrival"]["arrival_ns"]
    deliveries = [dict(attempt_id=f["attempt_id"], certificate=f["evidence_id"],
                       at_ns=f["checked_ns"]-origin, service_ns=f["service_ns"],
                       label=f["evidence_label"], writeback=f["writeback"])
                  for f in target_rows("feedback") if f["stage"] == "validation"]
    return dict(probe=probe, native_hash=row["native_hash"], starts=[e["event_id"] for e in starts],
                finishes=[e["event_id"] for e in finishes], service_ns=sum(e["payload"]["service_ns"] for e in finishes),
                deliveries=deliveries, unsubscribed=row["unsubscribed"], original_window=baseline["original_window"],
                observation_end_ns=row["observation_end_ns"], outcome=row["outcome"])


def measure(root, archive):
    root.mkdir(parents=True, exist_ok=False)
    source = queue.race.ARCHIVE
    records = queue.audit(archive)["records"]
    baseline = json.loads(source.with_name("heldout_late_verification.json").read_text())
    report = {}
    for arm, filename in (("A2", "heldout_a2_cpu.json"), ("A3", "heldout_available_cpu.json")):
        measured = json.loads(source.with_name(filename).read_text())
        report[arm] = {mode: run(root / (arm + mode), archive, arm, measured, records, baseline[arm], mode)
                       for mode in ("running", "completed", "unsubscribe")}
    queue.save(root / "report.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.archive)
