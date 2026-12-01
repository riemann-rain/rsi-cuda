"""Tests for .github/scripts/lean_fixture_check.py, the helper of the Lean
workflow: the library path of the toolchain record (derived from a Lake
project, or given the way "lake env" prints it), the configuration errors,
--only, --write-toolchain, the report and prepare.

Everything here is synthetic: a Lake project and a toolchain directory built
in a temporary directory, with made-up .olean files and a file in the place
of the Lean executable that no test starts. Where check would launch Lean,
LeanVerifier._run_lean is replaced by a stub that returns hand-written
messages, and subprocess.Popen is patched to fail, so no process starts.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import schema as S
from rsi import theorem as T
from rsi import verifier as V

REPO = Path(__file__).resolve().parents[1]
FIX = REPO / "fixtures"
HELPER = REPO / ".github" / "scripts" / "lean_fixture_check.py"
MATHLIB_REV = "a" * 40
TRAP_TASK = "tr_frob_01"
AX_OK = ("'RsiLean.Check.rsi_check_target' depends on axioms: "
         "[propext, Classical.choice, Quot.sound]")


def _load_helper():
    spec = importlib.util.spec_from_file_location("lean_fixture_check", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


H = _load_helper()


def _write(path, text="synthetic\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _lake_style(name):
    """A package build directory the way "lake env" prints it, relative to
    the project (with the separators of this platform)."""
    return os.sep.join([".", ".", ".lake/packages", name, ".lake", "build", "lib"])


def _accepting_run(_self, check_file):
    """Stand-in for LeanVerifier._run_lean: the '#print axioms' report of an
    accepted proof, at the line of that command."""
    text = Path(check_file).read_text(encoding="utf-8")
    msg = {"severity": "information", "data": AX_OK,
           "pos": {"line": V.print_axioms_line(text), "column": 0}}
    return V.LeanRunResult(returncode=0, stdout=json.dumps(msg).encode("utf-8"), stderr=b"",
                           timed_out=False, output_truncated=False, memory_exceeded=False,
                           wall_ns=7)


def _aborting_run(_self, _check_file):
    """Stand-in for a Lean process that ends with a signal and no message."""
    return V.LeanRunResult(returncode=-6, stdout=b"", stderr=b"synthetic: cannot start a thread\n",
                           timed_out=False, output_truncated=False, memory_exceeded=False,
                           wall_ns=3)


def _erroring_run(_self, _check_file):
    """Stand-in for a Lean process that reports an error in the proof."""
    msg = {"severity": "error", "data": "synthetic: unsolved goals", "fileName": "Check.lean",
           "pos": {"line": 7, "column": 2}}
    return V.LeanRunResult(returncode=1, stdout=json.dumps(msg).encode("utf-8"), stderr=b"",
                           timed_out=False, output_truncated=False, memory_exceeded=False,
                           wall_ns=4)


class SyntheticProject(unittest.TestCase):
    """A Lake project with three packages (one without build output), the
    project's own library and a toolchain directory, all made up."""

    PACKAGES = ("mathlib", "depA", "idle")     # manifest order
    BUILT = {"mathlib": ("Mathlib.olean", "Mathlib/Sub.olean"), "depA": ("DepA.olean",)}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "proj"
        self.exe = self.root / "toolchains" / "synthetic" / "bin" / "not-lean.bin"
        self.toolchain_lib = self.exe.parent.parent / "lib" / "lean"
        _write(self.exe, "synthetic bytes, not an executable\n")
        _write(self.toolchain_lib / "Init.olean")
        self.write_manifest(self.PACKAGES)
        _write(self.project / "lean-toolchain", "leanprover/lean4:vSYNTHETIC\n")
        for name in self.PACKAGES:
            self.package_dir(name).mkdir(parents=True)
            for rel in self.BUILT.get(name, ()):
                _write(self.package_lib(name) / rel)
        self.own_lib = self.project / ".lake" / "build" / "lib"
        _write(self.own_lib / "RsiLean" / "Common.olean")
        patcher = mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_manifest(self, names, mathlib_rev=MATHLIB_REV):
        packages = [{"name": n, "type": "git", "rev": mathlib_rev if n == "mathlib" else "b" * 40}
                    for n in names]
        _write(self.project / "lake-manifest.json",
               json.dumps({"version": "1.1.0", "packagesDir": ".lake/packages",
                           "packages": packages, "name": "rsiLean"}, indent=1) + "\n")

    def package_dir(self, name):
        return self.project / ".lake" / "packages" / name

    def package_lib(self, name):
        return self.package_dir(name) / ".lake" / "build" / "lib"

    def lake_env_form(self):
        """LEAN_PATH as "lake env" prints it for this project: the packages in
        reverse manifest order and the project's own library, all relative to
        the project, then the absolute toolchain library directory."""
        entries = [_lake_style(n) for n in reversed(self.PACKAGES)]
        entries += [os.sep.join([".", ".", ".lake", "build", "lib"]), str(self.toolchain_lib)]
        return os.pathsep.join(entries)

    def assert_no_local_path(self, text):
        # the base name of the temporary directory occurs in every absolute
        # path below it, however the separators are written or escaped
        self.assertNotIn(self.root.name, text)

    def run_helper(self, *argv, run=_accepting_run):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(V.LeanVerifier, "_run_lean", autospec=True,
                               side_effect=run) as launched, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = H.main(list(argv))
        return code, out.getvalue(), err.getvalue(), launched.call_count

    def check(self, *extra, run=_accepting_run, report="report"):
        return self.run_helper("check", "--project", str(self.project), "--lean", str(self.exe),
                               "--report", str(self.root / report), *extra, run=run)

    def report(self, name="report"):
        return json.loads((self.root / name / "lean_report.json").read_text(encoding="utf-8"))


