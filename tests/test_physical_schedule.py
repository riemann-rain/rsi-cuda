"""Block order, pace and release times of the physical protocol. Pure
functions of the config; the clock values below are made-up integers."""

import copy
import unittest
from collections import Counter, defaultdict
from fractions import Fraction

from rsi import physical as P
from tests.physical_fakes import CONFIG, tiny_workload

SEQUENCES = ["seq_00", "seq_01", "seq_02", "seq_03"]


def neighbour_pairs(rows):
    return Counter((r[i], r[i + 1]) for r in rows for i in range(len(r) - 1))


def units(schedule):
    out = defaultdict(list)
    for b in schedule["blocks"]:
        out[(b["regime"], b["cycle"], b["seq_id"])].append(b)
    return out


def rows_of(blocks):
    rows = defaultdict(dict)
    for b in blocks:
        rows[b["row"]][b["position"]] = b["cell"]
    return [[rows[r][p] for p in sorted(rows[r])] for r in sorted(rows)]


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = P.load_physical_config(CONFIG)

    def with_seed(self, seed):
        cfg = copy.deepcopy(self.cfg)
        cfg["schedule"]["seed"] = seed
        return cfg

    def test_williams_square_properties(self):
        for n in range(2, 6):
            sq = P.williams_square(n)
            self.assertEqual(sq[0][:3], [0, 1, n - 1][:min(3, n)] if n > 2 else [0, 1])
            for row in sq:
                self.assertEqual(sorted(row), list(range(n)))
            for col in zip(*sq):
                self.assertEqual(sorted(col), list(range(n)))
            mean_pos = {s: Fraction(sum(row.index(s) for row in sq), n) for s in range(n)}
            self.assertEqual(len(set(mean_pos.values())), 1)
            pairs = neighbour_pairs(sq)
            if n % 2 == 0:
                self.assertEqual(set(pairs.values()), {1})
                self.assertEqual(len(pairs), n * (n - 1))
            else:
                both = pairs + neighbour_pairs([list(reversed(r)) for r in sq])
                self.assertEqual(set(both.values()), {2})
                self.assertEqual(len(both), n * (n - 1))

    def test_schedule_is_seeded_and_balanced(self):
        a = P.build_schedule(self.cfg, SEQUENCES)
        self.assertEqual(a, P.build_schedule(self.cfg, SEQUENCES))
        self.assertEqual(a["schedule_digest"], P.schedule_digest(a))
        self.assertIsNone(a["pace"])
        self.assertEqual(Counter(b["regime"] for b in a["blocks"]),
                         {"asap": 128, "paced": 72})
        self.assertEqual([b["block_no"] for b in a["blocks"]], list(range(200)))
        for regime in ("asap", "paced"):
            self.assertIn("on_demand-twin", a["regimes"][regime]["cells"])
        for (regime, _, _), blocks in units(a).items():
            cells = self.cfg["cells"][regime]
            n = len(cells)
            self.assertEqual(len(blocks), n * n)
            rows = rows_of(blocks)
            for row in rows:
                self.assertEqual(sorted(row), sorted(cells))
            for col in zip(*rows):
                self.assertEqual(sorted(col), sorted(cells))
        others = {P.build_schedule(self.with_seed(s), SEQUENCES)["schedule_digest"]
                  for s in range(5)}
        self.assertGreater(len(others), 1)

    def test_only_balanced_orders_can_be_drawn(self):
        for seed in range(25):
            sched = P.build_schedule(self.with_seed(seed), SEQUENCES)
            by_unit = units(sched)
            for (regime, cycle, seq), blocks in by_unit.items():
                rows = rows_of(blocks)
                n = len(rows)
                for col in zip(*rows):
                    self.assertEqual(len(set(col)), n)
                pairs = neighbour_pairs(rows)
                if n % 2 == 0:
                    self.assertEqual(set(pairs.values()), {1}, (seed, regime, seq))
                elif cycle % 2 == 0 and (regime, cycle + 1, seq) in by_unit:
                    pairs += neighbour_pairs(rows_of(by_unit[(regime, cycle + 1, seq)]))
                    self.assertEqual(set(pairs.values()), {2}, (seed, regime, seq))
                    self.assertEqual(len(pairs), n * (n - 1))

    def test_smoke_and_layout_overrides(self):
        smoke = P.build_schedule(self.cfg, SEQUENCES, smoke=True)
        self.assertEqual(set(smoke["regimes"]), {"asap"})
        self.assertEqual(smoke["regimes"]["asap"]["cycles"], 1)
        self.assertEqual(len(smoke["blocks"]), 4 * 16)
        cells = P.session_cells(self.cfg, ["on_demand", "prefetch_deps"])
        self.assertEqual(cells["asap"], ["on_demand", "on_demand-twin", "prefetch_deps"])
        narrow = P.build_schedule(self.cfg, SEQUENCES, cells=cells)
        self.assertEqual(Counter(b["regime"] for b in narrow["blocks"]),
                         {"asap": 72, "paced": 72})
        self.assertNotIn("recompute", {b["cell"] for b in narrow["blocks"]})
        self.assertEqual(P.session_cells(self.cfg, ["recompute"])["paced"], [])

    def test_pace_parameters_are_exact(self):
        pace = P.pace_parameters(self.cfg, pilot_path_ns=1000, n_requests=7,
                                 logical_span_ns=3000)
        # scale = 1000 / (1/2 * 3000); lead = 4 * ceil(1000 / 7)
        self.assertEqual(pace["scale"], "2/3")
        self.assertEqual(pace["lead_ns"], 4 * 143)
        self.assertEqual((pace["target_load"], pace["lead_requests"]), ("1/2", 4))
        for value in pace.values():
            self.assertNotIsInstance(value, float)

    def test_release_times_follow_logged_order(self):
        w = tiny_workload()
        pace = P.pace_parameters(self.cfg, pilot_path_ns=1000, n_requests=6,
                                 logical_span_ns=18000)
        scale, lead = Fraction(pace["scale"]), pace["lead_ns"]
        for seq in ("seq_a", "seq_b"):
            items = w.items(seq)
            rel = P.release_times(items, pace)
            self.assertEqual(len(rel), len(items))
            self.assertEqual(rel, sorted(rel))
            self.assertEqual(rel[0], 0)                     # sequence_start
            first = next(i.logical_ns for i in items if i.kind == "request")
            for k, item in enumerate(items):
                if item.kind == "request":
                    self.assertEqual(rel[k], lead + int(scale * (item.logical_ns - first)))
                else:
                    nxt = next(j for j in range(k, len(items)) if items[j].kind == "request")
                    self.assertLessEqual(rel[k], rel[nxt])


if __name__ == "__main__":
    unittest.main()
