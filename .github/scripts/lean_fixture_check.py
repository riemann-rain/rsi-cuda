"""CI helper of the Lean workflow: sends the fixture reference proofs through
rsi.verifier.LeanVerifier under a pinned Lean 4 toolchain (stage pinned_lean),
then sends the same check files to the persistent checker of stage
fixed_library_online and compares the two.

Three subcommands, all run from the repository root. The workflow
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
rsi.verifier.LeanVerifier, which starts the Lean processes of check. Tasks
whose goal graph marks the reference unreachable are listed under not_sent
(the fixed-menu precheck refuses their text); the workflow compiles their
hidden Solution.lean files directly, together with all the others. The
helper writes <report dir>/lean_report.json (verdicts, the SHA-256 of what
each Lean process printed, the toolchain record without local paths, wall
time of every Lean pass) and keeps the check files of each case under
<report dir>/work/<task>-<case>/. For a case that came out differently it
also prints the case's diagnostic and what Lean itself wrote (to the
terminal only: Lean's messages can name local directories).

    python -X utf8 -B .github/scripts/lean_fixture_check.py session \
        --report <report dir of check> --toolchain-record <record written by check> \
        --session-record <session record>

reads lean_report.json and the toolchain record that check wrote with
--write-toolchain, and refuses both unless the record is the toolchain of
the report. It then builds the same cases as check, stamped with the session
environment fingerprint, and sends them to rsi.verifier.LeanSessionChecker,
the persistent checker of stage fixed_library_online, in two passes: a new
process in task order, then another new process in an order shuffled with
the schedule seed of configs/stage3.json. The checkers admit only check
files whose SHA-256 is one of the check files that the grammar of
configs/stage3.json enumerates (the hash allowlist), and the session record
(configs/lean_session.example.json in the workflow) gives their limits. For
every case and both passes the verdict, the reason, the check file's
SHA-256, the axioms of an accept and the SHA-256 of Lean's message lines
must equal those of the fresh processes of check (both processes for an
accept). The failing step is a function of the check file and the message
lines, so equal check files and equal message digests give equal failing
steps. The files on disk are compared with the toolchain record before the
first pass and after the second. Before the first pass the helper prints
the number of threads of this account, as check does. The helper writes
<report dir>/session_report.json (both sides of every case, the readiness
and close facts of each checker process, without paths) and keeps each
checker's working directory under <report dir>/work/session-<pass>/. When a
checker does not start, the report is still written, with "complete" false,
the pass and the reason under "failed_start", and the sides of the passes
that ran (no row of such a report is marked as agreeing); the rows of a pass
that ran are printed as well. To the terminal
only, the helper prints: for every checker that became ready, one line with
its readiness facts (time to ready, import time, peak memory, measured in
that run); for a case that differs, the persistent checker's message lines;
and the end of what a checker process wrote to stderr, for a checker that
does not start, for every process that was replaced after a limit or after
it ended, and for every process of a pass that has an infra_error case.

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

Exit codes of check: 0 every selected case came out as expected (references
accepted, trap rejected); 1 a case came out differently; 2 usage or
configuration error, nothing was sent; 3 the pinned Lean executable is not
available. Exit codes of session: 0 both passes agree with the fresh
processes on every case; 1 a case differs, a checker did not start or was
restarted after a limit, or the files on disk changed during the passes; 2
usage or configuration error (a missing or unreadable report, toolchain
record or session record, a record that is not the report's toolchain, files
on disk that differ from the record, a report without the cases of this
checkout), nothing was sent; 3 the pinned Lean executable is not available.
The persistent checkers are started by rsi.verifier.LeanSessionChecker.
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
import random
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from rsi import grammar as G  # noqa: E402
from rsi import manifest as M  # noqa: E402
from rsi import pilot as P  # noqa: E402
from rsi import schema as S  # noqa: E402
from rsi import theorem as T  # noqa: E402
from rsi import verifier as V  # noqa: E402
from rsi.liveproto import CheckRequest  # noqa: E402

FIXTURES = REPO / "fixtures"
STAGE3_CONFIG = REPO / "configs" / "stage3.json"
MATHLIB_URL = "https://github.com/leanprover-community/mathlib4"
REPO_MARKER = "<pinned mathlib repository>"
REV_MARKER = "<pinned 40-hex revision>"
PACKAGES_DIR = (".lake", "packages")
BUILD_LIB = (".lake", "build", "lib")
EXIT_OK, EXIT_UNEXPECTED, EXIT_CONFIG, EXIT_NO_LEAN = 0, 1, 2, 3
# Characters of each output stream of a Lean process that check prints for a
# case that came out differently.
MAX_SHOWN = 4000
# The clock of the persistent checkers that session starts (integer ns).
_clock = time.perf_counter_ns
# The fields that session compares between each persistent pass and the fresh
# processes of check.
SESSION_FIELDS = ("verdict", "reason", "check_file_sha256", "axioms", "messages_digest")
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


def message_digest(stdout: bytes) -> str:
    """The SHA-256 of what one Lean process printed, in the form that the
    persistent checkers and rsi.verifier.FreshTableChecker report: the
    non-empty lines of its standard output joined by line feeds."""
    lines = [ln for ln in stdout.decode("utf-8", errors="replace").split("\n") if ln.strip()]
    return S.sha256_text("\n".join(lines))


def verifier_cases(store: T.FixtureStore, env: str, only: Optional[Sequence[str]]
                   ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(cases, not_sent): the cases of check and session in task order, the
    trap last, each with its artifact stamped with ``env``; and the tasks
    whose reference is not sent, with the reason of their goal-graph mark.
    ``only`` keeps the tasks it names (None: every task)."""
    graphs = store.grant_hidden("consistency_check")
    menu = store.actions()

    def artifact(task_id: str, steps: List[S.Step]) -> S.Artifact:
        return S.Artifact(task_id=task_id,
                          theorem_fingerprint=store.task(task_id).theorem_fingerprint,
                          env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                          tactic_text=menu.render_steps(steps), used_macro_id=None)

    cases: List[Dict[str, Any]] = []
    not_sent: List[Dict[str, Any]] = []
    for task in sorted(store.tasks(), key=lambda t: t.task_id):
        if only is not None and task.task_id not in only:
            continue
        graph = store.goal_graph(task.task_id, graphs)
        if not graph.reference_reachable:
            # No arm can reproduce this hidden reference, and the fixed-menu precheck
            # refuses its text (a step outside the menu, or a binding the binder does
            # not derive from the statement), so it cannot be sent through LeanVerifier.
            not_sent.append({"task_id": task.task_id, "split": task.split,
                             "reason": graph.unreachable_reason})
            continue
        steps = list(graph.reference_path())
        cases.append({"case": "reference", "task_id": task.task_id, "split": task.split,
                      "expect": "accept", "artifact": artifact(task.task_id, steps)})
    if only is None or "tr_frob_01" in only:
        cases.append({"case": "trap_native_decide", "task_id": "tr_frob_01", "split": "train",
                      "expect": "reject",
                      "artifact": artifact("tr_frob_01",
                                           [S.Step(action_id="native_decide_close", binding={})])})
    return cases, not_sent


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
    cases, not_sent = verifier_cases(store, env, only)
    for skipped in not_sent:
        _say(f"{skipped['task_id']:<20} {'reference':<20} not sent ({skipped['reason']})")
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
               "message_digests": [message_digest(r.stdout) for r in lv.launches],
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
    scope = "" if only is None else f" (--only: {len(only)} of {len(tasks)} tasks)"
    _say(f"{len(rows) - failures}/{len(rows)} cases as expected{scope}; {len(not_sent)} not "
         f"sent; {n_passes} Lean passes, {_seconds(cases_ns)} for the cases")
    return EXIT_OK if failures == 0 else EXIT_UNEXPECTED


