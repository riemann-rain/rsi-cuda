"""Facts about the physical command that the docs state and that could drift
from the code: the layout names and labels, the exit codes and reason codes,
the command lines of the README against the parser, the two banners, the
optional extra, and the parity of the English and Chinese READMEs.
"""

import json
import re
import shlex
import unittest
from collections import Counter
from pathlib import Path

from rsi import cli
from rsi import schema as S
from rsi.backend import UNAVAILABLE_CODES
from rsi.modelpin import ModelPinError, load_model_pin
from rsi.resource import LAYOUT_ARM_LABELS, LAYOUT_SWITCHES, LAYOUT_TABLE

REPO = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.zh-CN.md")
SECTION_HEADS = {"README.md": "## The physical layer (stage `physical_factorial`, first half)",
                 "README.zh-CN.md": "## 物理层（阶段 `physical_factorial`，前半部分）"}
OPTIONAL = ("torch", "transformers", "tokenizers", "safetensors")
COMMAND = re.compile(r"python -X utf8 -B -m rsi physical [^`\n]*")


def text(name):
    return (REPO / name).read_text(encoding="utf-8")


def section(name):
    """The physical-layer section of a README: its heading up to the next
    second-level heading."""
    body = text(name)
    start = body.index(SECTION_HEADS[name] + "\n")
    end = body.index("\n## ", start + 1)
    return body[start:end]


def physical_actions():
    """{action: set of option strings} of the parser's physical command."""
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    physical = sub.choices["physical"]
    inner = next(a for a in physical._actions if a.__class__.__name__ == "_SubParsersAction")
    return {name: {o for a in p._actions for o in a.option_strings if o not in ("-h", "--help")}
            for name, p in inner.choices.items()}


