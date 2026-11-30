"""Error messages of ``python -m rsi``: an unreadable input is named by its
path relative to the repository root (as given when it lies outside the
repository) with the OS reason only, never with the OS message, which embeds
the absolute path. Nothing here runs an arm."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import cli
from tests.test_boundaries import LOCAL_PATH

REPO = Path(__file__).resolve().parents[1]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--repo-root", str(REPO), *argv])
    return code, out.getvalue(), err.getvalue()


class UnreadableInputMessages(unittest.TestCase):
    def assert_no_local_path(self, text):
        self.assertNotIn(str(REPO), text)
        self.assertNotIn(REPO.as_posix(), text)
        self.assertIsNone(LOCAL_PATH.search(text), text)
        self.assertNotIn("Errno", text)

    def test_missing_artifact_inside_the_repository(self):
        rel = "examples/artifacts/no_such_artifact.json"
        for given in (rel, str(REPO / rel)):
            code, out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", given)
            self.assertEqual(code, cli.EXIT_USAGE)
            self.assertEqual(out, "")
            self.assertTrue(err.startswith(f"usage error: cannot read artifact {rel}: "), err)
            self.assertGreater(len(err.strip()), len(f"usage error: cannot read artifact {rel}: "))
            self.assert_no_local_path(err)

    def test_directory_as_artifact(self):
        code, _out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", "examples")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertTrue(err.startswith("usage error: cannot read artifact examples: "), err)
        self.assert_no_local_path(err)

    def test_missing_artifact_outside_the_repository_is_named_as_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            given = str(Path(tmp) / "elsewhere.json")
            code, _out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact", given)
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertTrue(err.startswith(f"usage error: cannot read artifact {given}: "), err)
        self.assertNotIn("Errno", err)

    def test_missing_config(self):
        code, _out, err = run_cli("verify", "--task", "tr_ring_01", "--artifact",
                                  "examples/artifacts/accept_tr_ring_01.json",
                                  "--config", "configs/no_such_config.json")
        self.assertEqual(code, cli.EXIT_CHECK_FAILED)
        self.assertIn("no_such_config.json", err)
        self.assert_no_local_path(err)

    def test_os_error_of_any_command(self):
        missing = REPO / "runs" / "synthetic-run" / "events.jsonl"
        exc = FileNotFoundError(2, "No such file or directory", str(missing))
        with mock.patch.object(cli, "cmd_replay", side_effect=exc):
            code, _out, err = run_cli("replay", "runs/synthetic-run")
        self.assertEqual(code, cli.EXIT_CHECK_FAILED)
        self.assertEqual(err, "error: FileNotFoundError: runs/synthetic-run/events.jsonl: "
                              "No such file or directory\n")
        self.assert_no_local_path(err)

    def test_os_error_text(self):
        root = REPO
        inside = FileNotFoundError(2, "No such file or directory", str(REPO / "a" / "b.json"))
        self.assertEqual(cli._os_error_text(inside, root), "a/b.json: No such file or directory")
        with tempfile.TemporaryDirectory() as tmp:
            outside = PermissionError(13, "Permission denied", str(Path(tmp) / "c.json"))
            self.assertEqual(cli._os_error_text(outside, root), "c.json: Permission denied")
            self.assertEqual(cli._os_error_text(outside, root, outside="given/c.json"),
                             "given/c.json: Permission denied")
        self.assertEqual(cli._os_error_text(OSError("no file name"), root), "OSError")


if __name__ == "__main__":
    unittest.main()
