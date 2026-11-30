"""Unit tests for rsi.resource: durations (CRN), cold/hot cache, cost estimates,
worker and verifier pools (T02 subscription semantics, T15 cold path) and the
resource meter (vectors are never summed across components or units)."""

import json
import unittest
from pathlib import Path

from rsi import schema as S
from rsi.resource import (RESOURCE_COMPONENTS, ColdHotCache, CostConfig, CostModel,
                          DurationModel, PhysicalLayout, ResourceMeter, Subscriber, VerifierPool,
                          WorkerPool, derive_seed, zmod_card)
from rsi.theorem import ActionSpec

MS = 1_000_000
REPO = Path(__file__).resolve().parents[1]


def stage1_costs():
    with open(REPO / "configs" / "stage1.json", encoding="utf-8") as fh:
        return json.load(fh)["costs"]


def spec(aid, est_ms, per_card2_ns=0):
    return ActionSpec(action_id=aid, kind="close", slots=(), lean_template=aid,
                      prior_rank={"*": 1}, est_cost_ns=est_ms * MS,
                      est_cost_per_card2_ns=per_card2_ns, forbidden=False, axioms=())


class DurationTests(unittest.TestCase):
    def test_common_random_numbers(self):
        a, b = DurationModel(23, 20), DurationModel(23, 20)
        for step in range(30):
            self.assertEqual(a.step_ns(8 * MS, "tr_affine_01", 2, step),
                             b.step_ns(8 * MS, "tr_affine_01", 2, step))

    def test_jitter_bounds_and_variation(self):
        d = DurationModel(23, 20)
        values = [d.step_ns(10 * MS, "t", 1, s) for s in range(40)]
        self.assertTrue(all(10 * MS <= v <= 12 * MS for v in values))
        self.assertGreater(len(set(values)), 1)
        self.assertTrue(all(isinstance(v, int) for v in values))

    def test_zero_jitter_is_exact(self):
        self.assertEqual(DurationModel(5, 0).step_ns(7 * MS, "t", 1, 0), 7 * MS)

    def test_seed_changes_noise(self):
        a = [DurationModel(23, 50).step_ns(MS, "t", 1, s) for s in range(20)]
        b = [DurationModel(223, 50).step_ns(MS, "t", 1, s) for s in range(20)]
        self.assertNotEqual(a, b)

    def test_derive_seed_matches_manifest(self):
        from rsi import manifest
        self.assertEqual(manifest.derive_seed(23, "t", 1, 2), derive_seed(23, "t", 1, 2))

    def test_derive_seed_is_63_bit(self):
        self.assertLess(derive_seed(1, "x"), 2 ** 63)


class CostTests(unittest.TestCase):
    def test_stage1_costs_load(self):
        c = CostConfig.from_config(stage1_costs())
        self.assertEqual(c.planning_for("A3", macros_visible=True),
                         c.planning_ns["A3"] + c.macro_match_ns)
        self.assertEqual(c.planning_for("A3", macros_visible=False), c.planning_ns["A3"])
        self.assertEqual(c.planning_for("A2", macros_visible=True), c.planning_ns["A2"])

    def test_cost_config_rejects_bad_values(self):
        base = stage1_costs()
        for bad in ({"jitter_pct": 1.5}, {"index_delay_ns": True}, {"verify_base_ns": -1},
                    {"jitter_pct": 101}):
            with self.assertRaises(S.SchemaError):
                CostConfig.from_config(dict(base, **bad))
        with self.assertRaises(S.SchemaError):
            CostConfig.from_config(dict(base, surprise=1))
        missing = dict(base)
        del missing["env_cold_ns"]
        with self.assertRaises(S.SchemaError):
            CostConfig.from_config(missing)

    def test_estimate_action_uses_zmod_card(self):
        cm = CostModel(CostConfig.from_config(stage1_costs()),
                       {"decide_close": spec("decide_close", 2, 2 * MS), "ring_close": spec("ring_close", 5)})
        self.assertEqual(zmod_card("theorem x : ∀ x : ZMod 13, x ^ 2 = 0"), 13)
        self.assertEqual(cm.estimate_action("decide_close", "∀ x : ZMod 13, x = x"),
                         2 * MS + 2 * MS * 169)
        self.assertEqual(cm.estimate_action("decide_close", "(a b : ℤ) : a = a"), 2 * MS)
        self.assertEqual(cm.estimate_action("ring_close", "∀ x : ZMod 13, x = x"), 5 * MS)

    def test_cold_path_never_replaced_by_local_cost(self):
        # T15: macro_cold 30 ms, hot 0, one step 1 ms.
        costs = CostConfig.from_config(dict(stage1_costs(), macro_cold_ns=30 * MS, macro_hot_ns=0))
        cm = CostModel(costs, {"s": spec("s", 1)})
        self.assertEqual(cm.estimate_dependency(1 * MS, cold_ns=30 * MS, hot_ns=0,
                                                dep_loaded=False), 31 * MS)
        self.assertEqual(cm.estimate_dependency(1 * MS, cold_ns=30 * MS, hot_ns=0,
                                                dep_loaded=True), 1 * MS)
        self.assertEqual(cm.estimate_macro(("s",), "", dep_loaded=False), 31 * MS)
        self.assertEqual(cm.estimate_macro(("s",), "", dep_loaded=True), 1 * MS)
        # The cheaper local step cost does not stand in for the cold load.
        self.assertGreater(cm.estimate_macro(("s",), "", dep_loaded=False), cm.estimate_action("s", ""))
        with self.assertRaises(KeyError):
            cm.estimate_action("unknown", "")


