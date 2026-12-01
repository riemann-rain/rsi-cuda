"""Recheck the first retained A3 invariant macro on its complete train/dev gate plan."""
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rsi import proposer, replay, schema
from rsi.events import read_jsonl


def check_candidate(root, store, verifier):
    config_path = root / "configs/stage1.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    with TemporaryDirectory() as temp:
        run = replay.run_arm(config_path, "A3", runs_root=Path(temp), repo_root=root)
        library = [r["record"] for r in read_jsonl(run.run_dir / "library.jsonl")
                   if r["seq_id"] == "seq_00" and r["record_type"] == "candidate"]
        old, = (schema.Candidate.from_dict(c) for c in library
                if c["candidate_id"] == "cand-bc18721914a39cc820ffa1f1")
        records = {r["certificate_id"]: r for r in read_jsonl(run.run_dir / "certificates.jsonl")
                   if r["seq_id"] == "seq_00"}
        artifacts = {r["artifact_hash"]: r for r in read_jsonl(run.run_dir / "artifacts.jsonl")}

    env = verifier.env_fingerprint()
    menu = store.actions()
    lean_config = dict(config, verification={"evidence_label": verifier.label})
    learner = proposer.MacroProposer(menu, lean_config, env)
    traces, origins = [], []
    for parent in old.parent_trace_ids:
        rec = records[parent]
        raw = artifacts[rec["artifact_hash"]]
        source = schema.Artifact.from_dict({k: v for k, v in raw.items() if k != "artifact_hash"})
        task = store.task(source.task_id)
        if (rec["kernel_verdict"] != "accept" or rec["subject"] != "task_proof"
                or task.split != "train" or source.artifact_hash() != rec["artifact_hash"]):
            raise ValueError("invalid source proof")
        art = replace(source, env_fingerprint=env)
        cert = verifier.verify(art, task_id=task.task_id, checked_ns=0)
        origins.append({"logged_certificate_id": parent, "artifact": art.to_dict(),
                        "certificate": cert.to_dict()})
        if cert.kernel_verdict != "accept":
            return {"origins": origins, "reason": "origin_check_failed", "admission": None}
        view = store.view_of(task.task_id)
        traces.append(proposer.Trace(cert.certificate_id, task.task_id, task.split,
                                     task.source_group, tuple(schema.Step.from_dict(s) for s in art.steps),
                                     tuple(view.features), view, 0))

    candidate, = (c for c in learner.propose(traces, now_ns=0) if c.candidate_id == old.candidate_id)
    if (candidate.transform, candidate.entry, candidate.exit) != (old.transform, old.entry, old.exit):
        raise ValueError("relearned candidate differs from the logged transform")
    gate = proposer.MacroGate(config)
    train = [(store.view_of(t.task_id), t.source_group) for t in store.tasks() if t.split == "train"]
    dev = [store.view_of(t.task_id) for t in store.tasks() if t.split == "dev"]
    jobs = gate.plan_jobs(candidate, train, dev, learner)
    results, instances = [], []
    for job in jobs:
        art = schema.Artifact(task_id=job.task_id, theorem_fingerprint=store.task(job.task_id).theorem_fingerprint,
                              env_fingerprint=env, steps=tuple(s.to_dict() for s in job.steps),
                              tactic_text=menu.render_steps(job.steps), used_macro_id=None)
        cert = verifier.verify(art, task_id=job.task_id, checked_ns=0, subject="macro_gate")
        instances.append({"split": job.split, "artifact": art.to_dict(), "certificate": cert.to_dict()})
        results.append((job, cert))

    def decide(observed):
        observed_ids = {job.task_id for job, cert in observed}
        missing = sorted(job.task_id for job in jobs if job.task_id not in observed_ids)
        if missing:
            return {"reason": "missing_gate", "missing": missing, "admission": None}
        if any(cert.kernel_verdict == "infra_error" for _, cert in observed):
            return {"reason": "gate_infra_error", "admission": None}
        decision = gate.decide(candidate, observed)
        admission = None
        if decision.admitted:
            accepted = [cert for _, cert in observed if cert.kernel_verdict == "accept"]
            admission = verifier.admission_certificate(candidate, accepted, gate_summary=decision.summary,
                                                       checked_ns=0).to_dict()
        return {"reason": decision.reason_code, "gate_decision": asdict(decision), "admission": admission}

    return {"candidate": candidate.to_dict(), "origins": origins, "instances": instances,
            "complete": decide(results),
            "missing_control": decide([(j, c) for j, c in results if j.task_id != "dev_walk_02"])}
