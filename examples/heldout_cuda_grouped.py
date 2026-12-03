"""Compare serial and equal-length grouped scoring on the frozen A3 B1 request."""
import argparse
import hashlib
from itertools import permutations
import json
from pathlib import Path

from examples.heldout_cuda_profile import CUDA_REF_SHA
from examples.heldout_layout_cpu import cell
from examples.heldout_layout_request import ROOT, reconstruct
from examples.retraction_latency import ARCHIVE, SHA256
from rsi import backend, executor, physical, workload


MODES = ("serial", "grouped", "serial-twin")


class GroupedLayoutExecutor(executor.LayoutExecutor):
    def _score_candidates(self, task_state, last, candidate_views):
        return self.engine.score_group(task_state, last, candidate_views)


def cuda_reference():
    raw = ARCHIVE.with_name("heldout_cuda.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != CUDA_REF_SHA:
        raise ValueError("wrong #56 CUDA measurement")
    ref = json.loads(raw)
    if ref["archive_sha256"] != SHA256 or ref["model_files_unchanged"] is not True:
        raise ValueError("invalid #56 archive or model verification")
    return ref


def frozen_inputs(pin):
    ref = cuda_reference()
    arm = ref["arms"]["A3"]
    tokenizer = Path(json.loads(pin.read_bytes())["model_dir"]) / "tokenizer.json"
    request, deps, meta = reconstruct(tokenizer, "available")
    if any(arm["request"][key] != value for key, value in meta.items()):
        raise ValueError("reconstructed macro-available request differs from #56")
    controls = [row for row in arm["trials"] if row["label"] == "B1"]
    if sorted(row["block"] for row in controls) != list(range(6)):
        raise ValueError("expected one B1 reference per permutation block")
    first = controls[0]
    selected = workload.select(first["bits"])
    if (list(map(len, first["bits"])) != meta["candidate_tokens"] or
            any(row["bits"] != first["bits"] or row["bits_sha256"] != selected.bits_sha256 or
                row["ranking"] != list(selected.ranking) or row["chosen"] != meta["menu"][selected.choice_index]
                for row in controls)):
        raise ValueError("invalid B1 reference scores, ranking or winner")
    return ref, request, deps, first


def trial(engine, request, deps, menu, mode):
    cls = GroupedLayoutExecutor if mode == "grouped" else executor.LayoutExecutor
    engine.reset_peaks()
    before = engine.counters()
    row = cell(engine, "B1", request, deps, menu, executor_class=cls, include_device_span=True)
    row.update(mode=mode, counters={k: v - before[k] for k, v in engine.counters().items()},
               peak_allocated_bytes=engine.memory()["allocated_peak_bytes"])
    return row


def measure_request(pin, ref, request, deps, metadata, reference_digest, reference_winner):
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cuda", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    report = dict(cuda_reference_sha256=CUDA_REF_SHA, request=metadata,
                  reference_B1_bits_sha256=reference_digest, rows=[], scores={},
                  protocol="B1 prefetch for every cell, one warm model, fresh dependency state. "
                           "One discarded warmup per mode followed by all six mode orders. "
                           "Host times end after selection. Every total includes prefetch. "
                           "Decision CUDA events span the computation after H2D through score join. "
                           "Counters include prefetch and decision. Peak allocation includes weights. "
                           "The stack records the serial backend configuration. Each row's mode "
                           "records the scoring path used. The scores table retains all token words.")
    try:
        model.start()
        if model.model_record() != ref["model"] or model.stack_record() != ref["stack"]:
            raise ValueError("model or stack differs from #56")
        hardware = model.inventory()
        if hardware["devices"] != ref["device"]["devices"]:
            raise ValueError("CUDA device differs from #56")
        report.update(model=model.model_record(), stack=model.stack_record(), device=hardware)
        import torch
        with torch.cuda.device(cfg["execution"]["device_index"]):
            engine = model.engine()
            for mode in MODES:
                trial(engine, request, deps, metadata["menu"], mode)
            for block, order in enumerate(permutations(MODES)):
                for position, mode in enumerate(order):
                    row = trial(engine, request, deps, metadata["menu"], mode)
                    words = [list(candidate) for candidate in row.pop("bits")]
                    if list(map(len, words)) != metadata["candidate_tokens"]:
                        raise ValueError("scorer returned the wrong number of token scores")
                    if report["scores"].setdefault(row["bits_sha256"], words) != words:
                        raise ValueError("score digest collision")
                    row.update(block=block, position=position,
                               matches_reference_bits=row["bits_sha256"] == reference_digest,
                               matches_reference_winner=row["chosen"] == reference_winner)
                    report["rows"].append(row)
    finally:
        closed = model.close()
    report["model_files_unchanged"] = closed["model_files_unchanged"]
    return report


def measure(pin):
    ref, request, deps, baseline = frozen_inputs(pin)
    report = measure_request(pin, ref, request, deps, ref["arms"]["A3"]["request"],
                             baseline["bits_sha256"], baseline["chosen"])
    report["archive_sha256"] = SHA256
    return report


def run_cli(measurement, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("pin", type=Path)
    parser.add_argument("output", type=Path, help="fresh measurement JSON file")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output file already exists")
    result = measurement(args.pin)
    with args.output.open("x", encoding="utf-8", newline="\n") as dest:
        json.dump(result, dest, indent=2)
        dest.write("\n")
    raise SystemExit(int(not result["model_files_unchanged"]))


if __name__ == "__main__":
    run_cli(measure, __doc__)
