"""Checks on the two workflow files, read as text (the standard library has
no YAML parser): the triggers, the job names, the action pins, and the pins
of the Lean workflow (elan installer by commit and SHA-256, toolchain name,
Mathlib by commit), the persistent-checker step of the Lean workflow (after
the direct compile, on the cases and the toolchain record of the verifier
check, with no way to pass after an error), and the toy-backend steps of the
physical command in the test workflow, which installs nothing.

These tests read files only. What a workflow does on a runner is on the
repository's Actions page, not here.
"""

import re
import unittest
from pathlib import Path

from rsi import verifier as V

REPO = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO / ".github" / "workflows"
HELPER = REPO / ".github" / "scripts" / "lean_fixture_check.py"
USES = re.compile(r"\s*(?:-\s+)?uses:\s+([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-/]+)@([0-9a-f]{40})"
                  r"\s{2}#\s(v\d+\.\d+\.\d+)")
ELAN_URL = "https://raw.githubusercontent.com/leanprover/elan/${ELAN_INIT_COMMIT}/elan-init.sh"
LEAN_PATHS = ('"fixtures/**"', '"rsi/**"', '".github/scripts/**"', '"configs/stage3.json"',
              '"configs/lean_session.example.json"', '".github/workflows/lean.yml"')
RECORD = '"$RUNNER_TEMP/lean-toolchain.json"'
SESSION_IF = ("if: ${{ !cancelled() && (steps.check.conclusion == 'success' || "
              "steps.check.conclusion == 'failure') }}")


