"""Tests for rsi.executor on the toy engine: the three layouts run the same
passes and return the same bit patterns, a chunk has the declared shape and
an exact partition, the dependency store is accounted for, and planted state
faults change bit patterns. Every number here is a modelled cost on the fake
clock of the toy engine (simulated); nothing is measured."""

import dataclasses
import unittest
from fractions import Fraction

from rsi import schema as S
from rsi.backend import ChunkResult, DecisionInput, DependencyInput, ExecutionError
from rsi.executor import (STAT_KEYS, LayoutExecutor, bits_to_value, dependency_inputs,
                          max_abs_difference, reference_bits, self_test_report)
from rsi.resource import LAYOUT_TABLE, PHYSICAL_COMPONENTS, layout_named
from rsi.toy_backend import ID_BYTES, VALUE_BYTES, ToyEngine
from tests.executor_faults import (FAULTS, Workload, decision_bits, faulty_factory, key_of,
                                   run_block)

COSTS = {"per_call_ns": 2000000, "per_position_ns": 100000, "launch_ns_per_call": 50000,
         "prep_ns_per_token": 200, "select_ns_per_token": 100, "h2d_ns_per_byte": 1,
         "d2h_ns_per_byte": 1, "state_bytes_per_position": 65536, "weights_bytes": 1 << 30,
         "device_total_bytes": 1 << 32}
TIME_COSTS = ("per_call_ns", "per_position_ns", "launch_ns_per_call", "prep_ns_per_token",
              "select_ns_per_token", "h2d_ns_per_byte", "d2h_ns_per_byte")
WORK = Workload()


def run_layout(name, *, cls=LayoutExecutor, costs=COSTS, workload=WORK):
    """Both sequences, one block each, on one new engine. Returns
    ({seq_id: results}, executor, engine)."""
    engine = ToyEngine(costs)
    executor = cls(engine, layout_named(name), workload.deps)
    return ({seq_id: run_block(executor, items) for seq_id, items in workload.sequences.items()},
            executor, engine)


def all_bits(blocks):
    out = {}
    for results in blocks.values():
        out.update(decision_bits(results))
    return out


