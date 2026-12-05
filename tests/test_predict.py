"""The prediction (P4) on synthetic tables: the live core on the virtual
clock with table workers. Every number here is simulated."""

import copy
import unittest
from fractions import Fraction

from rsi import grammar as G

from rsi import manifest as M
from rsi import pilot as P
from rsi.events import RunDir
from tests import live_fakes as F

MS = F.MS
CAL = {"unit_ns": 900 * MS, "w_p50_ns": 320 * MS, "a_p50_ns": 600 * MS,
       "samples": {"w": [300 * MS, 320 * MS, 340 * MS], "a": [600 * MS]}}


def _config(seqs=("seq_00",)):
    cfg = copy.deepcopy(F.STAGE3)
    cfg["sequences"]["ids"] = list(seqs)
    return cfg


class Predict(unittest.TestCase):
    def setUp(self):
        self._ctx = F.interfaces()
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        self.st = F.store()
        self.table = F.synthetic_verdict_table(self.st)
        self.wt = F.synthetic_w_table(self.st)

    def run_predict(self, **kw):
        kw.setdefault("cells", ["4/1"])
        kw.setdefault("arms", ["A0", "A1", "A2"])
        return P.predict(config=kw.pop("config", _config()), table=self.table,
                         wtables={"primary": self.wt}, calibration=CAL,
                         overlap={"factor": "1/1"}, out_dir=None, repo_root=F.REPO,
                         draws=kw.pop("draws", 1), **kw)

    def test_prediction_draw_equals_virtual_live_block(self):
        cfg = _config()
        menu = self.st.actions()
        g = G.grammar_from_config(cfg["grammar"])
        budget = P.derive_budget(CAL, cfg)
        base = M.load_arrivals(F.REPO / cfg["arrivals_path"])
        arr = P.scaled_arrivals({"seq_00": base["seq_00"]}, budget)["seq_00"]
        est = F.fake_estimates(menu)
        svc, lat = P.draw_timing(cfg, CAL, {"factor": "1/1"}, 0)
        common = dict(config=cfg, table=self.table, wtable=self.wt, store=self.st, menu=menu,
                      g=g, budget=budget, estimates=est, arrivals=arr, arm="A0",
                      variant_kw={}, name="A0", units="4/1", model="primary", draw=0,
                      router_seed=5, svc=svc, lat=lat)
        light = P.run_draw(**common)
        import tempfile
        import shutil
        tmp = tempfile.mkdtemp(prefix="pred-")
        try:
            full = P.run_draw(out=RunDir(__import__("pathlib").Path(tmp)), **common)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual([(o.task_id, o.outcome, o.y, o.c_ns) for o in light.outcomes],
                         [(o.task_id, o.outcome, o.y, o.c_ns) for o in full.outcomes])
        self.assertEqual(full.status, "complete")

    def test_prediction_deterministic_hash(self):
        a, b = self.run_predict(), self.run_predict()
        self.assertEqual(a["hash"], b["hash"])
        self.assertTrue(a["banner"].startswith("PREDICTED"))
        for v in a["p_y"].values():
            self.assertIn(Fraction(v), (Fraction(0), Fraction(1)))

    def test_robust_threshold_19_of_20(self):
        cat = {t.task_id: t.to_dict() for t in self.st.tasks()}
        p = {"primary|4/1|A2|seq_00|tr_ring_02": Fraction(19, 20),
             "primary|4/1|A1|seq_00|tr_ring_02": Fraction(1, 20),
             "primary|4/1|A2|seq_00|ho_det_01": Fraction(18, 20),
             "primary|4/1|A1|seq_00|ho_det_01": Fraction(0)}
        res = P.summarize_prediction(p, config=_config(), table=self.table,
                                     wtables={"primary": self.wt}, catalog=cat, n_draws=20)
        c = res["contrasts"]["primary|4/1|A2-A1"]
        self.assertEqual(c["robust_positive"], ["seq_00|tr_ring_02"])
        self.assertEqual(c["timing_ambiguous"], ["seq_00|ho_det_01"])
        self.assertEqual(res["schedule_size"], 24)

    def test_classes_floor_ceiling_contested(self):
        cat = {t.task_id: t.to_dict() for t in self.st.tasks()}
        cls = P.task_classes(self.table, self.wt, cat)
        self.assertEqual(cls["ho_norm_01"], "floor")
        self.assertEqual(cls["tr_affine_01"], "ceiling")
        self.assertEqual(cls["tr_frob_01"], "ceiling")
        self.assertEqual(cls["tr_ring_01"], "contested")

    def test_controls_per_contrast_and_gap_label(self):
        cat = {t.task_id: t.to_dict() for t in self.st.tasks()}
        p = {"primary|4/1|A2|seq_00|tr_ring_02": Fraction(0),
             "primary|4/1|A1|seq_00|tr_ring_02": Fraction(0)}
        res = P.summarize_prediction(p, config=_config(), table=self.table,
                                     wtables={"primary": self.wt}, catalog=cat, n_draws=20)
        self.assertEqual(res["contrasts"]["primary|4/1|A2-A1"]["label"],
                         "not testable here (gap)")
        names = [v[0] for v in P.predict_variants(F.STAGE3)]
        self.assertEqual(len([n for n in names if n.startswith("A2_late")]), 12)
        for c in ("A0_static", "A0_prior", "A1_late_success"):
            self.assertIn(c, names)

    def test_schedule_size_24_or_6(self):
        none = {"contrasts": {"primary|4/1|A2-A1": {"robust_positive": [],
                                                   "robust_negative": []}}}
        one = {"contrasts": {"primary|4/1|A1-A0": {"robust_positive": [],
                                                  "robust_negative": ["seq_00|x"]}}}
        other_cell = {"contrasts": {"primary|8/1|A1-A0": {"robust_positive": ["k"],
                                                         "robust_negative": []}}}
        self.assertEqual(P.schedule_size(none, F.STAGE3), 6)
        self.assertEqual(P.schedule_size(one, F.STAGE3), 24)
        self.assertEqual(P.schedule_size(other_cell, F.STAGE3), 6)

    @unittest.skipUnless(F.real_router_available(), "needs the 0.2.0 live routers")
    def test_synthetic_ring_bucket_prediction(self):
        res = self.run_predict(arms=["A0", "A1", "A2", "A1_late_success",
                                     "A2_late0_all_decisions_eps1o10"],
                               config=_config(), draws=1)
        ring = ["tr_ring_01", "tr_ring_02", "ho_det_01", "ho_det_02"]

        def ys(arm):
            return [Fraction(res["p_y"][f"primary|4/1|{arm}|seq_00|{t}"]) for t in ring]
        self.assertEqual(ys("A0"), [0, 0, 0, 0])
        self.assertEqual(ys("A1"), [0, 0, 0, 0])
        self.assertEqual(ys("A2"), [0, 1, 1, 1])
        self.assertEqual(ys("A2_late0_all_decisions_eps1o10"), [0, 0, 0, 0])
        self.assertEqual(ys("A1_late_success"), [0, 1, 1, 1])

    def test_drop_diag_counterfactual_only_at_4u(self):
        cells = P.predict_cells(F.STAGE3)
        self.assertEqual([c for c in cells if c.endswith("-nodiag")], ["4/1-nodiag"])
        res = self.run_predict(cells=["4/1-nodiag"], arms=["A0"])
        self.assertTrue(res["p_y"])
        cat = {t.task_id: t.to_dict() for t in self.st.tasks()}
        for key in res["p_y"]:
            self.assertNotEqual(cat[key.split("|")[-1]]["split"], "diag_same_source")
            self.assertEqual(key.split("|")[1], "4/1-nodiag")



if __name__ == "__main__":
    unittest.main()