def workflow(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def block(text, key):
    """The lines under the top-level key ``key``: up to the next line that
    starts in column 0 with something other than a comment."""
    lines = text.split("\n")
    start = lines.index(f"{key}:")
    out = []
    for line in lines[start + 1:]:
        if line and not line.startswith((" ", "#")):
            break
        out.append(line)
    return [ln for ln in out if ln.strip()]


def job_names(text):
    return [ln.strip()[:-1] for ln in block(text, "jobs")
            if re.fullmatch(r"  [a-z][a-z0-9_-]*:", ln)]


def env_value(text, name):
    values = re.findall(rf"^\s+{name}:\s+(\S+)\s*$", text, re.M)
    return values[0] if len(values) == 1 else None


class WorkflowFileTests(unittest.TestCase):
    def setUp(self):
        self.tests = workflow("tests.yml")
        self.lean = workflow("lean.yml")

    def test_there_are_exactly_two_workflows(self):
        names = sorted(p.name for p in WORKFLOWS.iterdir())
        self.assertEqual(names, ["lean.yml", "tests.yml"])
        self.assertIn("\nname: tests\n", self.tests)
        self.assertIn("\nname: lean\n", self.lean)

    def test_job_names(self):
        self.assertEqual(job_names(self.tests), ["tests"])
        self.assertEqual(job_names(self.lean), ["lean"])

    def test_triggers(self):
        self.assertEqual(block(self.tests, "on"), ["  push:", "  pull_request:",
                                                   "  workflow_dispatch:"])
        self.assertEqual(block(self.lean, "on"),
                         ["  workflow_dispatch:", "  push:", "    paths:"]
                         + [f"      - {p}" for p in LEAN_PATHS])
        # the Lean workflow has no input and no manual switch: a push to one
        # of its paths is enough to start it
        for text in (self.tests, self.lean):
            self.assertNotIn("inputs", text)
            self.assertNotIn("github.event_name", text)

    def test_least_privilege_token(self):
        for text in (self.tests, self.lean):
            self.assertEqual(block(text, "permissions"), ["  contents: read"])

    def test_every_action_is_pinned_to_a_commit_and_names_its_tag(self):
        pins = {}
        for name, text in (("tests.yml", self.tests), ("lean.yml", self.lean)):
            lines = [ln for ln in text.split("\n") if re.match(r"\s*(?:-\s+)?uses:", ln)]
            self.assertTrue(lines, name)
            for line in lines:
                m = USES.fullmatch(line)
                self.assertIsNotNone(m, (name, line))
                pins.setdefault(name, {})[m.group(1)] = (m.group(2), m.group(3))
        self.assertEqual(sorted(pins["lean.yml"]), ["actions/checkout", "actions/setup-python",
                                                    "actions/upload-artifact"])
        for action, pin in pins["lean.yml"].items():
            self.assertEqual(pins["tests.yml"].get(action), pin, action)   # the same pins

    def test_tests_workflow_has_no_lean_job(self):
        for word in ("ELAN_", "MATHLIB_REV", "LEAN_TOOLCHAIN", "lean_fixture_check", "elan ",
                     "lake "):
            self.assertNotIn(word, self.tests, word)
        self.assertIn(".github/workflows/lean.yml", self.tests)      # it points at the other file

    def test_lean_workflow_pins(self):
        self.assertRegex(env_value(self.lean, "ELAN_INIT_COMMIT") or "", r"^[0-9a-f]{40}$")
        self.assertRegex(env_value(self.lean, "ELAN_INIT_SHA256") or "", r"^[0-9a-f]{64}$")
        self.assertRegex(env_value(self.lean, "MATHLIB_REV") or "", r"^[0-9a-f]{40}$")
        self.assertRegex(env_value(self.lean, "LEAN_TOOLCHAIN") or "",
                         r"^leanprover/lean4:v\d+\.\d+\.\d+$")

    def test_installer_is_fetched_at_the_commit_and_checked_before_it_runs(self):
        fetch = f'curl -sSfL "{ELAN_URL}" -o "$RUNNER_TEMP/elan-init.sh"'
        check = 'echo "${ELAN_INIT_SHA256}  $RUNNER_TEMP/elan-init.sh" | sha256sum -c -'
        run = 'bash "$RUNNER_TEMP/elan-init.sh" -y --default-toolchain none'
        # the only commands that touch the installer file, in this order
        commands = [ln.strip() for ln in self.lean.split("\n")
                    if "elan-init.sh" in ln and not ln.strip().startswith("#")]
        self.assertEqual(commands, [fetch, check, run])
        # no other download command
        self.assertEqual(self.lean.count("curl "), 1)
        self.assertEqual(self.lean.count("wget "), 0)

    def test_lean_steps_use_the_pins_and_derive_the_library_path(self):
        self.assertIn('prepare --out "$RUNNER_TEMP/lean-project" --toolchain "$LEAN_TOOLCHAIN" '
                      '--mathlib-rev "$MATHLIB_REV"', self.lean)
        for command in ("lake update", "lake exe cache get", "lake build RsiLean"):
            self.assertEqual(len(re.findall(rf"^\s+{command}$", self.lean, re.M)), 1, command)
        self.assertIn("lean_fixture_check.py check \\\n", self.lean)
        self.assertIn('--report "$RUNNER_TEMP/lean-report"', self.lean)
        self.assertNotIn("--lean-path", self.lean)               # derived from the project
        self.assertNotIn("--only", self.lean)                    # every case
        self.assertIn('lake env lean "$1"', self.lean)           # every hidden file, directly
        self.assertIn("fixtures/hidden", self.lean)
        self.assertIn("xargs -0 -n 1 -P 2 ", self.lean)          # two at a time at most
        self.assertIn('test -z "$(git status --porcelain --untracked-files=all)"', self.lean)
        minutes = int(re.search(r"^\s+timeout-minutes:\s+(\d+)$", self.lean, re.M).group(1))
        self.assertGreaterEqual(minutes, 180)

    def test_helper_options_used_by_the_workflow_exist(self):
        src = HELPER.read_text(encoding="utf-8")
        used = set(re.findall(r"(--[a-z][a-z-]+)", "\n".join(
            ln for ln in self.lean.split("\n")
            if "lean_fixture_check.py" in ln or ln.strip().startswith("--"))))
        self.assertEqual(used, {"--out", "--toolchain", "--mathlib-rev", "--project", "--lean",
                                "--report", "--timeout-s", "--memory-bytes", "--write-toolchain",
                                "--toolchain-record", "--session-record"})
        for option in used:
            self.assertIn(f'"{option}"', src, option)

    def test_session_step_follows_the_direct_compile_on_the_same_run(self):
        steps = re.split(r"\n      - ", self.lean.split("    steps:\n", 1)[1])[1:]
        names = [s.split("\n")[0] for s in steps]
        session = next(s for s in steps if "$PY .github/scripts/lean_fixture_check.py session" in s)
        check = next(s for s in steps if "$PY .github/scripts/lean_fixture_check.py check" in s)
        k = steps.index(session)
        self.assertIn("lake env lean", steps[k - 1])                     # the direct compile
        self.assertTrue(names[k + 1].startswith("name: Upload the Lean report"), names[k + 1])
        self.assertLess(steps.index(check), k)
        # the verifier check writes the record outside the checkout and outside the report
        self.assertIn(f"--write-toolchain {RECORD}", check)
        self.assertNotIn("lean-report", RECORD)
        self.assertIn("path: ${{ runner.temp }}/lean-report/\n", self.lean)
        # the session step reads that record, the report of the same run and the
        # committed session example, which the loader accepts
        self.assertIn("lean_fixture_check.py session \\\n", session)
        self.assertIn('--report "$RUNNER_TEMP/lean-report"', session)
        self.assertIn(f"--toolchain-record {RECORD}", session)
        self.assertIn("--session-record configs/lean_session.example.json\n", session)
        V.load_session_limits(REPO / "configs" / "lean_session.example.json")
        self.assertIn("id: check\n", check)
        self.assertEqual([ln.strip() for ln in session.split("\n") if ln.strip().startswith("if:")],
                         [SESSION_IF])

    def test_no_step_of_the_lean_workflow_can_pass_after_an_error(self):
        # every run block uses the job's bash shell, which stops at the first
        # failing command; nothing turns a failure into a success
        self.assertIn("    defaults:\n      run:\n        shell: bash\n", self.lean)
        for word in ("continue-on-error", "|| true", "|| :", "set +e", "exit 0"):
            self.assertNotIn(word, self.lean, word)
        self.assertNotIn("shell:", self.lean.split("    steps:\n", 1)[1])

    def test_physical_steps_are_present(self):
        self.assertEqual(job_names(self.tests), ["tests"])          # no new job
        for line in ("$PY -m rsi physical run --config configs/physical.json --backend toy "
                     "--session 0",
                     "$PY -m rsi physical run --config configs/physical.json --backend toy "
                     "--session 1",
                     "$PY -m rsi physical compare runs/physical/*-s0 runs/physical/*-s1",
                     "code 3 $PY -m rsi physical run --config configs/physical.json "
                     "--backend torch",
                     "code 3 $PY -m rsi run-arm --config configs/stage1.json --arm B0",
                     "grep -q '^SIMULATED PHYSICAL:'"):
            self.assertIn(line, self.tests, line)
        # the physical steps run before the unchanged-checkout step
        self.assertLess(self.tests.index("rsi physical run"),
                        self.tests.index("name: Unchanged checkout"))

    def test_tests_workflow_installs_nothing(self):
        for word in ("pip install", "pip3 install", "--extra-index-url", "torch==",
                     "rsi-lean[", "uv pip", "conda install"):
            self.assertNotIn(word, self.tests, word)

    def test_no_wording_about_pins_or_files_waiting_for_a_check(self):
        for name, text in (("tests.yml", self.tests), ("lean.yml", self.lean),
                           ("lean_fixture_check.py", HELPER.read_text(encoding="utf-8"))):
            for word in ("unverified", "unchecked", "fails closed", "fail closed"):
                self.assertNotIn(word, text, (name, word))


if __name__ == "__main__":
    unittest.main()
