"""Authenticate the measured Lean service for each held-out artifact in #18."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from examples.match_retraction_proofs import ARCHIVE
from rsi import schema


def audit(archive):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE:
        raise ValueError("wrong #18 evidence archive")
    with ZipFile(archive) as bundle:
        base = "heldout-retraction/"
        report = json.loads(bundle.read(base + "report.json"))
        native = json.loads(bundle.read(base + "pair.json"))
        sources = {}
        for path in bundle.namelist():
            if path.startswith(base + "work/") and path.endswith("/Check.lean"):
                digest = hashlib.sha256(bundle.read(path)).hexdigest()
                sources.setdefault((digest, path.split("/")[-2]), []).append(path)
        rows = {}
        for check in report["checks"]:
            label = check["label"]
            cert = check["certificate"]
            diag = cert["diagnostic"]
            artifact = schema.Artifact.from_dict(check["artifact"])
            if artifact.artifact_hash() != cert["artifact_hash"]:
                raise ValueError("expanded artifact differs from certificate")
            native_hash = check["native_artifact_hash"]
            accepted = cert["kernel_verdict"] == "accept"
            if accepted:
                hashes = {a["artifact_hash"] for a in native[label]["attempts"] if a["artifact_hash"]}
                if hashes != {native_hash} or diag["recheck"] != "agrees":
                    raise ValueError("missing native match or recheck")
            elif label != "falsifier" or cert["kernel_verdict"] != "reject" or native_hash is not None:
                raise ValueError("unexpected negative control")
            passes = ("p1", "p2") if accepted else ("p1",)
            if set(passes) != {p for p in ("p1", "p2") if p in diag}:
                raise ValueError("unexpected recorded passes")
            times = {}
            for p in passes:
                record = diag[p]
                if (not sources.get((diag["check_file_sha256"], p)) or
                        (record["returncode"] == 0) != accepted or record["wall_ns"] <= 0):
                    raise ValueError("pass evidence differs from archived verdict")
                times[p] = record["wall_ns"]
            if sum(times.values()) != cert["service_ns"]:
                raise ValueError("certificate time differs from sum of recorded passes")
            rows[label] = dict(native_hash=native_hash, expanded_hash=cert["artifact_hash"],
                               check_file_sha256=diag["check_file_sha256"], verdict=cert["kernel_verdict"],
                               reason=cert["reason_code"], certificate_id=cert["certificate_id"],
                               admission_dependency=check["admission_dependency"], pass_wall_ns=times,
                               service_ns=cert["service_ns"])
    return dict(archive_sha256=ARCHIVE, records=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(audit(parser.parse_args().archive), indent=2))