# ---------------------------------------------------------------- session
REPORT_ROW_KEYS = ("case", "task_id", "split", "verdict", "reason_code", "diagnostic",
                   "message_digests")


def read_report(report_dir: Path) -> Dict[str, Any]:
    """lean_report.json of check, with the fields that session compares."""
    try:
        report = json.loads((report_dir / "lean_report.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError("cannot read lean_report.json in --report "
                          f"({exc.strerror or type(exc).__name__}); run check first") from None
    except ValueError:
        raise ConfigError("lean_report.json in --report is not valid JSON") from None
    rows = report.get("rows") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ConfigError("lean_report.json in --report has no list of rows")
    for row in rows:
        missing = [k for k in REPORT_ROW_KEYS if k not in row]
        if missing:
            raise ConfigError(f"a row of lean_report.json lacks {missing}; run check of this "
                              "checkout first")
        if not isinstance(row["message_digests"], list) or not isinstance(row["diagnostic"], dict):
            raise ConfigError("a row of lean_report.json has malformed message digests or "
                              "diagnostic")
    for key in ("toolchain", "env_fingerprint", "only"):
        if key not in report:
            raise ConfigError(f"lean_report.json in --report has no {key}")
    return report


def fresh_side(row: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of one case of check that session compares: verdict and
    reason of the certificate, the check file's SHA-256, the axioms of an
    accept, and the message digest of each Lean process."""
    accept = row["verdict"] == "accept"
    digests = row["message_digests"]
    axioms = row["diagnostic"].get("axioms") if accept else None
    return {"verdict": row["verdict"], "reason": row["reason_code"],
            "check_file_sha256": row["diagnostic"].get("check_file_sha256"),
            "axioms": list(axioms) if isinstance(axioms, list) else axioms,
            "messages_digest": digests[0] if digests else None,
            "messages_digest_p2": digests[1] if accept and len(digests) > 1 else None}


def persistent_side(o: Any) -> Dict[str, Any]:
    """The fields of one persistent check (rsi.liveproto.CheckOutcome)."""
    return {"verdict": o.verdict, "reason": o.reason, "check_file_sha256": o.check_file_sha256,
            "axioms": list(o.axioms) if o.verdict == "accept" else None,
            "messages_digest": o.messages_digest, "failing_step": o.failing_step,
            "blame_kind": o.blame_kind, "replay": o.replay, "type_hash": o.target_type_hash,
            "restarted": o.restarted, "service_ns": o.service_ns, "cpu_ns": o.cpu_ns}


def differences(fresh: Dict[str, Any], sides: Dict[str, Dict[str, Any]]) -> List[str]:
    """The fields in which a persistent pass differs from the fresh processes
    of check, or the two passes from each other (``sides`` holds the passes
    that ran)."""
    out = []
    for tag, side in sides.items():
        out += [f"{tag} {k}" for k in SESSION_FIELDS if side[k] != fresh[k]]
        if fresh["verdict"] == "accept" and side["messages_digest"] != fresh["messages_digest_p2"]:
            out.append(f"{tag} messages_digest (fresh process 2)")
    if "p1" in sides and "p2" in sides:
        first, second = sides["p1"], sides["p2"]
        out += [f"p1/p2 {k}" for k in ("failing_step", "blame_kind", "type_hash")
                if first[k] != second[k]]
    return out


def stderr_shown(proc: Any) -> List[str]:
    """The end of what one checker process wrote to stderr, as indented lines
    for the terminal (the last MAX_SHOWN characters); empty when it wrote
    nothing."""
    shown = proc.stderr_tail().decode("utf-8", errors="replace").strip()[-MAX_SHOWN:]
    if not shown:
        return []
    return ["    stderr:"] + ["        " + line for line in shown.split("\n")]


def cmd_session(args: argparse.Namespace) -> int:
    report_dir = Path(args.report).resolve()
    report = read_report(report_dir)
    try:
        tc, limits = V.load_toolchain(Path(args.toolchain_record))
    except OSError as exc:
        raise ConfigError("cannot read --toolchain-record "
                          f"({exc.strerror or type(exc).__name__})") from None
    except ValueError as exc:
        raise ConfigError(f"--toolchain-record is refused ({exc})") from None
    try:
        session_limits = V.load_session_limits(Path(args.session_record))
    except V.VerificationError as exc:
        raise ConfigError(f"--session-record is refused ({exc})") from None
    if not V.lean_available(tc):
        print("session: the pinned Lean executable is not available", file=sys.stderr)
        return EXIT_NO_LEAN
    problem = V.lean_path_problem(tc.lean_path)
    if problem is not None:
        raise ConfigError(problem)
    store = T.FixtureStore(FIXTURES)
    known = sorted(t.task_id for t in store.tasks())
    only = report["only"]
    if only is not None:
        if not isinstance(only, list) or not all(isinstance(t, str) for t in only):
            raise ConfigError("lean_report.json in --report has a malformed only")
        only = selected_tasks(",".join(only), known)
    work = report_dir / "work"
    lv = V.LeanVerifier(tc, limits, store, store.grant_hidden("lean_verifier"), work)
    if tc.to_record() != report["toolchain"] or lv.env_fingerprint() != report["env_fingerprint"]:
        raise ConfigError("--toolchain-record is not the toolchain of the report (write it with "
                          "check --write-toolchain in the same run)")
    problem = lv.environment_problem()
    if problem is not None:
        raise ConfigError(f"the files on disk differ from the toolchain record ({problem})")
    config = M.load_live_config(STAGE3_CONFIG)
    grammar = G.grammar_from_config(config["grammar"])
    menu = store.actions()
    files, _refused = P.enumerate_check_files(store, menu, grammar)
    allowlist = {f.check_file_sha256: f.task_id for f in files}
    env = V.session_env_fingerprint(tc, menu.version)
    cases, _not_sent = verifier_cases(store, env, only)
    fresh_rows = {(r["task_id"], r["case"]): r for r in report["rows"]}
    keys = [(c["task_id"], c["case"]) for c in cases]
    if sorted(fresh_rows) != sorted(keys):
        raise ConfigError("lean_report.json in --report does not hold the cases of this "
                          "checkout; run check of this checkout first")
    seed = int(config["schedule"]["seed"])
    shuffled = list(cases)
    random.Random(seed).shuffle(shuffled)
    _say(f"allowlist: {len(allowlist)} check files of grammar {grammar.version}; "
         f"{len(cases)} cases; pass p2 shuffled with seed {seed}")
    threads = account_threads()
    if threads is not None:
        _say(f"threads of this account: {threads} (RLIMIT_NPROC of a checker process: "
             f"{V.LEAN_NPROC_LIMIT})")
    kept: List[Any] = []

    def transport(*a: Any) -> Any:
        proc = V._SessionProcess(*a)          # resolved at call time
        kept.append(proc)
        return proc

    outcomes: Dict[str, Dict[Tuple[str, str], Any]] = {}
    passes: Dict[str, Dict[str, Any]] = {}
    failed_start: Optional[Dict[str, str]] = None
    for k, (tag, order) in enumerate((("p1", cases), ("p2", shuffled)), 1):
        checker = V.LeanSessionChecker(lv, session_limits, role="A",
                                       work_dir=work / f"session-{tag}", allowlist=allowlist,
                                       clock=_clock, instance=k, transport=transport)
        first_proc = len(kept)
        try:
            started = checker.start()
        except V.LaunchRefused as exc:
            _say(f"session: persistent pass {tag} did not start ({exc.reason_code}: "
                 f"{exc.detail})")
            for proc in kept[first_proc:]:
                for line in stderr_shown(proc):
                    _say(line)
            failed_start = {"pass": tag, "reason_code": exc.reason_code}
            break
        _say(f"session: persistent pass {tag} is ready (measured in this run: ready_ns "
             f"{started.get('ready_ns')}, import_ns {started.get('import_ns')}, peak_bytes "
             f"{started.get('peak_bytes')})")
        outcomes[tag] = {}
        try:
            for j, c in enumerate(order):
                request = CheckRequest(job_id=f"{tag}-{j:04d}", role="A",
                                       artifact=c["artifact"], submitted_ns=_clock())
                outcomes[tag][(c["task_id"], c["case"])] = checker.check(request)
        finally:
            closed = checker.close()
        passes[tag] = {"order": "task order" if tag == "p1" else f"shuffled, seed {seed}",
                       "start": started, "close": closed}
        # stderr of the processes of this pass that were replaced, and of
        # every process of a pass that has an infra_error case
        infra = any(o.verdict == "infra_error" for o in outcomes[tag].values())
        procs = kept[first_proc:]
        for n, proc in enumerate(procs if infra else procs[:-1], 1):
            lines = stderr_shown(proc)
            if lines:
                _say(f"session: pass {tag}, checker process {n} of {len(procs)}:")
                for line in lines:
                    _say(line)
    rows: List[Dict[str, Any]] = []
    for c in cases:
        key = (c["task_id"], c["case"])
        fresh = fresh_side(fresh_rows[key])
        sides = {tag: persistent_side(outcomes[tag][key]) for tag in ("p1", "p2")
                 if tag in outcomes}
        diff = differences(fresh, sides)
        rows.append({"case": c["case"], "task_id": c["task_id"], "split": c["split"],
                     "fresh": fresh, "p1": sides.get("p1"), "p2": sides.get("p2"),
                     "agree": not diff and failed_start is None, "differences": diff})
        if not sides:
            continue

        def shown(side: Optional[Dict[str, Any]]) -> str:
            return f"{side['verdict']}/{side['reason'] or '-'}" if side else "not sent"

        _say(f"{c['task_id']:<20} {c['case']:<20} fresh {shown(fresh):<26} persistent "
             f"{shown(sides.get('p1')):<26} {shown(sides.get('p2')):<26} "
             f"{'agree' if not diff else 'DIFFERS'}")
        if diff:
            _say("    differs: " + ", ".join(diff))
            for tag in sides:
                lines = outcomes[tag][key].message_lines
                text = "\n".join(lines)
                if text:
                    _say(f"    persistent {tag} messages:")
                    cut = text[:MAX_SHOWN] + (" [cut]" if len(text) > MAX_SHOWN else "")
                    for line in cut.split("\n"):
                        _say("        " + line)
    after = lv.environment_problem()
    n_diff = sum(1 for r in rows if not r["agree"])
    restarts = sum(p["close"].get("restarts") or 0 for p in passes.values())
    stray = sum(p["close"].get("stray_lines") or 0 for p in passes.values())
    out = {"label": "lean_session", "recheck_label": "lean_session_recheck",
           "helper": "lean_fixture_check session (stage fixed_library_online)",
           "compared_with": "the fresh processes of check (labels lean_kernel, lean_recheck)",
           "toolchain": tc.to_record(), "env_fingerprint": report["env_fingerprint"],
           "session_env_fingerprint": env,
           "session_limits": {k: getattr(session_limits, k) for k in V.SESSION_KEYS},
           "allowlist": {"files": len(allowlist), "grammar": grammar.version,
                         "config": "configs/stage3.json"},
           "only": only, "order_seed": seed, "fields": list(SESSION_FIELDS), "passes": passes,
           "rows": rows, "differences": n_diff, "environment_after": after,
           "complete": failed_start is None, "failed_start": failed_start}
    _write(report_dir / "session_report.json",
           json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    if after is not None:
        _say(f"session: the files on disk changed during the passes ({after})")
    if failed_start is not None:
        _say(f"session: incomplete, pass {failed_start['pass']} did not start; "
             f"session_report.json holds the {len(passes)} pass(es) that ran")
        return EXIT_UNEXPECTED
    if restarts:
        _say(f"session: a persistent checker was restarted {restarts} time(s) after a limit")
    scope = "" if only is None else f" (--only: {len(only)} of {len(known)} tasks)"
    _say(f"{len(rows) - n_diff}/{len(rows)} cases: both persistent passes agree with the "
         f"fresh processes{scope}; {restarts} restarts, {stray} stray lines")
    return EXIT_OK if n_diff == 0 and after is None and not restarts else EXIT_UNEXPECTED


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
    s = sub.add_parser("session", help="send the cases of check to the persistent checker in "
                                       "two passes and compare its verdicts with the fresh "
                                       "processes of check")
    s.add_argument("--report", required=True, help="the report directory of check")
    s.add_argument("--toolchain-record", required=True,
                   help="the toolchain record that check wrote with --write-toolchain")
    s.add_argument("--session-record", required=True,
                   help="the limits of the persistent checkers (a session record)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:          # argparse exits 2 on usage errors, 0 on --help
        return int(exc.code or 0)
    commands = {"prepare": cmd_prepare, "check": cmd_check, "session": cmd_session}
    try:
        return commands[args.cmd](args)
    except ConfigError as exc:
        print(f"{args.cmd}: {exc}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
