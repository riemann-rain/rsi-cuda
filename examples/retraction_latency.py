"""Replay #20's masked CPU score on the serial prover's event clock.

python -X utf8 -B -m examples.retraction_latency NEW_ROOT
"""
import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from examples.heldout_retraction import pair
from rsi import manifest, replay, router, schema

ARCHIVE = Path(__file__).resolve().parent / "results/heldout_qwen_cpu.zip"
SHA256 = "2ccc213c5e10f8624e5483407921607796201da375673dc0975aeb450def10d6"


def scenario(root, archived, delay, *, masked=True, logic_arm="A3", first_winner=None):
    pair.prepare(root)
    pair.add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    records = {d["decision_id"]: d for d in archived["decisions"] if d["attempt_id"]}
    policy_class = {"A2": router.OnlineFixedMenuRouter, "A3": router.GrowLibraryRouter}[logic_arm]
    native = policy_class.choose
    requests = []
    released = []

    def recorded_choice(policy, ctx):
        if (ctx.seq_id, ctx.view.task_id) != (pair.SEQ, pair.TARGET):
            return native(policy, ctx)
        if delay and requests:
            raise ValueError("charged route requested an unmeasured continuation")
        key = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id,
                               ctx.attempt_no, ctx.step_index)
        d = records[key]
        policy._check_ctx(ctx)
        policy.freeze()
        options, excluded, evidence = policy._options(ctx)
        context_evidence = list(evidence)
        if logic_arm == "A2":
            _, _, read = policy.distribution(ctx, options)
            context_evidence.extend(read)
        if ([o.option_id for o in options], excluded, ctx.state_kind, ctx.now_ns,
            ctx.budget_remaining_ns, ctx.library.index_version, sorted(set(context_evidence))) != (
                d["menu"], d["excluded"], d["state_kind"], d["decision_ns"],
                d["budget_remaining_ns"], d["library_version"], d["visible_evidence_ids"]):
            raise ValueError(f"{key}: archived request differs")
        winner = first_winner if first_winner is not None and not requests else d["chosen"]
        chosen, = [o for o in options if o.option_id == winner]
        requests.append(dict(decision_id=key, submitted_ns=ctx.now_ns))
        return policy._choice(ctx, options, chosen, excluded,
                              {o.option_id: Fraction(int(o is chosen)) for o in options},
                              "live_score", evidence)

    class Timed(replay.Simulator):
        def _start_attempt(self, att):
            if not delay or (self.sq.seq_id, att.task_id) != (pair.SEQ, pair.TARGET):
                return super()._start_attempt(att)
            task = self.sq.tasks[att.task_id]
            ctx = self._decision_context(task, att)
            choice = self.router.choose(ctx)
            self._mark_running(att)
            att.token += 1
            att.segment_finish = self.sq.prover.occupy(self.sq.now, delay)
            self._push(att.segment_finish, replay.PRIORITY_COMPLETION,
                       ("score_ready", att.attempt_id, att.token, ctx, choice))

        def _stop_running(self, att, status):
            target = (self.sq.seq_id, att.task_id) == (pair.SEQ, pair.TARGET)
            super()._stop_running(att, status)
            if target:
                released.append(dict(at_ns=self.sq.now, free_slots=self.sq.prover.free_count(self.sq.now)))

        def _handle(self, item):
            if item[0] != "score_ready":
                return super()._handle(item)
            _, aid, token, ctx, choice = item
            att = self.sq.attempts[aid]
            if att.token == token and att.status == "running":
                att.segment_finish = None
                task = self.sq.tasks[att.task_id]
                _, planning = self._record_choice(task, att, ctx, choice)
                self._launch_first(att, choice, planning)

    with patch.object(replay, "Simulator", Timed), patch.object(policy_class, "choose", recorded_choice):
        arm = pair.run(root, config, masked=masked, arm=logic_arm)
    for field in ("prefix_sha256", "arrival", "library"):
        if arm[field] != archived[field]:
            raise ValueError(f"changed initial condition: {field}")
    if not delay:
        for field in ("decisions", "attempts", "atomic", "closed"):
            if arm[field] != archived[field]:
                raise ValueError(f"uncharged replay diverged: {field}")
    start = arm["arrival"]["arrival_ns"]
    decisions = [d for d in arm["decisions"] if d["attempt_id"]]
    ended = arm["attempts"][-1]["ended_ns"]
    events = pair.read_jsonl(root / arm["run"] / "events.jsonl")
    deadline, = [e for e in events if (e["seq_id"], e["task_id"], e["type"]) ==
                 (pair.SEQ, pair.TARGET, "task_deadline")]
    return dict(added_first_score_ns=delay, first_request=requests[0], requests=len(requests),
                first_choice=decisions[0]["chosen"] if decisions else None,
                first_choice_after_ns=decisions[0]["decision_ns"] - start if decisions else None,
                score_slot_ns=min(delay, ended - start), status_at_deadline=deadline["payload"]["status_at_deadline"],
                free_slots_after_stop=released, choices=len(decisions), completed=len(arm["atomic"]),
                applied=sum(step["applied"] for step in arm["atomic"]),
                artifacts=[a["artifact_hash"] for a in arm["attempts"] if a["artifact_hash"]],
                attempts=[a["status"] for a in arm["attempts"]], outcome=arm["closed"]["outcome"],
                closed_after_ns=arm["closed"]["closed_ns"] - start)


def measure(root):
    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise ValueError("wrong #20 archive")
    with ZipFile(ARCHIVE) as z:
        arms = json.loads(z.read("pair.json"))
    masked = arms["masked"]
    first = masked["scores"][0]
    decision = next(d for d in masked["decisions"] if d["attempt_id"])
    if (first["decision_id"], first["menu"], first["chosen"]) != (
            decision["decision_id"], decision["menu"], decision["chosen"]):
        raise ValueError("first timing belongs to another request")
    horizon = decision["budget_remaining_ns"]
    root.mkdir(parents=True, exist_ok=False)
    result = {"mode": "serial measured-latency replay", "archive_sha256": SHA256,
              "available_first_score_ns": arms["available"]["scores"][0]["elapsed_ns"],
              "masked_first_input_digest": first["input_digest"]}
    for name, delay in (("zero", 0), ("measured", first["elapsed_ns"]),
                        ("at_grace", horizon), ("after_grace", horizon + 1)):
        row = scenario(root / name, masked, delay)
        if delay and (row["requests"] != 1 or row["attempts"] != ["timed_out"] or
                      row["choices"] != int(delay == horizon) or row["completed"] or
                      row["artifacts"] or row["closed_after_ns"] != horizon):
            raise ValueError(f"{name}: unexpected completion or timeout")
        result[name] = row
    (root / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(measure(parser.parse_args().root.resolve()), indent=2))
