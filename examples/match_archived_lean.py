"""Compare one emitted proof with the exact source accepted in both archived Lean passes.

Supply the digest of the lean-report ZIP published by GitHub Actions. This
compares proof source only. It does not certify the simulator's environment,
macro admission, routing decisions, or timing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rsi import schema, theorem, verifier
from rsi.events import read_jsonl


def match(run_dir, artifact_hash, archive, archive_sha256):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != archive_sha256:
        raise ValueError("archive digest differs from the published digest")
    record, = (r for r in read_jsonl(run_dir / "artifacts.jsonl")
               if r["artifact_hash"] == artifact_hash)
    artifact = schema.Artifact.from_dict({k: v for k, v in record.items() if k != "artifact_hash"})
    if artifact.artifact_hash() != artifact_hash:
        raise ValueError("emitted artifact digest mismatch")
    store = theorem.FixtureStore(ROOT / "fixtures")
    spec = store.spec(artifact.task_id)
    if spec.task.theorem_fingerprint != artifact.theorem_fingerprint:
        raise ValueError("emitted artifact and local theorem differ")
    source = verifier.LeanVerifier.build_check_file(spec, artifact.tactic_text).encode("utf-8")
    digest = hashlib.sha256(source).hexdigest()
    with ZipFile(archive) as bundle:
        report = json.loads(bundle.read("lean_report.json"))
        row, = (r for r in report["rows"] if r["task_id"] == artifact.task_id
                and r["case"] == "reference")
        diag = row["diagnostic"]
        if (row["verdict"], row["evidence_label"], row["recheck_label"], diag.get("recheck"),
            diag.get("check_file_sha256")) != ("accept", "lean_kernel", "lean_recheck",
                                               "agrees", digest):
            raise ValueError("no matching two-pass acceptance")
        for name in ("p1", "p2"):
            prefix = row["work_dir"] + "/"
            path, = (p for p in bundle.namelist() if p.startswith(prefix)
                     and p.endswith(f"/{name}/Check.lean"))
            if bundle.read(path) != source:
                raise ValueError(f"{name} has different Lean source")
    return {"match": "identical_two_pass_source", "task_id": artifact.task_id,
            "artifact_hash": artifact_hash, "check_file_sha256": digest,
            "archive_sha256": archive_sha256, "axioms": diag["axioms"],
            "toolchain": report["toolchain"]["toolchain_name"],
            "mathlib_rev": report["toolchain"]["mathlib_rev"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("artifact_hash")
    parser.add_argument("archive", type=Path)
    parser.add_argument("archive_sha256")
    args = parser.parse_args()
    print(json.dumps(match(**vars(args)), indent=2))
