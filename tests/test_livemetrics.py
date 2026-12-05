"""Outcomes, clusters, the spread rule, the A/A floor and the summary text
of the live blocks (fake blocks on the virtual clock; simulated numbers)."""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from rsi import livemetrics as LM
from rsi import schema as S
from rsi.events import RunDir
from rsi.live import BlockSpec
from rsi.metrics import TaskOutcome
from tests import live_fakes as F


def _o(task, y, seq="seq_00", split="train", outcome=None, arm="A0"):
    return TaskOutcome(arm=arm, seq_id=seq, task_id=task, split=split, family_id="f",
                       source_group="s", operation_id="o",
                       outcome=outcome or ("timely_checked" if y else "kernel_reject"), y=y,
                       c_ns=None, arrival_ns=0, deadline_ns=1, evidence_label=None,
                       used_macro_ids=(), costs={})


class LiveMetrics(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.st = F.store()
        self.cat = {t.task_id: t.to_dict() for t in self.st.tasks()}
        self.tmp = Path(tempfile.mkdtemp(prefix="lmet-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def block(self, name, tasks, arm="A0", **kw):
        d = self.tmp / name
        d.mkdir()
        F.make_core(tasks, out=RunDir(d), arm=arm, router=F.FakeRouter(arm), **kw).run()
        return d

    def test_itt_denominators_include_censored_and_not_attempted(self):
        rows = [_o("a", 1), _o("b", 0, outcome="pending"), _o("c", 0, outcome="not_attempted"),
                _o("d", 0, outcome="admission_reject")]
        c = LM.itt_counts(rows)
        self.assertEqual((c["arrivals"], c["timely"], c["rate"]), (4, 1, "1/4"))
        bud = F.fake_budget()
        d = self.block("cens", ["tr_affine_01"], checker_a=F.FakeChecker(
            F.synthetic_verdict_table(self.st), self.st.actions(), role="A",
            service_ns=bud.deadline_ns + bud.grace_ns + bud.horizon_ns + F.MS))
        outs = LM.block_outcomes(d, catalog=self.cat)
        self.assertEqual([(o.outcome, o.y) for o in outs], [("pending", 0)])

    def test_heldout_primary_first_row(self):
        self.assertEqual(F.STAGE3["metrics"]["primary_split"], "heldout")
        self.assertEqual(F.STAGE3["metrics"]["contrasts"][0], ["A2", "A1"])

    def test_aa_floor_from_A0_A1_seed_sets(self):
        blocks = {BlockSpec("A0", "fixed", "seq_00", 0, 0): [_o("t1", 1), _o("t2", 0)],
                  BlockSpec("A0", "alt", "seq_00", 0, 1): [_o("t1", 0), _o("t2", 0)],
                  BlockSpec("A1", "fixed", "seq_00", 0, 2): [_o("t1", 1)],
                  BlockSpec("A1", "alt", "seq_00", 0, 3): [_o("t1", 1)],
                  BlockSpec("A2", "fixed", "seq_00", 0, 4): [_o("t1", 0)],
                  BlockSpec("A2", "alt", "seq_00", 0, 5): [_o("t1", 1)]}
        aa = LM.aa_floor(blocks)
        self.assertEqual((aa["F"], aa["flipping_keys"]), (1, ["seq_00|t1"]))

    def _pair_blocks(self, ys_x, ys_y, paths_differ=True):
        out = {}
        for k, ss in enumerate(("fixed", "alt")):
            for arm in ("A2", "A1"):
                d = self.block(f"{arm}-{ss}", ["tr_ring_02"], arm=arm)
                out[BlockSpec(arm, ss, "seq_00", 0, k)] = d
        return out

    def test_spread_requires_robust_confirmed_decision_caused(self):
        blocks = self._pair_blocks(None, None)
        y = {spec: next(iter(LM.block_outcomes(d, catalog=self.cat))).y
             for spec, d in blocks.items()}
        key = "seq_00|tr_ring_02"
        # the prediction says the two arms differ robustly in the direction they did not
        pred = {"robust": "19/20", "p_y": {f"primary|4/1|A2|{key}": "1/1",
                                           f"primary|4/1|A1|{key}": "0/1"}}
        res = LM.classify_pairs("A2", "A1", blocks, pred)
        self.assertEqual(res["confirmed"], [])
        self.assertFalse(res["spread"])
        self.assertEqual(set(y.values()), {0})
        self.assertEqual(res["prediction_failures"], [key])

    def test_queue_caused_difference_reported_separately(self):
        blocks = self._pair_blocks(None, None)
        key = "seq_00|tr_ring_02"
        for spec, d in blocks.items():
            if spec.arm == "A2":       # same decision path, a later outcome in the A2 log
                lines = (d / "events.jsonl").read_text(encoding="utf-8").splitlines()
                lines = [ln.replace('"y":0', '"y":1').replace('"kernel_reject"',
                                                             '"timely_checked"')
                         if '"task_closed"' in ln else ln for ln in lines]
                (d / "events.jsonl").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        pred = {"robust": "19/20", "p_y": {f"primary|4/1|A2|{key}": "1/1",
                                           f"primary|4/1|A1|{key}": "0/1"}}
        res = LM.classify_pairs("A2", "A1", blocks, pred)
        self.assertEqual((res["queue_caused"], res["confirmed"]), ([key], []))

    def test_prediction_failure_listed_first(self):
        blocks = self._pair_blocks(None, None)
        key = "seq_00|tr_ring_02"
        pred = {"robust": "19/20", "p_y": {f"primary|4/1|A2|{key}": "1/1",
                                           f"primary|4/1|A1|{key}": "1/1"}}
        res = LM.classify_pairs("A2", "A1", blocks, pred)
        self.assertEqual(res["prediction_failures"], [])
        self.assertEqual(list(res)[:5], ["confirmed", "queue_caused", "ambiguous",
                                         "prediction_failures", "unpredicted"])

    def test_merged_clusters_and_informative_counts(self):
        cl = LM.merged_clusters(self.cat, F.STAGE3)
        nondiag = {cl[t] for t, r in self.cat.items()
                   if r["split"] in ("train", "dev", "heldout")
                   and r["source_group"] != "src_residue_table"}
        held = {cl[t] for t, r in self.cat.items() if r["split"] == "heldout"}
        self.assertEqual((len(nondiag), len(held)), (4, 2))
        keys = ["seq_00|tr_ring_01", "seq_00|ho_det_01", "seq_00|ho_norm_01"]
        self.assertEqual(LM.informative_clusters(self.cat, F.STAGE3, keys), 2)
        self.assertEqual(cl["dev_sq_01"], "src_residue_table")

    def test_learner_flag_values(self):
        self.assertEqual(LM.learner_flag({"reproduces": True}, 2), "underpowered")
        self.assertEqual(LM.learner_flag({"reproduces": True}, 3), "fixed_rule_reproduces")
        self.assertEqual(LM.learner_flag({"reproduces": False}, 3), "reportable")
        self.assertEqual(set(LM.LEARNER_FLAGS),
                         {"fixed_rule_reproduces", "underpowered", "reportable"})

    def _summary(self):
        return {"banner": S.MEASURED_LIVE_BANNER, "wording": list(LM.SUMMARY_LINES),
                "not_claimed": list(LM.NOT_CLAIMED),
                "itt": {"A0": {"heldout": LM.itt_counts([_o("ho_det_01", 0, split="heldout")],
                                                        "heldout")}},
                "contrasts": {"A2-A1": {"confirmed": [], "queue_caused": [], "ambiguous": [],
                                        "prediction_failures": []}},
                "aa_floor": {"F": 0, "rule": LM.AA_RULE}, "learner_flag": "underpowered",
                "t17": {"rule": LM.FIXED_HISTORY_RULE, "decisions": 7, "r3_reproduces": 5,
                        "reproduces": False}}

    def test_banner_and_not_claimed_lines(self):
        md = LM.summary_markdown(self._summary())
        self.assertTrue(md.startswith("# MEASURED on one machine"))
        self.assertTrue(md.endswith("\n"))
        self.assertIn("rechecked on identical bytes by a separate persistent process", md)
        # the first wording line defines the column of the table it precedes
        self.assertTrue(LM.SUMMARY_LINES[0].startswith(
            "Timely means independently checked at or before the deadline: "))
        self.assertIn("| timely (measured) |", md)
        # the "Not claimed" list closes the text, as in the other summaries
        tail = md.rstrip("\n").split("\n")[-1 - len(LM.NOT_CLAIMED):]
        self.assertEqual(tail, ["Not claimed:"] + [f"- {line}" for line in LM.NOT_CLAIMED])

    def test_a2_a1_wording_line_agrees_with_the_diagnosis_and_the_flag(self):
        # the wording line names the diagnosis as the source and says when
        # the learner flag repeats it; summary.md prints both
        line = LM.SUMMARY_LINES[3]
        self.assertIn("never as a learner gain", line)
        self.assertNotIn("reproduces it", line)
        self.assertIn("the fixed-history diagnosis says whether", line)
        self.assertIn("the learner flag repeats it only when at least 3 merged clusters are "
                      "informative", line)
        seen = set()
        for reproduces in (True, False):
            for clusters in (0, 2, 3, 4):
                t17 = {"rule": LM.FIXED_HISTORY_RULE, "decisions": 7,
                       "r3_reproduces": 7 if reproduces else 5, "reproduces": reproduces}
                flag = LM.learner_flag(t17, clusters)
                seen.add(flag)
                # the flag repeats the diagnosis exactly from 3 clusters on
                if clusters >= 3:
                    self.assertEqual(flag, "fixed_rule_reproduces" if reproduces
                                     else "reportable")
                else:
                    self.assertEqual(flag, "underpowered")
                md = LM.summary_markdown(dict(self._summary(), learner_flag=flag, t17=t17))
                self.assertIn(f"- {line}", md)
                self.assertIn(f"learner flag {flag}.", md)
                self.assertIn(f"Fixed-history diagnosis (rule {LM.FIXED_HISTORY_RULE}): the "
                              "fixed rule r3_r2_w_ties gives A2's greedy choice in "
                              f"{t17['r3_reproduces']} of the 7 logged A2 decisions that are "
                              "not stops (measured).", md)
        self.assertEqual(seen, set(LM.LEARNER_FLAGS))

    def test_the_diagnosed_rule_is_the_third_fixed_history_rule(self):
        from rsi import router as R
        self.assertEqual(R.FIXED_HISTORY_RULES[2], "r3_r2_w_ties")

    def test_diag_never_pooled(self):
        rows = [_o("a", 1, split="train"), _o("b", 1, split="diag_same_source")]
        self.assertEqual(LM.itt_counts(rows)["arrivals"], 1)
        self.assertEqual(LM.itt_counts(rows, "diag_same_source")["arrivals"], 1)

    def test_curve_wording_under_4u_policy(self):
        self.assertTrue(any("under the 4u policy is descriptive" in w for w in LM.SUMMARY_LINES))

    def test_summary_has_no_device_names_or_paths(self):
        md = LM.summary_markdown(self._summary())
        self.assertIsNone(re.search(r"[A-Za-z]:[\\/]|/home/|/Users/|cuda:", md))


if __name__ == "__main__":
    unittest.main()
