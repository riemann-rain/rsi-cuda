"""Facts about the live command that the docs state and that could drift
from the code: the subcommands and options of the README synopses against
the parser, the environment variables, the banners and the "Not claimed"
lines, the guard keys and the session-record keys, the counts of plans,
check files and decision points, the command lines that a reader copies,
SECURITY.md on the persistent checkers, and the parity of the English and
Chinese READMEs over every section.
"""

import json
import re
import shlex
import unittest
from collections import Counter
from pathlib import Path

from rsi import cli
from rsi import grammar as G
from rsi import livemetrics as LM
from rsi import manifest as M
from rsi import pilot as P
from rsi import schema as S
from rsi import theorem as T
from rsi import verifier as V

REPO = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.zh-CN.md")
SECTION_HEADS = {"README.md": "## The live layer (stage `fixed_library_online`)",
                 "README.zh-CN.md": "## 实时层（阶段 `fixed_library_online`）"}
COMMAND = re.compile(r"python -X utf8 -B -m rsi (?:live|replay) [^`\n]*")


def text(name):
    return (REPO / name).read_text(encoding="utf-8")


def section(name):
    """The live-layer section of a README: its heading up to the next
    second-level heading."""
    body = text(name)
    start = body.index(SECTION_HEADS[name] + "\n")
    end = body.index("\n## ", start + 1)
    return body[start:end]


def live_actions():
    """{action: set of option strings} of the parser's live command."""
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    live = sub.choices["live"]
    inner = next(a for a in live._actions if a.__class__.__name__ == "_SubParsersAction")
    return {name: {o for a in p._actions for o in a.option_strings if o not in ("-h", "--help")}
            for name, p in inner.choices.items()}


def shape(body):
    """Headings, table rows, bullets and code spans of a text, code blocks
    left out."""
    body = re.sub(r"```.*?```", "", body, flags=re.S)
    lines = body.split("\n")
    return ([ln.count("#") for ln in lines if ln.startswith("#")],
            sum(1 for ln in lines if ln.startswith("|")),
            sum(1 for ln in lines if re.match(r"\s*- ", ln)),
            Counter(re.findall(r"`([^`]+)`", body)))


