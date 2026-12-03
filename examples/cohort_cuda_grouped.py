"""Measure one fresh member of the frozen CUDA top-two cohort."""
import argparse
import json
from pathlib import Path

from examples.cohort_cuda_inputs import load_hardware_inputs
from examples.competitive_cuda_grouped import compare_history
from examples.competitive_cuda_request import INPUT as MEASURED_INPUT
from examples.heldout_cuda_grouped import cuda_reference, measure_request


def measure(pin, digest_prefix, session):
    tokenizer = Path(json.loads(pin.read_bytes())["model_dir"]) / "tokenizer.json"
    manifest, inputs = load_hardware_inputs(session, tokenizer)
    matches = [group for group in manifest["groups"] if group["input_digest"].startswith(digest_prefix)]
    if not digest_prefix or len(matches) != 1:
        raise ValueError("input digest prefix must identify exactly one cohort member")
    group, = matches
    digest = group["input_digest"]
    if digest == MEASURED_INPUT:
        raise ValueError("reuse the existing competitive_cuda_grouped.json measurement for this input")
    request, deps = inputs[digest]
    first = group["occurrences"][0]
    metadata = dict(input_digest=digest, request_id=request.request_id, menu=group["menu"],
                    candidate_tokens=[len(ids) for ids in request.candidate_ids],
                    env_tokens=len(deps[request.env_key].ids), library_tokens=len(deps[request.lib_key].ids),
                    task_tokens=len(request.task_ids))
    report = measure_request(pin, cuda_reference(), request, deps, metadata,
                             first["logprob_bits_sha256"], first["choice_id"])
    histories = {}
    for occurrence in group["occurrences"]:
        comparisons, reproduced = compare_history(report, occurrence)
        histories[occurrence["request_id"]] = dict(comparisons=comparisons, serial_reproduced=reproduced)
    report.update(cohort_sha256=manifest["full_manifest_sha256"], historical_session_id=manifest["session_id"],
                  occurrences=group["occurrences"], history_by_request=histories,
                  historical_serial_reproduced=all(entry["serial_reproduced"] for entry in histories.values()))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=Path)
    parser.add_argument("digest_prefix", help="unique prefix of the frozen full-token digest")
    parser.add_argument("output", type=Path, help="fresh measurement JSON file")
    parser.add_argument("--source-session", required=True, type=Path, help="verified local historical session")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output file already exists")
    report = measure(args.pin, args.digest_prefix, args.source_session)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    raise SystemExit(int(not report["model_files_unchanged"]))
