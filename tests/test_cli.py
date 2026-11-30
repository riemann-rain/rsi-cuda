"""Entry-point tests for ``python -m rsi`` (see docs/architecture.md, section 8):
exit codes and outputs of validate-manifest, verify, replay, run-arm and
summarize. Runs are written to a temporary directory; every outcome is
simulated."""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import cli
from rsi import manifest as MF
from rsi import schema as S
from rsi import theorem as T

REPO = Path(__file__).resolve().parents[1]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--repo-root", str(REPO), *argv])
    return code, out.getvalue(), err.getvalue()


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


if __name__ == "__main__":
    unittest.main()
