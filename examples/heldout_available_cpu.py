"""Measure the single macro-enabled request and replay its own measured service."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from examples.heldout_available_request import check
from examples.heldout_layout_cpu import measure_cells, save
from examples.heldout_layout_request import reconstruct
from examples.heldout_prefetch_delivery import charge
from examples.retraction_latency import ARCHIVE, SHA256, scenario


def measure(root, pin, tokenizer):
    info = check(tokenizer)
    req, deps, _ = reconstruct(tokenizer, "available")
    with ZipFile(ARCHIVE) as z:
        model = json.loads(z.read("model.json"))
        arm = json.loads(z.read("pair.json"))["available"]
    causal = json.loads(ARCHIVE.with_name("heldout_prefetch_delivery.json").read_text())
    window, latest = causal["window"], causal["history"][-1]
    if (window["prefix_sha256"], window["arrival_ns"], latest["env_key"], latest["lib_key"], latest["version"]) != (
            arm["prefix_sha256"], arm["arrival"]["arrival_ns"], req.env_key, req.lib_key, info["library_version"]):
        raise ValueError("available prefix, library or request keys differ from #28")
    rows = measure_cells(root, pin, req, deps, info, model)
    original = arm["scores"][0]
    report = dict(archive_sha256=SHA256, model=model, request=info, cells=rows,
                  historical={k: original[k] for k in ("input_digest", "bits_digest", "means", "elapsed_ns", "chosen")},
                  cases={}, schedule_mode="unmasked first-choice replay using measured CPU service")
    save(root / "report.json", report)
    by_label = {row["label"]: row for row in rows}
    for name, available_ns in (("dedicated", window["arrival_ns"] - window["publication_ns"]),
                               ("shared", window["longest_shared_idle_ns"])):
        label = charge(available_ns, by_label["B1"]["prefetch_ns"], latest["lib_key"], req.lib_key)
        row = by_label[label]
        case = dict(available_ns=available_ns, layout=label, score_delay_ns=row["on_path_ns"])
        if row["chosen"] == original["chosen"]:
            try:
                case["schedule"] = scenario(root / name, arm, row["on_path_ns"], masked=False)
            except ValueError as exc:
                case["divergence"] = str(exc)
        else:
            case["divergence"] = "measured winner differs from archived choice"
        report["cases"][name] = case
    save(root / "report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "pin", "tokenizer"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    measure(args.root.resolve(), args.pin, args.tokenizer)
