"""Join every emitted seq_01 target proof to the pinned #18 archive, without invoking Lean."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from examples.heldout_retraction.pair import TARGET
from rsi import schema
from rsi.events import read_jsonl
from rsi.theorem import FixtureStore

ARCHIVE = "3f2970a79afb7c5d319ab43e4e3704a6d58ec43910dc90fff37dab1839da7da5"


def match(root, archive, *, report_unmatched=False, paired_baseline=None):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE:
        raise ValueError("archive differs from #18")
    pair = json.loads((root / "pair.json").read_text())
    store = FixtureStore(root / "fixtures")
    with ZipFile(archive) as bundle:
        prefix = "heldout-retraction/"
        report = json.loads(bundle.read(prefix + "report.json"))
        native = json.loads(bundle.read(prefix + "pair.json"))
        gate = report["admission"]
        output = []
        for arm, data in pair.items():
            if paired_baseline is not None:
                # The intervention may change eval events before this target.
                # Authenticate the control and compare the learned library;
                # below, still match each treatment artifact to #18 directly.
                match(paired_baseline, archive, report_unmatched=report_unmatched)
                control = json.loads((paired_baseline / "pair.json").read_text())[arm]
                def learned(rows):
                    return [r for r in rows if r["record_type"] != "index_version"]
                if learned(data["library"]) != learned(control["library"]) or data["arrival"] != control["arrival"]:
                    raise ValueError("different trained library or target arrival")
            elif arm == "A2":
                checkpoint = json.loads((Path(__file__).parent / "results/heldout_a2_request.json").read_text())
                if data["prefix_sha256"] != checkpoint["prefix_sha256"] or any(
                        row["record_type"] == "macro" for row in data["library"]):
                    raise ValueError("wrong A2 native prefix or nonempty macro library")
            elif data["library"] != native[arm]["library"] or data["prefix_sha256"] != native[arm]["prefix_sha256"]:
                raise ValueError("library or history differs from #18")
            artifacts = {r["artifact_hash"]: r for r in read_jsonl(root / data["run"] / "artifacts.jsonl")}
            for attempt in data["attempts"]:
                key = attempt["artifact_hash"]
                if key is None:
                    continue
                raw = dict(artifacts[key])
                raw.pop("artifact_hash")
                art = schema.Artifact.from_dict(raw)
                if art.artifact_hash() != key or art.task_id != TARGET:
                    raise ValueError("wrong emitted artifact")
                steps = [schema.Step(action_id=s["action_id"], binding=s["binding"]).to_dict()
                         for s in art.steps]
                witnesses = [c for c in report["checks"] if c["native_artifact_hash"] == key]
                if not witnesses and report_unmatched:
                    output.append(dict(arm=arm, attempt=attempt["attempt_no"], artifact_hash=key,
                                       status="no archived native artifact match"))
                    continue
                witness, = witnesses
                checked = witness["artifact"]
                cert = witness["certificate"]
                if (steps != checked["steps"] or art.tactic_text != checked["tactic_text"]
                        or art.theorem_fingerprint != checked["theorem_fingerprint"]
                        or art.theorem_fingerprint != store.task(TARGET).theorem_fingerprint
                        or cert["kernel_verdict"] != "accept" or cert["recheck_label"] != "lean_recheck"
                        or witness["admission_dependency"] != (gate["certificate_id"] if art.used_macro_id else None)):
                    raise ValueError("emitted proof differs from the checked expansion")
                digest = cert["diagnostic"]["check_file_sha256"]
                for run in ("p1", "p2"):
                    if not any(hashlib.sha256(bundle.read(p)).hexdigest() == digest
                               for p in bundle.namelist() if p.startswith(prefix + "work/")
                               and p.endswith("/" + run + "/Check.lean")):
                        raise ValueError("missing archived pass")
                output.append(dict(arm=arm, attempt=attempt["attempt_no"], artifact_hash=key,
                                   check_file_sha256=digest, admission_dependency=witness["admission_dependency"]))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    print(json.dumps(match(**vars(parser.parse_args())), indent=2))
