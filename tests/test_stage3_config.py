"""Tests of the committed configuration of stage fixed_library_online
(configs/stage3.json) and of the example session record
(configs/lean_session.example.json), and a check that the stage-1 reference
record hashes printed in the README are unchanged.

The configuration holds rules only: every number in it is listed below with
its key, so a measured value cannot enter it unnoticed. No process is
started; the stage-1 runs are simulated fixture runs on the fake clock and
write only to a temporary directory.
"""

import json
import re
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from rsi import grammar as G
from rsi import liveproto as LP
from rsi import replay as R
from rsi import schema as S
from rsi import scorer as SC
from rsi import theorem as T

from tests.test_boundaries import LOCAL_PATH, ignored

REPO = Path(__file__).resolve().parents[1]
STAGE1 = REPO / "configs" / "stage1.json"
STAGE3 = REPO / "configs" / "stage3.json"
SESSION_EXAMPLE = REPO / "configs" / "lean_session.example.json"
SESSION_KEYS = ("request_timeout_ns", "request_cpu_ns", "response_bytes", "memory_bytes",
                "address_space_bytes", "start_timeout_ns")

# Every number of configs/stage3.json, by key path: seeds, counts, limits and
# guard thresholds, all declared as rules.
STAGE3_NUMBERS = {
    "seed_sets.fixed.router": 11, "seed_sets.fixed.bootstrap": 37,
    "seed_sets.alt.router": 101, "seed_sets.alt.bootstrap": 337,
    "seed_sets.smoke.router": 1009, "seed_sets.smoke.bootstrap": 1013,
    "schedule.seed": 20261204, "schedule.replicates": 1,
    "grammar.max_steps": 3,
    "verification.attempt.slots": 1, "verification.delivery.slots": 1,
    "verification.backstop.floor_ns": 60000000000, "verification.table_parallelism_max": 3,
    "calibration.blocks": 3,
    "budget_rule.max_attempts_per_task": 6, "budget_rule.max_decisions_per_attempt": 4,
    "budget_rule.max_queue": 1000, "budget_rule.watermark_ns": 20000000,
    "routers.A2.prior_alpha": 1, "routers.A2.prior_beta": 1,
    "prediction.draws": 200, "prediction.seed": 20261205,
    "prediction.a2_variants.late[1]": 0, "prediction.a2_variants.late[2]": 1,
    "metrics.n_boot": 2000,
    "guards.other_lean_processes": 0, "guards.host_headroom_bytes": 3758096384,
    "guards.checker_reserve_bytes": 2147483648, "guards.device_headroom_bytes": 1073741824,
}
_RATIO = re.compile(r"^[0-9]+/[0-9]+$")
# A row of the README's record-hash table: arm, then events / decisions of
# configs/stage1.json with seed set fixed (the first column).
_HASH_ROW = re.compile(r"^\| (A[0-3]) \| `([0-9a-f]{16})` / `([0-9a-f]{16})` \|", re.M)


def _no_float(text):
    raise ValueError(f"float {text}")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), parse_float=_no_float)


