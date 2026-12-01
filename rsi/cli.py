"""Command-line entry points: validate-manifest, verify, replay, run-arm, summarize, physical.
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
  python -m rsi physical pin --model-dir DIR [--out configs/model.local.json]
                             [--dtype float16] [--prepend-token-ids 1,2]
  python -m rsi physical run --config configs/physical.json --backend toy|torch
                             [--device cuda|cpu] [--model-config FILE] [--session N]
                             [--runs-root runs] [--layouts NAME,NAME] [--smoke]
  python -m rsi physical compare SESSION_DIR [SESSION_DIR ...] [--out DIR] [--config FILE]
  python -m rsi physical factorial A2_SESSION A3_SESSION --out DIR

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

The sixth entry point, ``physical`` (stage physical_factorial), executes one
frozen scoring workload under several layouts and compares them. Its numbers
are simulated on the toy backend and measured on the torch backend; the
first line it prints says which. ``physical run`` exits 0 for a complete
session whose logical records are identical under every layout (whatever the
layouts cost), 1 for a logical difference or an incomplete session, 2 for a
usage error (an existing session directory included), 3 when nothing can be
measured. ``physical pin`` exits 1 for a refused model directory.
``physical compare`` exits 1 for a mismatch, an incomplete session or a
session without identical records. ``physical factorial`` exits 1 when its
two sessions cannot be paired for the A2/A3 layout interaction.
The other entry points answer a manifest
of that stage with a pointer to ``physical compare`` (exit 2). This module
times nothing for the physical command.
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
        "one artifact with a pinned Lean toolchain), and physical (stage "
        "physical_factorial: one scoring workload under several layouts; numbers simulated "
        "on the toy backend, measured on the torch backend).")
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
    fact = act.add_parser("factorial", help="pair the B1 - B0 layout costs of A2 and A3")
    fact.add_argument("session_dirs", nargs=2, metavar="SESSION",
                      help="one A2 session and one A3 session, in either order")
    fact.add_argument("--out", required=True, help="directory for factorial.json and factorial.md")
    ph.set_defaults(func=cmd_physical)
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


# ---------------------------------------------------------------- validate-manifest
def cmd_validate_manifest(args: argparse.Namespace) -> int:
    from . import manifest as M
    root = _repo_root(args)
    path = _under(root, args.manifest)
    if not path.is_file():
        raise UsageError(f"no manifest at {_rel(path, root)}")
    _physical_guard(path, root)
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
    _physical_guard(run_dir / "manifest.json", root)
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
        _physical_guard(d / "manifest.json", root)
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


def _physical_factorial(args: argparse.Namespace, root: Path) -> int:
    from .factorial import compare_factorial
    dirs = [_under(root, d) for d in args.session_dirs]
    for d in dirs:
        if not (d / "session.json").is_file():
            raise UsageError(f"{_shown(d, root, d.name)} is not a session directory")
    out = _under(root, args.out)
    report = compare_factorial(dirs, repo_root=root, out_dir=out)
    _out(report["banner"])
    for row in report["rows"]:
        if row["primary"]:
            value = row["median_interaction"]
            result = "unavailable" if value is None else f"{value} {row['unit']}"
            _out(f"interaction {row['regime']} {row['statistic']}: {result} "
                 f"({row['n_units']} paired units)")
    rel = _shown(out, root, out.name)
    _out(f"wrote {rel}/factorial.json and {rel}/factorial.md")
    return EXIT_OK


def cmd_physical(args: argparse.Namespace) -> int:
    root = _repo_root(args)
    if args.action == "pin":
        return _physical_pin(args, root)
    if args.action == "run":
        return _physical_run(args, root)
    if args.action == "factorial":
        return _physical_factorial(args, root)
    return _physical_compare(args, root)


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