def service(result):
    return result.end_ns - result.start_ns


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {name: run_layout(name) for name in LAYOUT_TABLE}
        cls.reference = {r.request_id: reference_bits(ToyEngine(COSTS), r, WORK.deps)
                         for r in WORK.requests()}

    def test_bits_identical_across_layouts(self):
        bits = {name: all_bits(blocks) for name, (blocks, _, _) in self.runs.items()}
        self.assertEqual(len(bits["recompute"]), len(WORK.requests()))
        self.assertGreater(len(bits["recompute"]), 8)
        self.assertEqual(bits["recompute"], bits["on_demand"])
        self.assertEqual(bits["on_demand"], bits["prefetch_deps"])
        # the same values as one pass per candidate over the whole input
        self.assertEqual(bits["recompute"], self.reference)
        for request in WORK.requests():
            rows = bits["recompute"][request.request_id]
            self.assertEqual([len(row) for row in rows], [len(c) for c in request.candidate_ids])
            for row in rows:
                for pattern in row:
                    value = bits_to_value(pattern)
                    self.assertIsInstance(value, Fraction)
                    self.assertLess(value, 0)
        # the values depend on the task and on the library
        self.assertEqual(len({bits["recompute"][r.request_id] for r in WORK.requests()}),
                         len(WORK.requests()))

    def test_chunk_partition_is_exact(self):
        for name, (blocks, _, _) in self.runs.items():
            for results in blocks.values():
                previous_end = 0
                for r in results:
                    self.assertEqual(r.pre_sync_ns + r.prep_ns + r.launch_ns + r.wait_ns,
                                     r.end_ns - r.start_ns, (name, r.request_id))
                    for part in (r.pre_sync_ns, r.prep_ns, r.launch_ns, r.wait_ns):
                        self.assertGreaterEqual(part, 0)
                    self.assertGreaterEqual(r.start_ns, previous_end)
                    previous_end = r.end_ns
                    self.assertGreaterEqual(r.device_span_ns, r.dep_span_ns)

    def test_one_transfer_each_way_per_decision(self):
        env_ids = len(WORK.deps[WORK.env_key].ids)
        for name, (blocks, _, _) in self.runs.items():
            for results in blocks.values():
                for r in results:
                    if r.kind == "decision":
                        self.assertEqual((r.h2d_calls, r.d2h_calls), (1, 1), name)
                    else:
                        self.assertEqual((r.h2d_calls, r.d2h_calls, r.d2h_bytes), (1, 0, 0), name)
                        self.assertEqual(r.logprob_bits, ())
        # the transfer carries only the ids of the passes that run
        by_id = {r.request_id: r for r in WORK.requests()}
        for name, (blocks, _, _) in self.runs.items():
            for r in blocks["seq_a"]:
                if r.kind != "decision":
                    continue
                request = by_id[r.request_id]
                own = len(request.task_ids) + sum(len(c) for c in request.candidate_ids)
                cold = sum(len(WORK.deps[key].ids)
                           for (kind, load), key in zip(r.deps, (request.env_key, request.lib_key))
                           if load == "cold")
                self.assertEqual(r.h2d_bytes, ID_BYTES * (own + cold), (name, r.request_id))
                self.assertEqual(r.d2h_bytes,
                                 VALUE_BYTES * sum(len(c) for c in request.candidate_ids))
                self.assertEqual(r.forward_calls,
                                 1 + sum(1 for _, load in r.deps if load == "cold")
                                 + sum(1 for c in request.candidate_ids if len(c) > 1))
        first = self.runs["recompute"][0]["seq_a"][0]
        self.assertGreater(first.h2d_bytes, ID_BYTES * env_ids)

    def test_cold_and_hot_accounting(self):
        cold, hot, pre = ("env", "cold"), ("env", "hot"), ("env", "prefetch")
        n = len(WORK.requests("seq_b"))
        blocks, executor, _ = self.runs["recompute"]
        for results in blocks.values():
            self.assertEqual({r.deps for r in results}, {(cold, ("lib", "cold"))})
        self.assertEqual(executor.stats(), dict(dict.fromkeys(STAT_KEYS, 0), cold_loads=2 * n))
        self.assertEqual(executor.retained_keys(), ())
        # on_demand: one cold load per dependency per block, every other use is hot
        blocks, executor, _ = self.runs["on_demand"]
        for results in blocks.values():
            loads = [r.deps for r in results]
            self.assertEqual(loads[0], (cold, ("lib", "cold")))
            self.assertEqual(loads.count((hot, ("lib", "cold"))), 1)       # the library change
            self.assertEqual(loads.count((hot, ("lib", "hot"))), n - 2)
            self.assertEqual(sum(r.kind == "prefetch" for r in results), 0)
        self.assertEqual(executor.stats(), dict(dict.fromkeys(STAT_KEYS, 0), cold_loads=3,
                                                hot_loads=2 * n - 3, evictions=1))
        # prefetch_deps: nothing is cold on the path; the event positions take
        # the prefetched states
        blocks, executor, _ = self.runs["prefetch_deps"]
        for seq_id, results in blocks.items():
            self.assertEqual([r.kind for r in results if r.kind != "decision"], ["prefetch"] * 2)
            starts = [i for i, r in enumerate(results) if r.kind == "prefetch"]
            self.assertEqual(results[starts[0]].deps, (pre, ("lib", "prefetch")))
            self.assertEqual(results[starts[1]].deps, (hot, ("lib", "prefetch")))
            self.assertEqual(results[starts[0] + 1].deps, (pre, ("lib", "prefetch")))
            self.assertEqual(results[starts[1] + 1].deps, (hot, ("lib", "prefetch")))
            for r in results:
                self.assertNotIn("cold", [load for _, load in r.deps], seq_id)
        self.assertEqual(executor.stats(), dict(dict.fromkeys(STAT_KEYS, 0), hot_loads=2 * n,
                                                prefetch_loads=3, prefetch_used=3, evictions=1))
        for _, executor, _ in self.runs.values():
            stats = executor.stats()
            self.assertEqual(tuple(stats), STAT_KEYS)
            self.assertEqual(stats["prefetch_loads"],
                             stats["prefetch_used"] + stats["prefetch_wasted"])

    def test_work_is_relocated_not_removed(self):
        on_demand, prefetch = self.runs["on_demand"][0], self.runs["prefetch_deps"][0]
        for seq_id in WORK.sequences:
            a, b = on_demand[seq_id], prefetch[seq_id]
            path_a = sum(service(r) for r in a if r.kind == "decision")
            path_b = sum(service(r) for r in b if r.kind == "decision")
            off_b = sum(service(r) for r in b if r.kind == "prefetch")
            self.assertGreater(off_b, 0)
            self.assertEqual(sum(service(r) for r in a), path_b + off_b)     # equal total work
            self.assertEqual(path_b, path_a - off_b)                          # moved off the path
            for name in ("h2d_bytes", "d2h_bytes", "forward_calls", "positions"):
                self.assertEqual(sum(getattr(r, name) for r in a),
                                 sum(getattr(r, name) for r in b), name)
            # recompute does more work: the dependency passes run in every decision
            c = self.runs["recompute"][0][seq_id]
            self.assertGreater(sum(service(r) for r in c), sum(service(r) for r in a))
            self.assertGreater(sum(r.positions for r in c), sum(r.positions for r in a))

    def test_result_carries_no_text(self):
        ids = {r.request_id for r in WORK.requests()}
        vocabulary = set(S.CHUNK_KINDS) | set(S.DEPENDENCY_KINDS) | set(S.DEPENDENCY_LOADS)

        def plain(value, name):
            if isinstance(value, tuple):
                return all(plain(v, name) for v in value)
            if isinstance(value, str):
                return value in (ids if name == "request_id" else vocabulary)
            return value is None or (isinstance(value, int) and not isinstance(value, bool))

        seen = set()
        for blocks, _, _ in self.runs.values():
            for results in blocks.values():
                for r in results:
                    self.assertIsInstance(r, ChunkResult)
                    seen.add(r.kind)
                    for field in dataclasses.fields(r):
                        self.assertTrue(plain(getattr(r, field.name), field.name), field.name)
                    self.assertEqual(r.request_id is not None, r.kind == "decision")
                    for name, unit in PHYSICAL_COMPONENTS.items():
                        if unit != "ns":
                            self.assertGreaterEqual(getattr(r, name), 0)
        self.assertEqual(seen, {"decision", "prefetch"})


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = ToyEngine(COSTS)

    def executor(self, name, cls=LayoutExecutor):
        return cls(self.engine, layout_named(name), WORK.deps)

    def test_reset_and_eviction(self):
        for name in ("on_demand", "prefetch_deps"):
            executor = self.executor(name)
            executor.reset()
            held = []
            for item in WORK.sequences["seq_a"]:
                if item[0] == "request":
                    result = executor.decide(item[1])
                elif name == "prefetch_deps":
                    result = executor.prefetch(item[2])
                else:
                    continue
                held.append(executor.retained_keys())
                self.assertLessEqual(len(held[-1]), 2)
                self.assertEqual(result.state_bytes,
                                 sum(self.engine.state_bytes(s) for s in executor.retained_states()))
            self.assertEqual(held[0], (WORK.env_key, WORK.lib_keys[0]))
            self.assertEqual(held[-1], (WORK.env_key, WORK.lib_keys[1]))      # the old one is gone
            self.assertEqual(executor.stats()["evictions"], 1)
            executor.reset()
            self.assertEqual(executor.retained_keys(), ())
            self.assertEqual(executor.retained_states(), ())
            self.assertEqual(executor.stats(), dict.fromkeys(STAT_KEYS, 0))

    def test_release_drops_states_and_keeps_counts(self):
        executor = self.executor("on_demand")
        executor.reset()
        executor.decide(WORK.sequences["seq_a"][1][1])
        stats = executor.stats()
        self.assertNotEqual(executor.retained_keys(), ())
        executor.release()
        self.assertEqual((executor.retained_keys(), executor.retained_states()), ((), ()))
        self.assertEqual(executor.stats(), stats)
        executor = self.executor("recompute")
        self.assertEqual(executor.decide(WORK.requests()[0]).state_bytes, 0)
        self.assertEqual(executor.retained_keys(), ())

    def test_prefetch_refused_without_the_switch(self):
        for name in ("recompute", "on_demand"):
            executor = self.executor(name)
            before = self.engine.counters()
            with self.assertRaises(S.SchemaError):
                executor.prefetch((WORK.env_key, WORK.lib_keys[0]))
            self.assertEqual(self.engine.counters(), before)
            self.assertEqual(self.engine.now_ns(), 0)
        executor = self.executor("prefetch_deps")
        for bad in (("unknown",), (WORK.lib_keys[0], WORK.lib_keys[1])):
            with self.assertRaises(S.SchemaError):
                executor.prefetch(bad)
        with self.assertRaises(S.SchemaError):
            LayoutExecutor(self.engine, "on_demand", WORK.deps)

    def test_retained_state_is_never_written(self):
        for name in ("on_demand", "prefetch_deps"):
            executor = self.executor(name)
            executor.reset()
            seen = {}                    # id(state) -> (state, digest when first retained)
            for item in WORK.sequences["seq_a"] + WORK.sequences["seq_b"][1:]:
                if item[0] == "request":
                    executor.decide(item[1])
                    executor.sentinel(item[1])
                elif name == "prefetch_deps":
                    executor.prefetch(item[2])
                for state in executor.retained_states():
                    seen.setdefault(id(state), (state, self.engine.state_digest(state)))
            self.assertGreaterEqual(len(seen), 4)        # env and three libraries
            for state, digest in seen.values():
                self.assertEqual(self.engine.state_digest(state), digest)
            positions = sorted(self.engine.state_positions(state) for state, _ in seen.values())
            self.assertEqual(positions[0], len(WORK.deps[WORK.env_key].ids))

    def test_stale_prefetch_is_charged_twice(self):
        executor = self.executor("prefetch_deps")
        executor.reset()
        first = executor.prefetch((WORK.env_key, WORK.lib_keys[0]))
        other = [r for r in WORK.requests() if r.lib_key == WORK.lib_keys[1]][0]
        result = executor.decide(other)
        self.assertEqual(result.deps, (("env", "prefetch"), ("lib", "cold")))
        stats = executor.stats()
        self.assertEqual((stats["prefetch_stale"], stats["cold_loads"], stats["prefetch_loads"],
                          stats["prefetch_used"], stats["prefetch_wasted"], stats["evictions"]),
                         (1, 1, 2, 1, 1, 1))
        # both costs are there: the prefetch ran its two passes, and the
        # decision ran the library pass again on the path
        self.assertEqual(first.forward_calls, 2)
        candidates = sum(1 for c in other.candidate_ids if len(c) > 1)
        self.assertEqual(result.forward_calls, 2 + candidates)
        clean = ToyEngine(COSTS)
        self.assertEqual(result.logprob_bits, reference_bits(clean, other, WORK.deps))
        # a prefetch for a key that is at hand computes nothing
        again = executor.prefetch((WORK.env_key, WORK.lib_keys[1]))
        self.assertEqual((again.h2d_calls, again.forward_calls, again.positions), (0, 0, 0))
        self.assertEqual(again.deps, (("env", "hot"), ("lib", "hot")))
        self.assertEqual(executor.stats(), stats)

    def test_sentinel_leaves_the_store_untouched(self):
        probe = WORK.requests()[1]
        for name in LAYOUT_TABLE:
            executor = self.executor(name)
            executor.reset()
            first = WORK.sequences["seq_a"][1][1]
            decided = executor.decide(first)
            keys, states, stats = (executor.retained_keys(), executor.retained_states(),
                                   executor.stats())
            sentinel = executor.sentinel(probe)
            self.assertEqual(executor.retained_keys(), keys)
            self.assertEqual([id(s) for s in executor.retained_states()], [id(s) for s in states])
            self.assertEqual(executor.stats(), stats)
            self.assertEqual((sentinel.kind, sentinel.request_id), ("sentinel", None))
            self.assertEqual(sentinel.deps, (("env", "cold"), ("lib", "cold")))
            self.assertEqual(sentinel.state_bytes, decided.state_bytes)
            self.assertEqual(sentinel.logprob_bits, executor.decide(probe).logprob_bits)
            self.assertEqual(executor.sentinel(first).logprob_bits, decided.logprob_bits)

    def test_host_object_on_the_device_raises(self):
        engine = self.engine
        host = engine.host_ids((1, 2, 3))
        dev = engine.h2d(host)
        state, last = engine.extend(engine.empty_state(), dev, want_last=True)
        values = engine.score(state, last, engine.view(dev, 0, 2))
        calls = (lambda: engine.extend(engine.empty_state(), host, want_last=False),
                 lambda: engine.extend(engine.empty_state(), (1, 2, 3), want_last=False),
                 lambda: engine.extend(host, dev, want_last=False),
                 lambda: engine.score(state, last, host),
                 lambda: engine.score(state, state, dev),
                 lambda: engine.score(last, last, dev),
                 lambda: engine.reference(host, dev),
                 lambda: engine.view(host, 0, 1),
                 lambda: engine.view(dev, 2, 5),
                 lambda: engine.h2d(dev),
                 lambda: engine.h2d([1, 2, 3]),
                 lambda: engine.join([values, (1, 2)]),
                 lambda: engine.d2h_bits((1, 2)),
                 lambda: engine.d2h_bits(dev),
                 lambda: engine.state_digest(dev))
        for call in calls:
            with self.assertRaises(ExecutionError) as caught:
                call()
            self.assertEqual((caught.exception.code, str(caught.exception)),
                             ("state_fault", "state_fault"))
        self.assertEqual(len(engine.d2h_bits(values)), 2)
        # a request the workload cannot serve is refused before anything runs
        executor = self.executor("on_demand")
        request = WORK.requests()[0]
        for bad in (dataclasses.replace(request, env_key="unknown"),
                    dataclasses.replace(request, lib_key=WORK.env_key),
                    dataclasses.replace(request, env_key=request.lib_key),
                    dataclasses.replace(request, task_ids=()),
                    dataclasses.replace(request, candidate_ids=()),
                    dataclasses.replace(request, candidate_ids=((1,), ()))):
            before = engine.counters()
            with self.assertRaises(S.SchemaError):
                executor.decide(bad)
            self.assertEqual(engine.counters(), before)
        with self.assertRaises(S.SchemaError):
            dependency_inputs(WORK.deps, WORK.lib_keys[0], WORK.lib_keys[1])


class FaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clean = {name: all_bits(run_layout(name)[0]) for name in LAYOUT_TABLE}

    def test_planted_state_faults_change_bits(self):
        self.assertEqual(len(FAULTS), 4)
        for fault, faulty in FAULTS.items():
            self.assertTrue(issubclass(faulty, LayoutExecutor) and faulty is not LayoutExecutor)
            for name in ("on_demand", "prefetch_deps"):
                bits = all_bits(run_layout(name, cls=faulty)[0])
                self.assertEqual(set(bits), set(self.clean[name]))
                changed = [key for key in bits if bits[key] != self.clean[name][key]]
                self.assertTrue(changed, (fault, name))
                self.assertTrue(all(len(a) == len(b) for key in bits
                                    for a, b in zip(bits[key], self.clean[name][key])), fault)
        # which requests a fault reaches
        requests = WORK.requests()
        changed = {fault: {key for key, value in all_bits(run_layout("on_demand", cls=faulty)[0]
                                                         ).items()
                           if value != self.clean["on_demand"][key]}
                   for fault, faulty in FAULTS.items()}
        self.assertEqual(changed["candidate_state_not_renewed"],
                         {r.request_id for r in requests if len(r.candidate_ids) > 1})
        self.assertEqual(changed["positions_shifted"], {r.request_id for r in requests})
        self.assertEqual(changed["library_keyed_by_index"],
                         {r.request_id for r in WORK.requests("seq_b")
                          if r.lib_key == WORK.lib_keys[2]})
        self.assertEqual(changed["previous_task_state_reused"],
                         {r.request_id for r in requests[1:]})
        # without retained states the library fault has nothing to file
        self.assertEqual(all_bits(run_layout("recompute", cls=FAULTS["library_keyed_by_index"])[0]),
                         self.clean["recompute"])

    def test_faulty_factory_plants_one_cell(self):
        engine = ToyEngine(COSTS)
        layout = layout_named("prefetch_deps")
        for fault, faulty in FAULTS.items():
            build = faulty_factory(fault, "prefetch_deps")
            self.assertIs(type(build(engine, layout, "prefetch_deps", WORK.deps)), faulty)
            self.assertIs(type(build(engine, layout_named("on_demand"), "on_demand-twin",
                                     WORK.deps)), LayoutExecutor)
        with self.assertRaises(KeyError):
            faulty_factory("no_such_fault", "on_demand")

    def test_speed_does_not_change_bits(self):
        fast = dict(COSTS)
        slow = dict(COSTS, **{name: COSTS[name] * 10 for name in TIME_COSTS})
        for name in LAYOUT_TABLE:
            blocks_fast = run_layout(name, costs=fast)[0]
            blocks_slow = run_layout(name, costs=slow)[0]
            self.assertEqual(all_bits(blocks_slow), self.clean[name])
            for seq_id in WORK.sequences:
                for a, b in zip(blocks_fast[seq_id], blocks_slow[seq_id]):
                    self.assertEqual(service(b), 10 * service(a))
                    self.assertEqual((b.deps, b.forward_calls, b.positions, b.h2d_bytes,
                                      b.state_bytes),
                                     (a.deps, a.forward_calls, a.positions, a.h2d_bytes,
                                      a.state_bytes))


