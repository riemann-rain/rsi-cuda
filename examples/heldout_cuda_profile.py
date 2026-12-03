"""Profile the candidate group on the archived A3 B1 first request."""
import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from examples.heldout_layout_cpu import cell
from examples.heldout_layout_request import ROOT, reconstruct
from examples.retraction_latency import ARCHIVE, SHA256
from rsi import backend, executor, physical


CUDA_REF_SHA = "e4c96634c8bc44627e51ce7e6e79415ca37f0190e357925fc9b36b973d569bd8"


def matches_bits(bits, reference):
    return [list(candidate) for candidate in bits] == reference


def trial(engine, request, deps, menu, profiled):
    # cell() constructs a new runner for each trial and measures through host choice.
    # On CUDA the existing decision interval is recorded after H2D and through join.
    spans, marks = [], []
    calls = 0
    native_decide, native_score = executor.LayoutExecutor.decide, engine.score

    def decide(runner, req):
        chunk = native_decide(runner, req)
        spans.append(chunk.device_span_ns)
        return chunk

    def score(*args):
        nonlocal calls
        if calls == 0:
            marks.append(engine.mark())
        result = native_score(*args)
        calls += 1
        if calls == len(request.candidate_ids):
            marks.append(engine.mark())
        return result

    with ExitStack() as scope:
        scope.enter_context(patch.object(executor.LayoutExecutor, "decide", decide))
        if profiled:
            scope.enter_context(patch.object(engine, "score", score))
        row = cell(engine, "B1", request, deps, menu)
    decision, = spans
    if not isinstance(decision, int) or decision <= 0:
        raise ValueError("decision has no valid CUDA event span")
    row.update(profiled=profiled, decision_device_ns=decision)
    if profiled:
        if calls != len(request.candidate_ids) or len(marks) != 2:
            raise ValueError("candidate count or event boundaries changed")
        # Existing blocking readback at the end of decide() completed both events.
        group = engine.span_ns(*marks)
        if group is None or not 0 < group <= decision:
            raise ValueError("candidate event span outside the decision event span")
        row.update(score_calls=calls, candidate_group_device_ns=group)
    return row


def measure(pin):
    raw = ARCHIVE.with_name("heldout_cuda.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != CUDA_REF_SHA:
        raise ValueError("CUDA reference digest differs from the pinned digest")
    ref = json.loads(raw)
    if ref["archive_sha256"] != SHA256:
        raise ValueError("wrong held-out archive pin")
    arm = ref["arms"]["A3"]
    tokenizer = Path(json.loads(pin.read_text())["model_dir"]) / "tokenizer.json"
    req, deps, metadata = reconstruct(tokenizer, "available")  # checks entire ZIP and tokenizer
    if any(arm["request"][key] != value for key, value in metadata.items()):
        raise ValueError("reconstructed A3 input differs from the archived request")
    controls = [r for r in arm["trials"] if r["label"] == "B1"]
    if len(controls) != 6 or any(r["bits"] != controls[0]["bits"] for r in controls):
        raise ValueError("CUDA reference needs six consistent B1 controls")
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cuda", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    report = dict(cuda_reference_sha256=CUDA_REF_SHA, archive_sha256=SHA256,
                  request=metadata, rows=[], protocol="B1 only, fresh retained state each trial. "
                  "One plain and one instrumented discarded warmup. Alternating order in three pairs. "
                  "Both variants capture the existing decision span after H2D through join. "
                  "Instrumented rows add two events around all score calls with no inner sync. "
                  "Stream spans include launch gaps and instrumentation overhead; host path ends after selection.")
    try:
        model.start()
        import torch
        if model.model_record() != ref["model"] or model.stack_record() != ref["stack"]:
            raise ValueError("model or stack differs from the archived CUDA control")
        engine = model.engine()
        report.update(model=model.model_record(), stack=model.stack_record(), device=model.inventory())
        with torch.cuda.device(cfg["execution"]["device_index"]):
            for pair, order in enumerate(((False, True), (False, True), (True, False), (False, True))):
                for position, detailed in enumerate(order):
                    row = trial(engine, req, deps, metadata["menu"], detailed)
                    row.update(pair=pair, position=position, warmup=(pair == 0),
                               matches_reference_bits=matches_bits(row["bits"], controls[0]["bits"]),
                               matches_reference_winner=(row["chosen"] == controls[0]["chosen"]))
                    report["rows"].append(row)
    finally:
        closed = model.close()
    report["model_files_unchanged"] = closed["model_files_unchanged"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=Path)
    parser.add_argument("output", type=Path, help="fresh JSON file")
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8", newline="\n") as dest:
        report = measure(args.pin)
        json.dump(report, dest, indent=2)
        dest.write("\n")
    raise SystemExit(int(not (report["model_files_unchanged"] and all(
        r["matches_reference_bits"] and r["matches_reference_winner"] for r in report["rows"]))))
