"""Optional CI helper for stage pinned_lean.

Two subcommands, both run from the repository root by the optional `lean` job
of .github/workflows/tests.yml.

    python -X utf8 -B .github/scripts/lean_fixture_check.py prepare \
        --out <project dir> --toolchain <leanprover/lean4:vX.Y.Z> --mathlib-rev <rev>

copies fixtures/lean into a fresh Lake project directory outside the checkout
and fills the <pinned> markers of the placeholder lakefile and lean-toolchain
there. The committed placeholders are never edited.

    python -X utf8 -B .github/scripts/lean_fixture_check.py check \
        --project <project dir> --lean <lean executable> --lean-path <LEAN_PATH> \
        --report <report dir>

builds the pinned toolchain record (executable hash, toolchain name, Mathlib
revision from lake-manifest.json, olean digest, Common.lean hash), then sends
the reference artifact of every fixture task whose reference an arm can
reproduce, and the native_decide trap of tr_frob_01, through
rsi.verifier.LeanVerifier, the only component that starts a process. Tasks
whose goal graph marks the reference unreachable are listed under not_sent
(the fixed-menu precheck refuses their text). It writes
<report dir>/lean_report.json and exits 1 unless every reference artifact
sent is accepted and the trap is rejected.

This helper installs nothing; the workflow installs the toolchain. Until this
job has run and passed, every Lean file in fixtures/ stays unchecked.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from rsi import schema as S  # noqa: E402
from rsi import theorem as T  # noqa: E402
from rsi import verifier as V  # noqa: E402

FIXTURES = REPO / "fixtures"
MATHLIB_URL = "https://github.com/leanprover-community/mathlib4"
REPO_MARKER = "<pinned mathlib repository>"
REV_MARKER = "<pinned 40-hex revision>"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def cmd_prepare(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    if out == REPO or REPO in out.parents:
        print("prepare: the project directory must be outside the checkout", file=sys.stderr)
        return 2
    if out.exists() and any(out.iterdir()):
        print("prepare: the project directory must be new or empty", file=sys.stderr)
        return 2
    src = FIXTURES / "lean"
    lakefile = (src / "lakefile.lean").read_text(encoding="utf-8")
    if REPO_MARKER not in lakefile or REV_MARKER not in lakefile:
        print("prepare: placeholder markers not found in fixtures/lean/lakefile.lean",
              file=sys.stderr)
        return 1
    shutil.copytree(src / "RsiLean", out / "RsiLean")
    lakefile = lakefile.replace(REPO_MARKER, MATHLIB_URL).replace(REV_MARKER, args.mathlib_rev)
    _write(out / "lakefile.lean", lakefile)
    _write(out / "lean-toolchain", args.toolchain.strip() + "\n")
    print(f"prepared Lake project: toolchain {args.toolchain}, mathlib {args.mathlib_rev}")
    return 0


def _toolchain(args: argparse.Namespace) -> V.LeanToolchain:
    project = Path(args.project).resolve()
    manifest_path = project / "lake-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    revs = [p.get("rev") for p in manifest.get("packages", []) if p.get("name") == "mathlib"]
    if len(revs) != 1 or not revs[0]:
        raise SystemExit("check: lake-manifest.json has no single mathlib entry")
    entries = [e for e in args.lean_path.split(os.pathsep) if e]
    lean_path = tuple(str(Path(e).resolve()) for e in entries if Path(e).is_dir())
    if not lean_path:
        raise SystemExit("check: LEAN_PATH has no existing directory")
    olean = V.olean_tree_digest(lean_path)  # the digest LeanVerifier recomputes before each launch
    exe = Path(args.lean).resolve()
    return V.LeanToolchain(
        lean_executable=str(exe), lean_sha256=_sha256_file(exe),
        toolchain_name=(project / "lean-toolchain").read_text(encoding="utf-8").strip(),
        mathlib_rev=str(revs[0]), lake_manifest_sha256=_sha256_file(manifest_path),
        lean_path=lean_path, olean_digest=olean, max_heartbeats=args.max_heartbeats,
        common_lean_sha256=_sha256_file(FIXTURES / "lean" / "RsiLean" / "Common.lean"))


def cmd_check(args: argparse.Namespace) -> int:
    if not Path(args.lean).is_file():
        print("check: the pinned Lean executable is not available", file=sys.stderr)
        return 3
    tc = _toolchain(args)
    if not V.lean_available(tc):
        print("check: the pinned Lean executable is not available", file=sys.stderr)
        return 3
    limits = V.LeanLimits(timeout_ns=args.timeout_s * 1_000_000_000,
                          memory_bytes=args.memory_bytes, output_bytes=args.output_bytes)
    report_dir = Path(args.report).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    store = T.FixtureStore(FIXTURES)
    graphs = store.grant_hidden("consistency_check")
    lv = V.LeanVerifier(tc, limits, store, store.grant_hidden("lean_verifier"),
                        report_dir / "work")
    env = lv.env_fingerprint()
    menu = store.actions()

    def artifact(task_id: str, steps: List[S.Step]) -> S.Artifact:
        return S.Artifact(task_id=task_id,
                          theorem_fingerprint=store.task(task_id).theorem_fingerprint,
                          env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                          tactic_text=menu.render_steps(steps), used_macro_id=None)

    cases: List[Dict[str, Any]] = []
    not_sent: List[Dict[str, Any]] = []
    for task in sorted(store.tasks(), key=lambda t: t.task_id):
        graph = store.goal_graph(task.task_id, graphs)
        if not graph.reference_reachable:
            # No arm can reproduce this hidden reference, and the fixed-menu precheck
            # refuses its text (a step outside the menu, or a binding the binder does
            # not derive from the statement), so it cannot be sent through LeanVerifier.
            not_sent.append({"task_id": task.task_id, "split": task.split,
                             "reason": graph.unreachable_reason})
            print(f"{task.task_id:<16} {'reference':<20} not sent ({graph.unreachable_reason})")
            continue
        steps = list(graph.reference_path())
        cases.append({"case": "reference", "task_id": task.task_id, "split": task.split,
                      "expect": "accept", "artifact": artifact(task.task_id, steps)})
    cases.append({"case": "trap_native_decide", "task_id": "tr_frob_01", "split": "train",
                  "expect": "reject",
                  "artifact": artifact("tr_frob_01",
                                       [S.Step(action_id="native_decide_close", binding={})])})
    rows: List[Dict[str, Any]] = []
    failures = 0
    for c in cases:
        cert = lv.verify(c["artifact"], task_id=c["task_id"], checked_ns=0)
        ok = cert.kernel_verdict == c["expect"]
        failures += 0 if ok else 1
        rows.append({"case": c["case"], "task_id": c["task_id"], "split": c["split"],
                     "expect": c["expect"], "verdict": cert.kernel_verdict,
                     "reason_code": cert.reason_code, "ok": ok,
                     "evidence_label": cert.evidence_label, "diagnostic": cert.diagnostic})
        print(f"{c['task_id']:<16} {c['case']:<20} {cert.kernel_verdict:<12} "
              f"{cert.reason_code or '-':<20} {'ok' if ok else 'UNEXPECTED'}")
    report = {"label": "lean_kernel", "helper": "lean_fixture_check (stage pinned_lean)",
              "toolchain": tc.to_record(), "env_fingerprint": env,
              "limits": {"timeout_ns": limits.timeout_ns, "memory_bytes": limits.memory_bytes,
                         "output_bytes": limits.output_bytes},
              "not_covered": "modeled goal-graph edges other than the reference paths; the "
                             "hidden Solution.lean of the tasks listed in not_sent",
              "not_sent": not_sent, "rows": rows, "failures": failures}
    _write(report_dir / "lean_report.json",
           json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"{len(rows) - failures}/{len(rows)} cases as expected")
    return 0 if failures == 0 else 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="write the pinned Lake project outside the checkout")
    p.add_argument("--out", required=True)
    p.add_argument("--toolchain", required=True)
    p.add_argument("--mathlib-rev", required=True)
    c = sub.add_parser("check", help="send the reference artifact of every task with a "
                                     "reachable reference, and the native_decide trap, through "
                                     "LeanVerifier; list the other tasks under not_sent")
    c.add_argument("--project", required=True)
    c.add_argument("--lean", required=True, help="the pinned lean executable (not the elan proxy)")
    c.add_argument("--lean-path", required=True, help="LEAN_PATH as printed by lake env")
    c.add_argument("--report", required=True)
    c.add_argument("--max-heartbeats", type=int, default=200000)
    c.add_argument("--timeout-s", type=int, default=60)
    c.add_argument("--memory-bytes", type=int, default=4294967296)
    c.add_argument("--output-bytes", type=int, default=1048576)
    args = ap.parse_args(argv)
    return cmd_prepare(args) if args.cmd == "prepare" else cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
