"""Compare one completed-score reuse with fresh on-demand CUDA scoring."""
import argparse
from itertools import permutations
import json
from pathlib import Path
from time import perf_counter_ns

from examples.heldout_cuda_grouped import cuda_reference
from examples.heldout_layout_request import ROOT
from examples.score_reuse_inputs import live_key, load
from rsi import backend, executor, physical, resource, schema, workload


MODES = ("uncached", "cached", "uncached-twin")


class ScoreSlot:
    """One completed score tensor on the host, private to a single request pair."""

    def __init__(self):
        self.entry = None

    def lookup(self, key, now_ns):
        if self.entry is None:
            return None
        stored_key, words, published_ns = self.entry
        return words if stored_key == key and published_ns < now_ns else None

    def publish(self, key, words, completed_ns=None):
        frozen = tuple(tuple(candidate) for candidate in words)
        published_ns = perf_counter_ns() if completed_ns is None else completed_ns
        self.entry = (key, frozen, published_ns)
        return published_ns


def measure_one(engine, member, req, deps, identity, slot, origin):
    engine.reset_peaks()
    before = engine.counters()
    start = perf_counter_ns()
    key = live_key(req, deps, member, *identity, "serial")
    key_end = perf_counter_ns()
    words = slot.lookup(key, key_end) if slot is not None else None
    lookup_end = perf_counter_ns()
    hit = words is not None
    device_span = None
    if not hit:
        runner = executor.LayoutExecutor(engine, resource.layout_named("on_demand"), deps)
        runner.reset()
        try:
            chunk = runner.decide(req)
            words, device_span = chunk.logprob_bits, chunk.device_span_ns
        finally:
            runner.release()
    selection_start = perf_counter_ns()
    result = workload.select(words)
    chosen = member["menu"][result.choice_index]
    selection_end = perf_counter_ns()
    published = slot.publish(key, words) if slot is not None and not hit else None
    end = perf_counter_ns()
    row = dict(request_id=req.request_id, key=key, cache_hit=hit, chosen=chosen, ranking=list(result.ranking),
               means=[str(mean) for mean in result.means], bits_sha256=result.bits_sha256,
               decision_device_ns=device_span, key_ns=key_end-start, lookup_ns=lookup_end-key_end,
               score_path_ns=selection_start-lookup_end, selection_ns=selection_end-selection_start,
               lookup_after_start_ns=key_end-start, published_after_start_ns=None if published is None else published-start,
               host_start_offset_ns=start-origin, host_end_offset_ns=end-origin, wall_ns=end-start,
               counters={k: v-before[k] for k, v in engine.counters().items()},
               peak_allocated_bytes=engine.memory()["allocated_peak_bytes"])
    return row, words


def measure_pair(engine, manifest, pair, identity, mode, scores):
    slot = ScoreSlot() if mode == "cached" else None
    origin = perf_counter_ns()
    rows = []
    for role in ("source", "target"):
        req, deps = pair[role]
        row, words = measure_one(engine, manifest[role], req, deps, identity, slot, origin)
        row["role"] = role
        rows.append(row)
        if scores.setdefault(row["bits_sha256"], words) != words:
            raise ValueError("score digest collision")
    source, target = rows
    gap = manifest["target"]["decision_ns"] - manifest["source"]["decision_ns"]
    ready = source["published_after_start_ns"] if slot is not None else source["wall_ns"]
    return dict(requests=rows, mode=mode, sum_request_wall_ns=source["wall_ns"]+target["wall_ns"],
                source_ready_elapsed_ns=ready, source_ready_before_target=ready < gap,
                source_completed_before_target=source["wall_ns"] < gap,
                measured_pair_wall_ns=target["host_end_offset_ns"]-source["host_start_offset_ns"],
                measured_target_start_after_source_start_ns=target["host_start_offset_ns"]-source["host_start_offset_ns"])


def measure(pin, source_session):
    tokenizer = Path(json.loads(pin.read_bytes())["model_dir"]) / "tokenizer.json"
    manifest, pair = load(source_session, tokenizer)
    source, target = manifest["source"], manifest["target"]
    gap = target["decision_ns"] - source["decision_ns"]
    if gap <= 0:
        raise ValueError("target must follow the source in native decision time")
    ref = cuda_reference()
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cuda", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    report = dict(input_manifest_sha256=schema.sha256_hex(manifest), source_native_decision_ns=source["decision_ns"],
                  target_native_decision_ns=target["decision_ns"], native_gap_ns=gap, scores={}, blocks=[],
                  protocol="One warm model, on-demand serial scoring and fresh dependency state for each miss. "
                           "All modes recompute the whole key. Only cached mode has a private one-entry host slot; "
                           "a hit repeats host selection. Source selection precedes publication. "
                           "One discarded pair per mode, then all six orders. "
                           "Host wall time includes key construction, scoring or lookup, selection and publication. "
                           "Peak allocator queries and evidence serialization are outside each timed request. "
                           "The target runs after the source returns. The native-gap comparison uses the source "
                           "publication time for cached mode and the source completion for uncached controls. "
                           "It does not apply the target action or run the native scheduler.")
    try:
        model.start()
        hardware = model.inventory()
        identity = model.model_record(), model.stack_record(), hardware["devices"]
        if identity != (ref["model"], ref["stack"], ref["device"]["devices"]):
            raise ValueError("model, stack or device differs from the frozen CUDA reference")
        report.update(model=identity[0], stack=identity[1], device=hardware)
        import torch
        with torch.cuda.device(cfg["execution"]["device_index"]):
            engine = model.engine()
            for mode in MODES:
                measure_pair(engine, manifest, pair, identity, mode, {})
            for block, order in enumerate(permutations(MODES)):
                for position, mode in enumerate(order):
                    record = measure_pair(engine, manifest, pair, identity, mode, report["scores"])
                    record.update(block=block, position=position)
                    report["blocks"].append(record)
    finally:
        closed = model.close()
    report["model_files_unchanged"] = closed["model_files_unchanged"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=Path)
    parser.add_argument("output", type=Path, help="fresh measurement JSON file")
    parser.add_argument("--source-session", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output file already exists")
    report = measure(args.pin, args.source_session)
    with args.output.open("x", encoding="utf-8", newline="\n") as dest:
        json.dump(report, dest, indent=2)
        dest.write("\n")
    raise SystemExit(int(not report["model_files_unchanged"]))
