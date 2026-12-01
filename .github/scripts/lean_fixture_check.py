"""CI helper for stage pinned_lean: sends the fixture reference proofs through
rsi.verifier.LeanVerifier under a pinned Lean 4 toolchain.

Two subcommands, both run from the repository root. The workflow
.github/workflows/lean.yml runs them in this order and installs the toolchain;
this helper installs nothing and starts no process itself.

    python -X utf8 -B .github/scripts/lean_fixture_check.py prepare \
        --out <project dir> --toolchain <leanprover/lean4:vX.Y.Z> --mathlib-rev <rev>

copies fixtures/lean into a new Lake project directory outside the checkout
and fills the <pinned> markers of the placeholder lakefile and lean-toolchain
there. The committed placeholders are never edited. The project is then set
up in that directory with lake update, lake exe cache get and
lake build RsiLean.

    python -X utf8 -B .github/scripts/lean_fixture_check.py check \
        --project <project dir> --lean <lean executable> --report <report dir> \
        [--lean-path <LEAN_PATH>] [--only TASK[,TASK...]] [--write-toolchain FILE]

builds the pinned toolchain record (executable hash, toolchain name, Mathlib
revision from lake-manifest.json, library path, olean digest, Common.lean
hash), then sends the reference artifact of every fixture task whose reference
an arm can reproduce, and the native_decide trap of tr_frob_01, through
rsi.verifier.LeanVerifier, the only component that starts a process. Tasks
whose goal graph marks the reference unreachable are listed under not_sent
(the fixed-menu precheck refuses their text); the workflow compiles their
hidden Solution.lean files directly, together with all the others. The
helper writes <report dir>/lean_report.json (verdicts, the toolchain record
without local paths, wall time of every Lean pass) and keeps the check files
of each case under <report dir>/work/<task>-<case>/. For a case that came out
differently it also prints the case's diagnostic and what Lean itself wrote
(to the terminal only: Lean's messages can name local directories).

Library path. Without --lean-path the list is derived from the project:
.lake/packages/<name>/.lake/build/lib for every package of lake-manifest.json,
in manifest order, then .lake/build/lib, then the toolchain's own library
directory (lib/lean next to the bin directory of --lean). With --lean-path the
value is split on the platform's path separator and every relative entry is
resolved against --project, the directory that "lake env" prints its entries
relative to. Either way every entry must be an existing directory. The one
exception is the build directory of a manifest package whose directory exists
while that build directory does not: the package has no build output (Lake
builds a module only when a target needs it), and Lean skips a search-path
entry that does not exist. Such an entry is left out of the record and listed
under lean_path_not_built. Before anything is sent or written, every module
that a check file imports must have its .olean file under one of the entries.

The order of the entries is kept. Lean serves a module from the first entry
that holds the module's root name, and the olean digest is taken over the
entries in order, so the same directories in another order give another
olean digest and another environment fingerprint.

--only keeps the cases of the named tasks (the trap is a case of tr_frob_01).
--write-toolchain writes the record, local paths included, to a file that
rsi.verifier.load_toolchain reads (see configs/lean_toolchain.example.json);
inside the checkout only configs/<name>.local.json is accepted, which
.gitignore ignores.

A full successful reference check also reconstructs the first A3 invariant macro,
checks its origins and gate instances and writes macro_admission.json, including
a control with one missing gate result. --only skips this full-plan audit.

Exit codes: 0 every selected case came out as expected (references accepted,
trap rejected); 1 a case came out differently; 2 usage or configuration
error, nothing was sent; 3 the pinned Lean executable is not available.
The helper's own messages name a library-path entry by its path relative to
the Lake project, or by its base name when it lies outside the project; a
relative --lean-path entry is named as given. They hold no absolute path.
What Lean wrote, printed for a case that came out differently, is passed on
as it is.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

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
PACKAGES_DIR = (".lake", "packages")
BUILD_LIB = (".lake", "build", "lib")
EXIT_OK, EXIT_UNEXPECTED, EXIT_CONFIG, EXIT_NO_LEAN = 0, 1, 2, 3
# Characters of each output stream of a Lean process that check prints for a
# case that came out differently.
MAX_SHOWN = 4000
_HEX40 = re.compile(r"[0-9a-f]{40}")
_PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_REV = re.compile(r"[0-9A-Za-z][0-9A-Za-z._/\-]*")
_TOOLCHAIN = re.compile(r"[0-9A-Za-z][0-9A-Za-z._/:\-]*")


class ConfigError(Exception):
    """A usage or configuration error of this helper (exit code 2). The
    message never holds an absolute path."""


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


def _shown(path: Path, project: Path) -> str:
    """A path for messages and for the report: relative to the Lake project
    when it lies inside it, else its base name. Never an absolute path."""
    try:
        return path.relative_to(project).as_posix()
    except ValueError:
        return path.name


# ---------------------------------------------------------------- prepare
def cmd_prepare(args: argparse.Namespace) -> int:
    if not _TOOLCHAIN.fullmatch(args.toolchain.strip()):
        raise ConfigError("--toolchain must look like leanprover/lean4:vX.Y.Z")
    if not _REV.fullmatch(args.mathlib_rev):
        raise ConfigError("--mathlib-rev must be a commit or a tag name")
    out = Path(args.out).resolve()
    if out == REPO or REPO in out.parents:
        raise ConfigError("the project directory must be outside the checkout")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ConfigError("the project directory must be new or empty")
    src = FIXTURES / "lean"
    lakefile = (src / "lakefile.lean").read_text(encoding="utf-8")
    if REPO_MARKER not in lakefile or REV_MARKER not in lakefile:
        raise ConfigError("placeholder markers not found in fixtures/lean/lakefile.lean")
    shutil.copytree(src / "RsiLean", out / "RsiLean")
    lakefile = lakefile.replace(REPO_MARKER, MATHLIB_URL).replace(REV_MARKER, args.mathlib_rev)
    _write(out / "lakefile.lean", lakefile)
    _write(out / "lean-toolchain", args.toolchain.strip() + "\n")
    print(f"prepared Lake project: toolchain {args.toolchain.strip()}, mathlib {args.mathlib_rev}")
    return EXIT_OK


# ---------------------------------------------------------------- toolchain record
def read_manifest(project: Path) -> Tuple[List[str], str]:
    """(package names in manifest order, the 40-hex Mathlib revision) from the
    project's lake-manifest.json."""
    try:
        data = json.loads((project / "lake-manifest.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError("cannot read lake-manifest.json of the project "
                          f"({exc.strerror or type(exc).__name__}); run lake update "
                          "there") from None
    except ValueError:
        raise ConfigError("lake-manifest.json of the project is not valid JSON") from None
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list) or not all(isinstance(p, dict) for p in packages):
        raise ConfigError("lake-manifest.json of the project has no package list")
    names = [p.get("name") for p in packages]
    if not all(isinstance(n, str) and _PACKAGE_NAME.fullmatch(n) for n in names) \
            or len(set(names)) != len(names):
        raise ConfigError("lake-manifest.json of the project has a package name that is "
                          "not a plain, unique directory name")
    revs = [p.get("rev") for p in packages if p.get("name") == "mathlib"]
    if len(revs) != 1 or not isinstance(revs[0], str) or not _HEX40.fullmatch(revs[0]):
        raise ConfigError("lake-manifest.json of the project has no single mathlib entry "
                          "with a 40-hex rev")
    return names, revs[0]


