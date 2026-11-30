"""Command-line entry points: validate-manifest, verify, replay, run-arm, summarize.
See docs/architecture.md, section 8.

Usage (from the repository root):
  python -m rsi validate-manifest runs/<run_id>/manifest.json
  python -m rsi verify --task <task_id> --artifact <artifact.json> [--verifier sim|lean]
                       [--snapshot runs/<run_dir> --seq seq_00 --at NS]
  python -m rsi replay runs/<run_id>
  python -m rsi run-arm --config configs/stage1.json --arm A0|A1|A2|A3|all
                        [--seed-set fixed|alt] [--repeat 2] [--runs-root runs]
                        [--crash-after TYPE:N] [--layout on_demand|prefetch_deps]
  python -m rsi summarize runs/<run_id> [runs/<run_id> ...] --out runs/summary-<name>

Exit codes: 0 ok; 1 check failed (invalid manifest, rejected artifact,
invariant violation, hash mismatch between repeats); 2 usage error;
3 not implemented / reserved arm or stage / Lean toolchain missing.
Nothing here starts a subprocess except through verifier.LeanVerifier.
Every outcome printed in stage fixture_fake_clock is simulated.

verify --verifier lean (stage pinned_lean) starts Lean only with a pinned
toolchain record. The environment variable RSI_LEAN_TOOLCHAIN_FILE names one
anywhere on disk and is the switch for this path; without it the record named
by the config's lean.toolchain_config is read, and lean.enabled must be true.
A certificate from this path carries the label lean_kernel and is not
simulated.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import schema as S

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_USAGE = 2
EXIT_NOT_IMPLEMENTED = 3

LAYOUTS = ("on_demand", "prefetch_deps")


class UsageError(Exception):
    """Bad arguments or unreadable inputs (exit 2)."""


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _err(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def _repo_root(args: argparse.Namespace) -> Path:
    return Path(getattr(args, "repo_root", None) or ".").resolve()


def _rel(path: Path, root: Path) -> str:
    """Path relative to the repository root (logs never carry local paths)."""
    path = Path(path).resolve()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _under(root: Path, text: str) -> Path:
    p = Path(text)
    return p if p.is_absolute() else root / p


def _shown(path: Path, root: Path, outside: str) -> str:
    """A path for messages: relative to the repository root, or ``outside``
    when it lies outside the repository. Never the absolute path of a file
    inside the repository."""
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return outside


def _os_error_text(exc: OSError, root: Path, outside: Optional[str] = None) -> str:
    """'<path>: <reason>' for an OSError without the OS message, which embeds the
    absolute path: the path as _shown prints it (``outside`` defaults to the
    file name) and only ``strerror``."""
    reason = exc.strerror or type(exc).__name__
    if exc.filename is None:
        return reason
    name = Path(str(exc.filename))
    return f"{_shown(name, root, outside if outside is not None else name.name)}: {reason}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m rsi",
        description="rsi-lean entry points. Every outcome of stage fixture_fake_clock is "
                    "simulated; verify --verifier lean checks one artifact with a pinned "
                    "Lean toolchain.")
    p.add_argument("--repo-root", default=".", help="repository root (default: current directory)")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate-manifest", help="schema check + recompute every digest")
    v.add_argument("manifest")
    v.add_argument("--config", default=None, help="config file (default: found by digest)")
    v.set_defaults(func=cmd_validate_manifest)

    f = sub.add_parser("verify", help="check one artifact with the independent verifier")
    f.add_argument("--task", required=True)
    f.add_argument("--artifact", required=True, help="artifact JSON (schema.Artifact)")
    f.add_argument("--verifier", choices=("sim", "lean"), default="sim")
    f.add_argument("--config", default="configs/stage1.json")
    f.add_argument("--seed-set", default="fixed")
    f.add_argument("--attempt-no", type=int, default=1)
    f.add_argument("--snapshot", default=None,
                   help="run directory whose library supplies visible macros")
    f.add_argument("--seq", default="seq_00", help="sequence of the snapshot")
    f.add_argument("--at", type=int, default=None,
                   help="snapshot time in ns (default: end of the sequence)")
    f.set_defaults(func=cmd_verify)

    r = sub.add_parser("replay", help="rebuild from logs, invariants I1-I12, hash check")
    r.add_argument("run_dir")
    r.set_defaults(func=cmd_replay)

    a = sub.add_parser("run-arm", help="simulate arms and compare repeats")
    a.add_argument("--config", required=True)
    a.add_argument("--arm", required=True, help="A0|A1|A2|A3|all (A4, B0, B1, M0, M1 reserved)")
    a.add_argument("--seed-set", default="fixed")
    a.add_argument("--repeat", type=int, default=1)
    a.add_argument("--runs-root", default="runs")
    a.add_argument("--crash-after", default=None,
                   help="TYPE:N: crash repeat 0 after the Nth event of TYPE, then resume it")
    a.add_argument("--layout", choices=LAYOUTS, default="on_demand",
                   help="physical layout (timing only; prefetch_deps for the T08 check)")
    a.set_defaults(func=cmd_run_arm)

    s = sub.add_parser("summarize", help="paired summary over one run per arm")
    s.add_argument("run_dirs", nargs="+")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_summarize)
    return p


# ---------------------------------------------------------------- validate-manifest
def cmd_validate_manifest(args: argparse.Namespace) -> int:
    from . import manifest as M
    root = _repo_root(args)
    path = _under(root, args.manifest)
    if not path.is_file():
        raise UsageError(f"no manifest at {_rel(path, root)}")
    cfg = _under(root, args.config) if args.config else None
    problems = M.validate_manifest_file(path, repo_root=root, config_path=cfg)
    for prob in problems:
        _out(f"problem: {prob}")
    _out(f"{_rel(path, root)}: {'valid' if not problems else f'{len(problems)} problem(s)'}")
    return EXIT_OK if not problems else EXIT_CHECK_FAILED


# ---------------------------------------------------------------- verify
def _snapshot(run_dir: Path, seq_id: str, at_ns: Optional[int]):
    """IndexSnapshot + visible macros of one sequence of a run at a time. A run
    directory without library.jsonl, or without any library record of
    ``seq_id``, is a usage error."""
    from .events import IndexSnapshot
    rows = []
    lib = run_dir / "library.jsonl"
    if not lib.is_file():
        raise UsageError(f"{run_dir.name} has no library.jsonl")
    for line in lib.read_text(encoding="utf-8").split("\n")[:-1]:
        rows.append(json.loads(line))
    if not any(r.get("seq_id") == seq_id for r in rows):
        raise UsageError(f"{run_dir.name}/library.jsonl has no record of sequence {seq_id!r} "
                         "(--seq)")
    t = at_ns if at_ns is not None else (1 << 62)
    version, visible, evidence = 0, 0, []
    for r in rows:
        if r.get("record_type") == "index_version" and r.get("seq_id") == seq_id:
            rec = r["record"]
            if rec["visible_ns"] <= t and rec["index_version"] > version:
                version, visible = rec["index_version"], rec["visible_ns"]
    for r in sorted((r for r in rows if r.get("record_type") == "index_version"
                     and r.get("seq_id") == seq_id), key=lambda r: r["record"]["index_version"]):
        rec = r["record"]
        if rec["index_version"] <= version:
            evidence = [e for e in evidence if e not in rec.get("removed_ids", [])]
            evidence += [e for e in rec.get("added_ids", []) if e not in evidence]
    macros = {r["record"]["macro_id"]: r["record"] for r in rows
              if r.get("record_type") == "macro" and r.get("seq_id") == seq_id
              and r["record"]["visible_ns"] <= t}
    snap = IndexSnapshot(index_version=version, visible_ns=visible,
                         evidence_ids=tuple(sorted(evidence)), macro_ids=tuple(sorted(macros)))
    return snap, macros


def _lean_toolchain(config: Dict[str, Any], root: Path):
    """(toolchain, limits, None) for the Lean path of verify, or (None, None,
    detail) when Lean must not be started.

    The record is the file named by the environment variable
    RSI_LEAN_TOOLCHAIN_FILE when that is set; setting it is also the switch
    for this path. Otherwise it is the config's lean.toolchain_config, and
    lean.enabled must be true as well. The detail never holds a path: an
    unreadable or invalid record is named by the error type (and, for a
    refused record, the loader's message), an executable that is absent or
    differs from the record by 'toolchain_missing', and a lean_path that
    cannot be used by the text of verifier.lean_path_problem."""
    from . import verifier as V
    lean_cfg = config.get("lean") or {}
    override = os.environ.get(V.TOOLCHAIN_FILE_ENV, "")
    if override:
        tc_path = Path(override)
    elif lean_cfg.get("toolchain_config"):
        tc_path = _under(root, str(lean_cfg["toolchain_config"]))
    else:
        return None, None, "toolchain_missing (no toolchain record is named)"
    try:
        toolchain, limits = V.load_toolchain(tc_path)
    except V.VerificationError as exc:
        return None, None, f"toolchain_missing ({type(exc).__name__}: {exc})"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, None, f"toolchain_missing ({type(exc).__name__})"
    if not V.lean_available(toolchain):
        return None, None, "toolchain_missing"
    problem = V.lean_path_problem(toolchain.lean_path)
    if problem is not None:
        return None, None, problem
    if not override and not lean_cfg.get("enabled", False):
        return None, None, "lean.enabled is false"
    return toolchain, limits, None


def cmd_verify(args: argparse.Namespace) -> int:
    from . import manifest as M
    from . import theorem as T
    from . import verifier as V
    from .events import IndexSnapshot
    root = _repo_root(args)
    cfg_path = _under(root, args.config)
    config = M.load_config(cfg_path)
    art_path = _under(root, args.artifact)
    try:
        artifact = S.Artifact.from_dict(json.loads(art_path.read_text(encoding="utf-8")))
        artifact.validate()
    except OSError as exc:
        # the path relative to the repository root (as given when outside it)
        # and the OS reason only: the OS message embeds the absolute path
        raise UsageError(f"cannot read artifact {_shown(art_path, root, args.artifact)}: "
                         f"{exc.strerror or type(exc).__name__}") from None
    except ValueError as exc:
        raise UsageError(f"cannot read artifact {_shown(art_path, root, args.artifact)}: "
                         f"{exc}") from None
    store = T.FixtureStore(root / config["fixtures_root"])
    if args.verifier == "lean":
        toolchain, limits, refusal = _lean_toolchain(config, root)
        if refusal is not None:
            note = ("no process was started; the Lean path needs a pinned toolchain record "
                    f"(environment variable {V.TOOLCHAIN_FILE_ENV})")
            _out(json.dumps({"verifier": "lean", "kernel_verdict": "infra_error",
                             "reason_code": "toolchain_missing", "detail": refusal,
                             "note": note}, sort_keys=True))
            return EXIT_NOT_IMPLEMENTED
        lv = V.LeanVerifier(toolchain, limits, store, store.grant_hidden("lean_verifier"),
                            root / "runs" / "verify")
        lean_env = lv.env_fingerprint()
        sim_env = M.env_fingerprint(M.sim_env_descriptor(config, repo_root=root))
        if artifact.env_fingerprint == sim_env:
            # A stage-1 artifact of this configuration is checked as the same
            # steps and text stamped with the Lean environment. An artifact
            # with any other fingerprint is checked as it is: the verifier
            # answers env_mismatch unless the fingerprint is its own.
            artifact = S.Artifact.from_dict(dict(artifact.to_dict(), env_fingerprint=lean_env))
            _err("note: the artifact carries the simulated environment fingerprint of this "
                 "configuration; it is checked as stamped with the Lean environment "
                 f"fingerprint {lean_env}")
        cert = lv.verify(artifact, task_id=args.task, checked_ns=0)
    else:
        env = M.env_fingerprint(M.sim_env_descriptor(config, repo_root=root))
        costs = config["costs"]
        sv = V.SimVerifier(store, store.grant_hidden("sim_verifier"), env_fingerprint=env,
                           menu=store.actions(), verify_base_ns=costs["verify_base_ns"],
                           verify_per_step_ns=costs["verify_per_step_ns"])
        if args.snapshot:
            snap, macros = _snapshot(_under(root, args.snapshot), args.seq, args.at)
        else:
            snap, macros = IndexSnapshot(index_version=0, visible_ns=0, evidence_ids=(),
                                         macro_ids=()), {}
        if args.seed_set not in config["seed_sets"]:
            raise UsageError(f"unknown seed set {args.seed_set!r}")
        seed = int(config["seed_sets"][args.seed_set]["sim"])
        cert = sv.verify(artifact, task_id=args.task, library=snap, macros=macros, seed=seed,
                         attempt_no=args.attempt_no, checked_ns=0)
        _err(S.SIMULATED_BANNER)
    _out(json.dumps(cert.to_dict(), indent=2, sort_keys=True, ensure_ascii=False))
    return EXIT_OK if cert.kernel_verdict == "accept" else EXIT_CHECK_FAILED


# ---------------------------------------------------------------- replay
def cmd_replay(args: argparse.Namespace) -> int:
    from . import replay as R
    root = _repo_root(args)
    run_dir = _under(root, args.run_dir)
    if not (run_dir / "manifest.json").is_file():
        raise UsageError(f"{_rel(run_dir, root)} is not a run directory")
    report = R.replay_log(run_dir, repo_root=root)
    _out(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    ok = report["ok"] and report["hashes_match"]
    _out(f"replay {_rel(run_dir, root)}: {'ok' if ok else 'FAILED'} (simulated)")
    return EXIT_OK if ok else EXIT_CHECK_FAILED


# ---------------------------------------------------------------- run-arm
def cmd_run_arm(args: argparse.Namespace) -> int:
    from . import manifest as M
    from . import replay as R
    from .resource import PhysicalLayout
    root = _repo_root(args)
    if args.arm == "all":
        arms = list(S.IMPLEMENTED_ARMS)
    elif args.arm in S.RESERVED_ARMS:
        _out(f"arm {args.arm} is an extension point reserved for a later stage")
        return EXIT_NOT_IMPLEMENTED
    elif args.arm in S.IMPLEMENTED_ARMS:
        arms = [args.arm]
    else:
        raise UsageError(f"unknown arm {args.arm!r}")
    if args.repeat < 1:
        raise UsageError("--repeat must be at least 1")
    crash = R.CrashPoint.parse(args.crash_after) if args.crash_after else None
    layout = PhysicalLayout(args.layout)
    cfg = _under(root, args.config)
    runs_root = _under(root, args.runs_root)
    failed = False
    _out(S.SIMULATED_BANNER)
    for arm in arms:
        results = []
        for k in range(args.repeat):
            t0 = time.monotonic()
            try:
                res = R.run_arm(cfg, arm, runs_root=runs_root, repo_root=root,
                                seed_set=args.seed_set, repeat_index=k, layout=layout,
                                crash=crash if k == 0 else None)
            except R.SimulatedCrash as exc:
                man = M.build_manifest(M.load_config(cfg), arm, repo_root=root,
                                       seed_set=args.seed_set, repeat_index=k)
                crashed = runs_root / R.run_dir_name(man.run_id, k, layout)
                _out(f"{arm} r{k}: {exc}; resuming {_rel(crashed, root)}")
                res = R.resume(crashed, repo_root=root)
            secs = time.monotonic() - t0
            results.append(res)
            _out(f"{arm} r{k}: {_rel(res.run_dir, root)}  events {res.hashes['events'][:16]}  "
                 f"decisions {res.hashes['decisions'][:16]}  ({secs:.2f} s wall)")
        for k in range(1, len(results)):
            bad = R.pair_mismatches(results[0], results[k])
            if bad:
                failed = True
                where = R.first_difference(results[0].run_dir, results[k].run_dir)
                _out(f"{arm}: r0 and r{k} differ in {bad}; first difference {where}")
            else:
                _out(f"{arm}: r0 and r{k} identical hashes (events, decisions, attempts, "
                     "feedback, certificates, library; host metadata excluded)")
    return EXIT_CHECK_FAILED if failed else EXIT_OK


# ---------------------------------------------------------------- summarize
def cmd_summarize(args: argparse.Namespace) -> int:
    from . import metrics
    root = _repo_root(args)
    dirs = [_under(root, d) for d in args.run_dirs]
    for d in dirs:
        if not (d / "manifest.json").is_file():
            raise UsageError(f"{_rel(d, root)} is not a run directory")
    out = _under(root, args.out)
    metrics.summarize(dirs, out, repo_root=root)
    _out((out / "summary.md").read_text(encoding="utf-8").rstrip("\n"))
    _out(f"wrote {_rel(out / 'summary.json', root)} and {_rel(out / 'summary.md', root)}")
    return EXIT_OK


# ---------------------------------------------------------------- main
def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:          # argparse exits 2 on usage errors, 0 on --help
        return int(exc.code or 0)
    try:
        return int(args.func(args))
    except UsageError as exc:
        _err(f"usage error: {exc}")
        return EXIT_USAGE
    except NotImplementedError as exc:
        _err(f"not implemented: {exc}")
        return EXIT_NOT_IMPLEMENTED
    except OSError as exc:
        _err(f"error: {type(exc).__name__}: {_os_error_text(exc, _repo_root(args))}")
        return EXIT_CHECK_FAILED
    except (S.SchemaError, ValueError, KeyError, RuntimeError) as exc:
        _err(f"error: {type(exc).__name__}: {exc}")
        return EXIT_CHECK_FAILED
