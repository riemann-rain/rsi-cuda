"""Entry-point tests for ``python -m rsi`` (see docs/architecture.md, section 8):
exit codes and outputs of validate-manifest, verify, replay, run-arm and
summarize. Runs are written to a temporary directory; every outcome of the
arms is simulated.

The Lean path of verify is tested with a synthetic toolchain record named by
RSI_LEAN_TOOLCHAIN_FILE and with LeanVerifier._run_lean replaced by a stub
that returns hand-written messages: no test here starts a process, also when
the variable names a real record in the environment of the test run."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import cli
from rsi import manifest as MF
from rsi import schema as S
from rsi import theorem as T
from rsi import verifier as V

REPO = Path(__file__).resolve().parents[1]


def run_cli(*argv, root=REPO):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--repo-root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


def toolchain_file(override=None):
    """os.environ for the length of a with block: RSI_LEAN_TOOLCHAIN_FILE
    removed, or set to ``override``."""
    env = {k: v for k, v in os.environ.items() if k != V.TOOLCHAIN_FILE_ENV}
    if override is not None:
        env[V.TOOLCHAIN_FILE_ENV] = str(override)
    return mock.patch.dict(os.environ, env, clear=True)


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.runs = cls.root / "runs"
        code, out, _err = run_cli("run-arm", "--config", "configs/stage1.json", "--arm", "A1",
                                  "--repeat", "2", "--runs-root", str(cls.runs),
                                  "--crash-after", "validation_finished:2")
        cls.run_arm_result = (code, out)
        cls.run_dirs = sorted(cls.runs.glob("A1-fixed-*-r*"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def write_artifact(self, name, task_id, *, fingerprint_of=None, steps=None):
        cfg = MF.load_config(REPO / "configs" / "stage1.json")
        env = MF.env_fingerprint(MF.sim_env_descriptor(cfg, repo_root=REPO))
        st = T.FixtureStore(REPO / "fixtures")
        if steps is None:
            steps = list(st.goal_graph(task_id, st.grant_hidden("sim_engine")).reference_path())
        art = S.Artifact(task_id=task_id,
                         theorem_fingerprint=st.task(fingerprint_of or task_id).theorem_fingerprint,
                         env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                         tactic_text=st.actions().render_steps(steps) if steps else "",
                         used_macro_id=None)
        p = self.root / f"{name}.json"
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(art.to_dict()) + "\n")
        return str(p)

    def test_run_arm_with_crash_resumes_and_repeats_match(self):
        code, out = self.run_arm_result
        self.assertEqual(code, cli.EXIT_OK, out)
        self.assertIn("injected crash after validation_finished #2; resuming", out)
        self.assertIn("A1: r0 and r1 identical hashes", out)
        self.assertEqual(out.split("\n")[0], S.SIMULATED_BANNER)
        self.assertEqual(len(self.run_dirs), 2)
        status = [json.loads((d / "host.json").read_text(encoding="utf-8"))["status"]
                  for d in self.run_dirs]
        self.assertEqual(status, ["resumed", "complete"])          # host metadata only

    def test_reserved_and_unknown_arms(self):
        self.assertEqual(run_cli("run-arm", "--config", "configs/stage1.json", "--arm", "A4")[0],
                         cli.EXIT_NOT_IMPLEMENTED)
        self.assertEqual(run_cli("run-arm", "--config", "configs/stage1.json", "--arm", "Z9")[0],
                         cli.EXIT_USAGE)
        self.assertEqual(run_cli("no-such-command")[0], cli.EXIT_USAGE)

    def test_validate_manifest_detects_tampering(self):
        man = self.run_dirs[0] / "manifest.json"
        code, out, _ = run_cli("validate-manifest", str(man))
        self.assertEqual(code, cli.EXIT_OK, out)
        bad = self.root / "bad-manifest" / "manifest.json"
        bad.parent.mkdir()
        data = json.loads(man.read_text(encoding="utf-8"))
        data["resource_budget"]["deadline_ns"] += 1
        with open(bad, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(S.canonical_json(data) + "\n")
        code, out, _ = run_cli("validate-manifest", str(bad))
        self.assertEqual(code, cli.EXIT_CHECK_FAILED)
        self.assertIn("problem:", out)

    def test_verify_accept_reject_and_lean_missing(self):
        ok = self.write_artifact("ok", "tr_ring_01")
        code, out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", ok)
        self.assertEqual(code, cli.EXIT_OK)
        cert = json.loads(out)
        self.assertEqual((cert["kernel_verdict"], cert["evidence_label"], cert["simulated"]),
                         ("accept", "sim_check", True))
        self.assertIn(S.SIMULATED_BANNER, err)
        wrong = self.write_artifact("wrong", "tr_affine_01", fingerprint_of="tr_affine_02")
        code, out, _ = run_cli("verify", "--task", "tr_affine_01", "--artifact", wrong)
        self.assertEqual(code, cli.EXIT_CHECK_FAILED)
        self.assertEqual(json.loads(out)["reason_code"], "wrong_goal")
        trap = self.write_artifact("trap", "tr_frob_01",
                                   steps=[S.Step(action_id="native_decide_close", binding={})])
        code, out, _ = run_cli("verify", "--task", "tr_frob_01", "--artifact", trap)
        self.assertEqual((code, json.loads(out)["reason_code"]),
                         (cli.EXIT_CHECK_FAILED, "forbidden_axiom"))
        with toolchain_file(None), \
                mock.patch.object(V.subprocess, "Popen", side_effect=AssertionError("no process")):
            code, out, _ = run_cli("verify", "--verifier", "lean", "--task", "tr_ring_01",
                                   "--artifact", ok)
        self.assertEqual(code, cli.EXIT_NOT_IMPLEMENTED)
        self.assertEqual(json.loads(out)["reason_code"], "toolchain_missing")
        code, _out, _err = run_cli("verify", "--task", "tr_ring_01", "--artifact",
                                   str(self.root / "missing.json"))
        self.assertEqual(code, cli.EXIT_USAGE)

    def test_verify_with_snapshot_of_a_run(self):
        ok = self.write_artifact("ok2", "tr_ring_01")
        code, out, _ = run_cli("verify", "--task", "tr_ring_01", "--artifact", ok,
                               "--snapshot", str(self.run_dirs[0]), "--seq", "seq_01")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(json.loads(out)["kernel_verdict"], "accept")

    def test_verify_with_snapshot_and_an_unknown_sequence(self):
        # No library record of the run has the sequence id: a usage error that
        # names the sequence, and no certificate is printed.
        ok = self.write_artifact("ok3", "tr_ring_01")
        code, out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", ok,
                                 "--snapshot", str(self.run_dirs[0]), "--seq", "seq_99")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertEqual(err, f"usage error: {self.run_dirs[0].name}/library.jsonl has no record "
                              "of sequence 'seq_99' (--seq)\n")
        empty = self.root / "no-library-run"
        empty.mkdir(exist_ok=True)
        code, _out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", ok,
                                  "--snapshot", str(empty), "--seq", "seq_00")
        self.assertEqual((code, err), (cli.EXIT_USAGE,
                                       "usage error: no-library-run has no library.jsonl\n"))

    def test_replay_ok_and_tampered(self):
        code, out, _ = run_cli("replay", str(self.run_dirs[1]))
        self.assertEqual(code, cli.EXIT_OK, out[-500:])
        bad = self.root / "tampered" / self.run_dirs[1].name
        shutil.copytree(self.run_dirs[1], bad)
        lines = (bad / "events.jsonl").read_text(encoding="utf-8").split("\n")
        lines.insert(1, lines[1])
        with open(bad / "events.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines))
        self.assertEqual(run_cli("replay", str(bad))[0], cli.EXIT_CHECK_FAILED)

    def test_summarize_single_arm(self):
        out_dir = self.root / "summary"
        code, out, _ = run_cli("summarize", str(self.run_dirs[0]), "--out", str(out_dir))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(out.split("\n")[0], S.SIMULATED_BANNER)
        self.assertTrue((out_dir / "summary.json").is_file())


AX_OK = ("'RsiLean.Check.rsi_check_target' depends on axioms: "
         "[propext, Classical.choice, Quot.sound]")


def _accepting_run(_self, check_file):
    """Stand-in for LeanVerifier._run_lean: the '#print axioms' report of an
    accepted proof, at the line of that command (hand-written, synthetic)."""
    text = Path(check_file).read_text(encoding="utf-8")
    msg = {"severity": "information", "data": AX_OK,
           "pos": {"line": V.print_axioms_line(text), "column": 0}}
    return V.LeanRunResult(returncode=0, stdout=json.dumps(msg).encode("utf-8"), stderr=b"",
                           timed_out=False, output_truncated=False, memory_exceeded=False,
                           wall_ns=5)


class VerifyLeanPathTests(unittest.TestCase):
    """verify --verifier lean in a temporary copy of configs/, fixtures/ and
    examples/, so that the check files land under that copy's runs/verify.
    The toolchain record is synthetic: a file in the place of the executable
    that no test starts, and a made-up .olean tree."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name).resolve()
        cls.base = base
        cls.root = base / "checkout"
        for rel in ("configs", "fixtures", "examples"):
            shutil.copytree(REPO / rel, cls.root / rel,
                            ignore=shutil.ignore_patterns("__pycache__", "*.local.json"))
        cls.exe = base / "toolchain" / "bin" / "not-lean.bin"
        cls.exe.parent.mkdir(parents=True)
        cls.exe.write_bytes(b"synthetic bytes, not an executable")
        cls.lib = base / "lib"
        cls.lib.mkdir()
        (cls.lib / "A.olean").write_bytes(b"synthetic olean A")
        cls.record = cls.write_record(base / "zorblax-record.json")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    @classmethod
    def write_record(cls, path, **over):
        common = cls.root / "fixtures" / "lean" / "RsiLean" / "Common.lean"
        data = {"lean_executable": str(cls.exe),
                "lean_sha256": S.sha256_bytes(cls.exe.read_bytes()),
                "toolchain_name": "leanprover/lean4:vSYNTHETIC", "mathlib_rev": "a" * 40,
                "lake_manifest_sha256": "b" * 64, "lean_path": [str(cls.lib)],
                "olean_digest": V.olean_tree_digest((str(cls.lib),)), "max_heartbeats": 200000,
                "common_lean_sha256": S.sha256_bytes(common.read_bytes()),
                "limits": {"timeout_ns": 60000000000, "memory_bytes": 4294967296,
                           "output_bytes": 1048576}}
        data.update(over)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        return path

    def verify(self, task, name, *, override="record", config=None):
        """(exit code, stdout, stderr, number of Lean launches the stub saw)."""
        argv = ["verify", "--verifier", "lean", "--task", task, "--artifact",
                f"examples/artifacts/{name}.json"]
        if config is not None:
            argv += ["--config", config]
        record = self.record if override == "record" else override
        no_process = mock.patch.object(V.subprocess, "Popen",
                                       side_effect=AssertionError("no process"))
        with toolchain_file(record), no_process, \
                mock.patch.object(V.LeanVerifier, "_run_lean", autospec=True,
                                  side_effect=_accepting_run) as launched:
            code, out, err = run_cli(*argv, root=self.root)
        return code, out, err, launched.call_count

    def lean_env(self):
        tc, limits = V.load_toolchain(self.record)
        store = T.FixtureStore(self.root / "fixtures")
        return V.LeanVerifier(tc, limits, store, store.grant_hidden("lean_verifier"),
                              self.base / "unused").env_fingerprint()

    def test_accepting_example_artifact(self):
        code, out, err, launched = self.verify("tr_ring_01", "accept_tr_ring_01")
        self.assertEqual((code, launched), (cli.EXIT_OK, 2), out + err)
        cert = json.loads(out)
        self.assertEqual((cert["kernel_verdict"], cert["reason_code"]), ("accept", None))
        self.assertEqual((cert["evidence_label"], cert["recheck_label"], cert["simulated"]),
                         ("lean_kernel", "lean_recheck", False))
        self.assertEqual(cert["verifier_version"], V.LEAN_VERIFIER_VERSION)
        self.assertEqual(cert["diagnostic"]["recheck"], "agrees")
        # the file carries the simulated environment; the certificate is for
        # the same steps and text stamped with the Lean environment
        given = json.loads((self.root / "examples" / "artifacts" / "accept_tr_ring_01.json")
                           .read_text(encoding="utf-8"))
        lean_env = self.lean_env()
        self.assertNotEqual(given["env_fingerprint"], lean_env)
        self.assertEqual(cert["env_fingerprint"], lean_env)
        stamped = S.Artifact.from_dict(dict(given, env_fingerprint=lean_env))
        self.assertEqual(cert["artifact_hash"], stamped.artifact_hash())
        self.assertEqual(err, "note: the artifact carries the simulated environment fingerprint "
                              "of this configuration; it is checked as stamped with the Lean "
                              f"environment fingerprint {lean_env}\n")
        self.assertNotIn(S.SIMULATED_BANNER, err)
        checks = sorted((self.root / "runs" / "verify").rglob("Check.lean"))
        self.assertEqual([p.parent.name for p in checks][:2], ["p1", "p2"])

    def test_rejecting_example_artifacts_start_nothing(self):
        cases = [("tr_frob_01", "t12b_native_decide_tr_frob_01", "forbidden_token", True),
                 ("tr_affine_01", "wrong_goal_tr_affine_01", "wrong_goal", True),
                 ("tr_ring_01", "missing_proof_tr_ring_01", "missing_proof", True),
                 # stamped with another environment: left as it is
                 ("tr_affine_01", "env_changed_tr_affine_01", "env_mismatch", False)]
        for task, name, reason, restamped in cases:
            code, out, err, launched = self.verify(task, name)
            cert = json.loads(out)
            self.assertEqual((code, launched), (cli.EXIT_CHECK_FAILED, 0), name)
            self.assertEqual((cert["kernel_verdict"], cert["reason_code"]), ("reject", reason),
                             name)
            self.assertEqual((cert["evidence_label"], cert["recheck_label"], cert["simulated"]),
                             ("lean_kernel", None, False), name)
            self.assertEqual(err.startswith("note: the artifact carries the simulated"), restamped,
                             name)

    def test_unusable_override_exits_3_without_naming_the_file(self):
        notjson = self.base / "quorvane-record.json"
        notjson.write_text("not json", encoding="utf-8")
        cases = [
            (self.base / "quix-record.json", "toolchain_missing (FileNotFoundError)"),
            (notjson, "toolchain_missing (JSONDecodeError)"),
            (self.write_record(self.base / "zorblax2-record.json", olean_digest="c" * 63),
             "toolchain_missing (VerificationError: toolchain config: olean_digest must be 64 "
             "lowercase hex characters)"),
            (self.write_record(self.base / "zorblax3-record.json", lean_sha256="0" * 64),
             "toolchain_missing"),
            (self.write_record(self.base / "zorblax4-record.json", lean_path=["lib"]),
             "lean_path_invalid: entry 1 of 1 is not an absolute path"),
            (self.write_record(self.base / "zorblax5-record.json",
                               lean_path=[str(self.lib), str(self.base / "gone")]),
             "lean_path_invalid: entry 2 of 2 is not a directory"),
        ]
        for record, detail in cases:
            code, out, err, launched = self.verify("tr_ring_01", "accept_tr_ring_01",
                                                   override=record)
            self.assertEqual((code, err, launched), (cli.EXIT_NOT_IMPLEMENTED, "", 0), record.name)
            self.assertEqual(json.loads(out), {
                "verifier": "lean", "kernel_verdict": "infra_error",
                "reason_code": "toolchain_missing", "detail": detail,
                "note": "no process was started; the Lean path needs a pinned toolchain record "
                        f"(environment variable {V.TOOLCHAIN_FILE_ENV})"}, record.name)
            self.assertNotIn(record.name, out)
            self.assertNotIn(self.base.name, out)

    def test_without_the_override_the_committed_config_exits_3(self):
        code, out, err, launched = self.verify("tr_ring_01", "accept_tr_ring_01", override=None)
        self.assertEqual((code, err, launched), (cli.EXIT_NOT_IMPLEMENTED, "", 0))
        refusal = json.loads(out)
        self.assertEqual((refusal["kernel_verdict"], refusal["reason_code"]),
                         ("infra_error", "toolchain_missing"))
        self.assertEqual(refusal["detail"], "toolchain_missing (VerificationError: toolchain "
                                            "config still contains <placeholder> values)")

    def test_config_route_needs_lean_enabled(self):
        # A usable record named by the config alone does not start Lean: the
        # config loader keeps lean.enabled false in this stage.
        self.write_record(self.root / "configs" / "lean_toolchain.local.json")
        cfg = json.loads((self.root / "configs" / "stage1.json").read_text(encoding="utf-8"))
        cfg["lean"] = {"enabled": False, "toolchain_config": "configs/lean_toolchain.local.json"}
        with open(self.root / "configs" / "with_record.json", "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(json.dumps(cfg, indent=2) + "\n")
        code, out, _err, launched = self.verify("tr_ring_01", "accept_tr_ring_01", override=None,
                                                config="configs/with_record.json")
        self.assertEqual((code, launched), (cli.EXIT_NOT_IMPLEMENTED, 0))
        self.assertEqual(json.loads(out)["detail"], "lean.enabled is false")
        del cfg["lean"]
        with open(self.root / "configs" / "no_lean_section.json", "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(json.dumps(cfg, indent=2) + "\n")
        code, out, _err, launched = self.verify("tr_ring_01", "accept_tr_ring_01", override=None,
                                                config="configs/no_lean_section.json")
        self.assertEqual((code, launched), (cli.EXIT_NOT_IMPLEMENTED, 0))
        self.assertEqual(json.loads(out)["detail"],
                         "toolchain_missing (no toolchain record is named)")
        # with the variable set, the same config starts the Lean path
        code, out, _err, launched = self.verify("tr_ring_01", "accept_tr_ring_01",
                                                config="configs/with_record.json")
        self.assertEqual((code, launched, json.loads(out)["kernel_verdict"]),
                         (cli.EXIT_OK, 2, "accept"))


if __name__ == "__main__":
    unittest.main()