class CacheTests(unittest.TestCase):
    def test_cold_then_hot(self):
        c = ColdHotCache(PhysicalLayout.ON_DEMAND)
        self.assertEqual(c.load("mac-x", cold_ns=30 * MS, hot_ns=0), (30 * MS, "cold"))
        self.assertEqual(c.load("mac-x", cold_ns=30 * MS, hot_ns=0), (0, "hot"))
        self.assertTrue(c.is_loaded("mac-x"))
        self.assertEqual(c.stats()["cold_loads"], 1)
        self.assertEqual(c.stats()["hot_loads"], 1)

    def test_prefetch_only_in_prefetch_layout(self):
        on = ColdHotCache(PhysicalLayout.ON_DEMAND)
        self.assertEqual(on.prefetch(("env",), 30 * MS), 0)
        self.assertFalse(on.is_loaded("env"))
        pre = ColdHotCache(PhysicalLayout.PREFETCH_DEPS)
        self.assertEqual(pre.prefetch(("env",), 30 * MS), 30 * MS)
        self.assertEqual(pre.prefetch(("env",), 30 * MS), 0)
        self.assertEqual(pre.load("env", cold_ns=30 * MS, hot_ns=0), (0, "hot"))
        self.assertEqual(pre.stats()["prefetch_ns"], 30 * MS)
        self.assertEqual(pre.stats()["cold_ns"], 0)


