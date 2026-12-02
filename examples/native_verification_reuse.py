"""Count task-proof jobs and their natural deliveries in an original #38 replay."""
import argparse
from collections import Counter
import json
from pathlib import Path

from examples.heldout_retraction.pair import SEQ, TARGET, read_jsonl


def audit(root, *, deliveries=None):
    pair, = json.loads((root / "pair.json").read_text()).values()
    run = root / pair["run"]
    def rows(name):
        return read_jsonl(run / (name + ".jsonl"))

    events = rows("events")
    arrivals = {(e["seq_id"], e["task_id"]): e["payload"] for e in events if e["type"] == "task_arrived"}
    routed = {(e["seq_id"], e["task_id"]): set(e["payload"]["attempt_ids"])
              for e in events if e["type"] == "task_closed"}
    starts = {}
    finished = {}
    by_certificate = {}
    for e in events:
        p = e["payload"]
        if p.get("subject") != "task_proof":
            continue
        key = e["seq_id"], p["validation_id"]
        if e["type"] == "validation_started":
            if key in starts:
                raise ValueError("duplicate physical start")
            starts[key] = p
        elif e["type"] == "validation_finished":
            if key not in starts or key in finished or starts[key]["job_key"] != p["job_key"]:
                raise ValueError("unmatched physical finish")
            finished[key] = p
            if p["certificate_id"] is not None:
                cert_key = e["seq_id"], p["certificate_id"]
                if cert_key in by_certificate:
                    raise ValueError("ambiguous physical job for certificate")
                by_certificate[cert_key] = key

    attempts = {(a["seq_id"], a["attempt_id"]): a for a in rows("attempts")}
    certs = {(c["seq_id"], c["certificate_id"]): c for c in rows("certificates")}
    counts = Counter()
    target = Counter()
    unmatched = []
    gate_feedback = 0
    delivered = set()
    examples = {}
    for f in rows("feedback"):
        if f["stage"] != "validation":
            continue
        seq = f["seq_id"]
        ck = seq, f["evidence_id"]
        if ck in certs and certs[ck]["subject"] == "macro_gate":
            gate_feedback += 1
            continue
        if ck not in by_certificate or ck not in certs:
            unmatched.append(f["event_id"])
            continue
        key = by_certificate[ck]
        aid = f["attempt_id"]
        if aid not in routed[seq, f["task_id"]]:
            raise ValueError("subscriber outside the native task attempt budget")
        att = attempts[seq, aid]
        cert = certs[ck]
        start, finish = starts[key], finished[key]
        task = arrivals[seq, f["task_id"]]
        if (finish["verdict"] != cert["kernel_verdict"]
                or {"proved": "accept", "kernel_reject": "reject", "infra_error": "infra_error"}.get(f["status"]) != cert["kernel_verdict"]
                or not (att["artifact_hash"] == cert["artifact_hash"] == start["artifact_hash"])
                or not (att["task_id"] == cert["task_id"] == f["task_id"])
                or att["certificate_id"] != f["evidence_id"]
                or task["theorem_fingerprint"] != cert["theorem_fingerprint"]
                or cert["checked_ns"] != finish["finished_ns"]):
            raise ValueError("attempt/certificate/job mismatch")
        if aid == start["subscribers"][0]["attempt_id"]:
            kind = "original"
        elif any(s["attempt_id"] == aid for s in finish["subscribers"]):
            kind = "in_flight"
        else:
            kind = "completed_reuse"
        if (f["checked_ns"] < finish["finished_ns"] or
                (kind == "completed_reuse" and (att["ended_ns"] < finish["finished_ns"] or f["service_ns"] != 0))):
            raise ValueError("reuse before physical finish or duplicate service")
        label = "/".join((task["split"], cert["kernel_verdict"], kind))
        counts[label] += 1
        if (seq, f["task_id"]) == (SEQ, TARGET):
            target[label] += 1
        if deliveries is not None:
            deliveries[seq, aid] = dict(kind=kind, feedback=f, validation=key[1], reason=cert["reason_code"])
        delivered.add(key)
        examples.setdefault(label, dict(validation=key[1], feedback=f["event_id"], task=f["task_id"],
                                        attempt=aid, certificate=f["evidence_id"], sequence=seq))

    return dict(starts=len(starts), finishes=len(finished), pending=[k for k in starts if k not in finished],
                physical_service_ns=sum(j["service_ns"] for j in finished.values()),
                without_delivery=[k for k in finished if k not in delivered], unmatched_feedback=unmatched,
                excluded_macro_gate_feedback=gate_feedback,
                deliveries=dict(sorted(counts.items())), target=dict(target), examples=examples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="original extended-window output containing A2/ and A3/")
    args = parser.parse_args()
    print(json.dumps({arm: audit(args.root / arm) for arm in ("A2", "A3")}, indent=2))