class SelfTestReportTests(unittest.TestCase):
    def test_report_on_the_toy_engine(self):
        probe = WORK.requests()[1]
        report = self_test_report(ToyEngine(COSTS), probe, WORK.deps)
        self.assertEqual(report, {
            "candidates": len(probe.candidate_ids),
            "tokens": sum(len(c) for c in probe.candidate_ids),
            "prompt_positions": len(WORK.deps[probe.env_key].ids)
            + len(WORK.deps[probe.lib_key].ids) + len(probe.task_ids),
            "retained_unchanged": True, "order_independent": True, "chunk_equal": True,
            "reference_equal": True, "finite": True, "max_abs_diff": "0/1"})

    def test_bit_pattern_values(self):
        self.assertEqual(bits_to_value(0xBF800000), Fraction(-1))
        self.assertEqual(bits_to_value(0x3E000000), Fraction(1, 8))
        self.assertEqual(bits_to_value(0), Fraction(0))
        for bad in (0x7F800000, 0xFF800000, 0x7FC00000, -1, 1 << 32, True, 1.0, "1", None):
            self.assertIsNone(bits_to_value(bad))
        self.assertEqual(max_abs_difference(((0xBF800000,), (0,)), ((0xBF000000,), (0,))),
                         Fraction(1, 2))
        self.assertEqual(max_abs_difference((), ()), Fraction(0))
        self.assertIsNone(max_abs_difference(((0,),), ((0, 0),)))
        self.assertIsNone(max_abs_difference(((0,),), ((0x7FC00000,),)))
        self.assertEqual(key_of((1, 2)), key_of([1, 2]))
        dep = DependencyInput("k", "env", None, (1,))
        self.assertIsInstance(dep, DependencyInput)
        self.assertIsInstance(WORK.requests()[0], DecisionInput)


if __name__ == "__main__":
    unittest.main()
