"""Recheck seq_01's two real origins, its full reviewed gate, and one extra false dev job."""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from examples.independent_train.audit import audit
from examples.independent_train.prepare import ROOT, prepare
from rsi import proposer as P, schema as S, verifier as V
from rsi.events import read_jsonl
from rsi.replay import run_arm
from rsi.theorem import FixtureStore

NEGATIVE = "dev_shifted_swap_product"


def check(root, run, store, verifier):
    checkpoint, = audit(run)["seq_01"]["candidates"]
    old, = [S.Candidate.from_dict(r["record"]) for r in read_jsonl(run / "library.jsonl")
            if r["seq_id"] == "seq_01" and r["record_type"] == "candidate"]
    artifacts = {r["artifact_hash"]: r for r in read_jsonl(run / "artifacts.jsonl")}
    config = json.loads((root / "configs/independent_train.json").read_text())
    env = verifier.env_fingerprint()
    learner = P.MacroProposer(store.actions(), dict(config, verification={"evidence_label": verifier.label}), env)
    gate = P.MacroGate(config)
    traces = []
    report = {"native": checkpoint, "origins": [], "jobs": [], "admission": None}
    for parent in checkpoint["parents"]:
        raw = dict(artifacts[parent["artifact_hash"]])
        expected_hash = raw.pop("artifact_hash")
        source = S.Artifact.from_dict(raw)
        if source.artifact_hash() != expected_hash:
            raise ValueError("origin artifact hash mismatch")
        artifact = replace(source, env_fingerprint=env)
        tid = artifact.task_id
        cert = verifier.verify(artifact, task_id=tid, checked_ns=0)
        report["origins"].append({"trace_id": parent["trace_id"], "certificate": cert.to_dict()})
        if cert.kernel_verdict != "accept" or cert.recheck_label != verifier.recheck_label:
            return report
        task, view = store.task(tid), store.view_of(tid)
        traces.append(P.Trace(cert.certificate_id, tid, task.split, task.source_group,
                              tuple(S.Step.from_dict(s) for s in artifact.steps), view.features, view, 0))
    candidate, = learner.propose(traces, now_ns=0)
    if (candidate.candidate_id, candidate.transform, candidate.entry, candidate.exit) != (
            old.candidate_id, old.transform, old.entry, old.exit):
        raise ValueError("Lean origins produced a different candidate")
    report["lean_candidate"] = candidate.to_dict()
    train = [(store.view_of(t.task_id), t.source_group) for t in store.tasks() if t.split == "train"]
    dev = [store.view_of(t.task_id) for t in store.tasks() if t.split == "dev" and t.task_id != NEGATIVE]
    jobs = gate.plan_jobs(candidate, train, dev, learner)
    known = {w["task_id"]: w for w in checkpoint["witnesses"]}
    if {j.task_id for j in jobs} != set(known):
        raise ValueError("incomplete native gate plan")
    report["ineligible_dev"] = sorted(v.task_id for v in dev if v.task_id not in known)
    extra, = gate.plan_jobs(candidate, [], [store.view_of(NEGATIVE)], learner)
    results = []
    for job in [*jobs, extra]:
        tid = job.task_id
        artifact = S.Artifact(task_id=tid, theorem_fingerprint=store.task(tid).theorem_fingerprint,
                              env_fingerprint=env, steps=tuple(s.to_dict() for s in job.steps),
                              tactic_text=store.actions().render_steps(job.steps), used_macro_id=None)
        if tid in known and replace(artifact, env_fingerprint=old.scope["env_fingerprint"]).artifact_hash() != known[tid]["artifact_hash"]:
            raise ValueError(f"{tid}: expanded bytes differ from native gate witness")
        cert = verifier.verify(artifact, task_id=tid, checked_ns=0, subject="macro_gate")
        report["jobs"].append({"task_id": tid, "split": job.split, "raw_source": job.source_group,
                               "artifact": artifact.to_dict(), "certificate": cert.to_dict()})
        results.append((job, cert))
    positive = gate.decide(candidate, results[:-1])
    negative = gate.decide(candidate, results)
    report.update(positive=asdict(positive), counterfactual=asdict(negative))
    if positive.admitted and all(c.kernel_verdict == "accept" for _, c in results[:-1]):
        report["admission"] = verifier.admission_certificate(
            candidate, [c for _, c in results[:-1]], gate_summary=positive.summary, checked_ns=0).to_dict()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    tc, limits = V.load_toolchain(args.toolchain)
    with TemporaryDirectory() as tmp:
        root = Path(tmp) / "experiment"
        prepare(root)
        run = run_arm(root / "configs/independent_train.json", "A3", seed_set="fixed",
                      runs_root=root / "runs", repo_root=root)
        # Extend only the independent verifier's store after the native run.
        fx = Path(tmp) / "check-fixtures"
        shutil.copytree(root / "fixtures", fx)
        probes = ROOT / "examples/dev_product"
        catalog = fx / "catalog.json"
        negative, = [t for t in json.loads((probes / "catalog.json").read_text()) if t["task_id"] == NEGATIVE]
        catalog.write_text(json.dumps([*json.loads(catalog.read_text()), negative]))
        rel = Path("tasks/dev") / NEGATIVE
        shutil.copytree(probes / rel, fx / rel)
        store = FixtureStore(fx)
        args.out.mkdir(parents=True, exist_ok=True)
        verifier = V.LeanVerifier(tc, limits, store, store.grant_hidden("lean_verifier"), args.out / "work")
        report = check(root, run.run_dir, store, verifier)
        report["toolchain"] = tc.to_record()
        (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        negative_cert = next((j["certificate"] for j in report["jobs"] if j["task_id"] == NEGATIVE), {})
        return bool(report["admission"] and report["counterfactual"]["reason_code"] == "dev_reject"
                    and negative_cert.get("reason_code") == "lean_error"
                    and "check_file_sha256" in negative_cert.get("diagnostic", {}))


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
