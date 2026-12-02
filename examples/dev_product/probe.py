"""Expand the frozen stage1/fixed seq_00 macro on every dev view and both swap probes."""
import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from rsi import theorem as T
from rsi import verifier as V
from rsi.events import read_jsonl
from rsi.proposer import instantiate_macro
from rsi.schema import Artifact, Step

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parents[1] / "fixtures"
MACRO = "mac-680c167421c837e14eb2bf83"
PARENTS = {"cert-c256b5d3145a22be099eaa75", "cert-d3c053a8d323a9af8a2d2e82"}
EXPECTED = {"dev_swap_product": "accept", "dev_shifted_swap_product": "reject"}


def run(run_dir, output, toolchain):
    macro, = [r["record"] for r in read_jsonl(run_dir / "library.jsonl")
              if r["seq_id"] == "seq_00" and r["record_type"] == "macro"
              and r["record"]["macro_id"] == MACRO]
    if set(macro["origin_trace_ids"]) != PARENTS:
        raise ValueError("unexpected frozen macro origins")
    baseline = T.FixtureStore(FIXTURES)
    menu = baseline.actions()
    parents = [{"certificate_id": c["certificate_id"], "task_id": c["task_id"],
                "raw_source": baseline.task(c["task_id"]).source_group}
               for c in read_jsonl(run_dir / "certificates.jsonl")
               if c["seq_id"] == "seq_00" and c["certificate_id"] in PARENTS
               and c["kernel_verdict"] == "accept"]
    if {p["certificate_id"] for p in parents} != PARENTS:
        raise ValueError("missing accepted origin certificate")
    output.mkdir(parents=True, exist_ok=True)
    report = {"macro": macro, "parents": parents, "dev_plan": [], "checks": {}}
    ok = True
    with TemporaryDirectory() as tmp:
        overlay = Path(tmp)
        shutil.copytree(HERE / "tasks", overlay / "tasks")
        shutil.copy(HERE / "catalog.json", overlay)
        shutil.copy(FIXTURES / "actions.json", overlay)
        common = overlay / V.COMMON_LEAN_PATH
        common.parent.mkdir(parents=True)
        shutil.copy(FIXTURES / V.COMMON_LEAN_PATH, common)
        probe = T.FixtureStore(overlay)
        verifier = None
        if toolchain:
            tc, limits = V.load_toolchain(toolchain)
            report["toolchain"] = tc.to_record()
            verifier = V.LeanVerifier(tc, limits, probe, probe.grant_hidden("lean_verifier"),
                                      output / "work")
        for store in (baseline, probe):
            for task in store.tasks():
                if task.split != "dev":
                    continue
                view = store.view_of(task.task_id)
                steps = instantiate_macro(macro, view, menu, T.resolve_binding)
                report["dev_plan"].append({"task_id": task.task_id, "eligible": steps is not None})
                if store is baseline:
                    continue
                if steps is None:
                    raise ValueError(f"cannot bind {task.task_id}")
                plain = tuple(Step(action_id=s.action_id, binding=s.binding) for s in steps)
                body = menu.render_steps(plain)
                case = {"theorem_fingerprint": view.theorem_fingerprint,
                        "expanded_steps": [s.to_dict() for s in steps], "tactic_text": body}
                report["checks"][task.task_id] = case
                if verifier is not None:
                    artifact = Artifact(task_id=task.task_id, theorem_fingerprint=view.theorem_fingerprint,
                                        env_fingerprint=verifier.env_fingerprint(),
                                        steps=tuple(s.to_dict() for s in plain),
                                        tactic_text=body, used_macro_id=None)
                    cert = verifier.verify(artifact, task_id=task.task_id, checked_ns=0)
                    case["artifact_hash"] = artifact.artifact_hash()
                    case["certificate"] = cert.to_dict()
                    ok &= (cert.kernel_verdict == EXPECTED[task.task_id]
                           and "check_file_sha256" in cert.diagnostic
                           and (cert.reason_code == "lean_error" if EXPECTED[task.task_id] == "reject"
                                else cert.recheck_label == "lean_recheck"))
    (output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    return ok and set(report["checks"]) == set(EXPECTED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--toolchain", type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if run(args.run_dir, args.out, args.toolchain) else 1)
