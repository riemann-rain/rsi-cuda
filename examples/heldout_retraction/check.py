"""Check emitted proofs and the separate false expansion against the pinned seq_01 admission."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil

from examples.heldout_retraction.pair import TARGET, add_task
from rsi import proposer, schema, theorem, verifier
from rsi.events import read_jsonl


def check(root, gate, store, engine):
    pair = json.loads((root / "pair.json").read_text())
    report = {"checks": [], "admission": gate["admission"], "origins": gate["origins"]}
    admission = gate["admission"]
    parents = [o["certificate"]["certificate_id"] for o in gate["origins"]]
    jobs = [j["certificate"] for j in gate["jobs"] if j["task_id"] != "dev_shifted_swap_product"]
    if (admission["env_fingerprint"] != engine.env_fingerprint()
            or admission["kernel_verdict"] != "accept" or len(parents) != 2 or len(jobs) != 5
            or set(admission["dependency_ids"]) != set(parents + [j["certificate_id"] for j in jobs])):
        raise ValueError("wrong admission or incomplete gate dependencies")
    report["gate_jobs"] = jobs

    def verify(label, tid, steps, expected_text, source_hash, dependency):
        plain = tuple(schema.Step(action_id=s.action_id, binding=s.binding) for s in steps)
        text = store.actions().render_steps(plain)
        if text != expected_text:
            raise ValueError("native proof text differs from expanded steps")
        art = schema.Artifact(task_id=tid, theorem_fingerprint=store.task(tid).theorem_fingerprint,
                              env_fingerprint=engine.env_fingerprint(), steps=tuple(s.to_dict() for s in plain),
                              tactic_text=text, used_macro_id=None)
        cert = engine.verify(art, task_id=tid, checked_ns=0)
        report["checks"].append(dict(label=label, native_artifact_hash=source_hash,
                                     admission_dependency=dependency, artifact=art.to_dict(),
                                     certificate=cert.to_dict()))

    for arm, data in pair.items():
        macro, = [r["record"] for r in data["library"] if r["record_type"] == "macro"]
        if macro != gate["native"]["publication"]:
            raise ValueError("native publication differs from admission checkpoint")
        artifacts = {r["artifact_hash"]: r for r in read_jsonl(root / data["run"] / "artifacts.jsonl")}
        for attempt in data["attempts"]:
            key = attempt["artifact_hash"]
            if key is None:
                continue
            raw = dict(artifacts[key])
            raw.pop("artifact_hash")
            art = schema.Artifact.from_dict(raw)
            if art.artifact_hash() != key or art.task_id != TARGET:
                raise ValueError("native artifact mismatch")
            steps = tuple(schema.Step.from_dict(s) for s in art.steps)
            dependency = None
            if art.used_macro_id:
                choices = [d for d in data["decisions"] if d["attempt_id"] == attempt["attempt_id"]
                           and d["used_macro_id"] == macro["macro_id"]]
                if (art.used_macro_id != macro["macro_id"] or not choices
                        or any(d["macro_certificate_id"] != macro["certificate_id"] for d in choices)):
                    raise ValueError("missing native macro decision or certificate")
                dependency = admission["certificate_id"]
            verify(arm, TARGET, steps, art.tactic_text, key, dependency)

    tid = "ho_retraction_2"
    steps = proposer.instantiate_macro(gate["lean_candidate"], store.view_of(tid, phase="eval"),
                                       store.actions(), theorem.resolve_binding)
    if steps is None:
        raise ValueError("unbound falsifier")
    verify("falsifier", tid, steps, store.actions().render_steps(steps), None, admission["certificate_id"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pair", "gate", "toolchain", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    tc, limits = verifier.load_toolchain(args.toolchain)
    with TemporaryDirectory() as tmp:
        fx = Path(tmp) / "fixtures"
        shutil.copytree(args.pair / "fixtures", fx)
        add_task(fx, 2)
        store = theorem.FixtureStore(fx)
        engine = verifier.LeanVerifier(tc, limits, store, store.grant_hidden("lean_verifier"), args.out / "work")
        result = check(args.pair, json.loads(args.gate.read_text()), store, engine)
    result["toolchain"] = tc.to_record()
    (args.out / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    ok = True
    for item in result["checks"]:
        cert = item["certificate"]
        if item["label"] == "falsifier":
            ok &= cert["kernel_verdict"] == "reject" and cert["reason_code"] == "lean_error"
        else:
            ok &= cert["kernel_verdict"] == "accept" and cert["recheck_label"] == "lean_recheck"
        ok &= "check_file_sha256" in cert["diagnostic"]
    raise SystemExit(0 if ok else 1)