class LibraryPathTests(SyntheticProject):
    def derived(self):
        return H.library_path(self.project, self.exe, list(self.PACKAGES), None)

    def test_derived_list_follows_the_manifest_then_project_then_toolchain(self):
        entries, not_built = self.derived()
        self.assertEqual(entries, (str(self.package_lib("mathlib")), str(self.package_lib("depA")),
                                   str(self.own_lib), str(self.toolchain_lib)))
        self.assertEqual(not_built, [".lake/packages/idle/.lake/build/lib"])
        self.assertIsNone(V.lean_path_problem(entries))
        self.assertEqual(H.read_manifest(self.project), (list(self.PACKAGES), MATHLIB_REV))

    def test_lake_env_form_resolves_against_the_project(self):
        # The working directory of the test run is not the project: an entry
        # resolved against it would not be one of the project's directories.
        entries, not_built = H.library_path(self.project, self.exe, list(self.PACKAGES),
                                            self.lake_env_form())
        self.assertEqual(entries, (str(self.package_lib("depA")), str(self.package_lib("mathlib")),
                                   str(self.own_lib), str(self.toolchain_lib)))
        self.assertEqual(not_built, [".lake/packages/idle/.lake/build/lib"])
        self.assertIsNone(V.lean_path_problem(entries))
        # the same directories as the derived list; only the order differs
        self.assertEqual(sorted(entries), sorted(self.derived()[0]))
        self.assertNotEqual(V.olean_tree_digest(entries), V.olean_tree_digest(self.derived()[0]))

    def test_absolute_entries_are_kept_in_the_given_order(self):
        given = os.pathsep.join([str(self.toolchain_lib), str(self.package_lib("mathlib")),
                                 str(self.own_lib)])
        entries, not_built = H.library_path(self.project, self.exe, list(self.PACKAGES), given)
        self.assertEqual(entries, (str(self.toolchain_lib), str(self.package_lib("mathlib")),
                                   str(self.own_lib)))
        self.assertEqual(not_built, [])

    def test_entries_that_are_not_existing_directories_are_refused(self):
        _write(self.project / "afile.txt")
        outside = self.root / "elsewhere" / "zorblax"
        ok = str(self.own_lib)
        cases = {
            "relative, nowhere": (os.pathsep.join([ok, "nowhere/lib"]),
                                  "--lean-path entry 2 of 2 (nowhere/lib) is not an existing "
                                  "directory"),
            "a file": ("afile.txt", "--lean-path entry 1 of 1 (afile.txt) is not an existing "
                                    "directory"),
            "absolute, in the project": (str(self.project / "gone" / "lib"),
                                         "--lean-path entry 1 of 1 (gone/lib) is not an existing "
                                         "directory"),
            "absolute, outside the project": (str(outside), "--lean-path entry 1 of 1 (zorblax) "
                                                            "is not an existing directory"),
            "no entry": (os.pathsep, "--lean-path names no entry"),
        }
        for name, (given, want) in cases.items():
            with self.subTest(name):
                with self.assertRaises(H.ConfigError) as ctx:
                    H.library_path(self.project, self.exe, list(self.PACKAGES), given)
                self.assertIn(want, str(ctx.exception))
                self.assert_no_local_path(str(ctx.exception))

    def test_only_a_package_without_build_output_may_be_missing(self):
        # the package directory itself is missing: the package was not fetched
        names = list(self.PACKAGES) + ["ghost"]
        with self.assertRaises(H.ConfigError) as ctx:
            H.library_path(self.project, self.exe, names, None)
        self.assertIn("package ghost of lake-manifest.json is not in .lake/packages",
                      str(ctx.exception))
        with self.assertRaises(H.ConfigError) as ctx:
            H.library_path(self.project, self.exe, names, _lake_style("ghost"))
        self.assertIn("is not an existing directory", str(ctx.exception))
        # a file in the place of a package build directory is not "not built"
        _write(self.package_dir("idle") / ".lake" / "build" / "lib")
        with self.assertRaises(H.ConfigError) as ctx:
            self.derived()
        self.assertIn(".lake/packages/idle/.lake/build/lib is not an existing directory",
                      str(ctx.exception))
        self.assert_no_local_path(str(ctx.exception))

    def test_project_library_and_toolchain_library_are_required(self):
        proxy = self.root / "proxy" / "bin" / "lean"
        _write(proxy)
        with self.assertRaises(H.ConfigError) as ctx:
            H.library_path(self.project, proxy, list(self.PACKAGES), None)
        self.assertIn("lib/lean next to the bin directory of --lean", str(ctx.exception))
        self.assert_no_local_path(str(ctx.exception))
        (self.own_lib / "RsiLean" / "Common.olean").unlink()
        (self.own_lib / "RsiLean").rmdir()
        self.own_lib.rmdir()
        with self.assertRaises(H.ConfigError) as ctx:
            self.derived()
        self.assertIn(".lake/build/lib of the project", str(ctx.exception))

    def test_missing_imports(self):
        entries, _ = self.derived()
        self.assertEqual(H.missing_imports(entries, ["Mathlib", "RsiLean.Common", "Mathlib.Sub"]),
                         [])
        self.assertEqual(H.missing_imports(entries, ["Mathlib", "Nowhere", "RsiLean.Other"]),
                         ["Nowhere", "RsiLean.Other"])
        self.assertEqual(H.missing_imports((), ["Mathlib"]), ["Mathlib"])

    def test_manifest_problems(self):
        bad = {"no mathlib": (("depA", "idle"), MATHLIB_REV),
               "a tag as rev": (self.PACKAGES, "v1.0")}
        for name, (packages, rev) in bad.items():
            with self.subTest(name):
                self.write_manifest(packages, rev)
                with self.assertRaises(H.ConfigError) as ctx:
                    H.read_manifest(self.project)
                self.assertIn("no single mathlib entry with a 40-hex rev", str(ctx.exception))
        self.write_manifest(("mathlib", "../up"))
        with self.assertRaises(H.ConfigError):
            H.read_manifest(self.project)
        _write(self.project / "lake-manifest.json", "not json\n")
        with self.assertRaises(H.ConfigError):
            H.read_manifest(self.project)
        (self.project / "lake-manifest.json").unlink()
        with self.assertRaises(H.ConfigError) as ctx:
            H.read_manifest(self.project)
        self.assertIn("cannot read lake-manifest.json of the project", str(ctx.exception))
        self.assert_no_local_path(str(ctx.exception))


