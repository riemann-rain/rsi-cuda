"""Probe only the first candidate whose archived segmented mean changed."""
import argparse
import json
from pathlib import Path

from examples.heldout_layout_cpu import ROOT, reconstruct, save
from examples.heldout_score_drift import ARCHIVE, audit
from rsi import backend, physical, workload


def measure(root, pin, tokenizer):
    baseline = audit()
    req, deps, info = reconstruct(tokenizer)
    evidence = json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())
    i = info["menu"].index(baseline["first_changed_option"])
    env, lib = deps[req.env_key].ids, deps[req.lib_key].ids
    task, ids = req.task_ids, req.candidate_ids[i]
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cpu", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    root.mkdir(parents=True, exist_ok=False)
    rows = {}
    try:
        model.start()
        if (model.model_record(), model.stack_record()) != (
                evidence["model"]["model"], evidence["model"]["stack"]):
            raise ValueError("model or stack differs")
        engine = model.engine()

        def device(tokens):
            return engine.h2d(engine.host_ids(tokens))

        prompt = tuple(env) + tuple(lib) + tuple(task)
        candidate = device(ids)
        for label, segments in (("reference", ()), ("joined_prompt", (prompt,)),
                                ("env_lib_task", (env, lib, task)), ("reference_twin", ())):
            if segments:
                state = engine.empty_state()
                for j, segment in enumerate(segments):
                    state, last = engine.extend(state, device(segment), want_last=j == len(segments)-1)
                values = engine.score(state, last, candidate)
            else:
                values = engine.reference(device(prompt), candidate)
            bits = list(engine.d2h_bits(values))
            rows[label] = dict(bits=bits, mean=str(workload.select([bits]).means[0]))
            save(root / (label + ".json"), rows[label])
    finally:
        closed = model.close()
    if not closed["model_files_unchanged"]:
        raise ValueError("model files changed")
    pairs = {}
    for a, b in (("reference", "joined_prompt"), ("joined_prompt", "env_lib_task"),
                 ("reference", "env_lib_task"), ("reference", "reference_twin")):
        pairs[f"{a}/{b}"] = [j for j in range(len(ids)) if rows[a]["bits"][j] != rows[b]["bits"][j]]
    report = dict(input_digest=info["input_digest"], option=info["menu"][i], token_ids=ids,
                  rows=rows, mismatching_token_indices=pairs,
                  reference_mean_reproduced=rows["reference"]["mean"] == baseline["candidates"][i]["reference"],
                  segmented_bits_reproduced=rows["env_lib_task"]["bits"] == evidence["cells"][0]["bits"][i],
                  repeat_identical=rows["reference"]["bits"] == rows["reference_twin"]["bits"])
    save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("pin", type=Path)
    parser.add_argument("tokenizer", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.root.resolve(), args.pin, args.tokenizer), indent=2))