def numbers(body):
    """The numbers of a text outside code blocks, code spans and link targets."""
    body = re.sub(r"```.*?```", "", body, flags=re.S)
    body = re.sub(r"`[^`]*`", "", body)
    body = re.sub(r"\]\([^)]*\)", "]", body)
    return Counter(re.findall(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?(?![A-Za-z0-9_])", body))


def second_level_sections(body):
    parts = re.split(r"(?m)^(## .*)$", body)
    return [parts[0]] + [parts[i] + parts[i + 1] for i in range(1, len(parts), 2)]


class LiveDocsTests(unittest.TestCase):
    def test_readmes_name_every_live_subcommand_and_option(self):
        actions = live_actions()
        self.assertEqual(sorted(actions), ["audit", "calibrate", "predict", "run", "summarize",
                                           "table", "wtable"])
        for name in READMES:
            body = section(name)
            for action, options in actions.items():
                self.assertIn(f"`live {action}`", body, (name, action))
                synopsis = next(line for line in body.split("\n")
                                if line.startswith(f"python -X utf8 -B -m rsi live {action} "))
                used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", synopsis))
                self.assertEqual(used, options, (name, action))
            for arm in cli.LIVE_REFUSED_ARMS:
                self.assertIn(arm, body, (name, arm))

    def test_readmes_name_the_variables_banners_and_not_claimed_lines(self):
        for name in READMES:
            body = section(name)
            for word in (V.TOOLCHAIN_FILE_ENV, V.SESSION_FILE_ENV):
                self.assertIn(f"`{word}`", body, (name, word))
            self.assertIn(f"`{S.MEASURED_LIVE_BANNER}`", body, name)
            self.assertIn(f"`{P.PREDICTED_BANNER}`", body, name)
            for line in LM.NOT_CLAIMED:
                self.assertIn(f"`{line}`", body, (name, line))
            self.assertIn(f"`{LM.SUMMARY_LINES[3]}`", body, name)
            for key in V.SESSION_KEYS:
                self.assertIn(f"`{key}`", body, (name, key))

    def test_guard_keys_and_rule_names_are_those_of_the_config(self):
        cfg = M.load_live_config(REPO / "configs" / "stage3.json")
        for name in READMES:
            body = section(name)
            for key in cfg["guards"]:
                self.assertIn(f"`guards.{key}`", body, (name, key))
            for rule in (cfg["grammar"]["version"], cfg["model"]["prompt_template"],
                         cfg["model"]["scoring_rule"], cfg["budget_rule"]["version"],
                         cfg["routers"]["A2"]["reward_rule"], cfg["routers"]["budget_filter"],
                         cfg["calibration"]["rule"], cfg["prediction"]["schedule_rule"],
                         cfg["metrics"]["spread_rule"], cfg["metrics"]["aa_floor"],
                         cfg["metrics"]["fixed_history"], cfg["metrics"]["clusters"]["rule"],
                         cfg["verification"]["failing_step_rule"], cfg["schedule"]["order"]):
                self.assertIn(f"`{rule}`", body, (name, rule))

    def test_counts_of_plans_files_and_points_follow_from_the_fixtures(self):
        cfg = M.load_live_config(REPO / "configs" / "stage3.json")
        store = T.FixtureStore(REPO / "fixtures")
        menu, g = store.actions(), G.grammar_from_config(cfg["grammar"])
        plans = sum(len(G.enumerate_plans(menu, g, store.view_of(t.task_id)))
                    for t in store.tasks())
        files, refused = P.enumerate_check_files(store, menu, g)
        points = P.decision_points(store, menu, g)
        multi = sum(1 for p in points if len(p.options) > 1)
        counts = (plans, len(refused), len(files), len(points), multi)
        self.assertEqual(counts, (332, 48, 284, 62, 48))
        for name in READMES:
            body = section(name)
            for n in counts:
                self.assertIn(str(n), body, (name, n))

    def test_concrete_command_lines_parse(self):
        parser = cli.build_parser()
        for name in READMES:
            lines = [m.group(0).strip().rstrip(".") for m in COMMAND.finditer(text(name))]
            concrete = [ln for ln in lines if "[" not in ln and "|" not in ln]
            self.assertGreaterEqual(len(concrete), 9, name)
            for line in concrete:
                # a placeholder such as <model pin> stands for one argument
                argv = shlex.split(re.sub(r"<[^>]*>", "X", line))[6:]
                args = parser.parse_args(argv)
                self.assertIn(args.command, ("live", "replay"), line)

    def test_security_describes_the_persistent_checkers(self):
        security = text("SECURITY.md")
        for word in ("LeanSessionChecker", "lean_session_argv", V.SESSION_SCRIPT_NAME, "--run",
                     "SESSION_CHECKER_SOURCE", V.SESSION_FILE_ENV, "ActiveProcessLimit",
                     "token", "not_allowlisted", "RLIMIT_AS", "/proc", "host census",
                     "configs/lean_session.example.json", "session_report.json"):
            self.assertIn(word, security, word)
        for key in V.SESSION_KEYS:
            self.assertIn(f"`{key}`", security, key)
        self.assertEqual(V.SESSION_ACTIVE_PROCESS_LIMIT, 1)
        self.assertEqual(V.lean_session_argv(V.LeanToolchain(
            lean_executable="lean", lean_sha256="0" * 64, toolchain_name="t", mathlib_rev="0" * 40,
            lake_manifest_sha256="0" * 64, lean_path=("p",), olean_digest="0" * 64,
            max_heartbeats=7, common_lean_sha256="0" * 64), V.SESSION_SCRIPT_NAME,
            ("Mathlib", "RsiLean.Common"))[1:4], ("--run", "RsiChecker.lean", "maxHeartbeats=7"))

    def test_readmes_are_at_parity_section_by_section(self):
        en = second_level_sections(text("README.md"))
        zh = second_level_sections(text("README.zh-CN.md"))
        self.assertEqual(len(en), len(zh))
        for a, b in zip(en, zh):
            head = a.split("\n")[0]
            self.assertEqual(shape(a), shape(b), head)
            self.assertEqual(numbers(a), numbers(b), head)
        self.assertEqual(re.findall(r"(?ms)^```\n(.*?)```", text("README.md")),
                         re.findall(r"(?ms)^```\n(.*?)```", text("README.zh-CN.md")))

    def test_the_session_example_is_a_usable_session_record(self):
        limits = V.load_session_limits(REPO / "configs" / "lean_session.example.json")
        self.assertEqual(sorted(json.loads(text("configs/lean_session.example.json"))),
                         sorted(V.SESSION_KEYS))
        self.assertGreater(limits.start_timeout_ns, limits.request_timeout_ns)


if __name__ == "__main__":
    unittest.main()
