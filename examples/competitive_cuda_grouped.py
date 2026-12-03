"""Compare serial and grouped CUDA scoring on the archived close-margin request."""
from fractions import Fraction

from examples.competitive_cuda_request import load
from examples.heldout_cuda_grouped import cuda_reference, measure_request, run_cli
from rsi import schema, workload


def measure(pin):
    evidence, request, deps = load()
    ref = cuda_reference()
    history = evidence["historical"]
    model_keys = ("weights_sha256", "config_sha256", "tokenizer_sha256")
    if (evidence["reference_model"] != ref["model"] or evidence["stack"] != ref["stack"] or
            any(evidence["model"][key] != ref["model"][key] for key in model_keys)):
        raise ValueError("historical model files or stack differ from the #56 CUDA reference")
    metadata = dict(input_digest=evidence["input_digest"], request_id=request.request_id,
                    menu=history["option_ids"], candidate_tokens=[len(ids) for ids in request.candidate_ids],
                    env_tokens=len(deps[request.env_key].ids), library_tokens=len(deps[request.lib_key].ids),
                    task_tokens=len(request.task_ids))
    if request.request_id != history["request_id"] or metadata["candidate_tokens"] != history["n_tokens"]:
        raise ValueError("request or candidate lengths differ from the historical choice")
    report = measure_request(pin, ref, request, deps, metadata, history["logprob_bits_sha256"],
                             history["choice_id"])
    report.update(historical=history, historical_model=evidence["model"],
                  historical_session_id=evidence["session_id"], source_decision_id=evidence["source_decision_id"],
                  selection_sha256=schema.sha256_hex(evidence))
    comparisons, reproduced = compare_history(report, history)
    report.update(historical_comparisons=comparisons, historical_serial_reproduced=reproduced)
    return report


def compare_history(report, history):
    """Compare every distinct measured score and both serial controls to one ledger row."""
    historical_sums = tuple(map(Fraction, history["score_sum"]))
    comparisons = {}
    for digest, words in report["scores"].items():
        selected = workload.select(words)
        if selected.bits_sha256 != digest:
            raise ValueError("score table digest differs from its token words")
        comparisons[digest] = dict(bits=digest == history["logprob_bits_sha256"],
                                   sums=selected.sums == historical_sums,
                                   ranking=list(selected.ranking) == history["ranking"],
                                   winner=selected.choice_index == history["choice_index"],
                                   margin=selected.margin == Fraction(history["margin"]))
    serial_rows = [row for row in report["rows"] if row["mode"] in ("serial", "serial-twin")]
    reproduced = bool(serial_rows) and all(all(comparisons[row["bits_sha256"]].values()) for row in serial_rows)
    return comparisons, reproduced


if __name__ == "__main__":
    run_cli(measure, __doc__)
