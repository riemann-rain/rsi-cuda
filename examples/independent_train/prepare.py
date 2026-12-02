"""Prepare an isolated native A3 run with a sign-cancellation train source.

Run from the checkout with python -m examples.independent_train.prepare NEW_DIRECTORY.
"""
import argparse
import json
import shutil
from pathlib import Path

from fixtures._gen import generate as G
from rsi import manifest
from rsi.theorem import parse_challenge

ROOT = Path(__file__).resolve().parents[2]


def sign_product():
    it = "((fun p : ℤ × ℤ => (-p.1, -p.2))^[n] (x, y))"
    return "", f"(n : ℕ) (x y : ℤ) :\n    {it}.1 *\n      {it}.2 = x * y"


def swap_product():
    path = ROOT / "examples/dev_product/tasks/dev/dev_swap_product/Challenge.lean"
    task = parse_challenge(path.read_text(encoding="utf-8"))
    return task["decl_prefix"], task["statement_text"]


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    # The run manifest hashes the actual code tree and the generated task catalog.
    shutil.copytree(ROOT / "rsi", root / "rsi", ignore=shutil.ignore_patterns("__pycache__"))
    tasks = [row for row in G.TASKS if row[2] != "fam_dev_walk"]
    # Only the independent swap can supply the required dev pass. The two
    # square-residue dev tasks remain in the catalog as ineligible controls.
    tasks.extend([
        ("tr_sign_product", "train", "fam_sign_product", "src_sign_pair", "tpl_sign_product",
         "op_inv_closure", "vg_sign_product", None, sign_product, (), "inv", None),
        ("dev_swap_product", "dev", "fam_swap_product", "src_coordinate_swap", "tpl_swap_product",
         "op_inv_closure", "vg_swap_product", None, swap_product, (), "inv", None),
    ])
    for rel, contents in G.build(tasks).items():
        path = root / "fixtures" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8", newline="\n")
    shutil.copytree(ROOT / "fixtures/expected", root / "fixtures/expected")
    config = json.loads((ROOT / "configs/stage1_source_reasons.json").read_text(encoding="utf-8"))
    config["proposer"]["reason_by_source"]["src_sign_pair"] = "paired_sign_cancellation"
    config["arrivals_path"] = "configs/arrivals/independent_train.json"
    config_path = root / "configs/independent_train.json"
    config_path.parent.mkdir()
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    manifest.generate_arrivals(config_path, root)
    # Sensitivity control on the identical catalog, schedule, seeds and budget.
    config["proposer"]["reason_by_source"]["src_sign_pair"] = "translation_kernel"
    (config_path.parent / "collapsed_train.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    prepare(parser.parse_args().root)
