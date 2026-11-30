"""Tests for rsi.toy_backend: the toy engine on its fake clock and the toy
backend. Every number in this file is a modelled cost (simulated); no model
and no device runs."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import schema as S
from rsi.backend import BackendUnavailable, ExecutionError, make_backend
from rsi.executor import LayoutExecutor, reference_bits
from rsi.modelpin import make_pin, write_pin
from rsi.resource import MEMORY_KEYS, PHYSICAL_COMPONENTS, layout_named
from rsi.toy_backend import (ID_BYTES, TOY_COST_KEYS, TOY_ENCODER, TOY_VERSION, VALUE_BYTES,
                             ToyBackend, ToyEngine, check_costs)
from tests.executor_faults import Workload, decision_bits, run_block
from tests.test_modelpin import make_model_dir

REPO = Path(__file__).resolve().parents[1]
COSTS = {"per_call_ns": 2000000, "per_position_ns": 100000, "launch_ns_per_call": 50000,
         "prep_ns_per_token": 200, "select_ns_per_token": 100, "h2d_ns_per_byte": 1,
         "d2h_ns_per_byte": 1, "state_bytes_per_position": 65536, "weights_bytes": 1 << 30,
         "device_total_bytes": 1 << 32}
EXECUTION = {"dtype": "float16", "attention": "sdpa_math", "deterministic": "warn",
             "candidate_mode": "single", "weights_mmap": False, "num_threads": 1,
             "device_index": 0, "selftest_tolerance": "1/4"}
BUDGET = {"device_fraction_of_free": "3/4", "min_cap_over_weights": "5/4",
          "min_free_bytes": 1 << 28}
OPTIONAL = ("torch", "transformers", "tokenizers", "safetensors", "huggingface_hub")
WORK = Workload()


def factory_arguments(**over):
    arguments = dict(execution=EXECUTION, budget=BUDGET, toy=COSTS, repo_root=REPO)
    arguments.update(over)
    return arguments


class ToyEngineTests(unittest.TestCase):
    def test_two_instances_agree(self):
        runs = []
        for _ in range(2):
            engine = ToyEngine(COSTS)
            executor = LayoutExecutor(engine, layout_named("prefetch_deps"), WORK.deps)
            results = [run_block(executor, items) for items in WORK.sequences.values()]
            runs.append((results, engine.now_ns(), engine.counters(), engine.memory()))
        self.assertEqual(runs[0], runs[1])            # bits, clock readings, counters, memory
        self.assertGreater(runs[0][1], 0)
        self.assertGreater(len(decision_bits(runs[0][0][0])), 3)

    def test_device_timeline(self):
        # sync moves the host clock to the time at which the device is free
        engine = ToyEngine(COSTS)
        dev = engine.h2d(engine.host_ids((1, 2, 3)))
        after_transfer = engine.now_ns()
        self.assertEqual(after_transfer, 3 * 200 + 3 * ID_BYTES)
        start = engine.mark()
        engine.extend(engine.empty_state(), dev, want_last=False)
        self.assertEqual(engine.now_ns(), after_transfer + 50000)      # the launch only
        end = engine.mark()
        self.assertEqual(engine.span_ns(start, end), 2000000 + 3 * 100000)
        engine.sync()
        self.assertEqual(engine.now_ns(), end)
        engine.sync()
        self.assertEqual(engine.now_ns(), end)                         # nothing is queued
        self.assertEqual(engine.wait_until(end + 7), end + 7)
        self.assertEqual(engine.wait_until(end), end + 7)              # the clock never goes back
        engine.host_work(5)
        self.assertEqual(engine.now_ns(), end + 7 + 5 * 100)
        # a span includes device idle: with a launch that takes longer than a
        # pass, the device waits for the host between two passes
        slow_host = ToyEngine(dict(COSTS, per_call_ns=10, per_position_ns=1,
                                   launch_ns_per_call=1000))
        dev = slow_host.h2d(slow_host.host_ids((1, 2, 3)))
        start = slow_host.mark()
        state, _ = slow_host.extend(slow_host.empty_state(), dev, want_last=False)
        slow_host.extend(state, dev, want_last=False)
        span = slow_host.span_ns(start, slow_host.mark())
        busy = 2 * (10 + 3 * 1)
        self.assertEqual(span, 2 * 1000)               # the device waits for the host twice
        self.assertGreater(span, busy)
        with self.assertRaises(ExecutionError):
            slow_host.span_ns(5, 3)
        for bad in (-1, 1.5, True, None):
            with self.assertRaises(S.SchemaError):
                engine.wait_until(bad)
        with self.assertRaises(S.SchemaError):
            engine.host_ids((1, -2))

    def test_memory_model_and_peaks(self):
        engine = ToyEngine(COSTS)
        weights, per = COSTS["weights_bytes"], COSTS["state_bytes_per_position"]
        start = engine.memory()
        self.assertEqual(tuple(start), MEMORY_KEYS)
        self.assertEqual((start["allocated_bytes"], start["allocated_peak_bytes"],
                          start["reserved_bytes"]), (weights, weights, weights))
        executor = LayoutExecutor(engine, layout_named("on_demand"), WORK.deps)
        results = run_block(executor, WORK.sequences["seq_a"])
        # the modelled maximum: at the end of a candidate pass the device holds
        # the two retained states, the state after the task and the state the
        # candidate pass works on
        env = len(WORK.deps[WORK.env_key].ids)
        expected = 0
        for request in WORK.requests("seq_a"):
            lib = env + len(WORK.deps[request.lib_key].ids)
            task = lib + len(request.task_ids)
            longest = max(len(c) for c in request.candidate_ids)
            expected = max(expected,
                           env + lib + task + (task + longest - 1 if longest > 1 else 0))
        memory = engine.memory()
        self.assertEqual(memory["allocated_peak_bytes"], weights + per * expected)
        self.assertEqual(memory["reserved_bytes"], memory["allocated_peak_bytes"])
        self.assertEqual(memory["device_free_bytes"],
                         COSTS["device_total_bytes"] - memory["reserved_bytes"])
        retained = sum(engine.state_bytes(state) for state in executor.retained_states())
        self.assertEqual(retained, results[-1].state_bytes)
        self.assertEqual(memory["allocated_bytes"], weights + retained)
        self.assertEqual((memory["num_ooms"], memory["num_alloc_retries"],
                          memory["num_sync_all_streams"]), (0, 0, 0))
        engine.reset_peaks()
        self.assertEqual(engine.memory()["allocated_peak_bytes"], weights + retained)
        self.assertEqual(engine.memory()["reserved_bytes"], memory["reserved_bytes"])
        executor.reset()                                   # the states are dropped
        self.assertEqual(engine.memory()["allocated_bytes"], weights)
        engine.reset_peaks()
        self.assertEqual(engine.memory()["allocated_peak_bytes"], weights)
        # a device that is too small raises instead of holding more than it has
        small = ToyEngine(dict(COSTS, device_total_bytes=weights + per * 4))
        dev = small.h2d(small.host_ids(range(5)))
        with self.assertRaises(ExecutionError) as caught:
            small.extend(small.empty_state(), dev, want_last=False)
        self.assertEqual(caught.exception.code, "device_memory")
        self.assertEqual(small.memory()["num_ooms"], 1)

    def test_values_are_exact_32_bit_patterns(self):
        engine = ToyEngine(COSTS)
        request = WORK.requests()[3]
        for row in reference_bits(engine, request, WORK.deps):
            for pattern in row:
                self.assertTrue(0x80000000 <= pattern < 1 << 32)       # negative, 32 bits
        counters = engine.counters()
        self.assertEqual(list(counters), [name for name, unit in PHYSICAL_COMPONENTS.items()
                                          if unit != "ns"])
        tokens = sum(len(c) for c in request.candidate_ids)
        self.assertEqual(counters["d2h_bytes"], VALUE_BYTES * tokens)
        self.assertEqual((counters["h2d_calls"], counters["d2h_calls"]), (1, 1))
        with self.assertRaises(S.SchemaError):
            check_costs(dict(COSTS, extra=1))
        with self.assertRaises(S.SchemaError):
            check_costs({k: v for k, v in COSTS.items() if k != "per_call_ns"})
        for bad in (-1, 1.5, True, "1"):
            with self.assertRaises(S.SchemaError):
                check_costs(dict(COSTS, per_call_ns=bad))
        self.assertEqual(tuple(check_costs(COSTS)), TOY_COST_KEYS)


class ToyBackendTests(unittest.TestCase):
    def started(self, **kwargs):
        backend = ToyBackend(COSTS, **kwargs)
        backend.start()
        return backend

    def test_encode_is_utf8_bytes(self):
        backend = ToyBackend(COSTS)
        text = "theorem t : a ≤ b\n"
        self.assertEqual(backend.encode(text), list(text.encode("utf-8")))
        self.assertEqual(backend.encode(""), [])
        self.assertEqual(len(backend.encode("≤")), 3)
        self.assertEqual((backend.prepend_ids(), backend.max_positions()), ([], None))
        with self.assertRaises(S.SchemaError):
            backend.encode(b"bytes")
        with self.assertRaises(S.SchemaError):
            backend.engine()                               # the backend is not started
        backend.start()
        engine = backend.engine()
        backend.start()
        self.assertIs(backend.engine(), engine)            # starting twice changes nothing

    def test_reference_equals_segmented_bits(self):
        backend = self.started()
        engine = backend.engine()
        probe = WORK.requests()[1]
        before = (engine.now_ns(), engine.counters(), engine.memory())
        record = backend.self_test(probe, WORK.deps)
        self.assertTrue(record["passed"])
        self.assertEqual((record["status"], record["reference_equal"], record["max_abs_diff"],
                          record["tolerance"]), ("simulated", True, "0/1", "0/1"))
        # the check ran on a private engine: the session's clock did not move
        self.assertEqual((engine.now_ns(), engine.counters(), engine.memory()), before)
        executor = LayoutExecutor(engine, layout_named("on_demand"), WORK.deps)
        self.assertEqual(executor.decide(probe).logprob_bits,
                         reference_bits(ToyEngine(COSTS), probe, WORK.deps))
        S.canonical_json(record)                           # plain data without floats

        # an engine whose reference pass disagrees is refused with the record attached
        class Skewed(ToyEngine):
            def reference(self, dev_prompt_ids, dev_candidate_ids):
                return super().reference(dev_candidate_ids, dev_candidate_ids)

        with mock.patch("rsi.toy_backend.ToyEngine", Skewed):
            with self.assertRaises(BackendUnavailable) as caught:
                backend.self_test(probe, WORK.deps)
        self.assertEqual(caught.exception.code, "adapter_selftest")
        self.assertEqual((caught.exception.record["passed"],
                          caught.exception.record["reference_equal"],
                          caught.exception.record["retained_unchanged"]), (False, False, True))

    def test_toy_needs_no_optional_library(self):
        blocked = dict.fromkeys(OPTIONAL)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, blocked), \
                mock.patch.dict(os.environ):
            backend = make_backend("toy", **factory_arguments())
            self.assertIsInstance(backend, ToyBackend)
            backend.start()
            executor = LayoutExecutor(backend.engine(), layout_named("prefetch_deps"), WORK.deps)
            self.assertEqual(len(run_block(executor, WORK.sequences["seq_a"])), 8)
            backend.self_test(WORK.requests()[0], WORK.deps)
            # the torch backend is refused with one code and nothing else happens
            with self.assertRaises(BackendUnavailable) as caught:
                make_backend("torch", **factory_arguments())
            self.assertEqual(caught.exception.code, "model_config_missing")
            pin_file = Path(tmp) / "model.local.json"
            write_pin(pin_file, make_pin(make_model_dir(tmp), repo_root=REPO))
            for device in ("cuda", "cpu"):
                torch_backend = make_backend("torch", device=device, model_config=pin_file,
                                             **factory_arguments())
                self.assertEqual(torch_backend.kind, "torch_" + device)
                self.assertEqual(torch_backend.model_record()["kind"], "causal_lm")
                with self.assertRaises(BackendUnavailable) as caught:
                    torch_backend.start()
                self.assertEqual((caught.exception.code, str(caught.exception)),
                                 ("backend_missing", "backend_missing"))
                with self.assertRaises(S.SchemaError):
                    torch_backend.engine()
            for name in OPTIONAL:
                self.assertIsNone(sys.modules[name])

    def test_records_are_labelled_simulated(self):
        backend = self.started()
        engine = backend.engine()
        self.assertEqual((backend.kind, backend.number_status, backend.device_class),
                         ("toy", "simulated", "toy"))
        self.assertEqual((engine.kind, engine.number_status, engine.clock),
                         ("toy", "simulated", "fake"))
        self.assertIn(backend.kind, S.BACKEND_KINDS)
        self.assertIn(backend.device_class, S.DEVICE_CLASSES)
        self.assertIn(engine.clock, S.PHYSICAL_CLOCKS)
        self.assertIsNone(engine.host_sentinel_ns())
        self.assertIsNone(engine.sensors())
        probe = WORK.requests()[0]
        for record in (backend.setup_record(), backend.floors(),
                       backend.sync_check(probe, WORK.deps), backend.close(),
                       backend.self_test(probe, WORK.deps)):
            self.assertEqual(record["status"], "simulated")
            S.canonical_json(record)
        for part in backend.setup_record()["components"].values():
            self.assertEqual(part["status"], "simulated")
        self.assertEqual(backend.close()["model_files_unchanged"], True)
        self.assertEqual(backend.storage_read_bytes(), 0)
        model = backend.model_record()
        self.assertEqual(sorted(model), sorted(
            ("kind", "sampling", "decoding", "format", "trust_remote_code", "files_digest",
             "weights_sha256", "tokenizer_sha256", "config_sha256", "dtype", "param_count")))
        self.assertEqual((model["kind"], model["sampling"], model["format"],
                          model["trust_remote_code"]), ("toy", None, "none", False))
        self.assertEqual(model["tokenizer_sha256"], S.sha256_text(TOY_ENCODER))
        self.assertEqual(model, ToyBackend(dict(COSTS, per_call_ns=1)).model_record())
        self.assertEqual(backend.stack_record()["adapter"], TOY_VERSION)
        for record in (model, backend.stack_record(), backend.inventory()):
            text = S.canonical_json(record)
            self.assertNotIn("/", text.replace(TOY_VERSION, ""))
            self.assertNotIn("\\", text)
        self.assertEqual(backend.inventory()["kind"], "simulated")
        marked = {"kind": "simulated", "class": "toy", "count": 1, "name": "made-up-device"}
        self.assertEqual(self.started(inventory=marked).inventory(), marked)
        self.assertEqual(TOY_VERSION, "toy-lm/0.1.0")


if __name__ == "__main__":
    unittest.main()