class CheckCommandTests(SyntheticProject):
    def setUp(self):
        super().setUp()
        store = T.FixtureStore(FIX)
        access = store.grant_hidden("consistency_check")
        ids = sorted(t.task_id for t in store.tasks())
        self.reachable = [t for t in ids if store.goal_graph(t, access).reference_reachable]
        self.unreachable = [t for t in ids if t not in self.reachable]
        self.assertIn(TRAP_TASK, self.reachable)

    def test_derived_path_runs_every_case_and_reports_the_passes(self):
        code, out, err, launched = self.check()
        self.assertEqual((code, err), (H.EXIT_OK, ""), out)
        n = len(self.reachable)
        self.assertEqual(launched, 2 * (n + 2 + 8 + 1))  # reference cases, origins, gate instances
        audit = json.loads((self.root / "report/macro_admission.json").read_text())
        use = json.loads((self.root / "report/macro_use.json").read_text())
        target = use["target"]["certificate"]
        self.assertEqual(target["artifact_hash"], S.Artifact.from_dict(use["artifact"]).artifact_hash())
        self.assertEqual(target["macro_certificate_id"], audit["complete"]["admission"]["certificate_id"])
        self.assertEqual(set(target["origin_trace_ids"]),
                         {r["certificate"]["certificate_id"] for r in audit["origins"]})
        self.assertIsNone(use["changed_binding"]["certificate"])
        self.assertIsNone(use["before_visibility"]["certificate"])
        gates = [r["certificate"] for r in audit["instances"]]
        self.assertTrue(all(c["subject"] == "macro_gate" for c in gates))
        deps = audit["complete"]["admission"]["dependency_ids"]
        self.assertCountEqual(deps, [r["certificate"]["certificate_id"] for r in audit["origins"]]
                              + [c["certificate_id"] for c in gates])
        self.assertIsNone(audit["missing_control"]["admission"])
        rep = self.report()
        self.assertEqual([(r["task_id"], r["case"]) for r in rep["rows"]],
                         [(t, "reference") for t in self.reachable]
                         + [(TRAP_TASK, "trap_native_decide")])
        self.assertEqual([r["task_id"] for r in rep["not_sent"]], self.unreachable)
        self.assertEqual((rep["failures"], rep["only"], rep["label"]), (0, None, "lean_kernel"))
        self.assertEqual(rep["lean_path_not_built"], [".lake/packages/idle/.lake/build/lib"])
        self.assertEqual(rep["toolchain"]["lean_path_entries"], 4)
        self.assertEqual(rep["toolchain"]["mathlib_rev"], MATHLIB_REV)
        for row in rep["rows"][:-1]:
            self.assertEqual((row["verdict"], row["evidence_label"], row["recheck_label"]),
                             ("accept", "lean_kernel", "lean_recheck"), row["task_id"])
            self.assertEqual((row["pass_wall_ns"], row["lean_wall_ns"]), ([7, 7], 14))
            self.assertGreaterEqual(row["case_wall_ns"], 0)
            checks = sorted((self.root / "report" / row["work_dir"]).rglob("Check.lean"))
            self.assertEqual([p.parent.name for p in checks], ["p1", "p2"], row["task_id"])
        trap = rep["rows"][-1]
        self.assertEqual((trap["verdict"], trap["reason_code"], trap["ok"], trap["pass_wall_ns"]),
                         ("reject", "forbidden_token", True, []))
        self.assertEqual(rep["timing"]["lean_passes"], 2 * n)
        self.assertEqual(rep["timing"]["lean_pass_ns"], 14 * n)
        self.assertIn(f"{n + 1}/{n + 1} cases as expected; {len(self.unreachable)} not sent; "
                      f"{2 * n} Lean passes", out.strip().split("\n")[-1])
        self.assertIn("library path: 4 entries", out)
        self.assertIn("library path: left out .lake/packages/idle/.lake/build/lib", out)
        self.assert_no_local_path(out)
        self.assert_no_local_path((self.root / "report" / "lean_report.json")
                                  .read_text(encoding="utf-8"))

    def test_lake_env_form_is_accepted(self):
        task = self.reachable[0]
        record = self.root / "outside" / "record.json"
        code, out, err, launched = self.check("--lean-path", self.lake_env_form(), "--only", task,
                                              "--write-toolchain", str(record))
        self.assertEqual((code, err, launched), (H.EXIT_OK, "", 2), out)
        tc, _limits = V.load_toolchain(record)
        self.assertEqual(tc.lean_path, (str(self.package_lib("depA")),
                                        str(self.package_lib("mathlib")),
                                        str(self.own_lib), str(self.toolchain_lib)))
        self.assertEqual(self.report()["rows"][0]["verdict"], "accept")

    def test_only_keeps_the_cases_of_the_named_tasks(self):
        other = next(t for t in self.reachable if t != TRAP_TASK)
        code, out, _err, launched = self.check("--only", f"{TRAP_TASK}, {other}")
        self.assertEqual((code, launched), (H.EXIT_OK, 4), out)
        rep = self.report()
        self.assertEqual(sorted((r["task_id"], r["case"]) for r in rep["rows"]),
                         sorted([(other, "reference"), (TRAP_TASK, "reference"),
                                 (TRAP_TASK, "trap_native_decide")]))
        self.assertEqual((rep["only"], rep["not_sent"]), (sorted([TRAP_TASK, other]), []))
        self.assertIn("(--only: 2 of ", out)

    def test_only_with_a_task_whose_reference_is_not_sent_launches_nothing(self):
        if not self.unreachable:
            self.skipTest("every fixture task has a reachable reference")
        code, out, _err, launched = self.check("--only", self.unreachable[0])
        self.assertEqual((code, launched), (H.EXIT_OK, 0), out)
        rep = self.report()
        self.assertEqual((rep["rows"], [r["task_id"] for r in rep["not_sent"]]),
                         ([], [self.unreachable[0]]))
        self.assertIn("0/0 cases as expected", out)

    def test_unknown_task_id_is_a_usage_error(self):
        code, _out, err, launched = self.check("--only", f"{self.reachable[0]},no_such_task")
        self.assertEqual((code, err, launched),
                         (H.EXIT_CONFIG, "check: --only names unknown task ids: no_such_task\n", 0))
        code, _out, err, launched = self.check("--only", " , ")
        self.assertEqual((code, err, launched), (H.EXIT_CONFIG, "check: --only names no task\n", 0))
        self.assertFalse((self.root / "report").exists())

    def test_write_toolchain_round_trip(self):
        record = self.root / "outside" / "record.json"
        code, out, err, _ = self.check("--only", self.reachable[0], "--write-toolchain",
                                       str(record), "--timeout-s", "5", "--memory-bytes",
                                       "123456789", "--max-heartbeats", "4242")
        self.assertEqual((code, err), (H.EXIT_OK, ""), out)
        tc, limits = V.load_toolchain(record)
        self.assertEqual(limits, V.LeanLimits(timeout_ns=5_000_000_000, memory_bytes=123456789,
                                              output_bytes=1048576))
        self.assertEqual((tc.lean_executable, tc.max_heartbeats, tc.mathlib_rev),
                         (str(self.exe), 4242, MATHLIB_REV))
        self.assertEqual(tc.lean_path, H.library_path(self.project, self.exe,
                                                      list(self.PACKAGES), None)[0])
        self.assertTrue(V.lean_available(tc))
        self.assertIsNone(V.lean_path_problem(tc.lean_path))
        self.assertEqual(tc.olean_digest, V.olean_tree_digest(tc.lean_path))
        self.assertEqual(tc.to_record(), self.report()["toolchain"])
        raw = record.read_bytes()
        self.assertTrue(raw.endswith(b"\n") and b"\r" not in raw)
        self.assertNotIn(str(record), out)          # the message does not name the file
        self.assert_no_local_path(out)

    def test_record_target_inside_the_checkout(self):
        self.assertEqual(H.record_target(str(REPO / "configs" / "x.local.json")),
                         REPO / "configs" / "x.local.json")
        self.assertEqual(H.record_target(str(self.root / "r.json")), self.root / "r.json")
        for inside in (REPO / "configs" / "record.json", REPO / "x.local.json",
                       REPO / "configs" / "sub" / "x.local.json", REPO / "runs" / "x.local.json"):
            with self.assertRaises(H.ConfigError) as ctx:
                H.record_target(str(inside))
            self.assertIn("configs/<name>.local.json", str(ctx.exception))
        code, _out, err, launched = self.check("--write-toolchain",
                                               str(REPO / "configs" / "record.json"))
        self.assertEqual((code, launched), (H.EXIT_CONFIG, 0))
        self.assertTrue(err.startswith("check: --write-toolchain: the record holds local paths"))
        self.assertFalse((REPO / "configs" / "record.json").exists())

    def test_configuration_errors_exit_2_and_send_nothing(self):
        def broken_manifest():
            (self.project / "lake-manifest.json").unlink()

        def no_mathlib_olean():
            (self.package_lib("mathlib") / "Mathlib.olean").unlink()

        def no_common_olean():
            (self.own_lib / "RsiLean" / "Common.olean").unlink()

        def no_toolchain_file():
            (self.project / "lean-toolchain").unlink()

        cases = [
            ((), broken_manifest, "check: cannot read lake-manifest.json of the project"),
            ((), no_toolchain_file, "check: cannot read lean-toolchain of the project"),
            ((), no_mathlib_olean, "check: no entry of the library path holds the .olean of "
                                   "Mathlib ("),
            ((), no_common_olean, "check: no entry of the library path holds the .olean of "
                                  "RsiLean.Common ("),
            (("--lean-path", "nowhere"), None, "check: library path: --lean-path entry 1 of 1 "
                                               "(nowhere) is not an existing directory"),
            (("--lean-path", _lake_style("mathlib")), None,
             "check: no entry of the library path holds the .olean of RsiLean.Common ("),
        ]
        for extra, damage, want in cases:
            with self.subTest(want):
                saved = {p: p.read_bytes() for p in self.project.rglob("*") if p.is_file()}
                if damage is not None:
                    damage()
                code, out, err, launched = self.check(*extra)
                for p, data in saved.items():
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(data)
                self.assertEqual((code, launched), (H.EXIT_CONFIG, 0), err)
                self.assertTrue(err.startswith(want), err)
                self.assert_no_local_path(out + err)
                self.assertFalse((self.root / "report").exists())
        code, _out, err, launched = self.run_helper(
            "check", "--project", str(self.root / "no-project"), "--lean", str(self.exe),
            "--report", str(self.root / "report"))
        self.assertEqual((code, err, launched), (H.EXIT_CONFIG, "check: --project is not a "
                                                                "directory\n", 0))

    def test_missing_executable_exits_3(self):
        code, _out, err, launched = self.run_helper(
            "check", "--project", str(self.project), "--lean", str(self.root / "no-lean"),
            "--report", str(self.root / "report"))
        self.assertEqual((code, launched), (H.EXIT_NO_LEAN, 0))
        self.assertEqual(err, "check: the pinned Lean executable is not available\n")

    def test_unexpected_verdict_exits_1_and_prints_the_diagnostic(self):
        task = self.reachable[0]
        code, out, _err, launched = self.check("--only", task, run=_aborting_run)
        self.assertEqual((code, launched), (H.EXIT_UNEXPECTED, 1), out)
        row = self.report()["rows"][0]
        self.assertEqual((row["verdict"], row["reason_code"], row["ok"], row["pass_wall_ns"]),
                         ("reject", "lean_error", False, [3]))
        lines = out.strip().split("\n")
        self.assertRegex(lines[-7],
                         rf"^{task}\s+reference\s+reject\s+lean_error\s+UNEXPECTED\s+p1 ")
        self.assertTrue(lines[-6].startswith("    diagnostic: {"), lines[-6])
        self.assertIn('"returncode": -6', lines[-6])
        self.assertEqual(lines[-5:-2], ["    Lean ended with return code -6", "    stderr:",
                                        "        synthetic: cannot start a thread"])
        self.assertIn("Lean ended without an error message", lines[-2])
        self.assertTrue(lines[-1].startswith("0/1 cases as expected"), lines[-1])
        # what Lean wrote goes to the terminal, not into the report
        self.assertNotIn("cannot start a thread",
                         (self.root / "report" / "lean_report.json").read_text(encoding="utf-8"))

    def test_lean_error_messages_are_printed_for_an_unexpected_case(self):
        task = self.reachable[0]
        code, out, _err, launched = self.check("--only", task, run=_erroring_run)
        self.assertEqual((code, launched), (H.EXIT_UNEXPECTED, 1), out)
        lines = out.strip().split("\n")
        self.assertEqual(lines[-4:-2], ["    Lean ended with return code 1", "    stdout:"])
        self.assertIn('"data": "synthetic: unsolved goals"', lines[-2])
        self.assertNotIn("Lean ended without an error message", out)
        self.assertEqual(self.report()["rows"][0]["diagnostic"]["p1"]["n_errors"], 1)

    def test_lean_output_is_cut(self):
        result = V.LeanRunResult(returncode=1, stdout=b"x" * (H.MAX_SHOWN + 50), stderr=b" \n",
                                 timed_out=False, output_truncated=False, memory_exceeded=False,
                                 wall_ns=1)
        self.assertEqual(H.lean_output(result), ["    Lean ended with return code 1", "    stdout:",
                                                 "        " + "x" * H.MAX_SHOWN + " [cut]"])

    def test_usage_errors_of_the_argument_parser_exit_2(self):
        code, _out, err, _ = self.run_helper("check", "--project", str(self.project))
        self.assertEqual(code, H.EXIT_CONFIG)
        self.assertIn("--lean", err)
        self.assertEqual(self.run_helper("no-such-command")[0], H.EXIT_CONFIG)


