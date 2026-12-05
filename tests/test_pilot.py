"""The pilot without Lean or a scorer model: enumeration, the verdict table
and G1, G2, calibration, the budget rule, estimates and the audit (fake
checkers and synthetic tables; every time here is simulated)."""

import dataclasses
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import grammar as G
from rsi import manifest as M
from rsi import pilot as P
from rsi.live import BlockResult, BlockSpec

from rsi.schema import Step, canonical_json
from tests import live_fakes as F

MS = F.MS


def _jl(path, *records):
    path.write_bytes("".join(canonical_json(r) + "\n" for r in records).encode("utf-8"))


class Fresh(F.FakeChecker):
    """The table role: message lines carry the digests of both processes."""

    def check(self, request):
        o = super().check(request)
        lines = (o.messages_digest, o.messages_digest) if o.verdict == "accept" else \
            (o.messages_digest,)
        return dataclasses.replace(o, role="table", message_lines=lines)


class Pilot(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.st = F.store()
        self.menu = self.st.actions()
        self.g = G.grammar_from_config(F.STAGE3["grammar"])
        self.table = F.synthetic_verdict_table(self.st)
        self.tmp = Path(tempfile.mkdtemp(prefix="pilot-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def files(self):
        out = []
        for r in self.table.rows():
            view = self.st.view_of(r["task_id"])
            steps = tuple(Step(a, dict(F.resolve_binding(self.menu.get(a), view)))
                          for a in r["steps"])
            out.append(P.PlanFile(r["task_id"], r["split"], steps, self.menu.render_steps(steps),
                                  r["check_file_sha256"],
                                  self.st.task(r["task_id"]).theorem_fingerprint))
        return out

    def test_enumeration_is_visible_only(self):
        src = Path(P.__file__).read_text(encoding="utf-8")
        for word in ("grant_hidden", "goal_graph", "hidden_proof", "LeanVerifier"):
            self.assertNotIn(word, src)
        files, refused = P.enumerate_check_files(self.st, self.menu, self.g)
        self.assertEqual((len(files), len(refused)), (284, 48))
        self.assertEqual(len({f.check_file_sha256 for f in files}), 284)
        self.assertTrue(all(any(s.action_id == "native_decide_close" for s in p)
                            for _, p in refused))

    def build(self, **over):
        a1 = F.FakeChecker(self.table, self.menu, role="A", **over)
        a2 = F.FakeChecker(self.table, self.menu, role="A")
        fresh = Fresh(self.table, self.menu, role="A")
        return P.build_verdict_table(self.files(), persistent=(a1, a2), fresh=fresh,
                                     order_seed=7, parallel=2, out_dir=self.tmp)

    def test_table_rows_cover_every_file_and_both_passes(self):
        t = self.build()
        self.assertEqual(len(t), len(self.table))
        for r in t.rows():
            self.assertEqual(set(r["passes"]), {"p1", "p2", "fresh_p1", "fresh_p2"})
            self.assertEqual(r["passes"]["fresh_p2"] is None, r["verdict"] != "accept")
        self.assertEqual(P.read_verdict_table(self.tmp / P.PILOT_FILES["table"]).digest(),
                         t.digest())
        self.assertTrue(P.gate_g1(t).passed)

    def test_g1_fails_on_any_difference(self):
        base = self.build()
        row = next(r for r in base.rows() if r["verdict"] == "accept")
        for name, field, value in (("p2", "verdict", "reject"), ("p2", "reason", "lean_error"),
                                   ("fresh_p1", "axioms", ["sorryAx"]),
                                   ("p2", "failing_step", 0), ("fresh_p1", "messages_digest",
                                                               "0" * 64),
                                   ("fresh_p2", "messages_digest", "1" * 64)):
            rows = base.rows()
            r = next(x for x in rows if x["check_file_sha256"] == row["check_file_sha256"])
            r["passes"][name][field] = value
            self.assertFalse(P.gate_g1(P.VerdictTable(rows)).passed, (name, field))
        rows = base.rows()
        r = next(x for x in rows if x["check_file_sha256"] == row["check_file_sha256"])
        r["passes"]["fresh_p2"] = None
        self.assertFalse(P.gate_g1(P.VerdictTable(rows)).passed)

    def test_g1_type_hash_consistency_per_task(self):
        rows = self.build().rows()
        rows[0]["passes"]["p2"]["type_hash"] = "other"
        res = P.gate_g1(P.VerdictTable(rows))
        self.assertFalse(res.passed)
        self.assertTrue(any("type hashes" in p for p in res.problems))

    def test_g2_bit_identity(self):
        wt = F.synthetic_w_table(self.st)
        rows = wt.rows() + [dataclasses.replace(r, pass_index=1) for r in wt.rows()]
        self.assertTrue(P.gate_g2(rows).passed)
        bad = list(rows)
        bad[-1] = dataclasses.replace(bad[-1], bits_sha256=("0" * 64,) * len(bad[-1].options))
        self.assertFalse(P.gate_g2(bad).passed)

    def test_calibration_tasks_train_dev_only(self):
        arr = P.calibration_arrivals(self.st, F.STAGE3, 900 * MS)
        self.assertEqual(sorted(arr), ["cal_00", "cal_01", "cal_02"])
        for rows in arr.values():
            self.assertEqual(len(rows), 15)
            self.assertEqual({self.st.task(a.task_id).split for a in rows}, {"train", "dev"})
            self.assertEqual(rows[1].arrival_ns - rows[0].arrival_ns, 12 * 900 * MS)

    def test_unit_rule_exact_integers(self):
        blocks = []
        for k, (w, a) in enumerate(((301, 600), (303, 640), (299, 630))):
            d = self.tmp / f"b{k}"
            d.mkdir()
            _jl(d / "scores.jsonl",
                {"task_id": "tr_affine_01", "service_ns": w * MS, "discarded": False})
            _jl(d / "checks.jsonl", {"task_id": "tr_affine_01", "service_ns": a * MS, "role": "A"})
            blocks.append(BlockResult(BlockSpec("A0", "calibration", f"cal_{k:02d}", 0, k),
                                      "complete", (), {}, (), d))
        cal = P.calibrate(blocks, config=F.STAGE3)
        self.assertEqual((cal["w_p50_ns"], cal["a_p50_ns"]), (301 * MS, 630 * MS))
        self.assertEqual(cal["unit_ns"], 931 * MS)
        self.assertIsInstance(cal["unit_ns"], int)

    def test_budget_rule_scales_stage1_timeline(self):
        b = P.derive_budget({"unit_ns": 900 * MS}, F.STAGE3)
        d = 3600 * MS
        self.assertEqual((b.deadline_ns, b.grace_ns, b.horizon_ns), (d, 5 * d // 2, 25 * d // 2))
        self.assertEqual(b.backstop_ns, 60_000 * MS)
        base = M.load_arrivals(F.REPO / F.STAGE3["arrivals_path"])
        scaled = P.scaled_arrivals(base, b)
        for seq, rows in base.items():
            new = scaled[seq]
            self.assertEqual([a.task_id for a in rows], [a.task_id for a in new])
            for x, y in zip(rows, new):
                self.assertEqual(y.arrival_ns, x.arrival_ns * 45)
                self.assertEqual(y.deadline_ns - y.arrival_ns, d)
        self.assertEqual(100 * MS * 45, 5 * d // 4)       # the stage-1 gap unit is 1.25 D

    def test_estimates_independent_of_verdicts(self):
        cal = {"w_p50_ns": 320 * MS, "a_p50_ns": 600 * MS}
        files = self.files()
        a = P.estimate_table(self.table, files, cal, self.menu, self.g)
        rows = self.table.rows()
        verdicts = [r["verdict"] for r in rows]
        random.Random(3).shuffle(verdicts)
        perm = P.VerdictTable([dict(r, verdict=v) for r, v in zip(rows, verdicts)])
        self.assertEqual(P.estimate_table(perm, files, cal, self.menu, self.g).digest(),
                         a.digest())

    def test_estimate_trap_and_nonterminal(self):
        cal = {"w_p50_ns": 320 * MS, "a_p50_ns": 600 * MS}
        est = P.estimate_table(self.table, self.files(), cal, self.menu, self.g)
        self.assertEqual(est.estimate_ns(Step("native_decide_close", {}), "open"), 320 * MS)
        intro = est.estimate_ns(Step("inv_intro", {}), "open")
        self.assertEqual(intro, 3 * 320 * MS + 2 * 600 * MS)

    def test_audit_flags_disagreement(self):
        d = self.tmp / "blk"
        d.mkdir()
        row = next(r for r in self.table.rows() if r["verdict"] == "reject")
        _jl(d / "checks.jsonl", {"job_id": "chk.x", "check_file_sha256": row["check_file_sha256"],
                                 "verdict": "accept"})
        _jl(d / "certificates.jsonl")
        res = P.audit_block(d, self.table)
        self.assertFalse(res.passed)
        _jl(d / "checks.jsonl", {"job_id": "chk.x", "check_file_sha256": row["check_file_sha256"],
                                 "verdict": "reject"})
        self.assertTrue(P.audit_block(d, self.table).passed)

    def test_audit_needs_both_record_files(self):
        d = self.tmp / "blk2"
        d.mkdir()
        res = P.audit_block(d, self.table)
        self.assertEqual((res.passed, res.problems),
                         (False, ("checks.jsonl is missing", "certificates.jsonl is missing")))
        _jl(d / "checks.jsonl")
        res = P.audit_block(d, self.table)
        self.assertEqual((res.passed, res.problems), (False, ("certificates.jsonl is missing",)))
        _jl(d / "certificates.jsonl")        # both present and empty: nothing disagrees
        self.assertTrue(P.audit_block(d, self.table).passed)


if __name__ == "__main__":
    unittest.main()
