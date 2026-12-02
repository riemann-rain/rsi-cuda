"""Drive the #18 held-out target with fresh #2 scoring at each decision (CPU only)."""
import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import time
from unittest.mock import patch

from examples.heldout_retraction import pair
from rsi import backend, executor, manifest, physical, router, schema, theorem, workload

ROOT = Path(__file__).resolve().parents[1]


# The menu encoder and scoring rule from #5 (d014cf2).
def request_inputs(engine_backend, limits, menu, spec, ctx, options, decision_id):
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
    return request, deps, schema.sha256_hex([env_key, lib_key, list(task), candidates])


def recover(source, model, label):
    """Read a prior journal, or the eight pre-journal decisions from #20."""
    if source is None:
        return []
    header = source / "scoring-context.json"
    if header.exists():
        previous = json.loads(header.read_text())
        previous.setdefault("prepend_token_ids", [])
        if previous != model:
            raise ValueError("checkpoint scoring context differs")
        journal = source / f"{label}-scores.jsonl"
        if not journal.exists():
            return []
        with journal.open("rb") as stream:
            return [json.loads(line) for line in stream if line.endswith(b"\n")]
    # This one legacy run lost its in-memory scores. Restore only its recorded
    # winners; the historical bit patterns, means and timings are unavailable.
    if schema.sha256_hex(model) != "4d82fedb3a0c3365886d16819a2b5adc69f34c160b1f638e14b6a8d86e6a58b2":
        raise ValueError("legacy checkpoint used the pinned Qwen model")
    decisions, = (source / "available").glob("A3-*/decisions.jsonl")
    rows = [r for r in pair.read_jsonl(decisions) if r["reason_code"] == "live_score"]
    if schema.sha256_hex(rows) != "1a813ab9dae0644be6cda18efe8bb3721c9b172226463b5bf311499780995158":
        raise ValueError("unrecognized legacy decisions")
    if label == "masked":
        return []
    return [dict(decision_id=r["decision_id"], chosen=r["chosen"], menu=r["menu"],
                 legacy_decision=r, input_digest=None, bits_digest=None, means=None,
                 elapsed_ns=None) for r in rows]


def measure(root, kind, model_pin, resume=None):
    pair.prepare(root)
    pair.add_task(root / "fixtures", 1)
    config = root / "configs/independent_train.json"
    manifest.generate_arrivals(config, root, overwrite=True)
    physical_config = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend(kind, device="cpu", model_config=model_pin, repo_root=ROOT,
                                 execution=physical_config["execution"], budget=physical_config["budget"],
                                 toy=physical_config["toy"])
    store = theorem.FixtureStore(root / "fixtures")
    native = router.GrowLibraryRouter.choose
    scores = []
    arms = {}
    restored_counts = {}

    def live(policy, ctx):
        if (ctx.seq_id, ctx.view.task_id, ctx.view.phase) != (pair.SEQ, pair.TARGET, "eval"):
            return native(policy, ctx)
        policy._check_ctx(ctx)
        policy.freeze()
        options, excluded, read = policy._options(ctx)
        if not options:
            return policy._stop(ctx, excluded, read)
        decision_id = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id,
                                       ctx.attempt_no, ctx.step_index)
        start = time.monotonic_ns()
        request, deps, digest = request_inputs(model, physical_config["workload"], policy.menu,
                                               store.spec(pair.TARGET), ctx, options, decision_id)
        menu = [o.option_id for o in options]
        if len(scores) < len(prior):
            row = prior[len(scores)]
            if row["decision_id"] != decision_id or row["menu"] != menu:
                raise ValueError("checkpoint menu or decision differs")
            if "legacy_decision" in row:
                old = row["legacy_decision"]
                if (old["decision_ns"], old["budget_remaining_ns"], old["state_kind"],
                        old["library_version"], old["chosen"]) != (
                        ctx.now_ns, ctx.budget_remaining_ns, ctx.state_kind,
                        ctx.library.index_version, row["chosen"]):
                    raise ValueError("legacy decision context differs")
            elif (row["input_digest"] != digest or len(row["means"]) != len(menu)
                  or menu[max(range(len(menu)), key=lambda i: Fraction(row["means"][i]))] != row["chosen"]):
                raise ValueError("checkpoint decision does not match live request")
            selected = options[menu.index(row["chosen"])]
        else:
            bits = executor.reference_bits(model.engine(), request, deps)
            result = workload.select(bits)
            selected = options[result.choice_index]
            row = dict(decision_id=decision_id, input_digest=digest, bits_digest=result.bits_sha256,
                       menu=menu, means=[str(v) for v in result.means],
                       chosen=selected.option_id, elapsed_ns=time.monotonic_ns() - start)
        journal.write(json.dumps(row) + "\n")
        journal.flush()
        os.fsync(journal.fileno())
        scores.append(row)
        probs = {o.option_id: Fraction(int(o is selected)) for o in options}
        return policy._choice(ctx, options, selected, excluded, probs, "live_score", read)

    try:
        model.start()
        context = dict(backend=kind, model=model.model_record(), stack=model.stack_record(),
                       prepend_token_ids=list(model.prepend_ids()),
                       scoring_rule=physical_config["workload"]["scoring_rule"])
        (root / "scoring-context.json").write_text(json.dumps(context, indent=2) + "\n")
        with patch.object(router.GrowLibraryRouter, "choose", live):
            for label in ("available", "masked"):
                scores.clear()
                prior = recover(resume, context, label)
                restored_counts[label] = len(prior)
                with (root / f"{label}-scores.jsonl").open("x") as journal:
                    arm = pair.run(root, config, label == "masked")
                if len(scores) < len(prior):
                    raise ValueError("checkpoint extends beyond reconstructed target")
                decisions = {d["decision_id"]: d for d in arm["decisions"]}
                for row in prior:
                    if "legacy_decision" in row and row["legacy_decision"] != decisions[row["decision_id"]]:
                        raise ValueError("legacy decision context differs")
                arm["scores"] = list(scores)
                arms[label] = arm
        model_record = model.model_record()
        stack = model.stack_record()
    finally:
        closed = model.close()
    if not closed["model_files_unchanged"]:
        raise ValueError("model files changed")
    for arm in arms.values():
        if arm["prefix_sha256"] != "7a53cdf295a7af51105abab97709ad71e73e1a3098502e70b4ea66fbcd61e3dc":
            raise ValueError("prefix differs from the registered native checkpoint")
        chosen = {d["decision_id"]: d["chosen"] for d in arm["decisions"] if d["reason_code"] == "live_score"}
        if not chosen or chosen != {s["decision_id"]: s["chosen"] for s in arm["scores"]}:
            raise ValueError("scores do not match executed decisions")
    for field in ("library", "arrival"):
        if arms["available"][field] != arms["masked"][field]:
            raise ValueError(f"unmatched {field}")
    (root / "pair.json").write_text(json.dumps(arms, indent=2) + "\n")
    (root / "restored-counts.json").write_text(json.dumps(restored_counts) + "\n")
    (root / "model.json").write_text(json.dumps(dict(backend=kind, model=model_record, stack=stack),
                                                indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--backend", choices=("toy", "torch"), required=True)
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--resume-from", type=Path, help="previous result directory; root must be new")
    args = parser.parse_args()
    if args.backend == "torch" and not args.model_config:
        parser.error("--backend torch requires --model-config")
    measure(args.root.resolve(), args.backend, args.model_config, args.resume_from)