def leaves(obj, path=""):
    """(key path, value) of every scalar in a parsed JSON value."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaves(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, f"{path}[{i}]")
    else:
        yield path, obj


def readme_reference_hashes(name):
    text = (REPO / name).read_text(encoding="utf-8")
    return {arm: (events, decisions) for arm, events, decisions in _HASH_ROW.findall(text)}


class Stage3Config(unittest.TestCase):
    def test_rules_only_no_floats_no_machine_numbers(self):
        cfg = load(STAGE3)          # a float anywhere fails the parse
        numbers = {p: v for p, v in leaves(cfg)
                   if isinstance(v, (int, float)) and not isinstance(v, bool)}
        self.assertEqual(numbers, STAGE3_NUMBERS)
        text = STAGE3.read_text(encoding="utf-8")
        self.assertIsNone(LOCAL_PATH.search(text))
        for p, v in leaves(cfg):
            if isinstance(v, str) and _RATIO.match(v):
                self.assertGreater(Fraction(v).denominator, 0, p)
        for key in ("fixtures_root", "arrivals_path", "timeline_from"):
            self.assertTrue((REPO / cfg[key]).exists(), key)
        self.assertTrue((REPO / cfg["model"]["execution_from"]).is_file())
        self.assertEqual(cfg["schema_version"], LP.LIVE_SCHEMA)
        self.assertEqual(cfg["stage"], LP.LIVE_STAGE)
        self.assertEqual(tuple(cfg["arms"]), S.LIVE_ARMS)

    def test_values_copied_from_stage1_equal(self):
        s1, s3 = load(STAGE1), load(STAGE3)
        self.assertEqual(s3["sequences"]["ids"], s1["sequences"]["ids"])
        for seed_set in ("fixed", "alt"):
            for seed in ("router", "bootstrap"):
                self.assertEqual(s3["seed_sets"][seed_set][seed], s1["seed_sets"][seed_set][seed])
        self.assertEqual(s3["routers"]["bucket_features"], s1["routers"]["bucket_features"])
        for key in ("epsilon", "prior_alpha", "prior_beta", "eval_feedback"):
            self.assertEqual(s3["routers"]["A2"][key], s1["routers"]["A2"][key], key)
        for key in ("max_attempts_per_task", "max_decisions_per_attempt"):
            self.assertEqual(s3["budget_rule"][key], s1["budget"][key], key)
        self.assertEqual(s3["budget_rule"]["max_queue"], s1["admission"]["max_queue"])
        self.assertIsNone(s3["budget_rule"]["cancel_after"])
        self.assertIsNone(s1["budget"]["cancel_after_ns"])
        for key in ("n_boot", "ci_level", "primary_split"):
            self.assertEqual(s3["metrics"][key], s1["metrics"][key], key)
        for key in ("fixtures_root", "arrivals_path"):
            self.assertEqual(s3[key], s1[key], key)
        self.assertEqual(REPO / s3["timeline_from"], STAGE1)

    def test_rule_names_match_the_code(self):
        cfg = load(STAGE3)
        self.assertEqual(cfg["grammar"]["version"], G.GRAMMAR_VERSION)
        self.assertEqual(cfg["verification"]["failing_step_rule"], G.FAILING_STEP_RULE)
        self.assertEqual(cfg["model"]["prompt_template"], SC.TEMPLATE)
        self.assertEqual(cfg["model"]["scoring_rule"], SC.SCORING_RULE)
        ver = cfg["verification"]
        self.assertEqual((ver["attempt"]["label"], ver["delivery"]["label"]),
                         (LP.SESSION_LABEL, LP.SESSION_RECHECK_LABEL))
        self.assertEqual((ver["table"]["label"], ver["table"]["recheck_label"]),
                         (LP.TABLE_LABEL, LP.TABLE_RECHECK_LABEL))
        # the grammar speaks of the menu's action and state kinds
        menu = T.FixtureStore(REPO / cfg["fixtures_root"]).actions()
        kinds = {a.kind for a in menu.all()}
        grammar = cfg["grammar"]
        self.assertEqual(set(grammar["allowed"]), {"open", "open_inv", "open_step"})
        used = {k for ks in grammar["allowed"].values() for k in ks}
        self.assertEqual(used | set(grammar["after"]) | set(grammar["terminal"]), kinds)
        self.assertTrue(set(grammar["after"].values()) <= set(grammar["allowed"]))
        # the merged clusters name source groups of the catalog, each once
        groups = {t.source_group for t in T.FixtureStore(REPO / cfg["fixtures_root"]).tasks()}
        merged = [g for cluster in cfg["metrics"]["clusters"]["merge"] for g in cluster]
        self.assertEqual(len(merged), len(set(merged)))
        self.assertTrue(set(merged) <= groups)

    def test_session_example_keys_and_no_paths(self):
        text = SESSION_EXAMPLE.read_text(encoding="utf-8")
        record = load(SESSION_EXAMPLE)
        self.assertEqual(tuple(record), SESSION_KEYS)
        for key, value in record.items():
            self.assertIs(type(value), int, key)
            self.assertGreater(value, 0, key)
        self.assertIsNone(LOCAL_PATH.search(text))
        cfg = load(STAGE3)
        self.assertEqual(record["request_timeout_ns"], cfg["verification"]["backstop"]["floor_ns"])
        self.assertEqual(record["request_cpu_ns"],
                         Fraction(cfg["verification"]["cpu_cap"]["backstop_units"])
                         * record["request_timeout_ns"])
        self.assertGreaterEqual(record["address_space_bytes"], 16 << 30)
        # a local session record next to it is ignored by .gitignore
        self.assertTrue(ignored(("configs", "lean_session.local.json"), False))
        self.assertFalse(ignored(("configs", SESSION_EXAMPLE.name), False))

    def test_stage1_reference_hashes_unchanged(self):
        reference = readme_reference_hashes("README.md")
        self.assertEqual(sorted(reference), ["A0", "A1", "A2", "A3"])
        self.assertEqual(readme_reference_hashes("README.zh-CN.md"), reference)
        with tempfile.TemporaryDirectory() as tmp:
            for arm in S.IMPLEMENTED_ARMS:
                run = R.run_arm(STAGE1, arm, runs_root=Path(tmp) / "runs", repo_root=REPO,
                                seed_set="fixed", repeat_index=0)
                self.assertEqual((run.hashes["events"][:16], run.hashes["decisions"][:16]),
                                 reference[arm], arm)


if __name__ == "__main__":
    unittest.main()
