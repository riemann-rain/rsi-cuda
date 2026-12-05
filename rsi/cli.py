"""Command-line entry points: validate-manifest, verify, replay, run-arm, summarize,
physical and live. See docs/architecture.md, section 8.

Usage (from the repository root):
  python -m rsi validate-manifest runs/<run_id>/manifest.json
  python -m rsi verify --task <task_id> --artifact <artifact.json> [--verifier sim|lean]
                       [--snapshot runs/<run_dir> --seq seq_00 --at NS]
  python -m rsi replay runs/<run_id>
  python -m rsi run-arm --config configs/stage1.json --arm A0|A1|A2|A3|all
                        [--seed-set fixed|alt] [--repeat 2] [--runs-root runs]
                        [--crash-after TYPE:N] [--layout on_demand|prefetch_deps]
  python -m rsi summarize runs/<run_id> [runs/<run_id> ...] --out runs/summary-<name>
  python -m rsi physical pin --model-dir DIR [--out configs/model.local.json]
                             [--dtype float16] [--prepend-token-ids 1,2]
  python -m rsi physical run --config configs/physical.json --backend toy|torch
                             [--device cuda|cpu] [--model-config FILE] [--session N]
                             [--runs-root runs] [--layouts NAME,NAME] [--smoke]
  python -m rsi physical compare SESSION_DIR [SESSION_DIR ...] [--out DIR] [--config FILE]
  python -m rsi live table [--config FILE] [--runs-root DIR] [--parallel N]
  python -m rsi live wtable [--config FILE] [--runs-root DIR] [--model-config FILE]
                            [--device cuda|cpu] [--role primary|secondary]
  python -m rsi live calibrate [--config FILE] [--runs-root DIR] [--model-config FILE]
                               [--device cuda|cpu]
  python -m rsi live predict [--config FILE] [--runs-root DIR] [--draws N]
  python -m rsi live run [--config FILE] [--runs-root DIR] [--model-config FILE]
                         [--device cuda|cpu] [--continue] [--max-blocks N] [--smoke]
                         [--arms A0,A1,A2]
  python -m rsi live audit BLOCK_DIR
  python -m rsi live summarize STAGE3_ROOT --out DIR

Exit codes: 0 ok; 1 check failed (invalid manifest, rejected artifact,
invariant violation, hash mismatch between repeats); 2 usage error;
3 not implemented / reserved arm or stage / Lean toolchain missing.
Nothing here starts a subprocess except through verifier.LeanVerifier and
verifier.LeanSessionChecker.
Every outcome printed in stage fixture_fake_clock is simulated.

verify --verifier lean (stage pinned_lean) starts Lean only with a pinned
toolchain record. The environment variable RSI_LEAN_TOOLCHAIN_FILE names one
anywhere on disk and is the switch for this path; without it the record named
by the config's lean.toolchain_config is read, and lean.enabled must be true.
A certificate from this path carries the label lean_kernel and is not
simulated.

The sixth entry point, ``physical`` (stage physical_factorial), executes one
frozen scoring workload under several layouts and compares them. Its numbers
are simulated on the toy backend and measured on the torch backend; the
first line it prints says which. ``physical run`` exits 0 for a complete
session whose logical records are identical under every layout (whatever the
layouts cost), 1 for a logical difference or an incomplete session, 2 for a
usage error (an existing session directory included), 3 when nothing can be
measured. ``physical pin`` exits 1 for a refused model directory.
``physical compare`` exits 1 for a mismatch, an incomplete session or a
session without identical records. The other entry points answer a manifest
of that stage with a pointer to ``physical compare`` (exit 2). This module
times nothing for the physical command.

The seventh entry point, ``live`` (stage fixed_library_online): ``live
table`` and ``live wtable`` build the pilot tables, ``live calibrate`` the
calibration, ``live predict`` the prediction on a virtual clock, ``live run``
the live blocks; ``live audit`` checks a block against the verdict table and
``live summarize`` summarizes a complete schedule. ``live table``, ``live
calibrate`` and ``live run`` start the persistent checkers of
verifier.LeanSessionChecker, and ``live table`` also the fresh-process
verifier. They exit 3 when the toolchain record, the session record, the
scorer or a guard is unavailable, and then start nothing. run-arm answers a
config of that stage, and summarize and validate-manifest a manifest of it,
with a pointer to ``live`` (exit 2); verify --config and validate-manifest
--config reject such a config as invalid (exit 1). replay dispatches a block
of that stage to livereplay and exits 1 when an invariant fails or cannot be
checked; a block without a manifest (a calibration block or a crashed block)
and a stage-3 root are usage errors (exit 2), the root with a pointer to
``live summarize``.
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
from .backend import BackendUnavailable, ExecutionError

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
    p.description = (
        "rsi-lean entry points: validate-manifest, verify, replay, run-arm and summarize "
        "(stage fixture_fake_clock: all outcomes simulated; verify --verifier lean checks "
        "one artifact with a pinned Lean toolchain), physical (stage "
        "physical_factorial: one scoring workload under several layouts; numbers simulated "
        "on the toy backend, measured on the torch backend), and live (stage "
        "fixed_library_online: pilot tables, calibration, prediction, live blocks, audit and "
        "summary; numbers measured on one machine or predicted from measured tables; replay "
        "also replays a live block).")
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

    r = sub.add_parser("replay", help="rebuild from logs, invariants I1-I12 (I1-I16 for a live "
                                      "block), hash check")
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

    ph = sub.add_parser("physical", help="one scoring workload under several layouts "
                                         "(stage physical_factorial)")
    act = ph.add_subparsers(dest="action", required=True)
    pin = act.add_parser("pin", help="hash a local model directory into an untracked pin file")
    pin.add_argument("--model-dir", required=True)
    pin.add_argument("--out", default="configs/model.local.json")
    pin.add_argument("--dtype", default="float16")
    pin.add_argument("--prepend-token-ids", default="", help="comma-separated ids")
    run = act.add_parser("run", help="run one session, then summarise it")
    run.add_argument("--config", required=True)
    run.add_argument("--backend", required=True, choices=("toy", "torch"))
    run.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    run.add_argument("--model-config", default="configs/model.local.json")
    run.add_argument("--session", type=int, default=0, help="session index (default 0)")
    run.add_argument("--runs-root", default="runs")
    run.add_argument("--layouts", default=None,
                     help="comma-separated layout names; marks the session not preregistered")
    run.add_argument("--smoke", action="store_true",
                     help="first requests of every sequence, one cycle, no paced block; "
                          "marks the session not preregistered")
    cmp_ = act.add_parser("compare", help="re-derive verdict and summary of sessions")
    cmp_.add_argument("session_dirs", nargs="+")
    cmp_.add_argument("--out", default=None)
    cmp_.add_argument("--config", default=None, help="config file (default: found by digest)")
    ph.set_defaults(func=cmd_physical)
    lv = sub.add_parser("live", help="stage fixed_library_online: pilot tables, calibration, "
                                     "prediction, live blocks, audit, summary")
    lact = lv.add_subparsers(dest="action", required=True)
    for name in ("table", "wtable", "calibrate", "predict", "run"):
        q = lact.add_parser(name)
        q.add_argument("--config", default="configs/stage3.json")
        q.add_argument("--runs-root", default="runs")
        if name == "table":
            q.add_argument("--parallel", type=int, default=3)
        if name in ("wtable", "calibrate", "run"):
            q.add_argument("--model-config", default="configs/model.local.json")
            q.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
        if name == "wtable":
            q.add_argument("--role", choices=("primary", "secondary"), default="primary")
        if name == "predict":
            q.add_argument("--draws", type=int, default=None)
        if name == "run":
            q.add_argument("--continue", dest="cont", action="store_true")
            q.add_argument("--max-blocks", type=int, default=None)
            q.add_argument("--smoke", action="store_true")
            q.add_argument("--arms", default="A0,A1,A2")
    au = lact.add_parser("audit")
    au.add_argument("block_dir")
    su = lact.add_parser("summarize")
    su.add_argument("stage3_root")
    su.add_argument("--out", required=True)
    lv.set_defaults(func=cmd_live)
    return p


def _physical_guard(manifest: Path, root: Path) -> None:
    """A manifest of stage physical_factorial, or a session directory, is
    answered by ``physical compare``: a usage error that says so."""
    stage = None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        stage = data.get("stage") if isinstance(data, dict) else None
    except (OSError, ValueError):
        pass
    if stage == S.PHYSICAL_STAGE or (manifest.parent / "session.json").is_file():
        raise UsageError(f"{_rel(manifest.parent, root)} belongs to stage {S.PHYSICAL_STAGE}; "
                         "use `python -m rsi physical compare <session directory>`")


def _stage3_root_guard(path: Path, root: Path, hint: str) -> None:
    """A stage-3 root (a directory with ``pilot/`` and no manifest) is not a
    run directory: a usage error that ends with ``hint`` (exit 2). It holds
    a session.json, so it is asked about before _physical_guard."""
    if (path / "pilot").is_dir() and not (path / "manifest.json").is_file():
        raise UsageError(f"{_rel(path, root)} is a root of stage {S.LIVE_STAGES[0]}, not a "
                         f"run directory; {hint}")


# ---------------------------------------------------------------- validate-manifest
def cmd_validate_manifest(args: argparse.Namespace) -> int:
    from . import manifest as M
    root = _repo_root(args)
    path = _under(root, args.manifest)
    if not path.is_file():
        raise UsageError(f"no manifest at {_rel(path, root)}")
    _physical_guard(path, root)
    _live_guard(path, root, "audit <block directory>")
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
    if _stage_of(run_dir / "manifest.json") in S.LIVE_STAGES:
        from . import livereplay as LR
        violations, report = LR.replay_block(run_dir, repo_root=root)
        _out(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
        # an invariant that could not be checked (missing input) fails the replay
        ok = not violations and bool(report.get("ok"))
        missing = list(report.get("not_checked") or [])
        note = f"; not checked: {', '.join(missing)}" if missing else ""
        _out(f"replay {_rel(run_dir, root)}: {'ok' if ok else 'FAILED'} (live block{note})")
        return EXIT_OK if ok else EXIT_CHECK_FAILED
    _stage3_root_guard(run_dir, root, "replay takes one block directory under blocks/, and "
                       "`python -m rsi live summarize <stage3 root> --out <dir>` the root")
    _physical_guard(run_dir / "manifest.json", root)
    if not (run_dir / "manifest.json").is_file():
        if (run_dir / "block.json").is_file():
            raise UsageError(f"{_rel(run_dir, root)} is a live block without a manifest (a "
                             "calibration block or a crashed block); replay needs the manifest")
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
    elif args.arm in ("B0", "B1"):
        _out(f"arm {args.arm} is the label of a layout of the physical command, not a value "
             "of run-arm --arm; see `python -m rsi physical run`")
        return EXIT_NOT_IMPLEMENTED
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
    _live_guard(cfg, root, "run")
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
        _stage3_root_guard(d, root, "use `python -m rsi live summarize <stage3 root> --out "
                           "<dir>`")
        _physical_guard(d / "manifest.json", root)
        _live_guard(d / "manifest.json", root, "summarize <stage3 root> --out <dir>")
        if not (d / "manifest.json").is_file():
            raise UsageError(f"{_rel(d, root)} is not a run directory")
    out = _under(root, args.out)
    metrics.summarize(dirs, out, repo_root=root)
    _out((out / "summary.md").read_text(encoding="utf-8").rstrip("\n"))
    _out(f"wrote {_rel(out / 'summary.json', root)} and {_rel(out / 'summary.md', root)}")
    return EXIT_OK


# ---------------------------------------------------------------- physical
def _refusal_line(exc: BaseException, code: str) -> str:
    """One line for a refusal: the reason code and, when the error carries a
    detail without any path separator, that detail."""
    detail = str(exc)
    detail = detail[len(code) + 2:] if detail.startswith(code + ": ") else ""
    if not detail or "/" in detail or "\\" in detail:
        return f"not available: {code}"
    return f"not available: {code} ({detail})"


def physical_exit_code(status: str, label: Optional[str]) -> int:
    """Exit code of ``physical run`` for a session status and identity label:
    3 refused (nothing was measured), 1 incomplete or a label other than
    'physical', 0 otherwise. A physical difference between the layouts, or
    its absence, never changes the exit code."""
    if status == "refused":
        return EXIT_NOT_IMPLEMENTED
    return EXIT_OK if status == "complete" and label == "physical" else EXIT_CHECK_FAILED


def _physical_pin(args: argparse.Namespace, root: Path) -> int:
    from . import modelpin
    try:
        ids = [int(part) for part in args.prepend_token_ids.split(",") if part.strip()]
    except ValueError:
        raise UsageError("--prepend-token-ids takes comma-separated integers") from None
    out = _under(root, args.out).resolve()
    inside = out == root or root in out.parents
    if inside and not (out.parent == root / "configs" and out.name.endswith(".local.json")) \
            and root / "runs" not in out.parents:
        raise UsageError("inside the repository a pin file must be configs/<name>.local.json "
                         "(git-ignored): it holds a local path")
    if not out.parent.is_dir():
        raise UsageError(f"the directory of {out.name} does not exist")
    try:
        pin = modelpin.make_pin(_under(root, args.model_dir), repo_root=root, dtype=args.dtype,
                                prepend_token_ids=ids)
        modelpin.write_pin(out, pin)
    except modelpin.ModelPinError as exc:
        _err("pin refused" + _refusal_line(exc, exc.code)[len("not available"):])
        return EXIT_CHECK_FAILED
    _out(f"wrote {_shown(out, root, out.name)} (a local path is in it; never commit it)")
    return EXIT_OK


def _physical_run(args: argparse.Namespace, root: Path) -> int:
    from . import physical as P
    from .backend import make_backend
    from .resource import LAYOUT_TABLE
    cfg = _under(root, args.config)
    if not cfg.is_file():
        raise UsageError(f"no config at {_shown(cfg, root, cfg.name)}")
    if args.session < 0:
        raise UsageError("--session must not be negative")
    layouts = None
    if args.layouts is not None:
        layouts = [name.strip() for name in args.layouts.split(",") if name.strip()]
        if not layouts:
            raise UsageError("--layouts needs at least one layout name")
        unknown = sorted(set(layouts) - set(LAYOUT_TABLE))
        if unknown:
            raise UsageError(f"unknown layout {unknown[0]!r}; the layouts are "
                             f"{list(LAYOUT_TABLE)}")
    try:
        config = P.load_physical_config(cfg)
        backend = make_backend(
            args.backend, device=args.device, execution=config["execution"],
            budget=config["budget"], toy=config["toy"], repo_root=root,
            model_config=_under(root, args.model_config) if args.backend == "torch" else None)
        result = P.run_session(cfg, backend, repo_root=root,
                               runs_root=_under(root, args.runs_root),
                               session_index=args.session, layouts=layouts, smoke=args.smoke,
                               notify=_out)
    except P.SessionDirError as exc:
        raise UsageError(str(exc)) from None
    except Exception as exc:
        code = P.refusal_code(exc)
        if code is None:
            raise
        _err(_refusal_line(exc, code))
        return EXIT_NOT_IMPLEMENTED
    rel = _shown(result.session_dir, root, result.session_dir.name)
    if result.status == "refused":
        _err(f"not available: {result.reason}")
        return EXIT_NOT_IMPLEMENTED
    _out(f"session {rel}")
    if result.status != "complete":
        _err(f"session incomplete: {result.reason}")
        return EXIT_CHECK_FAILED
    _out(f"identity: {result.label}")
    summary = json.loads((result.session_dir / "summary.json").read_text(encoding="utf-8"))
    for line in _primary_lines(config["analysis"]["primary"], summary["contrasts"]):
        _out(line)
    _out(f"wrote {rel}/summary.json and {rel}/summary.md")
    return physical_exit_code(result.status, result.label)


def _primary_lines(primary: Any, rows: Any) -> List[str]:
    """One line per preregistered contrast: its name and its label only."""
    lines = []
    for name, regime, statistic in primary:
        label = next((row["label"] for row in rows if (row["contrast"], row["regime"],
                                                       row["statistic"]) == (name, regime,
                                                                             statistic)),
                     "not_available")
        lines.append(f"contrast {name} {regime} {statistic}: {label}")
    return lines


def _physical_compare(args: argparse.Namespace, root: Path) -> int:
    from . import physmetrics as PM
    dirs = [_under(root, d) for d in args.session_dirs]
    for d in dirs:
        if not (d / "session.json").is_file():
            raise UsageError(f"{_shown(d, root, d.name)} is not a session directory")
    out = _under(root, args.out) if args.out else None
    report = PM.compare_sessions(dirs, repo_root=root, out_dir=out,
                                 config_path=_under(root, args.config) if args.config else None)
    _out(report["banner"])
    for d, entry in zip(dirs, report["sessions"]):
        _out(f"session {_shown(d, root, d.name)}: status {entry['status']}, identity "
             f"{entry['identity']}, summary "
             + ("equal to its re-derivation" if entry["summary_equal"] else "not confirmed"))
        for problem in entry["problems"]:
            _out(f"  problem: {problem}")
        for row in entry["contrasts"]:
            if row["primary"]:
                _out(f"  contrast {row['contrast']} {row['regime']} {row['statistic']}: "
                     f"{row['label']}")
    if out is not None:
        rel = _shown(out, root, out.name)
        _out(f"wrote {rel}/compare.json and {rel}/compare.md")
    return EXIT_OK if report["ok"] else EXIT_CHECK_FAILED


def cmd_physical(args: argparse.Namespace) -> int:
    root = _repo_root(args)
    if args.action == "pin":
        return _physical_pin(args, root)
    if args.action == "run":
        return _physical_run(args, root)
    return _physical_compare(args, root)


# ---------------------------------------------------------------- live (stage fixed_library_online)
LIVE_REFUSED_ARMS = ("A3", "A4", "B0", "B1", "M0", "M1")


class _Unavailable(Exception):
    """Lean, the session record, the scorer or the guards are not available
    (exit 3; nothing was started)."""


def _stage_of(path: Path) -> Optional[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("stage") if isinstance(data, dict) else None


def _live_guard(path: Path, root: Path, command: str) -> None:
    """A config or manifest of stage fixed_library_online is answered by
    ``rsi live``: a usage error that says so (exit 2)."""
    if _stage_of(path) in S.LIVE_STAGES:
        raise UsageError(f"{_rel(path, root)} belongs to stage {S.LIVE_STAGES[0]}; "
                         f"use `python -m rsi live {command}`")


def _live_lean(config: Dict[str, Any], root: Path, work: Path):
    """(verifier module, LeanVerifier, session limits, store); every
    Lean-backed checker of stage 3 is built here."""
    from . import verifier as V
    from .theorem import FixtureStore
    tc = os.environ.get(V.TOOLCHAIN_FILE_ENV, "")
    ss = os.environ.get(V.SESSION_FILE_ENV, "")
    if not tc or not ss:
        raise _Unavailable(f"toolchain_missing (set {V.TOOLCHAIN_FILE_ENV} and "
                           f"{V.SESSION_FILE_ENV})")
    try:
        toolchain, limits = V.load_toolchain(Path(tc))
        slimits = V.load_session_limits(Path(ss))
    except (V.VerificationError, OSError, ValueError, KeyError, TypeError) as exc:
        raise _Unavailable(f"toolchain_missing ({type(exc).__name__})") from None
    if not V.lean_available(toolchain):
        raise _Unavailable("toolchain_missing")
    store = FixtureStore(root / config["fixtures_root"])
    work.mkdir(parents=True, exist_ok=True)
    lv = V.LeanVerifier(toolchain, limits, store, store.grant_hidden("lean_verifier"), work)
    return V, lv, slimits, store


def _live_guards(config: Dict[str, Any]):
    from . import verifier as V
    g = config["guards"]

    def check() -> Optional[str]:
        census = V.host_census()
        if census.get("other_lean_processes", 0) > g["other_lean_processes"]:
            return "another Lean process is running"
        free = census.get("free_host_bytes")
        if free is not None and free < 2 * g["checker_reserve_bytes"] + g["host_headroom_bytes"]:
            return "not enough free host memory"
        return None
    return check


def _live_scorer(config: Dict[str, Any], root: Path, args: argparse.Namespace, *,
                 table: Any, clock: Any) -> Any:
    from . import physical as PH
    from . import scorer as SC
    from .backend import make_backend
    from .theorem import FixtureStore
    phys = PH.load_physical_config(_under(root, config["model"]["execution_from"]))
    backend = make_backend("torch", device=args.device, execution=phys["execution"],
                           budget=phys["budget"], toy=phys["toy"], repo_root=root,
                           model_config=_under(root, args.model_config))
    store = FixtureStore(root / config["fixtures_root"])
    return SC.LiveScorer(backend, store.actions(), store.spec, layout=config["model"]["layout"],
                         table=table, clock=clock)


def _same_model(scorer: Any, wtable: Any) -> None:
    """The started scorer must be the model the score table was made with."""
    want = getattr(wtable, "model_digest", "")
    if want and scorer.record().get("model_record_digest") != want:
        raise _Unavailable("the score table was made with another model")


def _live_table(args: argparse.Namespace, root: Path, config: Dict[str, Any], s3: Path) -> int:
    from . import grammar as G
    from . import pilot as P
    from .live import RealClock
    if args.parallel < 1 or args.parallel > config["verification"]["table_parallelism_max"]:
        raise UsageError("--parallel must be between 1 and the config's table_parallelism_max")
    V, lv, slimits, store = _live_lean(config, root, s3 / "pilot" / "lean")
    problem = _live_guards(config)()
    if problem:
        raise _Unavailable(f"guard: {problem}")
    menu = store.actions()
    files, refused = P.enumerate_check_files(store, menu, G.grammar_from_config(config["grammar"]))
    allow = {f.check_file_sha256: f.task_id for f in files}
    clock = RealClock()

    def session(role: str, k: int) -> Any:
        return V.LeanSessionChecker(lv, slimits, role=role, work_dir=s3 / "pilot" / f"s{k}",
                                    allowlist=allow, clock=clock.now_ns, instance=k)

    table = P.build_verdict_table(files, persistent=(session("A", 1), session("A", 2)),
                                  fresh=V.FreshTableChecker(lv, clock=clock.now_ns),
                                  order_seed=int(config["schedule"]["seed"]),
                                  parallel=args.parallel, out_dir=s3 / "pilot",
                                  clock=clock.now_ns)
    a, b = session("A", 3), session("B", 4)
    a.start()
    b.start()
    try:
        accepted = [f for f in files if table.lookup(f.check_file_sha256)["verdict"] == "accept"]
        overlap = P.overlap_probe(a, b, accepted) if accepted else {"factor": "1/1"}
    finally:
        a.close()
        b.close()
    P._write_json(s3 / "pilot" / P.PILOT_FILES["overlap"], overlap)
    g1 = P.gate_g1(table)
    P._write_json(s3 / "pilot" / P.PILOT_FILES["g1"], g1.__dict__)
    _out(f"MEASURED: {len(files)} check files, {len(refused)} plans refused by the lexical "
         f"layer; G1 {'passed' if g1.passed else 'FAILED'} ({len(g1.problems)} problem(s))")
    return EXIT_OK if g1.passed else EXIT_CHECK_FAILED


def _live_wtable(args: argparse.Namespace, root: Path, config: Dict[str, Any], s3: Path) -> int:
    from . import grammar as G
    from . import pilot as P
    from . import scorer as SC
    from .live import RealClock
    from .theorem import FixtureStore
    store = FixtureStore(root / config["fixtures_root"])
    points = P.decision_points(store, store.actions(), G.grammar_from_config(config["grammar"]))
    scorer = _live_scorer(config, root, args, table=None, clock=RealClock().now_ns)
    scorer.start()
    rows = P.build_w_table(points, scorer, passes=2)
    SC.write_w_table(s3 / "pilot" / f"wtable_{args.role}.json", rows,
                     model_digest=scorer.record()["model_record_digest"])
    g2 = P.gate_g2(rows)
    P._write_json(s3 / "pilot" / P.PILOT_FILES["g2"].replace(".json", f"_{args.role}.json"),
                  g2.__dict__)
    _out(f"MEASURED: {len(points)} decision points, two passes; G2 "
         f"{'passed' if g2.passed else 'FAILED'}")
    return EXIT_OK if g2.passed else EXIT_CHECK_FAILED


def _pilot_inputs(s3: Path, *, need_calibration: bool) -> Dict[str, Any]:
    from . import pilot as P
    from . import scorer as SC
    pilot = s3 / "pilot"
    out: Dict[str, Any] = {"table": P.read_verdict_table(pilot / P.PILOT_FILES["table"])}
    out["wtables"] = {role: SC.read_w_table(pilot / f"wtable_{role}.json")
                      for role in ("primary", "secondary")
                      if (pilot / f"wtable_{role}.json").is_file()}
    if "primary" not in out["wtables"]:
        raise P.PilotError("the primary score table is missing")
    if need_calibration:
        out["calibration"] = P._read_json(pilot / P.PILOT_FILES["calibration"], "calibration")
    ov = pilot / P.PILOT_FILES["overlap"]
    out["overlap"] = P._read_json(ov, "overlap") if ov.is_file() else {"factor": "1/1"}
    return out


def _live_calibrate(args: argparse.Namespace, root: Path, config: Dict[str, Any],
                    s3: Path) -> int:
    from . import grammar as G
    from . import live as L
    from . import pilot as P
    V, lv, slimits, store = _live_lean(config, root, s3 / "pilot" / "lean")
    problem = _live_guards(config)()
    if problem:
        raise _Unavailable(f"guard: {problem}")
    inputs = _pilot_inputs(s3, need_calibration=False)
    table, menu = inputs["table"], store.actions()
    g = G.grammar_from_config(config["grammar"])
    wt = inputs["wtables"]["primary"]
    w0 = P._median([r.latency_ns for r in P.table_rows(wt)])
    a0 = P._median([v for r in table.rows() if r["split"] in ("train", "dev")
                    for v in r["service_ns"]])
    u0 = w0 + a0
    arrivals = P.calibration_arrivals(store, config, u0)
    files, _ = P.enumerate_check_files(store, menu, g)
    pre_cal = {"unit_ns": u0, "w_p50_ns": w0, "a_p50_ns": a0}
    est = P.estimate_table(table, files, pre_cal, menu, g)
    budget = P.derive_budget(pre_cal, config, repo_root=root)
    clock = L.RealClock()
    scorer = _live_scorer(config, root, args, table=wt, clock=clock.now_ns)
    scorer.start()
    _same_model(scorer, wt)
    k = [0]

    def workers(spec: Any) -> Any:
        k[0] += 2
        mk = lambda role, n: V.LeanSessionChecker(           # noqa: E731
            lv, slimits, role=role, work_dir=s3 / "pilot" / "cal" / f"w{n}",
            allowlist=table.allowlist(), clock=clock.now_ns, instance=n)
        return scorer, mk("A", k[0]), mk("B", k[0] + 1)

    blocks = []
    for n, (seq, arr) in enumerate(sorted(arrivals.items())):
        spec = L.BlockSpec("A0", "calibration", seq, 0, n)
        blocks.append(L.run_block(spec, root=s3, config=config, repo_root=root,
                                  make_workers=workers, guards=_live_guards(config),
                                  env_check=lv.environment_problem, budget=budget,
                                  arrivals=arr, estimates=est, block_root=s3 / "pilot"))
    bad = [b for b in blocks if b.status != "complete" or b.flags]
    cal = P.calibrate(blocks, config=config)
    P._write_json(s3 / "pilot" / P.PILOT_FILES["calibration"], cal)
    P._write_json(s3 / "pilot" / P.PILOT_FILES["estimates"],
                  P.estimate_table(table, files, cal, menu, g).to_dict())
    _out(f"MEASURED: u = {cal['unit_ns']} ns from {len(blocks)} calibration blocks"
         + (f"; {len(bad)} block(s) flagged or incomplete" if bad else ""))
    return EXIT_CHECK_FAILED if bad else EXIT_OK


def _live_predict(args: argparse.Namespace, root: Path, config: Dict[str, Any],
                  s3: Path) -> int:
    from . import pilot as P
    try:
        inputs = _pilot_inputs(s3, need_calibration=True)
    except S.SchemaError as exc:
        _err(f"tables or calibration missing or invalid: {exc}")
        return EXIT_CHECK_FAILED
    res = P.predict(config=config, table=inputs["table"], wtables=inputs["wtables"],
                    calibration=inputs["calibration"], overlap=inputs["overlap"],
                    out_dir=s3 / "pilot", repo_root=root, draws=args.draws)
    _out(P.PREDICTED_BANNER)
    _out(f"prediction {res['hash'][:16]}; schedule size {res['schedule_size']} blocks")
    return EXIT_OK


def _live_run(args: argparse.Namespace, root: Path, config: Dict[str, Any], s3: Path) -> int:
    from . import live as L
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    refused = [a for a in arms if a in LIVE_REFUSED_ARMS]
    if refused:
        _out(f"arm {refused[0]} is not run in stage {S.LIVE_STAGES[0]}")
        return EXIT_NOT_IMPLEMENTED
    unknown = [a for a in arms if a not in config["arms"]]
    if unknown or not arms:
        raise UsageError(f"unknown arm {unknown[0]!r}" if unknown else "--arms is empty")
    if args.max_blocks is not None and args.max_blocks < 1:
        raise UsageError("--max-blocks must be at least 1")
    inputs = _pilot_inputs(s3, need_calibration=True)
    V, lv, slimits, store = _live_lean(config, root, s3 / "lean")
    guards = _live_guards(config)
    problem = guards()
    if problem:
        raise _Unavailable(f"guard: {problem}")
    clock = L.RealClock()
    scorer = _live_scorer(config, root, args, table=inputs["wtables"]["primary"],
                          clock=clock.now_ns)
    scorer.start()
    _same_model(scorer, inputs["wtables"]["primary"])
    n = [0]

    def workers(spec: Any) -> Any:
        n[0] += 2
        mk = lambda role, k: V.LeanSessionChecker(           # noqa: E731
            lv, slimits, role=role, work_dir=s3 / "lean" / f"w{k}",
            allowlist=inputs["table"].allowlist(), clock=clock.now_ns, instance=k)
        return scorer, mk("A", n[0]), mk("B", n[0] + 1)

    _out(S.MEASURED_LIVE_BANNER)
    res = L.run_schedule(s3, config=config, repo_root=root, max_blocks=args.max_blocks,
                         cont=args.cont, make_workers=workers, guards=guards, smoke=args.smoke,
                         arms=arms, env_check=lv.environment_problem)
    for r in res["ran"]:
        _out(f"{r['block']}: {r['status']}" + (f" flags {r['flags']}" if r["flags"] else ""))
    return EXIT_OK if res["ok"] else EXIT_CHECK_FAILED


def cmd_live(args: argparse.Namespace) -> int:
    from . import live as L
    from . import manifest as M
    from . import pilot as P
    root = _repo_root(args)
    if args.action == "audit":
        block = _under(root, args.block_dir)
        table_path = block.parent.parent / "pilot" / P.PILOT_FILES["table"]
        if not (block / "block.json").is_file():
            raise UsageError(f"{_rel(block, root)} is not a live block")
        res = P.audit_block(block, P.read_verdict_table(table_path))
        for prob in res.problems:
            _out(f"problem: {prob}")
        _out(f"audit {_rel(block, root)}: {'ok' if res.passed else 'FAILED'}")
        return EXIT_OK if res.passed else EXIT_CHECK_FAILED
    if args.action == "summarize":
        from . import livemetrics as LM
        try:
            summary = LM.summarize_live(_under(root, args.stage3_root), _under(root, args.out),
                                        repo_root=root)
        except LM.SummaryRefused as exc:
            _err(f"refused: {exc}")
            return EXIT_CHECK_FAILED
        _out(f"wrote {_rel(_under(root, args.out), root)} ({summary['blocks']} blocks)")
        return EXIT_OK
    cfg = _under(root, args.config)
    if not cfg.is_file():
        raise UsageError(f"no config at {_shown(cfg, root, cfg.name)}")
    config = M.load_live_config(cfg)
    s3 = L.stage3_root(_under(root, args.runs_root), config)
    handler ={"table": _live_table, "wtable": _live_wtable, "calibrate": _live_calibrate,
               "predict": _live_predict, "run": _live_run}[args.action]
    try:
        return handler(args, root, config, s3)
    except (_Unavailable, L.LiveRefused) as exc:
        _err(f"not available: {exc}")
        return EXIT_NOT_IMPLEMENTED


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
    except BackendUnavailable as exc:          # nothing can be measured
        _err(f"not available: {exc.code}")
        return EXIT_NOT_IMPLEMENTED
    except ExecutionError as exc:              # a failure after measurement began
        _err(f"execution failed: {exc}")
        return EXIT_CHECK_FAILED
    except NotImplementedError as exc:
        _err(f"not implemented: {exc}")
        return EXIT_NOT_IMPLEMENTED
    except OSError as exc:
        _err(f"error: {type(exc).__name__}: {_os_error_text(exc, _repo_root(args))}")
        return EXIT_CHECK_FAILED
    except (S.SchemaError, ValueError, KeyError, RuntimeError) as exc:
        _err(f"error: {type(exc).__name__}: {exc}")
        return EXIT_CHECK_FAILED
