"""The physical command line: pin, run, compare, and what the other
commands answer for a physical session. Toy sessions only (simulated, fake
clock); model directories are synthetic and live in a temporary folder."""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import cli
from rsi import physical as P
from rsi import schema as S
from rsi.modelpin import make_pin, write_pin
from tests.test_modelpin import make_model_dir

REPO = Path(__file__).resolve().parents[1]
OPTIONAL = ("torch", "transformers", "tokenizers", "safetensors", "huggingface_hub")
_TMP = None
SESSION = {}


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--repo-root", str(REPO), *argv])
    return code, out.getvalue(), err.getvalue()


def setUpModule():
    global _TMP
    _TMP = tempfile.TemporaryDirectory()
    runs = Path(_TMP.name) / "runs"
    code, out, err = run_cli("physical", "run", "--config", "configs/physical.json",
                             "--backend", "toy", "--smoke", "--runs-root", str(runs))
    SESSION.update(code=code, out=out, err=err,
                   dir=next((runs / "physical").iterdir()) if code == 0 else None)


def tearDownModule():
    _TMP.cleanup()


class PhysicalCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def assert_no_tmp_path(self, text):
        for root in (self.tmp, Path(_TMP.name), REPO):
            self.assertNotIn(str(root), text)
            self.assertNotIn(root.as_posix(), text)

    def test_run_toy_then_compare(self):
        self.assertEqual(SESSION["code"], 0, SESSION["err"])
        self.assertEqual(SESSION["out"].split("\n")[0], S.SIMULATED_PHYSICAL_BANNER)
        self.assertIn("identity: physical", SESSION["out"])
        code, out, err = run_cli("physical", "compare", str(SESSION["dir"]))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.split("\n")[0], S.SIMULATED_PHYSICAL_BANNER)
        self.assertIn("summary equal to its re-derivation", out)

    def pin_file(self):
        model = make_model_dir(self.tmp, "model")
        pin = self.tmp / "model.local.json"
        write_pin(pin, make_pin(model, repo_root=REPO))
        return pin

    def test_torch_backend_without_libraries_exits_3(self):
        pin = self.pin_file()
        with mock.patch.dict(sys.modules, {name: None for name in OPTIONAL}):
            code, out, err = run_cli("physical", "run", "--config", "configs/physical.json",
                                     "--backend", "torch", "--model-config", str(pin),
                                     "--runs-root", str(self.tmp / "runs"))
        text = out + err
        self.assertEqual(code, 3, text)
        self.assertEqual(len(text.strip().split("\n")), 1, text)
        self.assertIn("backend_missing", text)
        self.assertNotIn("Traceback", text)
        self.assert_no_tmp_path(text)

    def test_torch_backend_without_model_config_exits_3(self):
        code, out, err = run_cli("physical", "run", "--config", "configs/physical.json",
                                 "--backend", "torch", "--model-config",
                                 str(self.tmp / "absent.local.json"),
                                 "--runs-root", str(self.tmp / "runs"))
        text = out + err
        self.assertEqual(code, 3, text)
        self.assertEqual(text.strip(), "not available: model_config_missing")

    def test_unknown_layout_is_a_usage_error(self):
        code, out, err = run_cli("physical", "run", "--config", "configs/physical.json",
                                 "--backend", "toy", "--smoke", "--layouts", "on_demand,nowhere",
                                 "--runs-root", str(self.tmp / "runs"))
        self.assertEqual(code, 2, out + err)
        self.assertIn("unknown layout 'nowhere'", err)
        self.assertFalse((self.tmp / "runs").exists())

    def test_run_arm_still_refuses_b0_and_b1(self):
        for arm in ("B0", "B1"):
            code, out, err = run_cli("run-arm", "--config", "configs/stage1.json", "--arm", arm,
                                     "--runs-root", str(self.tmp / "runs"))
            self.assertEqual(code, 3, arm)
            self.assertIn("physical run", out + err)

    def test_existing_commands_point_at_physical_compare(self):
        cell = SESSION["dir"] / "on_demand"
        for argv in (("validate-manifest", str(cell / "manifest.json")),
                     ("replay", str(cell)),
                     ("summarize", str(cell), "--out", str(self.tmp / "out"))):
            code, out, err = run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("physical compare", out + err, argv)
            self.assert_no_tmp_path(out + err)

    def test_messages_never_show_absolute_paths(self):
        secret = self.tmp / "secret-dir" / "x.json"
        for argv in (("physical", "run", "--config", str(secret), "--backend", "toy",
                      "--runs-root", str(self.tmp / "runs")),
                     ("physical", "compare", str(secret.parent)),
                     ("physical", "pin", "--model-dir", str(secret.parent),
                      "--out", str(self.tmp / "pin.local.json"))):
            code, out, err = run_cli(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assert_no_tmp_path(out + err)
            self.assertNotIn("Traceback", out + err)
        boom = OSError(2, "No such file or directory", str(secret))
        with mock.patch.object(P, "run_session", side_effect=boom):
            code, out, err = run_cli("physical", "run", "--config", "configs/physical.json",
                                     "--backend", "toy", "--runs-root", str(self.tmp / "runs"))
        self.assertNotEqual(code, 0)
        self.assert_no_tmp_path(out + err)

    def test_refusal_at_backend_start_leaves_no_session_directory(self):
        # a backend that cannot start (here: the libraries are reported
        # missing) is refused before the session directory exists, so the
        # same command gives the same reason and exit code again
        from rsi import torch_backend
        from rsi.backend import BackendUnavailable
        model = make_model_dir(self.tmp, "model")
        pin_file = self.tmp / "model.local.json"
        code, out, err = run_cli("physical", "pin", "--model-dir", str(model), "--out",
                                 str(pin_file))
        self.assertEqual(code, 0, err)
        runs = self.tmp / "runs"
        argv = ("physical", "run", "--config", "configs/physical.json", "--backend", "torch",
                "--device", "cpu", "--model-config", str(pin_file), "--session", "0",
                "--runs-root", str(runs))
        missing = BackendUnavailable("backend_missing")
        results = []
        for _ in range(2):
            with mock.patch.object(torch_backend, "_deps", side_effect=missing):
                results.append(run_cli(*argv))
            self.assertFalse((runs / "physical").exists() and any((runs / "physical").iterdir()))
        self.assertEqual([r[0] for r in results], [3, 3])
        self.assertEqual(results[0][2], results[1][2])
        self.assertIn("backend_missing", results[0][2])
        self.assertNotIn(S.SIMULATED_PHYSICAL_BANNER, results[0][1])

    def refused_twice(self, argv, code, patches=()):
        """Run ``argv`` twice with the same --session: exit 3 with the reason
        code and a session directory with status refused, then exit 2."""
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            first = run_cli(*argv)
            second = run_cli(*argv)
        self.assertEqual(first[0], 3, first[2])
        self.assertIn(f"not available: {code}", first[2])
        self.assertNotIn("identity:", first[1])
        sessions = list((self.tmp / "runs" / "physical").iterdir())
        self.assertEqual(len(sessions), 1)
        session = json.loads((sessions[0] / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["status"], session["reason"]), ("refused", code))
        self.assertTrue((sessions[0] / "host.json").is_file())
        self.assertEqual(second[0], 2, second[2])
        self.assert_no_tmp_path(first[1] + first[2] + second[1] + second[2])

    def test_workload_over_a_ceiling_exits_3(self):
        cfg = json.loads((REPO / "configs" / "physical.json").read_text(encoding="utf-8"))
        cfg["workload"]["max_candidates"] = 2
        config = self.tmp / "physical.json"
        config.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        self.refused_twice(("physical", "run", "--config", str(config), "--backend", "toy",
                            "--smoke", "--session", "0", "--runs-root",
                            str(self.tmp / "runs")), "workload_ceiling")

    def test_failed_selftest_exits_3(self):
        from rsi.backend import BackendUnavailable
        from rsi.toy_backend import ToyBackend
        patch = mock.patch.object(ToyBackend, "self_test",
                                  side_effect=BackendUnavailable("adapter_selftest"))
        self.refused_twice(("physical", "run", "--config", "configs/physical.json",
                            "--backend", "toy", "--smoke", "--session", "0", "--runs-root",
                            str(self.tmp / "runs")), "adapter_selftest", (patch,))

    def test_pin_writes_the_local_file_and_refuses_a_repository_directory(self):
        model = make_model_dir(self.tmp, "model")
        out_file = self.tmp / "model.local.json"
        code, out, err = run_cli("physical", "pin", "--model-dir", str(model), "--out",
                                 str(out_file))
        self.assertEqual(code, 0, err)
        self.assertTrue(out_file.is_file())
        self.assert_no_tmp_path(out + err)
        refused = self.tmp / "refused.local.json"
        code, out, err = run_cli("physical", "pin", "--model-dir", str(REPO / "fixtures"),
                                 "--out", str(refused))
        self.assertEqual(code, 1, out + err)
        self.assertFalse(refused.exists())
        code, out, err = run_cli("physical", "pin", "--model-dir", str(model), "--out",
                                 "fixtures/model.local.json")
        self.assertEqual(code, 2)
        self.assertFalse((REPO / "fixtures" / "model.local.json").exists())

    def test_output_holds_labels_and_paths_only(self):
        name = SESSION["dir"].name
        lines = [line for line in SESSION["out"].split("\n") if line]
        self.assertEqual(sum(1 for line in lines if line.startswith("expected duration")), 1)
        for line in lines[1:]:
            if line.startswith("expected duration"):
                self.assertIn("simulated", line)
                continue
            rest = line.replace(name, "")
            self.assertIsNone(re.search(r"[0-9]", rest.replace("block_wall_ns", "")
                                        .replace("event_path_ns", "")
                                        .replace("event_latency_ns", "")), line)
        self.assertIn(f"session {name}", lines)

    def test_help_text(self):
        text = cli.build_parser().format_help()
        for entry in ("validate-manifest", "verify", "replay", "run-arm", "summarize",
                      "physical"):
            self.assertIn(entry, text)
        self.assertNotIn("relax", text.lower())
        code, out, _ = run_cli("physical", "--help")
        self.assertEqual(code, 0)
        for action in ("pin", "run", "compare"):
            self.assertIn(action, out)
        self.assertNotIn("relax", out.lower())


if __name__ == "__main__":
    unittest.main()
