"""Run the preregistered task-local rejection filter before native A2/A3 selection."""
import argparse
from contextlib import contextmanager, nullcontext
from functools import partial
import json
from pathlib import Path
from unittest.mock import patch

from examples import heldout_late_verification as late
from examples.heldout_late_verification import queue
from rsi import replay, schema


def prior_rejection(sim, ctx, option):
    if ctx.step_index:
        return None
    return matched_base_rejection(sim, ctx, option)


def matched_base_rejection(sim, ctx, option):
    if ctx.view.phase != "eval" or option.macro is not None or len(option.steps) != 1:
        return None
    # Predict only the identity of this bound one-step candidate, without
    # executing it or looking up any future result of the current attempt.
    candidate = schema.Artifact(task_id=ctx.view.task_id, theorem_fingerprint=ctx.view.theorem_fingerprint,
                                env_fingerprint=sim.env, steps=tuple(s.to_dict() for s in option.steps),
                                tactic_text=sim.menu.render_steps(option.steps), used_macro_id=None)
    digest = candidate.artifact_hash()
    prior = next((f for f in reversed(sim.sq.feedback)
                  if f.seq_id == ctx.seq_id and f.task_id == candidate.task_id
                  and f.effective_ns < ctx.now_ns and not f.writeback and f.status == "kernel_reject"
                  and sim.sq.attempts[f.attempt_id].artifact_hash == digest), None)
    if prior is None:
        return None
    key = f"{digest}:{candidate.theorem_fingerprint}"
    completed = sim.sq.finished_jobs.get(key)
    if completed is None:
        return None
    cert, _ = completed
    if (cert is None or cert.reason_code != "forbidden_axiom" or cert.kernel_verdict != "reject"
            or cert.certificate_id != prior.evidence_id or cert.artifact_hash != digest or cert.env_fingerprint != sim.env):
        return None
    return prior


def unchanged(sim, task, att):
    return (att.state == sim._graph(task.task_id).start and not att.applied
            and att.used_macro_id is None)


@contextmanager
def filtered_retries(*, later=False, after_rejection=None):
    decide = replay.Simulator._decide

    def filter_decision(sim, task, att):
        if task.arrival.phase != "eval" or att.attempt_no < 2:
            return decide(sim, task, att)
        if att.decision_ids and not (later and unchanged(sim, task, att)):
            return decide(sim, task, att)
        original = sim.router._options

        def options(ctx):
            menu, excluded, evidence = original(ctx)
            keep = []
            for option in menu:
                prior = matched_base_rejection(sim, ctx, option)
                if prior is None:
                    keep.append(option)
                else:
                    excluded[option.option_id] = "unchanged_goal_rejection" if ctx.step_index else "prior_bound_rejection"
                    evidence.append(prior.event_id)
            if after_rejection is not None and len(keep) < len(menu) and unchanged(sim, task, att):
                return after_rejection(sim, ctx, keep, excluded, evidence)
            return keep, excluded, evidence

        with patch.object(sim.router, "_options", options):
            return decide(sim, task, att)

    with patch.object(replay.Simulator, "_decide", filter_decision):
        yield


@contextmanager
def record_retry_steps(rows):
    complete = replay.Simulator._on_segment

    def observe(sim, attempt_id, token):
        att = sim.sq.attempts[attempt_id]
        if (att.attempt_no > 1 and att.token == token and att.status == "running" and not att.stop_pending
                and sim.sq.tasks[att.task_id].arrival.phase == "eval"):
            for step, outcome, before in att.segment:
                rows.append(dict(sequence=sim.sq.seq_id, task=att.task_id, attempt=attempt_id,
                                 decision=att.decision_ids[-1], step=step.to_dict(), at_ns=sim.sq.now,
                                 before=before, after=outcome.kind, applied=outcome.applied))
        return complete(sim, attempt_id, token)

    with patch.object(replay.Simulator, "_on_segment", observe):
        yield


def run(root, archive, baseline, *, later=False, after_rejection=None):
    root.mkdir(parents=True, exist_ok=False)
    records = queue.audit(archive)["records"]
    result = {}
    for arm, filename in (("A2", "heldout_a2_cpu.json"), ("A3", "heldout_available_cpu.json")):
        measured = json.loads(queue.race.ARCHIVE.with_name(filename).read_text())
        steps = []
        with record_retry_steps(steps) if later else nullcontext(), late.extended_window(), filtered_retries(later=later, after_rejection=after_rejection), patch.object(
                queue.race, "match", partial(queue.race.match, paired_baseline=baseline / arm)):
            result[arm] = queue.run(root / arm, archive, arm, measured, records, queue.race.CUTOFF_NS, "historical")
        if later:
            queue.save(root / arm / "retry_steps.json", steps)
    queue.save(root / "report.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--unchanged-goal", action="store_true", help="also filter eligible later retry decisions")
    args = parser.parse_args()
    run(args.root.resolve(), args.archive, args.baseline, later=args.unchanged_goal)