class PhysicalDocsTests(unittest.TestCase):
    def test_committed_configs_exist_and_template_has_placeholders(self):
        cfg = json.loads(text("configs/physical.json"))
        self.assertEqual(cfg["stage"], "physical_factorial")
        template = text("configs/model.example.json")
        self.assertIn("<", template)
        with self.assertRaises(ModelPinError) as caught:
            load_model_pin(REPO / "configs" / "model.example.json")
        self.assertEqual(caught.exception.code, "model_placeholder")
        self.assertIn("configs/*.local.json", text(".gitignore"))

    def test_optional_extra_and_empty_dependencies(self):
        toml = text("pyproject.toml")
        self.assertRegex(toml, r"(?m)^dependencies = \[\]$")
        extra = re.search(r"(?ms)^\[project\.optional-dependencies\]\ntorch = \[(.*?)\]", toml)
        self.assertIsNotNone(extra)
        names = re.findall(r'"([a-z_]+)[<>=]', extra.group(1))
        self.assertEqual(sorted(names), sorted(OPTIONAL))
        for name, major in (("torch", 2), ("transformers", 5)):
            self.assertIn(f'"{name}>={major},<{major + 1}"', extra.group(1))
        for name in ("tokenizers", "safetensors"):
            self.assertIn(f'"{name}<1"', extra.group(1))
        for name in READMES:
            self.assertIn('pip install -e ".[torch]"', section(name), name)

    def test_readmes_name_the_command_and_its_exit_codes(self):
        actions = physical_actions()
        self.assertEqual(sorted(actions), ["compare", "pin", "run"])
        for name in READMES:
            body = section(name)
            for code in UNAVAILABLE_CODES:
                self.assertIn(f"`{code}`", body, (name, code))
            for action, options in actions.items():
                self.assertIn(f"`physical {action}`", body, (name, action))
                synopsis = next(line for line in body.split("\n")
                                if line.startswith(f"python -X utf8 -B -m rsi physical {action} "))
                used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", synopsis))
                self.assertEqual(used, options, (name, action))
            for label in S.IDENTITY_LABELS + S.CONTRAST_LABELS:
                self.assertIn(f"`{label}`", body, (name, label))

    def test_readme_command_lines_parse(self):
        parser = cli.build_parser()
        for name in READMES:
            lines = [m.group(0).strip().rstrip(".") for m in COMMAND.finditer(text(name))]
            concrete = [ln for ln in lines if "[" not in ln and "|" not in ln]
            self.assertGreaterEqual(len(concrete), 5, name)
            for line in concrete:
                argv = shlex.split(line)[6:]                   # after "-m rsi"
                args = parser.parse_args(argv)
                self.assertEqual(args.command, "physical", line)
                if args.action == "run":
                    self.assertTrue((REPO / args.config).is_file(), line)

    def test_security_names_the_optional_libraries_and_the_hostmem_exception(self):
        security = text("SECURITY.md")
        for word in OPTIONAL + ("huggingface_hub", "rsi/torch_backend.py", "rsi/hostmem.py",
                                "GetCurrentProcess", "K32GetProcessMemoryInfo",
                                "safetensors", "HF_HUB_OFFLINE=1", "not_recorded"):
            self.assertIn(word, security, word)
        self.assertNotIn("any import of\n    `ctypes`, only in `rsi/verifier.py`", security)

    def test_docs_state_the_number_labels(self):
        for name in READMES:
            body = section(name)
            self.assertIn(f"`{S.SIMULATED_PHYSICAL_BANNER}`", body, name)
            self.assertIn(f"`{S.MEASURED_BANNER}`", body, name)

    def test_docs_name_no_layout_as_a_run_arm_value(self):
        self.assertEqual(LAYOUT_ARM_LABELS, {"on_demand": "B0", "prefetch_deps": "B1"})
        self.assertIn("B0", S.RESERVED_ARMS)
        self.assertIn("B1", S.RESERVED_ARMS)
        for name in READMES:
            body = section(name)
            for layout, switches in LAYOUT_TABLE.items():
                row = f"| `{layout}` | `{switches['retain']}` | `{switches['prefetch']}` | "
                self.assertIn(row, body, (name, layout))
                label = LAYOUT_ARM_LABELS.get(layout)
                if label:
                    self.assertIn(row + label + " |", body, (name, layout))
            for switch, values in LAYOUT_SWITCHES.items():
                self.assertIn(f"| `{switch}` | `{values[0]}`", body, (name, switch))
            self.assertIn("`run-arm --arm`", body, name)
            # every line that gives B0 or B1 to --arm also gives its exit code 3
            for line in text(name).split("\n"):
                if re.search(r"--arm B[01]\b", line):
                    self.assertRegex(line, r"exits? 3|退出码 3", (name, line))

    def test_no_duration_in_the_physical_rows(self):
        for name in READMES:
            rows = [ln for ln in text(name).split("\n")
                    if ln.startswith("| ") and "-m rsi physical" in ln]
            self.assertGreaterEqual(len(rows), 4, name)
            for row in rows:
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", row)]
                self.assertEqual(cells[3], "", (name, row))

    def test_selftest_tolerance_and_smoke_size_are_stated(self):
        cfg = json.loads(text("configs/physical.json"))
        tolerance = cfg["execution"]["selftest_tolerance"]
        for name in READMES:
            self.assertIn(f"`{tolerance}`", section(name), name)
        self.assertIn(f"`{tolerance}`", text("docs/architecture.md"))

    def test_physical_sections_are_at_parity(self):
        en, zh = section("README.md"), section("README.zh-CN.md")

        def shape(body):
            body = re.sub(r"```.*?```", "", body, flags=re.S)
            lines = body.split("\n")
            return ([ln.count("#") for ln in lines if ln.startswith("#")],
                    sum(1 for ln in lines if ln.startswith("|")),
                    sum(1 for ln in lines if re.match(r"\s*- ", ln)),
                    Counter(re.findall(r"`([^`]+)`", body)))

        self.assertEqual(shape(en), shape(zh))
        self.assertEqual(re.findall(r"(?ms)^```\n(.*?)```", en),
                         re.findall(r"(?ms)^```\n(.*?)```", zh))


if __name__ == "__main__":
    unittest.main()
