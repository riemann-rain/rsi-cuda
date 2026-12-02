"""Join each proposed macro back to its actual base attempts in the same sequence."""
import argparse
import json
from pathlib import Path

from rsi.events import read_jsonl


def audit(run_dir):
    def rows(name):
        return read_jsonl(run_dir / (name + ".jsonl"))

    library = rows("library")
    certificates = {(r["seq_id"], r["certificate_id"]): r for r in rows("certificates")}
    artifacts = {r["artifact_hash"]: r for r in rows("artifacts")}
    attempts = rows("attempts")
    decisions = {r["decision_id"]: r for r in rows("decisions")}
    report = {}
    for seq in json.loads((run_dir / "manifest.json").read_text())["sequence_ids"]:
        def records(kind):
            return [r["record"] for r in library if r["seq_id"] == seq and r["record_type"] == kind]

        origins = {r["trace_id"]: r for r in records("proposal_origin")}
        publications = {r["candidate_id"]: r for r in records("macro")}
        gates = {r["candidate_id"]: r for r in records("gate_decision")}
        candidates = []
        for candidate in records("candidate"):
            parents = []
            for tid in candidate["parent_trace_ids"]:
                cert = certificates[seq, tid]
                proof = artifacts[cert["artifact_hash"]]
                attempt, = [a for a in attempts if a["seq_id"] == seq and a["certificate_id"] == tid
                            and a["artifact_hash"] == proof["artifact_hash"]]
                choices = [decisions[k] for k in attempt["decision_ids"]]
                if (cert["subject"] != "task_proof" or cert["kernel_verdict"] != "accept"
                        or proof["used_macro_id"] or any(s["macro_id"] for s in proof["steps"])
                        or any(d["used_macro_id"] for d in choices)
                        or cert["task_id"] != origins[tid]["task_id"]
                        or not cert["checked_ns"] <= origins[tid]["visible_ns"] <= candidate["created_ns"]
                        or any(m["persist_ns"] <= attempt["ended_ns"] for m in publications.values())):
                    raise ValueError(f"{seq}: {tid} is not a pre-publication base proof")
                parents.append({**origins[tid], "artifact_hash": proof["artifact_hash"],
                                "attempt_id": attempt["attempt_id"],
                                "chosen": [d["chosen"] for d in choices],
                                "applied": [s["action_id"] for s in proof["steps"]]})
            cid = candidate["candidate_id"]
            gate = gates[cid]
            witnesses = [certificates[seq, k] for k in gate["certificate_ids"]]
            candidates.append({"candidate_id": cid, "created_ns": candidate["created_ns"],
                               "parents": parents, "gate": gate,
                               "witnesses": [{k: w[k] for k in ("task_id", "certificate_id",
                                              "kernel_verdict", "artifact_hash")} for w in witnesses],
                               "publication": publications.get(cid)})
        report[seq] = {"candidates": candidates,
                       "sign_attempts": [a["status"] for a in attempts
                                         if a["seq_id"] == seq and a["task_id"] == "tr_sign_product"]}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    print(json.dumps(audit(parser.parse_args().run_dir), indent=2))
