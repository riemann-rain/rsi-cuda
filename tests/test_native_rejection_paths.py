import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.native_rejection_paths import attempt_path, trace
from rsi.schema import canonical_json


class CorruptTraceTest(unittest.TestCase):
    def test_decision_must_exist_and_belong_to_attempt(self):
        a = dict(seq_id="s", task_id="t", attempt_id="a", decision_ids=["d"])
        for decisions in ({}, {("s", "d"): dict(task_id="t", attempt_id="other")}):
            with self.assertRaisesRegex(ValueError, "decision d"):
                attempt_path(a, decisions, {})

    def test_missing_certificate_delivery_is_not_counted_as_zero_reuse(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pair.json").write_text(json.dumps({"A2": {"run": "."}}))
            for name in ("events", "attempts", "certificates"):
                (root / (name + ".jsonl")).write_text("")
            row = dict(stage="validation", seq_id="s", evidence_id="missing", event_id="feedback")
            (root / "feedback.jsonl").write_bytes(canonical_json(row).encode("utf-8") + b"\n")
            with self.assertRaisesRegex(ValueError, "unmatched validation feedback"):
                trace(root)
