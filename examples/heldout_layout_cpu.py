"""Measure the three preregistered layouts on the frozen first masked request."""
import argparse
import json
from pathlib import Path
from time import perf_counter_ns
from zipfile import ZipFile

from examples.heldout_layout_request import ROOT, reconstruct
from examples.retraction_latency import ARCHIVE, SHA256, scenario
from rsi import backend, executor, physical, resource, workload


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def cell(engine, label, request, deps, menu, *, executor_class=executor.LayoutExecutor,
         include_device_span=False):
    prefetched = label == "B1"
    layout = resource.layout_named("prefetch_deps" if prefetched else "on_demand")
    runner = executor_class(engine, layout, deps)
    runner.reset()
    try:
        start = perf_counter_ns()
        if prefetched:
            runner.prefetch((request.env_key, request.lib_key))
        arrival = perf_counter_ns() if prefetched else start
        chunk = runner.decide(request)
        result = workload.select(chunk.logprob_bits)
        end = perf_counter_ns()
        row = dict(label=label, layout=layout.name, stats=runner.stats(),
                   prefetch_ns=arrival-start, on_path_ns=end-arrival, total_ns=end-start,
                   bits=chunk.logprob_bits, bits_sha256=result.bits_sha256,
                   means=[str(x) for x in result.means], ranking=result.ranking,
                   chosen=menu[result.choice_index])
        if include_device_span:
            row["decision_device_ns"] = chunk.device_span_ns
        return row
    finally:
        runner.release()


def measure_cells(root, pin, request, deps, report, archived):
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cpu", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    root.mkdir(parents=True, exist_ok=False)
    rows = []
    try:
        model.start()
        if model.model_record() != archived["model"] or model.stack_record() != archived["stack"]:
            raise ValueError("model or stack differs from #20")
        for label in ("B0", "B1", "B0-twin"):
            row = cell(model.engine(), label, request, deps, report["menu"])
            rows.append(row)
            save(root / (label + ".json"), row)
    finally:
        closed = model.close()
    if not closed["model_files_unchanged"]:
        raise ValueError("model files changed during measurement")

    return rows


def measure(root, pin, tokenizer):
    request, deps, report = reconstruct(tokenizer)
    with ZipFile(ARCHIVE) as z:
        archived = json.loads(z.read("model.json"))
        arm = json.loads(z.read("pair.json"))["masked"]
    rows = measure_cells(root, pin, request, deps, report, archived)
    for row in rows:
        row["matches_B0_bits"] = row["bits"] == rows[0]["bits"]
        row["matches_reference_bits"] = row["bits_sha256"] == report["reference_bits_digest"]
        row["matches_reference_choice"] = row["chosen"] == report["reference_winner"]
        # The scheduler replays the archived choice. A differing choice cannot be
        # replayed with that driver. Bit divergence is retained even for equal choices.
        row["schedule"] = {}
        if row["matches_reference_choice"]:
            for field in dict.fromkeys((row["on_path_ns"], row["total_ns"])):
                try:
                    result = scenario(root / f"{row['label']}-{field}", arm, field)
                except ValueError as exc:
                    result = {"divergence": str(exc)}
                for name in ("on_path_ns", "total_ns"):
                    if row[name] == field:
                        row["schedule"][name] = result

    output = dict(archive_sha256=SHA256, request=report, model=archived,
                  protocol="One CPU session, fresh retained state each cell; tokenization and model loading excluded. "
                           "Prefetch assumes both dependency keys are known before request arrival. "
                           "Total charges prefetch serially. Both times end after exact host selection.",
                  schedule_scope="Deadline replay with archived first choice if the winner agrees. "
                                 "A reference-bit mismatch limits the comparison to timing and choice.",
                  cells=rows)
    save(root / "report.json", output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("pin", type=Path)
    parser.add_argument("tokenizer", type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.pin, args.tokenizer)