class AccountThreadsTests(unittest.TestCase):
    def test_counts_the_threads_of_one_account_in_a_proc_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            rows = {"1": (0, 1), "200": (1001, 12), "201": (1001, 30), "202": (1002, 99)}
            for pid, (uid, threads) in rows.items():
                _write(proc / pid / "status",
                       f"Name:\tsynthetic\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nThreads:\t{threads}\n")
            _write(proc / "203" / "status", "Name:\tno uid line\n")
            _write(proc / "self" / "status", "Uid:\t1001\t1001\t1001\t1001\nThreads:\t500\n")
            (proc / "204").mkdir()                             # a process that has ended
            self.assertEqual(H.account_threads(proc, 1001), 42)
            self.assertEqual(H.account_threads(proc, 1002), 99)
            self.assertIsNone(H.account_threads(proc, 7))
            self.assertIsNone(H.account_threads(proc / "absent", 1001))


class PrepareTests(unittest.TestCase):
    def run_prepare(self, out_dir, toolchain="leanprover/lean4:v9.9.9", rev=MATHLIB_REV):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = H.main(["prepare", "--out", str(out_dir), "--toolchain", toolchain,
                           "--mathlib-rev", rev])
        return code, out.getvalue(), err.getvalue()

    def test_writes_the_pinned_project_outside_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "proj"
            code, out, err = self.run_prepare(project)
            self.assertEqual((code, err), (H.EXIT_OK, ""), out)
            lakefile = (project / "lakefile.lean").read_text(encoding="utf-8")
            committed = (FIX / "lean" / "lakefile.lean").read_text(encoding="utf-8")
            self.assertEqual(lakefile, committed.replace(H.REPO_MARKER, H.MATHLIB_URL)
                             .replace(H.REV_MARKER, MATHLIB_REV))
            self.assertIn(f'"{H.MATHLIB_URL}"', lakefile)
            self.assertIn(f'"{MATHLIB_REV}"', lakefile)
            self.assertNotIn(H.REPO_MARKER, lakefile)
            self.assertNotIn(H.REV_MARKER, lakefile)
            self.assertEqual((project / "lean-toolchain").read_bytes(),
                             b"leanprover/lean4:v9.9.9\n")
            self.assertEqual((project / "RsiLean" / "Common.lean").read_bytes(),
                             (FIX / "lean" / "RsiLean" / "Common.lean").read_bytes())
            self.assertNotIn(tmp, out)
            # a second run into the same directory, which is no longer empty, is refused
            code, _out, err = self.run_prepare(project)
            self.assertEqual((code, err), (H.EXIT_CONFIG, "prepare: the project directory must be "
                                                          "new or empty\n"))

    def test_refuses_the_checkout_and_values_that_are_not_names(self):
        code, _out, err = self.run_prepare(REPO / "runs" / "lean-project")
        self.assertEqual((code, err), (H.EXIT_CONFIG, "prepare: the project directory must be "
                                                      "outside the checkout\n"))
        self.assertFalse((REPO / "runs" / "lean-project").exists())
        with tempfile.TemporaryDirectory() as tmp:
            for kw in ({"rev": 'x" @ "y'}, {"rev": ""}, {"toolchain": "lean 4"},
                       {"toolchain": "a\nb"}):
                code, _out, err = self.run_prepare(Path(tmp) / "proj", **kw)
                self.assertEqual(code, H.EXIT_CONFIG, kw)
                self.assertFalse((Path(tmp) / "proj").exists())

    def test_committed_lakefile_carries_the_two_markers(self):
        lakefile = (FIX / "lean" / "lakefile.lean").read_text(encoding="utf-8")
        self.assertIn(H.REPO_MARKER, lakefile)
        self.assertIn(H.REV_MARKER, lakefile)


class HelperBoundaryTests(unittest.TestCase):
    def test_the_helper_starts_no_process_and_opens_no_connection(self):
        src = HELPER.read_text(encoding="utf-8")
        for pat in (r"\bsubprocess\b", r"os\.system", r"os\.popen", r"(?<![\w.])eval\(",
                    r"(?<![\w.])exec\(", r"\bpickle\b", r"\bsocket\b", r"urllib", r"http\.client",
                    r"shell\s*=\s*True"):
            self.assertIsNone(re.search(pat, src), pat)

    def test_exit_codes(self):
        self.assertEqual((H.EXIT_OK, H.EXIT_UNEXPECTED, H.EXIT_CONFIG, H.EXIT_NO_LEAN),
                         (0, 1, 2, 3))


if __name__ == "__main__":
    unittest.main()