def library_path(project: Path, exe: Path, packages: Sequence[str],
                 given: Optional[str]) -> Tuple[Tuple[str, ...], List[str]]:
    """(entries, not_built): the LEAN_PATH entries of the toolchain record as
    absolute directories, in order, and the package build directories left
    out because Lake built nothing in them (named relative to the project).

    ``project`` and ``exe`` are resolved paths. Without ``given`` the list is
    derived from the project (see the module docstring); with it, the value
    of --lean-path is split on os.pathsep and every relative entry is resolved
    against the project. Raises ConfigError for an entry that is not an
    existing directory, unless it is the build directory of a manifest
    package whose own directory exists."""
    package_dir = {name: project.joinpath(*PACKAGES_DIR, name) for name in packages}
    package_lib = {name: d.joinpath(*BUILD_LIB).resolve() for name, d in package_dir.items()}
    package_of = {os.path.normcase(str(lib)): name for name, lib in package_lib.items()}
    candidates: List[Tuple[str, Path]] = []
    if given is None:
        for name in packages:
            if not package_dir[name].is_dir():
                raise ConfigError(f"package {name} of lake-manifest.json is not in "
                                  f"{'/'.join(PACKAGES_DIR)} of the project (run lake update "
                                  "there)")
            candidates.append((_shown(package_lib[name], project), package_lib[name]))
        own = project.joinpath(*BUILD_LIB).resolve()
        candidates.append((f"{_shown(own, project)} of the project (lake build RsiLean "
                           "writes it)", own))
        candidates.append(("lib/lean next to the bin directory of --lean (pass the "
                           "toolchain's own lean, not the elan proxy)",
                           (exe.parent.parent / "lib" / "lean").resolve()))
    else:
        raw = [e.strip() for e in given.split(os.pathsep) if e.strip()]
        if not raw:
            raise ConfigError("--lean-path names no entry")
        for k, entry in enumerate(raw, 1):
            as_given = Path(entry)
            path = (as_given if as_given.is_absolute() else project / as_given).resolve()
            name = _shown(path, project) if as_given.is_absolute() else entry
            candidates.append((f"--lean-path entry {k} of {len(raw)} ({name})", path))
    kept: List[str] = []
    not_built: List[str] = []
    for label, path in candidates:
        if path.is_dir():
            kept.append(str(path))
            continue
        name = package_of.get(os.path.normcase(str(path)))
        if name is not None and not path.exists() and package_dir[name].is_dir():
            not_built.append(_shown(path, project))
            continue
        raise ConfigError(f"library path: {label} is not an existing directory")
    return tuple(kept), not_built


