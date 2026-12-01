"""Score the current menu at each decision of one target task from a fixed pivot.

python -X utf8 -B examples/live_scored_pair.py DECISION_ID NEW_DIR --backend toy
For local pinned weights, use --backend torch --model-config PIN --device cuda.
The two arms differ only in whether macros can be selected from the pivot on.
The library prompt stays visible. All task execution and deadlines are simulated.
completed_steps records the graph operations when a segment finishes, including
inapplicable operations. A decision without a segment completion retains null.
"""
import argparse
from fractions import Fraction
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from examples.macro_menu_control import snapshot
from rsi import backend, executor, physical, replay, router, schema, theorem, workload


def score(engine_backend, limits, menu, spec, ctx, options, decision_id):
    encode = engine_backend.encode
    env = tuple(engine_backend.prepend_ids()) + tuple(encode(workload.preamble_text(menu)))
    lib = tuple(encode(workload.library_text(ctx.macros)))
    task = tuple(encode(workload.task_text(spec, ctx.state_kind)))
    candidates = tuple(tuple(encode(workload.candidate_text(opt.steps, menu))) for opt in options)
    longest = max(map(len, candidates))
    positions = engine_backend.max_positions()
    if (len(env) + len(lib) > limits["max_prefix_tokens"] or len(task) > limits["max_task_tokens"]
            or len(candidates) > limits["max_candidates"] or longest > limits["max_candidate_tokens"]
            or (positions is not None and len(env) + len(lib) + len(task) + longest > positions)):
        raise workload.CeilingExceeded("live scoring request exceeds the configured token budget")
    env_key = workload.ids_key(env)
    lib_key = workload.ids_key(env + lib)
    deps = {env_key: backend.DependencyInput(env_key, "env", None, env),
            lib_key: backend.DependencyInput(lib_key, "lib", env_key, lib)}
    request = backend.DecisionInput(decision_id, env_key, lib_key, task, candidates)
    bits = executor.reference_bits(engine_backend.engine(), request, deps)
    return workload.select(bits), schema.sha256_hex([env_key, lib_key, list(task), candidates])


def run_pair(pivot, out, kind, device="cuda", pin=None):
    if kind == "torch" and pin is None:
        raise ValueError("torch requires a local model pin")
    config = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend(kind, device=device, model_config=pin, repo_root=ROOT,
                                 execution=config["execution"], budget=config["budget"], toy=config["toy"])
    store = theorem.FixtureStore(ROOT / "fixtures")
    out.mkdir(parents=True, exist_ok=False)
    arms = {}
    try:
        model.start()
        for label in ("available", "base_only"):
            log = {}
            active = None

            class ScoredRouter(router.GrowLibraryRouter):
                def choose(self, ctx):
                    nonlocal active
                    key = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id,
                                           ctx.attempt_no, ctx.step_index)
                    task_key = (ctx.seq_id, ctx.view.task_id)
                    if key == pivot:
                        active = task_key
                    if task_key != active:
                        return super().choose(ctx)
                    self._check_ctx(ctx)
                    if ctx.view.phase == "eval":
                        self.freeze()
                    options, excluded, read = self._options(ctx)
                    if label == "base_only":
                        options = [o for o in options if o.macro is None]
                    if not options:
                        return self._stop(ctx, excluded, read)
                    result, digest = score(model, config["workload"], self.menu,
                                           store.spec(ctx.view.task_id), ctx, options, key)
                    selected = options[result.choice_index]
                    log[key] = {"decision_id": key, "state_kind": ctx.state_kind,
                                "attempt_no": ctx.attempt_no, "step_index": ctx.step_index,
                                "input_digest": digest, "bits_digest": result.bits_sha256,
                                "menu": [o.option_id for o in options], "chosen": selected.option_id,
                                "means": [str(x) for x in result.means], "completed_steps": None}
                    probs = {o.option_id: Fraction(int(o is selected)) for o in options}
                    return self._choice(ctx, options, selected, excluded, probs, "live_score", read)

            def make_router(arm, *args, **kwargs):
                if arm != "A3":
                    raise ValueError("expected A3")
                return ScoredRouter(*args, **kwargs)

            def record_segment(decision_id, segment):
                if decision_id in log:
                    log[decision_id]["completed_steps"] = [
                        {"action_id": step.action_id, "binding": dict(step.binding),
                         "before_kind": before, "after_kind": result.kind,
                         "applied": result.applied, "reason": result.reason}
                        for step, result, before in segment]

            deps = replay.SimDeps.default()
            deps.on_segment_complete = record_segment
            deps.router = SimpleNamespace(make_router=make_router, DecisionContext=router.DecisionContext)
            run = replay.run_arm(ROOT / config["logic"]["config"], "A3", repo_root=ROOT,
                                 seed_set=config["logic"]["seed_set"], runs_root=out / label, deps=deps)
            if next(iter(log), None) != pivot:
                raise ValueError("pivot must be a scored action decision in both arms")
            arms[label] = dict(snapshot(run, pivot), scored=list(log.values()),
                               manifest_hash=run.manifest_hash)
        model_record = model.model_record()
        stack = model.stack_record()
    finally:
        closed = model.close()
    if not closed["model_files_unchanged"]:
        raise ValueError("model files changed during experiment")
    a, b = arms["available"], arms["base_only"]
    if (a["preceding_decisions_hash"] != b["preceding_decisions_hash"]
            or a["manifest_hash"] != b["manifest_hash"]
            or any(a["pivot"][k] != b["pivot"][k] for k in
                   ("decision_ns", "budget_remaining_ns", "library_version", "state_kind"))):
        raise ValueError("pre-pivot state mismatch")
    report = {"protocol": "live-scored-menu/2", "pivot": pivot, "backend": model.kind,
              "model": model_record, "stack": stack, "logic_evidence": "sim_check",
              "scoring_rule": config["workload"]["scoring_rule"], "arms": arms}
    (out / "live-pair.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n",
                                       encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pivot")
    parser.add_argument("output", type=Path)
    parser.add_argument("--backend", required=True, choices=["toy", "torch"])
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cuda")
    args = parser.parse_args()
    run_pair(args.pivot, args.output, args.backend, args.device, args.model_config)
    print(args.output / "live-pair.json")
