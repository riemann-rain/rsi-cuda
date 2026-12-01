"""Run a cold-start native A3 episode twice using the pinned Issue #8 archive."""
import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rsi import manifest, replay, schema
from rsi.events import read_jsonl

ARCHIVE_SHA256 = "761952a9ecd917b1f37a8b8be397d26da7b03a790fe9c5c8437d1126be85dc90"


def run_pair(archive, output):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("expected the pinned Issue #8 lean-report.zip")
    with ZipFile(archive) as z:
        use = json.loads(z.read("macro_use.json"))
        lean = json.loads(z.read("lean_report.json"))
        checked = use["target"]["certificate"]
        validation = schema.stable_id("val", "lean_kernel", checked["diagnostic"]["expanded_artifact_hash"],
                                      checked["env_fingerprint"])
        sources = [z.read(f"work/{validation}/run0/{p}/Check.lean") for p in ("p1", "p2")]
    macro = schema.PublishedMacro.from_dict(use["published"])
    config = manifest.load_config(ROOT / "configs/stage1.json")
    baseline = manifest.build_manifest(config, "A3", repo_root=ROOT, seed_set="fixed", repeat_index=0)
    # Keep simulator verdicts/times labeled as such. Artifact identity must name
    # the same proof environment in both arms to compare against the archived input.
    episode = replace(baseline, env_fingerprint=macro.env_fingerprint, sequence_ids=("seq_00",))
    arrival = schema.TaskArrival("seq_00", "diag_affine_01", "eval", 3, 80000003)
    output.mkdir(parents=True, exist_ok=False)
    result = {"protocol": "fixed-library-episode/1", "archive_sha256": ARCHIVE_SHA256,
              "seeds": episode.seeds, "arrival": arrival.to_dict(), "budget": episode.resource_budget,
              "logic_evidence": "sim_check", "arms": {}}

    for label in ("available", "base_only"):
        segments = []

        class Episode(replay.Simulator):
            def _on_arrival(self, task):
                if label == "available":
                    self.sq.macros[macro.macro_id] = macro
                    self.sq.index.add(macro.visible_ns, macro.evidence_ids + (macro.macro_id,))
                    self.sq.index.macro_ids.add(macro.macro_id)
                else:
                    self.sq.index.add(macro.visible_ns, ())
                super()._on_arrival(task)

            def _on_segment(self, attempt_id, token):
                att = self.sq.attempts[attempt_id]
                if att.token == token and att.status == "running":
                    segments.append({"attempt_no": att.attempt_no, "decision_id": att.decision_ids[-1],
                                     "completed_ns": self.sq.now, "operations": [
                                         {"step": step.to_dict(), "applied": r.applied, "reason": r.reason,
                                          "before": before, "after": r.kind} for step, r, before in att.segment]})
                super()._on_segment(attempt_id, token)

        directory = output / label
        sim = Episode(config=config, manifest=episode, repo_root=ROOT, run_dir=directory)
        try:
            sim.run_sequence(arrival.seq_id, [arrival])
        finally:
            sim.close()
        closed, = [r["payload"] for r in read_jsonl(directory / "events.jsonl") if r["type"] == "task_closed"]
        proofs = []
        for row in read_jsonl(directory / "artifacts.jsonl"):
            digest = row.pop("artifact_hash")
            art = schema.Artifact.from_dict(row)
            if art.artifact_hash() != digest:
                raise ValueError("artifact hash mismatch")
            # Compare the complete annotated input, or the exact base projection
            # actually submitted to Lean by the trusted downstream verifier.
            evidence = None
            if (digest == checked["artifact_hash"] or digest == checked["diagnostic"]["expanded_artifact_hash"]):
                if (checked["kernel_verdict"] != "accept" or checked["recheck_label"] != "lean_recheck"
                        or checked["env_fingerprint"] != lean["env_fingerprint"]
                        or any(hashlib.sha256(src).hexdigest() != checked["diagnostic"]["check_file_sha256"]
                               for src in sources)):
                    raise ValueError("inconsistent archived two-pass proof")
                evidence = {"match": "annotated" if digest == checked["artifact_hash"] else "base_projection",
                            "source_sha256": checked["diagnostic"]["check_file_sha256"],
                            "archived_certificate": checked["certificate_id"]}
            proofs.append({"artifact_hash": digest, "lean_evidence": evidence})
        result["arms"][label] = {"decisions": read_jsonl(directory / "decisions.jsonl"),
                                 "segments": segments, "attempts": read_jsonl(directory / "attempts.jsonl"),
                                 "closed": closed, "proofs": proofs}
    (output / "pair.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = run_pair(args.archive, args.output)
    for arm, data in report["arms"].items():
        print(arm, data["closed"]["outcome"], data["proofs"])
