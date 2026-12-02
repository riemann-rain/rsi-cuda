"""Compare archived Qwen candidate means before probing a single differing candidate."""
from fractions import Fraction
import hashlib
import json
from zipfile import ZipFile

from examples.retraction_latency import ARCHIVE, SHA256
from rsi.workload import select


def audit():
    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise ValueError("incorrect reference archive")
    with ZipFile(ARCHIVE) as z:
        reference = json.loads(z.read("pair.json"))["masked"]["scores"][0]
        model = json.loads(z.read("model.json"))
    report = json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())
    request = report["request"]
    menu = reference["menu"]
    if (request["request_id"], request["input_digest"], request["menu"], report["model"]) != (
            reference["decision_id"], reference["input_digest"], menu, model):
        raise ValueError("requests, menus or scorers differ")
    rows = report["cells"]
    cold, prefetch, twin = rows
    if ([c["label"] for c in rows] != ["B0", "B1", "B0-twin"]
            or not cold["bits"] == prefetch["bits"] == twin["bits"]):
        raise ValueError("layout evidence differs")
    physical = select(cold["bits"])
    baseline = [Fraction(x) for x in reference["means"]]
    if len(menu) != len(baseline) or len(menu) != len(physical.means):
        raise ValueError("scores do not cover the archived menu")
    ranking = sorted(range(len(menu)), key=lambda i: (-baseline[i], i))
    if menu[ranking[0]] != reference["chosen"]:
        raise ValueError("archived winner disagrees with the reference means")
    delta = [new - old for new, old in zip(physical.means, baseline)]
    error = max(map(abs, delta))
    gap = baseline[ranking[0]] - baseline[ranking[1]]
    first = next((i for i, value in enumerate(delta) if value), None)
    return dict(request_id=request["request_id"], input_digest=request["input_digest"],
                reference_bits_sha256=reference["bits_digest"], layout_bits_sha256=physical.bits_sha256,
                candidates=[dict(option=name, tokens=physical.n_tokens[i], reference=str(baseline[i]),
                                 layout=str(physical.means[i]), delta=str(delta[i]))
                            for i, name in enumerate(menu)],
                reference_ranking=[menu[i] for i in ranking],
                layout_ranking=[menu[i] for i in physical.ranking],
                reference_gap=str(gap), max_abs_observed_delta=str(error),
                gap_exceeds_twice_observed_delta=gap > 2 * error,
                first_changed_option=None if first is None else menu[first])


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