def build_record(args: argparse.Namespace, project: Path,
                 exe: Path) -> Tuple[V.LeanToolchain, List[str]]:
    """The toolchain record of the prepared project, and the package build
    directories that library_path left out."""
    names, mathlib_rev = read_manifest(project)
    try:
        toolchain_name = (project / "lean-toolchain").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError("cannot read lean-toolchain of the project "
                          f"({exc.strerror or type(exc).__name__})") from None
    lean_path, not_built = library_path(project, exe, names, args.lean_path)
    try:
        olean = V.olean_tree_digest(lean_path)  # LeanVerifier recomputes it before each launch
    except OSError as exc:
        raise ConfigError("cannot digest the library path "
                          f"({exc.strerror or type(exc).__name__})") from None
    except S.SchemaError as exc:
        raise ConfigError(f"cannot digest the library path ({exc})") from None
    tc = V.LeanToolchain(
        lean_executable=str(exe), lean_sha256=_sha256_file(exe), toolchain_name=toolchain_name,
        mathlib_rev=mathlib_rev, lake_manifest_sha256=_sha256_file(project / "lake-manifest.json"),
        lean_path=lean_path, olean_digest=olean, max_heartbeats=args.max_heartbeats,
        common_lean_sha256=_sha256_file(FIXTURES / "lean" / "RsiLean" / "Common.lean"))
    return tc, not_built


