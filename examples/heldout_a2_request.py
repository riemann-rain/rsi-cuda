"""Capture the first native fixed-menu A2 request and compare both A3 inputs."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from examples.heldout_layout_request import ROOT, reconstruct
from examples.heldout_retraction import pair
from examples.neural_retraction import request_inputs
from examples.retraction_latency import ARCHIVE
from rsi import manifest, physical, replay, router, schema, theorem


def capture(root, tokenizer_path):
    from tokenizers import Tokenizer

    controls = {arm: reconstruct(tokenizer_path, arm) for arm in ("masked", "available")}
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    encoder = SimpleNamespace(encode=lambda text: tokenizer.encode(text, add_special_tokens=False).ids,
                              prepend_ids=lambda: (), max_positions=lambda: None)
    pair.prepare(root)
    pair.add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    store = theorem.FixtureStore(root / "fixtures")
    limits = physical.load_physical_config(ROOT / "configs/physical.json")["workload"]
    native = router.OnlineFixedMenuRouter.choose
    first = []

    def observe(policy, ctx):
        choice = native(policy, ctx)
        if not first and (ctx.seq_id, ctx.view.task_id, ctx.view.phase) == (pair.SEQ, pair.TARGET, "eval"):
            options, _, _ = policy._options(ctx)
            key = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id, ctx.attempt_no, ctx.step_index)
            req, deps, digest = request_inputs(encoder, limits, policy.menu, store.spec(pair.TARGET), ctx, options, key)
            first.append((req, deps, dict(input_digest=digest, request_id=key, menu=[o.option_id for o in options],
                                          decision_ns=ctx.now_ns, budget_remaining_ns=ctx.budget_remaining_ns,
                                          library_version=ctx.library.index_version, macro_ids=[m["macro_id"] for m in ctx.macros],
                                          native_choice=choice.chosen)))
        return choice

    with patch.object(router.OnlineFixedMenuRouter, "choose", observe):
        run = replay.run_arm(config, "A2", repo_root=root, seed_set="fixed", runs_root=root / "runs")
    (req, deps, report), = first
    events = [r for r in pair.read_jsonl(run.run_dir / "events.jsonl") if r["seq_id"] == pair.SEQ]
    arrival, = [r for r in events if r["type"] == "task_arrived" and r["task_id"] == pair.TARGET]
    prefix = [r for r in events if r["event_seq"] < arrival["event_seq"]]
    with ZipFile(ARCHIVE) as z:
        a3 = json.loads(z.read("pair.json"))["masked"]
    d = next(d for d in a3["decisions"] if d["attempt_id"])
    if (arrival["payload"], report["decision_ns"], report["budget_remaining_ns"]) != (
            a3["arrival"], d["decision_ns"], d["budget_remaining_ns"]):
        raise ValueError("A2 target arrival or decision budget differs")
    report.update(prefix_sha256=schema.sha256_hex(prefix), env_key=req.env_key, lib_key=req.lib_key,
                  segment_lengths=[len(deps[req.env_key].ids), len(deps[req.lib_key].ids), len(req.task_ids)],
                  candidate_lengths=[len(ids) for ids in req.candidate_ids], comparisons={})
    for arm, (other, other_deps, info) in controls.items():
        report["comparisons"][arm] = dict(env_equal=deps[req.env_key].ids == other_deps[other.env_key].ids,
                                          lib_equal=deps[req.lib_key].ids == other_deps[other.lib_key].ids,
                                          task_equal=req.task_ids == other.task_ids,
                                          candidates_equal=req.candidate_ids == other.candidate_ids,
                                          menu_equal=report["menu"] == info["menu"],
                                          digest_equal=report["input_digest"] == info["input_digest"])
    (root / "request.json").write_text(json.dumps(report, indent=2) + "\n")
    return req, deps, report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("tokenizer", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.root.resolve(), args.tokenizer)[2], indent=2))
