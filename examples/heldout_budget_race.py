"""Race measured first-score service against the preregistered simulated cutoff."""
import argparse
from fractions import Fraction
import json
from pathlib import Path
from unittest.mock import patch

from examples.heldout_layout_cpu import save
from examples.heldout_retraction import pair
from examples.match_retraction_proofs import match
from examples.retraction_latency import ARCHIVE
from rsi import manifest, replay, schema, workload

CUTOFF_NS = 40_000_000


def run_case(root, arm, request, score, delay, archive, cutoff=CUTOFF_NS):
    pair.prepare(root)
    pair.add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    log = []
    scored = workload.select(score["bits"])
    winner = request["menu"][scored.choice_index]
    if winner != score["chosen"] or scored.bits_sha256 != score["bits_sha256"]:
        raise ValueError("score checkpoint differs")

    class Race(replay.Simulator):
        def _start_attempt(self, att):
            if (self.sq.seq_id, att.task_id) != (pair.SEQ, pair.TARGET) or log:
                return super()._start_attempt(att)
            task = self.sq.tasks[att.task_id]
            ctx = self._decision_context(task, att)
            options, _, _ = self.router._options(ctx)
            key = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id, ctx.attempt_no, ctx.step_index)
            if (key, ctx.library.index_version, [o.option_id for o in options]) != (
                    request["request_id"], request["library_version"], request["menu"]):
                raise ValueError("measured request differs at submission")
            self._mark_running(att)
            att.token += 1
            att.segment_finish = self.sq.prover.occupy(self.sq.now, delay)
            log.append(dict(event="submit", at_ns=self.sq.now, attempt=att.attempt_id, token=att.token))
            # Same priority, FIFO insertion: score completion wins exact ties.
            for kind, dt in (("score", delay), ("cutoff", cutoff)):
                self._push(self.sq.now + dt, replay.PRIORITY_COMPLETION, (kind, att.attempt_id, att.token))

        def _handle(self, item):
            if item[0] not in ("score", "cutoff"):
                return super()._handle(item)
            kind, aid, token = item
            att = self.sq.attempts[aid]
            if att.token != token or att.status != "running":
                log.append(dict(event="stale", kind=kind, at_ns=self.sq.now, status=att.status))
                return
            att.token += 1
            if att.segment_finish > self.sq.now:
                self.sq.prover.release_early(self.sq.now, att.segment_finish)
            att.segment_finish = None
            task = self.sq.tasks[att.task_id]
            ctx = self._decision_context(task, att)
            if kind == "cutoff":
                choice = self.router.choose(ctx)
            else:
                options, excluded, evidence = self.router._options(ctx)
                if (ctx.library.index_version, [o.option_id for o in options]) != (
                        request["library_version"], request["menu"]):
                    raise ValueError("scored menu changed before publication")
                selected, = [o for o in options if o.option_id == winner]
                choice = self.router._choice(ctx, options, selected, excluded,
                                             {o.option_id: Fraction(int(o is selected)) for o in options},
                                             "live_score", evidence)
            log.append(dict(event="publish", source=kind, at_ns=ctx.now_ns, choice=choice.chosen,
                            free_before_launch=self.sq.prover.free_count(ctx.now_ns)))
            if choice.chosen == schema.STOP_ACTION:
                raise ValueError("STOP at arbitration unsupported")
            choice, planning = self._record_choice(task, att, ctx, choice)
            self._launch_first(att, choice, planning)

    with patch.object(replay, "Simulator", Race):
        data = pair.run(root, config, masked=False, arm=arm)
    save(root / "pair.json", {"A2" if arm == "A2" else "available": data})
    matches = match(root, archive, report_unmatched=True)
    published, = [row for row in log if row["event"] == "publish"]
    decisions = [d for d in data["decisions"] if d["attempt_id"]]
    if (decisions[0]["chosen"], decisions[0]["decision_ns"]) != (published["choice"], published["at_ns"]):
        raise ValueError("publication and recorded decision differ")
    return dict(delay_ns=delay, cutoff_ns=cutoff, race=log, wait_ns=published["at_ns"]-log[0]["at_ns"],
                prefix_sha256=data["prefix_sha256"], choices=[d["chosen"] for d in decisions],
                certificates=[d["macro_certificate_id"] for d in decisions if d["used_macro_id"]],
                atomic=data["atomic"], outcome=data["closed"]["outcome"],
                delivery_after_ns=(data["closed"]["c_ns"]-data["arrival"]["arrival_ns"]
                                   if data["closed"]["c_ns"] is not None else None), artifacts=matches)


def measure(root, archive):
    root.mkdir(parents=True, exist_ok=False)
    report = {}
    for arm, file in (("A2", "heldout_a2_cpu.json"), ("A3", "heldout_available_cpu.json")):
        measured = json.loads(ARCHIVE.with_name(file).read_text())
        cold, hot, _ = measured["cells"]
        rows = {}
        for name, cell, delay in (("measured_B0", cold, cold["on_path_ns"]), ("measured_B1", hot, hot["on_path_ns"]),
                                  ("synthetic_before", hot, CUTOFF_NS-1), ("synthetic_tie", hot, CUTOFF_NS),
                                  ("synthetic_after", hot, CUTOFF_NS+1)):
            rows[name] = run_case(root / f"{arm}-{name}", arm, measured["request"], cell, delay, archive)
        report[arm] = rows
    save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.archive)
