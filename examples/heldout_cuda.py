"""Measure the two frozen held-out first requests on one CUDA device."""
import argparse
import json
from itertools import permutations
from pathlib import Path

from examples.heldout_a2_request import capture
from examples.heldout_available_request import check
from examples.heldout_layout_cpu import cell
from examples.heldout_layout_request import ROOT, reconstruct
from examples.retraction_latency import ARCHIVE, SHA256
from rsi import backend, physical


LABELS = ("B0", "B1", "B0-twin")
REFERENCES = {"A2": "heldout_a2_cpu.json", "A3": "heldout_available_cpu.json"}


def measure(root, pin):
    root.mkdir(parents=True, exist_ok=False)
    tokenizer = Path(json.loads(pin.read_text())["model_dir"]) / "tokenizer.json"
    inputs = {"A2": capture(root / "native-a2", tokenizer)}
    request, deps, _ = reconstruct(tokenizer, "available")
    inputs["A3"] = (request, deps, check(tokenizer))
    refs = {arm: json.loads(ARCHIVE.with_name(name).read_text()) for arm, name in REFERENCES.items()}
    for arm, (_, _, metadata) in inputs.items():
        if metadata != refs[arm]["request"]:
            raise ValueError(f"{arm} first request differs from its archived checkpoint")

    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cuda", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    arms = {arm: {"request": metadata, "trials": []} for arm, (_, _, metadata) in inputs.items()}
    try:
        model.start()
        record = model.model_record()
        if any(record != ref["model"]["model"] for ref in refs.values()):
            raise ValueError("model bytes differ from the held-out CPU controls")
        report = dict(archive_sha256=SHA256, model=record, stack=model.stack_record(),
                      device=model.inventory(), setup=model.setup_record(), arms=arms,
                      protocol="Frozen first requests. Three discarded warmups per arm, then all six "
                               "layout orders. Arms alternate the first position across blocks. "
                               "One warm model, fresh dependency state per cell including B0-twin. "
                               "Host timings end after selection. Serial total includes prefetch. "
                               "Transfer counters include prefetch and decision. Peaks include weights.")
        engine = model.engine()
        for request, deps, metadata in inputs.values():
            for label in LABELS:
                cell(engine, label, request, deps, metadata["menu"])
        for block, order in enumerate(permutations(LABELS)):
            for arm in (("A2", "A3") if block % 2 == 0 else ("A3", "A2")):
                request, deps, metadata = inputs[arm]
                for label in order:
                    engine.reset_peaks()
                    before = engine.counters()
                    trial = cell(engine, label, request, deps, metadata["menu"])
                    trial.update(block=block, counters={key: value - before[key]
                                 for key, value in engine.counters().items()},
                                 peak_allocated_bytes=engine.memory()["allocated_peak_bytes"])
                    arms[arm]["trials"].append(trial)
    finally:
        closed = model.close()
    if not closed["model_files_unchanged"]:
        raise ValueError("model files changed during measurement")
    report["model_files_unchanged"] = True
    (root / "heldout_cuda.json").write_bytes((json.dumps(report, indent=2) + "\n").encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="fresh output directory")
    parser.add_argument("pin", type=Path, help="three-file held-out model pin")
    args = parser.parse_args()
    measure(args.root.resolve(), args.pin)
