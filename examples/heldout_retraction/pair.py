"""Run the preregistered seq_01 native A3 evaluation in two isolated run directories."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

from examples.independent_train.prepare import prepare
from fixtures._gen import generate as G
from rsi import manifest, replay, router, schema
from rsi.events import read_jsonl

TARGET = "ho_retraction_1"
SEQ = "seq_01"


def statement(unit):
    it = f"((fun p : ℤ × ℤ => (p.1 * p.2, {unit}))^[n] (x, y))"
    return "", f"(n : ℕ) (x y : ℤ) : {it}.1 * {it}.2 = x * y"


def add_task(fixtures, unit):
    tid = f"ho_retraction_{unit}"
    row = (tid, "heldout", "fam_retraction", "src_mul_identity", "tpl_retraction",
           "op_inv_closure", "vg_retraction", None, statement, (unit,), "inv", None)
    for rel, body in G.build([row]).items():
        path = fixtures / rel
        if rel == "catalog.json":
            body = json.dumps(json.loads(path.read_text()) + json.loads(body), indent=2) + "\n"
        elif not rel.startswith(("tasks/", "hidden/", "sim/")):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def run(root, config, masked, *, arm="A3"):
    atomic = []
    complete = replay.Simulator._on_segment
    options = router.GrowLibraryRouter._macro_options

    def observe(sim, attempt_id, token):
        attempt = sim.sq.attempts[attempt_id]
        if (sim.sq.seq_id == SEQ and attempt.task_id == TARGET and attempt.token == token
                and attempt.status == "running"):
            for step, result, before in attempt.segment:
                atomic.append(dict(attempt=attempt.attempt_no, decision=attempt.decision_ids[-1],
                                   action=step.action_id, binding=dict(step.binding),
                                   before=before, after=result.kind, applied=result.applied))
        return complete(sim, attempt_id, token)

    def mask(policy, ctx):
        eligible, excluded, read = options(policy, ctx)
        if ctx.seq_id == SEQ and ctx.view.task_id == TARGET and ctx.view.phase == "eval":
            excluded.update({item.option_id: "evaluation_mask" for item in eligible})
            eligible = []
        return eligible, excluded, read

    with ExitStack() as stack:
        stack.enter_context(patch.object(replay.Simulator, "_on_segment", observe))
        if masked:
            stack.enter_context(patch.object(router.GrowLibraryRouter, "_macro_options", mask))
        result = replay.run_arm(config, arm, repo_root=root, seed_set="fixed",
                                runs_root=root / ("masked" if masked else "available"))
    def target_rows(name):
        return [r for r in read_jsonl(result.run_dir / (name + ".jsonl"))
                if r.get("seq_id") == SEQ and r.get("task_id") == TARGET]
    events = target_rows("events")
    arrival, = [e for e in events if e["type"] == "task_arrived"]
    closed, = [e for e in events if e["type"] == "task_closed"]
    prefix = [e for e in read_jsonl(result.run_dir / "events.jsonl")
              if e["seq_id"] == SEQ and e["event_seq"] < arrival["event_seq"]]
    records = [r for r in read_jsonl(result.run_dir / "library.jsonl") if r["seq_id"] == SEQ
               and (r["record_type"] != "index_version" or
                    r["record"]["visible_ns"] <= arrival["recorded_ns"])]
    return dict(prefix_sha256=schema.sha256_hex(prefix), library=records,
                arrival=arrival["payload"], closed=closed["payload"], atomic=atomic,
                decisions=target_rows("decisions"), attempts=target_rows("attempts"),
                run=str(result.run_dir.relative_to(root)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve()
    prepare(root)
    add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    pair = {arm: run(root, config, arm == "masked") for arm in ("available", "masked")}
    for field in ("prefix_sha256", "library", "arrival"):
        if pair["available"][field] != pair["masked"][field]:
            raise ValueError(f"unmatched {field}")
    (root / "pair.json").write_text(json.dumps(pair, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
