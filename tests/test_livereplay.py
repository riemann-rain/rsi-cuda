"""Replay of live blocks (virtual clock, fake workers; simulated times)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import livereplay as LR
from rsi.events import RunDir, read_jsonl
from rsi.schema import canonical_json
from tests import live_fakes as F

TASKS = ["tr_affine_01", "tr_ring_01", "tr_frob_01", "ho_norm_01", "ho_det_01"]


def _rewrite(path, rows):
    path.write_bytes("".join(canonical_json(r) + "\n" for r in rows).encode("utf-8"))


class LiveReplay(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.tmp = Path(tempfile.mkdtemp(prefix="lrep-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.table = F.synthetic_verdict_table()
        self.wt = F.synthetic_w_table()

    def block(self, name="b", **kw):
        d = self.tmp / name
        d.mkdir()
        core = F.make_core(TASKS, out=RunDir(d), router=F.FakeRouter("A0"), **kw)
        res = core.run()
        (d / "hashes.json").write_text(json.dumps(res.hashes), encoding="utf-8")
        return d

    def replay(self, d, **kw):
        kw.setdefault("table", self.table)
        kw.setdefault("wtable", self.wt)
        return LR.replay_block(d, repo_root=F.REPO, router_factory=lambda: F.FakeRouter("A0"),
                               **kw)

    def test_replay_rederives_every_decision_I13(self):
        v, rep = self.replay(self.block())
        self.assertEqual(v, [])
        self.assertEqual(set(rep["invariants"]), set(LR.LIVE_INVARIANTS))
        self.assertEqual(rep["invariants"]["I13"], "checked")

    def test_replay_detects_edited_choice(self):
        d = self.block()
        rows = read_jsonl(d / "decisions.jsonl")
        k = next(i for i, r in enumerate(rows) if len(r["menu"]) > 1)
        other = next(a for a in rows[k]["menu"] if a != rows[k]["chosen"])
        rows[k]["chosen"] = other
        rows[k]["probabilities"] = {other: "1/1"}
        _rewrite(d / "decisions.jsonl", rows)
        v, _ = self.replay(d)
        self.assertIn("I13", {x.code for x in v})

    def test_replay_detects_edited_probability(self):
        d = self.block()
        rows = read_jsonl(d / "decisions.jsonl")
        k = next(i for i, r in enumerate(rows) if len(r["menu"]) > 1)
        a, b = rows[k]["menu"][:2]
        rows[k]["probabilities"] = {a: "1/2", b: "1/2"}
        _rewrite(d / "decisions.jsonl", rows)
        v, _ = self.replay(d)
        self.assertTrue({"I13", "I12"} & {x.code for x in v})

    def test_replay_detects_order_violation_I16(self):
        d = self.block()
        rows = read_jsonl(d / "processing.jsonl")
        rows[3], rows[-1] = rows[-1], rows[3]
        _rewrite(d / "processing.jsonl", rows)
        v, _ = self.replay(d)
        self.assertIn("I16", {x.code for x in v})

    def test_score_table_mismatch_I14(self):
        d = self.block()
        bad = F.synthetic_w_table()
        rid = read_jsonl(d / "scores.jsonl")[0]["request_id"]
        import dataclasses
        row = bad.lookup(rid)
        bad._rows[rid] = dataclasses.replace(row, bits_sha256=("0" * 64,) * len(row.options))
        v, _ = self.replay(d, wtable=bad)
        self.assertIn("I14", {x.code for x in v})

    def test_certificate_table_disagreement_I15(self):
        d = self.block()
        rows = [dict(r, verdict="reject", reason="does_not_close", failing_step=2,
                     blame_kind="theorem_by", first_error=[3, 0], replay="not_run")
                if r["task_id"] == "tr_affine_01" and r["verdict"] == "accept" else r
                for r in self.table.rows()]
        v, _ = self.replay(d, table=F.P.VerdictTable(rows))
        self.assertIn("I15", {x.code for x in v})

    def test_missing_inputs_are_not_checked_and_fail_the_replay(self):
        d = self.block()
        v, rep = self.replay(d)
        self.assertEqual((v, rep["ok"], rep["not_checked"]), ([], True, []))
        (d / "hashes.json").rename(self.tmp / "hashes.json.moved")
        (d / "processing.jsonl").rename(self.tmp / "processing.jsonl.moved")
        v, rep = self.replay(d)
        self.assertEqual(v, [])
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["not_checked"], ["I12", "I16"])
        self.assertTrue(rep["invariants"]["I12"].startswith("not_checked"))

    def test_hashes_json_must_name_every_record_I12(self):
        d = self.block()
        hp = d / "hashes.json"
        full = json.loads(hp.read_text(encoding="utf-8"))
        self.assertEqual(sorted(full), sorted(LR.HASHED_RECORDS))
        # an altered record whose hash was taken out of hashes.json
        rows = read_jsonl(d / "decisions.jsonl")
        _rewrite(d / "decisions.jsonl", rows[:-1])
        hp.write_text(json.dumps({k: h for k, h in full.items() if k != "decisions"}),
                      encoding="utf-8")
        v, rep = self.replay(d)
        self.assertIn(("I12", "hashes.json has no decisions hash"),
                      {(x.code, x.detail) for x in v})
        self.assertEqual((rep["ok"], rep["invariants"]["I12"]), (False, "checked"))
        _rewrite(d / "decisions.jsonl", rows)
        for text, want in (("{}", [f"hashes.json has no {n} hash" for n in LR.HASHED_RECORDS]),
                           ("[]", ["hashes.json is not an object"]
                            + [f"hashes.json has no {n} hash" for n in LR.HASHED_RECORDS]),
                           (json.dumps(dict(full, processing="0" * 64)),
                            ["hashes.json names processing, which is not a record file"])):
            hp.write_text(text, encoding="utf-8")
            v, rep = self.replay(d)
            self.assertEqual([x.detail for x in v if x.code == "I12"], want)
            self.assertFalse(rep["ok"])
        hp.write_text(json.dumps(full), encoding="utf-8")
        self.assertEqual(self.replay(d)[0], [])

    def test_missing_record_files_are_violations_not_errors(self):
        d = self.block()
        (d / "events.jsonl").rename(self.tmp / "events.jsonl.moved")
        v, rep = self.replay(d)                 # a report, no KeyError
        codes = {x.code for x in v}
        self.assertTrue({"I12", "I13"} <= codes, codes)
        self.assertIn("events hash differs from hashes.json", [x.detail for x in v])
        self.assertFalse(rep["ok"])
        (self.tmp / "events.jsonl.moved").rename(d / "events.jsonl")
        (d / "feedback.jsonl").rename(self.tmp / "feedback.jsonl.moved")
        v, rep = self.replay(d)
        self.assertIn("I12", {x.code for x in v})
        self.assertFalse(rep["ok"])
        # no record at all and an empty hashes.json: not ok
        for name in LR.HASHED_RECORDS:
            (d / f"{name}.jsonl").unlink(missing_ok=True)
        (d / "hashes.json").write_text("{}", encoding="utf-8")
        v, rep = self.replay(d)
        self.assertEqual(len([x for x in v if x.code == "I12"]), len(LR.HASHED_RECORDS))
        self.assertFalse(rep["ok"])

    def test_replay_lists_non_derivable_items(self):
        _, rep = self.replay(self.block())
        self.assertEqual(rep["not_derivable"], list(LR.NOT_DERIVABLE))
        self.assertTrue(any("timings" in x for x in rep["not_derivable"]))

    def test_logical_projection_equal_for_AA_blocks(self):
        a = self.block("a", scorer=F.fake_scorer(latency_ns=320 * F.MS))
        b = self.block("b2", scorer=F.fake_scorer(latency_ns=321 * F.MS))
        self.assertEqual(LR.logical_projection(a), LR.logical_projection(b))
        self.assertNotEqual(json.loads((a / "hashes.json").read_text(encoding="utf-8")),
                            json.loads((b / "hashes.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