def record_target(text: str) -> Path:
    """The file --write-toolchain writes. The record holds local paths, so
    inside the checkout only configs/<name>.local.json is accepted."""
    path = Path(text).resolve()
    try:
        rel = path.relative_to(REPO)
    except ValueError:
        return path
    if len(rel.parts) == 2 and rel.parts[0] == "configs" and rel.name.endswith(".local.json"):
        return path
    raise ConfigError("--write-toolchain: the record holds local paths; inside the checkout "
                      "it may only go to configs/<name>.local.json, which .gitignore ignores")


def write_record(path: Path, tc: V.LeanToolchain, limits: V.LeanLimits) -> None:
    """Write the record in the form of configs/lean_toolchain.example.json and
    read it back with rsi.verifier.load_toolchain."""
    data = {
        "_note": "Local toolchain record written by lean_fixture_check.py check "
                 "--write-toolchain. It holds local paths: keep it out of version control.",
        "lean_executable": tc.lean_executable,
        "lean_sha256": tc.lean_sha256,
        "toolchain_name": tc.toolchain_name,
        "mathlib_rev": tc.mathlib_rev,
        "lake_manifest_sha256": tc.lake_manifest_sha256,
        "lean_path": list(tc.lean_path),
        "olean_digest": tc.olean_digest,
        "common_lean_sha256": tc.common_lean_sha256,
        "max_heartbeats": tc.max_heartbeats,
        "limits": {"timeout_ns": limits.timeout_ns, "memory_bytes": limits.memory_bytes,
                   "output_bytes": limits.output_bytes},
    }
    try:
        _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        back = V.load_toolchain(path)
    except OSError as exc:
        raise ConfigError("--write-toolchain: cannot write the record "
                          f"({exc.strerror or type(exc).__name__})") from None
    except ValueError as exc:
        raise ConfigError(f"--write-toolchain: the written record is refused ({exc})") from None
    if back != (tc, limits):
        raise ConfigError("--write-toolchain: the written record does not read back equal")


# ---------------------------------------------------------------- check
def selected_tasks(only: Optional[str], known: Sequence[str]) -> Optional[List[str]]:
    """The task ids of --only (None without the option). An id that is not a
    fixture task is a usage error."""
    if only is None:
        return None
    ids = sorted({t.strip() for t in only.split(",") if t.strip()})
    if not ids:
        raise ConfigError("--only names no task")
    unknown = [t for t in ids if t not in set(known)]
    if unknown:
        raise ConfigError("--only names unknown task ids: " + ", ".join(unknown))
    return ids


def missing_imports(lean_path: Sequence[str], modules: Iterable[str]) -> List[str]:
    """The modules without an .olean file under any entry of the library path
    (module A.B is the file A/B.olean)."""
    out = []
    for module in sorted(set(modules)):
        parts = module.split(".")
        rel = Path(*parts[:-1]) / (parts[-1] + ".olean")
        if not any((Path(entry) / rel).is_file() for entry in lean_path):
            out.append(module)
    return out


def account_threads(proc: Path = Path("/proc"), uid: Optional[int] = None) -> Optional[int]:
    """The number of threads of all processes of this account, read from a
    Linux /proc tree; None where there is no such tree. RLIMIT_NPROC, which
    LeanVerifier sets for the Lean process (rsi.verifier.LEAN_NPROC_LIMIT),
    counts all of them: an unprivileged account that is at or above the limit
    cannot start a thread in the Lean process."""
    if uid is None:
        if not hasattr(os, "getuid"):
            return None
        uid = os.getuid()
    try:
        entries = [d for d in proc.iterdir() if d.name.isdigit()]
    except OSError:
        return None
    total, seen = 0, False
    for d in entries:
        try:
            lines = (d / "status").read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError:
            continue  # the process has ended, or its entry is not readable
        fields = dict(ln.split(":", 1) for ln in lines if ":" in ln)
        if fields.get("Uid", "").split()[:1] != [str(uid)]:
            continue
        try:
            total += int(fields.get("Threads", "").strip())
        except ValueError:
            continue
        seen = True
    return total if seen else None


def _seconds(ns: int) -> str:
    return f"{ns / 1_000_000_000:.1f} s"