class PoolTests(unittest.TestCase):
    def test_worker_pool(self):
        p = WorkerPool("prover", 1)
        self.assertTrue(p.free_at(0))
        self.assertEqual(p.occupy(0, 10), 10)
        self.assertFalse(p.free_at(5))
        with self.assertRaises(S.SchemaError):
            p.occupy(5, 1)
        p.release_early(5, 10)
        self.assertTrue(p.free_at(5))
        self.assertEqual(p.busy_ns, 5)
        two = WorkerPool("v", 2)
        two.occupy(0, 10)
        self.assertTrue(two.free_at(0))
        two.occupy(0, 4)
        self.assertFalse(two.free_at(3))
        self.assertEqual(two.free_count(4), 1)

    def test_t02_short_subscription_does_not_cancel_long_one(self):
        pool = VerifierPool(1)
        s5 = Subscriber("t", "att-s5", 5 * MS)
        s100 = Subscriber("t", "att-s100", 100 * MS)
        job = pool.submit("K", s5, now_ns=0, service_ns=12 * MS)
        self.assertIs(pool.submit("K", s100, now_ns=0, service_ns=12 * MS), job)  # shared job
        self.assertEqual([j.job_key for j in pool.start_ready(0)], ["K"])
        self.assertTrue(pool.unsubscribe("K", "att-s5", now_ns=5 * MS))
        self.assertFalse(job.cancelled)
        self.assertFalse(pool.unsubscribe("K", "att-s5", now_ns=5 * MS))
        done = pool.finish("K", 12 * MS)
        self.assertEqual(done.finished_ns, 12 * MS)
        self.assertEqual(done.subscribers, [s100])        # gets the verdict, timely
        self.assertEqual(done.unsubscribed, [s5])         # left at its own deadline
        self.assertLessEqual(done.finished_ns, s100.deadline_ns)
        self.assertGreater(done.finished_ns, s5.deadline_ns)

    def test_t02_cancel_when_last_subscriber_leaves(self):
        pool = VerifierPool(1, cancel_when_unsubscribed=True)
        s5 = Subscriber("t", "att-s5", 5 * MS)
        job = pool.submit("K", s5, now_ns=0, service_ns=12 * MS)
        pool.start_ready(0)
        self.assertTrue(pool.unsubscribe("K", "att-s5", now_ns=5 * MS))
        self.assertTrue(job.cancelled)
        self.assertEqual(job.cancelled_ns, 5 * MS)
        self.assertIsNone(pool.get("K"))
        self.assertTrue(pool.pool.free_at(5 * MS))       # slot freed at 5 ms
        with self.assertRaises(S.SchemaError):
            pool.finish("K", 12 * MS)

    def test_cancel_policy_keeps_job_while_others_remain(self):
        pool = VerifierPool(1, cancel_when_unsubscribed=True)
        pool.submit("K", Subscriber("t", "a", 5), now_ns=0, service_ns=12)
        pool.submit("K", Subscriber("t", "b", 100), now_ns=0, service_ns=12)
        pool.start_ready(0)
        pool.unsubscribe("K", "a", now_ns=5)
        self.assertFalse(pool.get("K").cancelled)
        self.assertEqual(pool.finish("K", 12).subscribers[0].attempt_id, "b")

    def test_gate_job_without_subscribers_runs(self):
        pool = VerifierPool(1, cancel_when_unsubscribed=True)
        pool.submit("gate:c:t", None, now_ns=0, service_ns=3)
        pool.start_ready(0)
        self.assertEqual(pool.finish("gate:c:t", 3).subscribers, [])

    def test_fifo_and_slots(self):
        pool = VerifierPool(1)
        pool.submit("b", None, now_ns=1, service_ns=5)
        pool.submit("a", None, now_ns=1, service_ns=5)
        pool.submit("c", None, now_ns=0, service_ns=5)
        self.assertEqual([j.job_key for j in pool.start_ready(1)], ["c"])
        self.assertEqual(pool.start_ready(2), [])
        pool.finish("c", 6)
        self.assertEqual([j.job_key for j in pool.start_ready(6)], ["a"])
        with self.assertRaises(S.SchemaError):
            pool.finish("a", 10)                          # wrong finish time


class MeterTests(unittest.TestCase):
    def test_vectors_are_never_summed(self):
        m = ResourceMeter()
        m.add("queued_ns", 5, seq_id="s", task_id="t1")
        m.add("cold_ns", 30, seq_id="s", task_id="t1")
        m.add("queued_ns", 7, seq_id="s", task_id="t2")
        m.add("storage_read_bytes", 1000, seq_id="s", task_id=None)
        totals = m.totals()
        self.assertEqual(set(totals), set(RESOURCE_COMPONENTS))
        self.assertEqual(totals["queued_ns"], 12)
        self.assertEqual(totals["cold_ns"], 30)
        self.assertEqual(totals["storage_read_bytes"], 1000)
        self.assertFalse(any("total" in k for k in totals))
        by_unit = m.totals_by_unit()
        self.assertEqual(set(by_unit), {"ns", "bytes"})
        self.assertNotIn("storage_read_bytes", by_unit["ns"])
        self.assertEqual(m.vector("s", "t1")["queued_ns"], 5)
        self.assertEqual(m.vector("s", "t1")["hot_ns"], 0)
        self.assertEqual(sorted(m.by_task()), [("s", "t1"), ("s", "t2")])

    def test_meter_rejects_bad_input(self):
        m = ResourceMeter()
        for comp, amount in (("gpu_ms", 1), ("queued_ns", 1.0), ("queued_ns", True),
                             ("queued_ns", -1), ("total_ns", 1)):
            with self.assertRaises(S.SchemaError):
                m.add(comp, amount, seq_id="s", task_id="t")


if __name__ == "__main__":
    unittest.main()
