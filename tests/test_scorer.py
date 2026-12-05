"""rsi.scorer: prompts of template menu-score/0.2.0, the scoring rule, the
score table and the two scorers (over the toy backend; no optional library)."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from rsi import scorer as SC
from rsi.grammar import grammar_from_config, point_options
from rsi.schema import SchemaError, Step
from rsi.theorem import FixtureStore, resolve_binding
from rsi.toy_backend import ToyBackend

REPO = Path(__file__).resolve().parents[1]
CONFIG = json.loads((REPO / "configs" / "stage3.json").read_text(encoding="utf-8"))
COSTS = {"per_call_ns": 2000000, "per_position_ns": 100000, "launch_ns_per_call": 50000,
         "prep_ns_per_token": 200, "select_ns_per_token": 100, "h2d_ns_per_byte": 1,
         "d2h_ns_per_byte": 1, "state_bytes_per_position": 65536, "weights_bytes": 1 << 30,
         "device_total_bytes": 1 << 32}
HIDDEN = ("goal_graph", "hidden", "Solution", "sorry", "reference")


class Clock:
    def __init__(self):
        self.t = 0

    def __call__(self):
        self.t += 1000
        return self.t


class Scorer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st = FixtureStore(REPO / "fixtures")
        cls.menu = cls.st.actions()
        cls.g = grammar_from_config(CONFIG["grammar"])

    def steps(self, task_id, actions):
        view = self.st.view_of(task_id)
        return [Step(action_id=a, binding=resolve_binding(self.menu.get(a), view)) for a in actions]

    def request(self, task_id, state, prefix_actions=()):
        return SC.make_request(self.st.spec(task_id), self.st.view_of(task_id), self.menu, self.g,
                               state, self.steps(task_id, prefix_actions))

    def points(self):
        out = []
        for t in self.st.tasks():
            out.append(self.request(t.task_id, "open"))
            if "inv_intro" in [o.action_id for o in out[-1].options]:
                out.append(self.request(t.task_id, "open_inv", ["inv_intro"]))
                out.append(self.request(t.task_id, "open_step", ["inv_intro", "inv_step"]))
        return out

    def test_prompt_has_no_task_id_split_family_source_or_hidden_text(self):
        for t in self.st.tasks():
            spec = self.st.spec(t.task_id)
            for state, prefix in (("open", ()), ("open_step", ("inv_intro", "inv_step"))):
                if prefix and "inv_intro" not in [o.action_id for o in
                                                  self.request(t.task_id, "open").options]:
                    continue
                seg = SC.task_segment(spec, state, self.steps(t.task_id, prefix), self.menu)
                for value in (t.task_id, t.source_group, t.family_id, t.template_group,
                              t.variant_group, t.operation_id, f"split {t.split}"):
                    self.assertNotIn(value, seg, (t.task_id, value))
                for word in HIDDEN:
                    self.assertNotIn(word, seg)
                self.assertIn("theorem rsi_check_target ", seg)
                self.assertTrue(seg.endswith("Next step:\n"))

    def test_prefix_section_only_for_nonempty_prefix(self):
        spec = self.st.spec("tr_affine_01")
        empty = SC.task_segment(spec, "open", [], self.menu)
        self.assertNotIn(SC.PREFIX_HEADER, empty)
        self.assertEqual(empty, f"theorem rsi_check_target {spec.statement_text}\nState: open\n"
                                "Next step:\n")
        pre = self.steps("tr_affine_01", ["inv_intro", "inv_step"])
        seg = SC.task_segment(spec, "open_step", pre, self.menu)
        self.assertIn(SC.PREFIX_HEADER + "\n" + self.menu.render_block(pre) + "\nNext step:\n", seg)
        self.assertEqual(SC.PREFIX_HEADER.split(), ["Proof", "so", "far:"])

    def test_option_text_is_added_lines_plus_line_feed(self):
        pre = self.steps("tr_affine_01", ["inv_intro"])
        step = self.steps("tr_affine_01", ["inv_step"])[0]
        added = SC.option_text(self.menu, pre, step)
        self.assertEqual(added, "  " + self.menu.render(step) + "\n")
        self.assertEqual(self.menu.render_block(pre) + "\n" + added,
                         self.menu.render_block(pre + [step]) + "\n")
        ring = self.steps("tr_ring_01", ["ring_close"])[0]
        self.assertEqual(SC.option_text(self.menu, [], ring), "ring\n")

    def test_request_id_content_derived_and_versioned(self):
        a = self.request("tr_ring_01", "open")
        self.assertEqual(a, self.request("tr_ring_01", "open"))
        self.assertNotEqual(a.request_id, self.request("tr_ring_02", "open").request_id)
        self.assertNotEqual(a.request_id, SC.request_id("tr_ring_01", "open", (),
                                                        "menu-score/0.3.0"))
        self.assertEqual([o.action_id for o in a.options],
                         [o.action_id for o in point_options(self.menu, self.g,
                                                             self.st.view_of("tr_ring_01"),
                                                             "open")[0]])
        b = self.request("tr_affine_01", "open_step", ["inv_intro", "inv_step"])
        self.assertNotEqual(b.request_id, self.request("tr_affine_01", "open").request_id)
        self.assertEqual(len(self.points()), 62)

    def test_ranking_ties_to_lower_position(self):
        tie = [[0x3F000000, 0x3F000000], [0x3F000000], [0xBF800000]]
        got = SC.score_fields(["a", "b", "c"], tie)
        self.assertEqual(got["ranking"], ("a", "b", "c"))
        self.assertEqual(got["margin"], "0/1")
        got2 = SC.score_fields(["a", "b"], [[0xBF800000], [0x3F000000]])
        self.assertEqual(got2["ranking"], ("b", "a"))
        self.assertEqual(got2["means"], ("-1/1", "1/2"))

    def _rows(self, scorer, points, pass_index=0):
        return [SC.table_row(p, scorer.score(p), pass_index=pass_index) for p in points]

    def test_table_scorer_returns_table_rows_and_latency(self):
        live = SC.LiveScorer(ToyBackend(COSTS), self.menu, self.st.spec, clock=Clock())
        live.start()
        pts = self.points()[:5]
        table = SC.WTable(self._rows(live, pts), model_digest="m" * 4)
        ts = SC.TableScorer(table, lambda req: 320_000_000)
        for p in pts:
            s = ts.score(p)
            row = table.lookup(p.request_id)
            self.assertEqual((s.ranking, s.means, s.bits_sha256, s.service_ns, s.table_match),
                             (row.ranking, row.means, row.bits_sha256, 320_000_000, True))
        with self.assertRaises(SchemaError):
            ts.score(self.request("ho_det_01", "open"))
        self.assertEqual(ts.record()["model_record_digest"], "m" * 4)

    def test_live_scorer_flags_table_mismatch(self):
        pts = self.points()[:4]
        first = SC.LiveScorer(ToyBackend(COSTS), self.menu, self.st.spec, clock=Clock())
        first.start()
        rows = self._rows(first, pts)
        good = SC.WTable(rows, model_digest="x")
        bad_rows = [dataclasses.replace(rows[0], bits_sha256=("0" * 64,) + rows[0].bits_sha256[1:])] \
            + rows[1:]
        bad = SC.WTable(bad_rows, model_digest="x")
        for table, want in ((good, [True] * 4), (bad, [False, True, True, True])):
            live = SC.LiveScorer(ToyBackend(COSTS), self.menu, self.st.spec, table=table,
                                 clock=Clock())
            live.start()
            self.assertEqual([live.score(p).table_match for p in pts], want)
            live.reset()
        self.assertIsNone(first.score(pts[0]).table_match)
        rec = first.record()
        self.assertEqual((rec["template"], rec["scoring_rule"], rec["sampling"]),
                         (SC.TEMPLATE, SC.SCORING_RULE, None))
        self.assertNotIn("path", json.dumps(rec))

    def test_w_table_digest_excludes_latency(self):
        live = SC.LiveScorer(ToyBackend(COSTS), self.menu, self.st.spec, clock=Clock())
        live.start()
        pts = self.points()[:3]
        rows = self._rows(live, pts) + self._rows(live, pts, pass_index=1)
        slow = [dataclasses.replace(r, latency_ns=r.latency_ns + 7) for r in rows]
        self.assertEqual(SC.WTable(rows, model_digest="d").digest(),
                         SC.WTable(slow, model_digest="d").digest())
        self.assertNotEqual(SC.WTable(rows, model_digest="d").digest(),
                            SC.WTable(rows, model_digest="e").digest())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.json"
            digest = SC.write_w_table(path, rows, model_digest="d")
            back = SC.read_w_table(path)
            self.assertEqual((back.digest(), back.rows), (digest, tuple(rows)))
            raw = path.read_bytes()
            self.assertTrue(raw.endswith(b"\n") and b"\r" not in raw)


if __name__ == "__main__":
    unittest.main()