def _say(text: str) -> None:
    """One line of progress, flushed at once: a check takes long, and a
    redirected stdout would otherwise hold the lines back until the end."""
    print(text, flush=True)


class KeepingVerifier(V.LeanVerifier):
    """A LeanVerifier that keeps the result of each launch, so that check can
    print what Lean wrote when a case comes out differently. The launch itself
    is LeanVerifier._run_lean, unchanged."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.launches: List[V.LeanRunResult] = []

    def _run_lean(self, check_file: Path) -> V.LeanRunResult:
        result = super()._run_lean(check_file)
        self.launches.append(result)
        return result


def lean_output(result: V.LeanRunResult) -> List[str]:
    """What one Lean process wrote, as indented lines for the terminal: its
    return code, then each stream that is not empty, cut at MAX_SHOWN."""
    lines = [f"    Lean ended with return code {result.returncode}"]
    for name, data in (("stdout", result.stdout), ("stderr", result.stderr)):
        shown = data.decode("utf-8", errors="replace").strip()
        if not shown:
            continue
        if len(shown) > MAX_SHOWN:
            shown = shown[:MAX_SHOWN] + " [cut]"
        lines.append(f"    {name}:")
        lines.extend("        " + ln for ln in shown.split("\n"))
    return lines


def _ended_abnormally(row: Dict[str, Any]) -> bool:
    """A Lean process that ended with neither success nor an error message."""
    first = row["diagnostic"].get("p1")
    return row["reason_code"] == "lean_error" and isinstance(first, dict) \
        and first.get("n_errors") == 0 and first.get("returncode") not in (0, 1)


def cmd_check(args: argparse.Namespace) -> int:
    if not Path(args.lean).is_file():
        print("check: the pinned Lean executable is not available", file=sys.stderr)
        return EXIT_NO_LEAN
    exe = Path(args.lean).resolve()
    project = Path(args.project).resolve()
    if not project.is_dir():
        raise ConfigError("--project is not a directory")
    store = T.FixtureStore(FIXTURES)
    tasks = sorted(store.tasks(), key=lambda t: t.task_id)
    only = selected_tasks(args.only, [t.task_id for t in tasks])
    record_file = record_target(args.write_toolchain) if args.write_toolchain else None
    limits = V.LeanLimits(timeout_ns=args.timeout_s * 1_000_000_000,
                          memory_bytes=args.memory_bytes, output_bytes=args.output_bytes)
    started = time.monotonic_ns()
    tc, not_built = build_record(args, project, exe)
    record_ns = time.monotonic_ns() - started
    if not V.lean_available(tc):
        print("check: the pinned Lean executable is not available", file=sys.stderr)
        return EXIT_NO_LEAN
    problem = V.lean_path_problem(tc.lean_path)
    if problem is not None:
        raise ConfigError(problem)
    report_dir = Path(args.report).resolve()
    work = report_dir / "work"
    graphs = store.grant_hidden("consistency_check")
    access = store.grant_hidden("lean_verifier")
    probe = V.LeanVerifier(tc, limits, store, access, work)
    # Every module that a check file of a fixture task imports must have its
    # .olean file under the library path, whatever --only selects.
    imports = set()
    for task in tasks:
        text = probe.build_check_file(store.spec(task.task_id), "rfl")
        imports.update(ln[len("import "):].strip() for ln in text.split("\n")
                       if ln.startswith("import "))
    missing = missing_imports(tc.lean_path, imports)
    if missing:
        raise ConfigError("no entry of the library path holds the .olean of "
                          + ", ".join(missing) + " (in the project, run lake exe cache get "
                          "and lake build RsiLean)")
    _say(f"library path: {len(tc.lean_path)} entries, olean digest {tc.olean_digest[:16]} "
         f"({_seconds(record_ns)} to build the record)")
    for rel in not_built:
        _say(f"library path: left out {rel} (the package has no build output)")
    if record_file is not None:
        write_record(record_file, tc, limits)
        _say("wrote the toolchain record (it holds local paths; keep it out of version control)")
    report_dir.mkdir(parents=True, exist_ok=True)
    env = probe.env_fingerprint()
    menu = store.actions()

    def artifact(task_id: str, steps: List[S.Step]) -> S.Artifact:
        return S.Artifact(task_id=task_id,
                          theorem_fingerprint=store.task(task_id).theorem_fingerprint,
                          env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                          tactic_text=menu.render_steps(steps), used_macro_id=None)

    cases: List[Dict[str, Any]] = []
    not_sent: List[Dict[str, Any]] = []
    for task in tasks:
        if only is not None and task.task_id not in only:
            continue
        graph = store.goal_graph(task.task_id, graphs)
        if not graph.reference_reachable:
            # No arm can reproduce this hidden reference, and the fixed-menu precheck
            # refuses its text (a step outside the menu, or a binding the binder does
            # not derive from the statement), so it cannot be sent through LeanVerifier.
            not_sent.append({"task_id": task.task_id, "split": task.split,
                             "reason": graph.unreachable_reason})
            _say(f"{task.task_id:<20} {'reference':<20} not sent ({graph.unreachable_reason})")
            continue
        steps = list(graph.reference_path())
        cases.append({"case": "reference", "task_id": task.task_id, "split": task.split,
                      "expect": "accept", "artifact": artifact(task.task_id, steps)})
    if only is None or "tr_frob_01" in only:
        cases.append({"case": "trap_native_decide", "task_id": "tr_frob_01", "split": "train",
                      "expect": "reject",
                      "artifact": artifact("tr_frob_01",
                                           [S.Step(action_id="native_decide_close", binding={})])})
    threads = account_threads()
    if threads is not None:
        _say(f"threads of this account: {threads} (RLIMIT_NPROC of the Lean process: "
             f"{V.LEAN_NPROC_LIMIT})")
    rows: List[Dict[str, Any]] = []
    failures = 0
    cases_started = time.monotonic_ns()
    for c in cases:
        name = f"{c['task_id']}-{c['case']}"
        lv = KeepingVerifier(tc, limits, store, access, work / name)
        t0 = time.monotonic_ns()
        cert = lv.verify(c["artifact"], task_id=c["task_id"], checked_ns=0)
        case_ns = time.monotonic_ns() - t0
        passes = [cert.diagnostic[p]["wall_ns"] for p in ("p1", "p2")
                  if isinstance(cert.diagnostic.get(p), dict) and "wall_ns" in cert.diagnostic[p]]
        ok = cert.kernel_verdict == c["expect"]
        failures += 0 if ok else 1
        row = {"case": c["case"], "task_id": c["task_id"], "split": c["split"],
               "expect": c["expect"], "verdict": cert.kernel_verdict,
               "reason_code": cert.reason_code, "ok": ok,
               "evidence_label": cert.evidence_label, "recheck_label": cert.recheck_label,
               "pass_wall_ns": passes, "lean_wall_ns": cert.service_ns, "case_wall_ns": case_ns,
               "work_dir": f"work/{name}", "diagnostic": cert.diagnostic}
        rows.append(row)
        timing = ", ".join(f"p{k} {_seconds(ns)}" for k, ns in enumerate(passes, 1)) \
            or "no Lean pass"
        _say(f"{c['task_id']:<20} {c['case']:<20} {cert.kernel_verdict:<12} "
             f"{cert.reason_code or '-':<20} {'ok' if ok else 'UNEXPECTED':<10} "
             f"{timing}; case {_seconds(case_ns)}")
        if not ok:
            _say("    diagnostic: " + json.dumps(cert.diagnostic, sort_keys=True,
                                                 ensure_ascii=False))
            for result in lv.launches:
                for line in lean_output(result):
                    _say(line)
            if _ended_abnormally(row):
                _say("    Lean ended without an error message: check the process limits "
                     "first (--memory-bytes for the address space; RLIMIT_NPROC against "
                     "the threads of this account)")
    cases_ns = time.monotonic_ns() - cases_started
    n_passes = sum(len(r["pass_wall_ns"]) for r in rows)
    report = {"label": "lean_kernel", "helper": "lean_fixture_check (stage pinned_lean)",
              "toolchain": tc.to_record(), "env_fingerprint": env,
              "limits": {"timeout_ns": limits.timeout_ns, "memory_bytes": limits.memory_bytes,
                         "output_bytes": limits.output_bytes},
              "lean_path_not_built": not_built, "only": only,
              "not_covered": "modeled goal-graph edges other than the reference paths; the "
                             "hidden Solution.lean of the tasks listed in not_sent",
              "not_sent": not_sent, "rows": rows, "failures": failures,
              "timing": {"record_ns": record_ns, "cases_ns": cases_ns, "lean_passes": n_passes,
                         "lean_pass_ns": sum(sum(r["pass_wall_ns"]) for r in rows)}}
    _write(report_dir / "lean_report.json",
           json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    if only is None and failures == 0:
        from examples.lean_macro_admission import check_candidate
        admission = check_candidate(REPO, store, probe)
        _write(report_dir / "macro_admission.json", json.dumps(admission, indent=2, sort_keys=True) + "\n")
        complete = admission.get("complete", {})
        control = admission.get("missing_control", {})
        if not complete.get("admission") or control.get("missing") != ["dev_walk_02"]:
            _say("UNEXPECTED macro admission outcome; see macro_admission.json")
            return EXIT_UNEXPECTED
        from examples.lean_macro_use import check_downstream
        downstream = check_downstream(store, probe, admission)
        _write(report_dir / "macro_use.json", json.dumps(downstream, indent=2, sort_keys=True) + "\n")
        target = downstream["target"]["certificate"]
        if (not target or target["kernel_verdict"] != "accept"
                or downstream["before_visibility"]["reason"] != "macro_not_visible_or_uncertified"
                or downstream["changed_binding"]["reason"] != "target_expansion_mismatch"):
            _say("UNEXPECTED downstream result; see macro_use.json")
            return EXIT_UNEXPECTED
        _say("Retained macro admitted; incomplete gate evidence refused (macro_admission.json)")
    scope = "" if only is None else f" (--only: {len(only)} of {len(tasks)} tasks)"
    _say(f"{len(rows) - failures}/{len(rows)} cases as expected{scope}; {len(not_sent)} not "
         f"sent; {n_passes} Lean passes, {_seconds(cases_ns)} for the cases")
    return EXIT_OK if failures == 0 else EXIT_UNEXPECTED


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
    c.add_argument("--project", required=True, help="the prepared Lake project directory")
    c.add_argument("--lean", required=True, help="the pinned lean executable (not the elan proxy)")
    c.add_argument("--lean-path", default=None,
                   help="LEAN_PATH as lake env prints it in the project; relative entries are "
                        "resolved against --project (default: derived from the project)")
    c.add_argument("--report", required=True, help="directory for lean_report.json and work/")
    c.add_argument("--only", default=None, metavar="TASK[,TASK...]",
                   help="keep only the cases of these tasks")
    c.add_argument("--write-toolchain", default=None, metavar="FILE",
                   help="also write the toolchain record, with its local paths, to FILE")
    c.add_argument("--max-heartbeats", type=int, default=200000)
    c.add_argument("--timeout-s", type=int, default=60)
    c.add_argument("--memory-bytes", type=int, default=4294967296)
    c.add_argument("--output-bytes", type=int, default=1048576)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:          # argparse exits 2 on usage errors, 0 on --help
        return int(exc.code or 0)
    try:
        return cmd_prepare(args) if args.cmd == "prepare" else cmd_check(args)
    except ConfigError as exc:
        print(f"{args.cmd}: {exc}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
