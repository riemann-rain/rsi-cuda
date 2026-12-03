"""Tests for rsi.torch_backend.

Four classes:

* ``LoaderContract`` needs nothing optional: stand-in modules take the place
  of the optional libraries, so the tests see which variables are set before
  the import, which arguments the weights are loaded with and what is
  refused.
* ``CpuTier`` needs ``torch``: the engine runs on the host over the model
  objects of ``tests/torch_doubles.py`` in 32-bit floats.
* ``DeviceTier`` needs a CUDA device and ``RSI_PHYSICAL_DEVICE_TESTS=1``:
  the same model object in 16-bit floats on the device.
* ``PinnedModelTier`` needs, in addition, a local model pin
  (``configs/model.local.json``, or the file that ``RSI_PHYSICAL_MODEL_CONFIG``
  names).

A class whose condition does not hold is skipped with a fixed message. The
tests keep no number: byte counts are compared with shapes, and no test
asserts the sign or the size of a duration beyond what the definitions give.
"""

import importlib.abc
import importlib.machinery
import os
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from rsi import schema as S
from rsi.backend import BackendUnavailable, ExecutionError
from rsi.executor import LayoutExecutor, reference_bits
from rsi.modelpin import load_model_pin, make_pin, pin_from_mapping
from rsi.resource import LAYOUT_TABLE, MEMORY_KEYS, layout_named
from rsi import torch_backend as TB
from tests.executor_faults import FAULTS, Workload, decision_bits, run_block
from tests.test_modelpin import make_model_dir

try:
    import torch
except ImportError:                      # the standard-library environment
    torch = None
if torch is not None:
    from tests import torch_doubles

REPO = Path(__file__).resolve().parents[1]
DEVICE_ENV = "RSI_PHYSICAL_DEVICE_TESTS"
PIN_ENV = "RSI_PHYSICAL_MODEL_CONFIG"
EXECUTION = {"dtype": "float16", "attention": "sdpa_math", "deterministic": "warn",
             "candidate_mode": "single", "weights_mmap": False, "num_threads": 1,
             "device_index": 0, "selftest_tolerance": "1/4"}
BUDGET = {"device_fraction_of_free": "3/4", "min_cap_over_weights": "5/4",
          "min_free_bytes": 1 << 28}
OPTIONAL = ("torch", "transformers", "tokenizers", "safetensors", "huggingface_hub")
NO_TORCH = "torch is not installed: these tests run the torch engine on the host"
NO_DEVICE = (f"device tests are off: they need a CUDA device and {DEVICE_ENV}=1 in the "
             "environment")
NO_PIN = (f"no local model pin: these tests need configs/model.local.json or {PIN_ENV}, "
          f"a CUDA device and {DEVICE_ENV}=1")
WORK = Workload()


def device_tests_on():
    return torch is not None and os.environ.get(DEVICE_ENV) == "1" and torch.cuda.is_available()


def pin_file():
    named = os.environ.get(PIN_ENV)
    path = Path(named) if named else REPO / "configs" / "model.local.json"
    return path if path.is_file() else None


def backend_for(model, device, **over):
    arguments = dict(device=device, execution=EXECUTION, budget=BUDGET, repo_root=REPO,
                     model=model)
    arguments.update(over)
    return TB.TorchBackend(None, **arguments)


def started(model, device, **over):
    backend = backend_for(model, device, **over)
    backend.start()
    return backend


def run_layouts(engine, names=tuple(LAYOUT_TABLE), cls=LayoutExecutor):
    """{layout: {seq_id: results}} with one block per sequence on one engine."""
    out = {}
    for name in names:
        executor = cls(engine, layout_named(name), WORK.deps)
        out[name] = {seq_id: run_block(executor, items)
                     for seq_id, items in WORK.sequences.items()}
    return out


def all_bits(blocks):
    out = {}
    for results in blocks.values():
        out.update(decision_bits(results))
    return out


def strings(obj):
    """Every string in a record of plain data, keys included."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from strings(key)
            yield from strings(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            yield from strings(value)


# ---------------------------------------------------------------- stand-ins
class _StandIns(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves stand-in modules for the optional libraries and notes, for
    every import, which of the watched variables were set at that moment."""

    def __init__(self, versions, *, offline=True, missing=()):
        self.versions = dict(versions)
        self.offline = offline
        self.missing = set(missing)
        self.environment = {}                # module name -> variables at its import
        self.load_calls = []                 # (positional, keyword) of every load call
        self.tokenizer_files = []
        self.load_info = {"missing_keys": [], "unexpected_keys": [], "mismatched_keys": [],
                          "error_msgs": []}
        self.bars_disabled = 0

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] not in OPTIONAL:
            return None
        if fullname in self.missing or "." in fullname:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return importlib.machinery.ModuleSpec(fullname, self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        self.environment[name] = {key: os.environ.get(key)
                                  for key, _ in TB.OFFLINE_ENV}
        module.__version__ = self.versions[name]
        build = getattr(self, "_" + name, None)
        if build is not None:
            build(module)

    def _torch(self, module):
        module.float16 = types.SimpleNamespace(itemsize=2, name="float16")
        attention = types.SimpleNamespace(
            sdpa_kernel="kernel", SDPBackend=types.SimpleNamespace(MATH="math"))
        module.nn = types.SimpleNamespace(attention=attention)

    def _huggingface_hub(self, module):
        module.constants = types.SimpleNamespace(HF_HUB_OFFLINE=self.offline)

    def _tokenizers(self, module):
        outer = self

        class Tokenizer:
            @staticmethod
            def from_file(path):
                outer.tokenizer_files.append(path)
                return "tokenizer"

        module.Tokenizer = Tokenizer

    def _transformers(self, module):
        outer = self

        class Parameter:
            dtype = None

        class Module:
            def __init__(self, dtype):
                self.calls = []
                self._dtype = dtype

            def train(self, mode):
                self.calls.append(("train", mode))

            def requires_grad_(self, flag):
                self.calls.append(("requires_grad_", flag))

            def parameters(self):
                parameter = Parameter()
                parameter.dtype = self._dtype
                return [parameter]

        class AutoModelForCausalLM:
            @staticmethod
            def from_pretrained(*args, **kwargs):
                outer.load_calls.append((args, kwargs))
                outer.module = Module(kwargs.get("dtype"))
                return outer.module, dict(outer.load_info)

        def disable_progress_bar():
            outer.bars_disabled += 1

        module.AutoModelForCausalLM = AutoModelForCausalLM
        module.cache_utils = types.SimpleNamespace(DynamicCache="cache", DynamicLayer="layer")
        module.utils = types.SimpleNamespace(
            logging=types.SimpleNamespace(disable_progress_bar=disable_progress_bar))


class CudaTimingDevice(unittest.TestCase):
    def test_marker_uses_engines_stream_when_another_device_is_current(self):
        device = types.SimpleNamespace(type="cuda", index=1)
        ambient_stream = object()
        engine_stream = object()
        cuda = mock.Mock()
        cuda.current_stream.side_effect = lambda device=None: (
            engine_stream if device is not None and device.index == 1 else ambient_stream)
        libs = types.SimpleNamespace(torch=types.SimpleNamespace(cuda=cuda))
        engine = TB.TorchEngine(libs, None, device, EXECUTION)
        recorded = []
        cuda.Event.return_value.record.side_effect = lambda stream=None: recorded.append(
            cuda.current_stream() if stream is None else stream)

        engine.mark()
        self.assertEqual(recorded, [engine_stream])

    @unittest.skipUnless(device_tests_on() and torch.cuda.device_count() >= 2,
                         "requires opt-in CUDA tests and two visible GPUs")
    def test_marker_belongs_to_selected_gpu(self):
        device = torch.device("cuda", 1)
        engine = TB.TorchEngine(types.SimpleNamespace(torch=torch), None, device, EXECUTION)
        with torch.cuda.device(0):
            event = engine.mark()
            event.synchronize()
            self.assertEqual(event.device, device)
            self.assertEqual(torch.cuda.current_device(), 0)


class LoaderContract(unittest.TestCase):
    VERSIONS = {"torch": "2.9.1+build", "transformers": "5.3.0", "tokenizers": "0.30.1",
                "safetensors": "0.9.0", "huggingface_hub": "9.9.9"}

    def stand_ins(self, **kwargs):
        """Install stand-ins for the optional libraries for the rest of the
        test, with the real modules (if any) and the environment restored
        afterwards."""
        versions = dict(self.VERSIONS, **kwargs.pop("versions", {}))
        finder = _StandIns(versions, **kwargs)
        patch_modules = mock.patch.dict(sys.modules)
        patch_modules.start()
        self.addCleanup(patch_modules.stop)
        for name in list(sys.modules):
            if name.split(".")[0] in OPTIONAL:
                del sys.modules[name]
        patch_env = mock.patch.dict(os.environ)
        patch_env.start()
        self.addCleanup(patch_env.stop)
        for name, _ in TB.OFFLINE_ENV:
            os.environ.pop(name, None)
        os.environ.pop(TB.SYNCHRONOUS_LAUNCH_ENV, None)
        sys.meta_path.insert(0, finder)
        self.addCleanup(sys.meta_path.remove, finder)
        return finder

    def refused(self, code, call):
        with self.assertRaises(BackendUnavailable) as caught:
            call()
        self.assertEqual((caught.exception.code, str(caught.exception)), (code, code))

    def test_loader_arguments_and_environment_order(self):
        finder = self.stand_ins()
        os.environ["HF_HUB_OFFLINE"] = "0"                 # a setting that must not survive
        libs = TB._deps()
        expected = dict(TB.OFFLINE_ENV)
        self.assertEqual(expected["HF_HUB_OFFLINE"], "1")
        self.assertEqual(set(expected), {
            "HF_HUB_OFFLINE", "HF_HUB_DISABLE_IMPLICIT_TOKEN", "HF_HUB_DISABLE_TELEMETRY",
            "TOKENIZERS_PARALLELISM", "CUBLAS_WORKSPACE_CONFIG"})
        # every optional library saw every variable at its import
        self.assertEqual(set(finder.environment), set(OPTIONAL))
        for name in OPTIONAL:
            self.assertEqual(finder.environment[name], expected, name)
        self.assertEqual(libs.versions, self.VERSIONS)
        self.assertEqual(TB.SUPPORTED_MAJORS, {"torch": (2,), "transformers": (5,),
                                               "tokenizers": (0,), "safetensors": (0,)})
        # the load call
        model = TB.LibraryModel(libs, Path("some") / "model-dir", dtype="float16",
                                attention="sdpa_math")
        model.load()
        self.assertEqual(len(finder.load_calls), 1)
        args, kwargs = finder.load_calls[0]
        self.assertEqual(args, (str(Path("some") / "model-dir"),))
        self.assertEqual(kwargs, {
            "local_files_only": True, "use_safetensors": True, "token": False,
            "trust_remote_code": False, "dtype": libs.torch.float16,
            "attn_implementation": "sdpa", "disable_mmap": True, "output_loading_info": True})
        self.assertEqual(finder.module.calls, [("train", False), ("requires_grad_", False)])
        self.assertEqual(finder.bars_disabled, 1)
        self.assertEqual(model.tokenizer(), "tokenizer")
        self.assertEqual(finder.tokenizer_files, [str(Path("some") / "model-dir" /
                                                      "tokenizer.json")])
        self.assertEqual(sorted(model.call_forms()),
                         ["kernel", "load", "pass", "state", "tokenizer"])
        eager = TB.LibraryModel(libs, Path("m"), dtype="float16", attention="eager")
        eager.load()
        self.assertEqual(finder.load_calls[1][1]["attn_implementation"], "eager")
        self.assertNotEqual(eager.call_forms()["kernel"], model.call_forms()["kernel"])
        # weights that do not fit the module exactly are refused
        for key in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs"):
            finder.load_info = dict.fromkeys(finder.load_info, [])
            finder.load_info[key] = ["lm_head.weight"]
            self.refused("model_refused", TB.LibraryModel(libs, Path("m"), dtype="float16",
                                                          attention="sdpa_math").load)
        # with a model object only torch is imported
        finder = self.stand_ins(missing=("transformers", "tokenizers"))
        libs = TB._deps(adapter=False)
        self.assertEqual(set(finder.environment), {"torch"})
        self.assertEqual(finder.environment["torch"], expected)
        self.assertEqual(libs.versions, {"torch": self.VERSIONS["torch"]})

    def test_missing_libraries_and_refused_environments(self):
        for missing in OPTIONAL:
            self.stand_ins(missing=(missing,))
            self.refused("backend_missing", TB._deps)
        with mock.patch.dict(sys.modules, dict.fromkeys(OPTIONAL)):
            self.refused("backend_missing", TB._deps)
            self.refused("backend_missing", lambda: TB._deps(adapter=False))
        for name, version in (("torch", "3.0.0"), ("torch", "1.13.1"), ("transformers", "4.57.0"),
                              ("transformers", "6.0.0"), ("tokenizers", "1.0.0"),
                              ("safetensors", "1.0"), ("torch", "nightly")):
            self.stand_ins(versions={name: version})
            self.refused("stack_unsupported", TB._deps)
        self.stand_ins(offline=False)
        self.refused("environment_refused", TB._deps)
        finder = self.stand_ins()
        for value in ("1", "true"):
            os.environ[TB.SYNCHRONOUS_LAUNCH_ENV] = value
            self.refused("environment_refused", TB._deps)
        self.assertEqual(finder.environment, {})           # refused before any import
        os.environ[TB.SYNCHRONOUS_LAUNCH_ENV] = "0"
        TB._deps()

    def test_start_verifies_the_pin_before_any_import(self):
        finder = self.stand_ins()
        with tempfile.TemporaryDirectory() as tmp:
            path = make_model_dir(tmp)
            pin = pin_from_mapping(make_pin(path, repo_root=REPO))
            backend = TB.TorchBackend(pin, device="cpu", execution=EXECUTION, budget=BUDGET,
                                      repo_root=REPO)
            self.assertEqual((backend.kind, backend.device_class, backend.number_status),
                             ("torch_cpu", "cpu", "measured"))
            self.assertEqual(backend.prepend_ids(), [])
            self.assertEqual(backend.max_positions(), 128)
            self.assertEqual(backend.storage_read_bytes(),
                             sum(e["size"] for e in pin.files.values()))
            record = backend.model_record()
            self.assertEqual(record["kind"], "causal_lm")
            (path / "merges.txt").write_bytes(b"changed\n")
            changed = TB.TorchBackend(pin, device="cpu", execution=EXECUTION, budget=BUDGET,
                                      repo_root=REPO)
            with self.assertRaises(S.SchemaError) as caught:
                changed.start()
            self.assertEqual(caught.exception.code, "model_changed")
            self.assertEqual(finder.environment, {})        # nothing was imported
            for name in OPTIONAL:
                self.assertNotIn(name, sys.modules)
            # a pinned exact version that is not the installed one
            exact = pin_from_mapping(dict(make_pin(make_model_dir(tmp, name="other"),
                                                   repo_root=REPO),
                                          stack={"torch": "2.9.0"}))
            self.refused("stack_unsupported", TB.TorchBackend(
                exact, device="cpu", execution=EXECUTION, budget=BUDGET, repo_root=REPO).start)

    def test_settings_are_checked_when_the_backend_is_built(self):
        def build(**over):
            arguments = dict(device="cpu", execution=EXECUTION, budget=BUDGET, repo_root=REPO,
                             model=object())
            arguments.update(over)
            return TB.TorchBackend(None, **arguments)

        self.assertEqual(build().kind, "torch_cpu")
        self.assertEqual(build(device="cuda").device_class, "cuda")
        with self.assertRaises(ValueError):
            build(device="cuda:0")
        with self.assertRaises(S.SchemaError):
            build(model=None)                               # neither a pin nor a model
        with self.assertRaises(NotImplementedError):
            build(execution=dict(EXECUTION, candidate_mode="batch"))
        for change in ({"dtype": "float32"}, {"attention": "flash"}, {"deterministic": "off"},
                       {"candidate_mode": "trie"}, {"weights_mmap": True}, {"num_threads": 0},
                       {"device_index": -1}, {"selftest_tolerance": 0.125},
                       {"selftest_tolerance": "1/0"}, {"extra": 1}):
            with self.assertRaises(S.SchemaError):
                build(execution=dict(EXECUTION, **change))
        for change in ({"device_fraction_of_free": "5/4"}, {"device_fraction_of_free": "0/1"},
                       {"min_cap_over_weights": "1/2"}, {"min_free_bytes": -1},
                       {"min_free_bytes": 1.5}, {"extra": 1}):
            with self.assertRaises(S.SchemaError):
                build(budget=dict(BUDGET, **change))
        self.assertEqual(TB.check_execution(EXECUTION), EXECUTION)
        self.assertEqual(TB.ADAPTER_VERSION, "torch-adapter/0.1.0")
        backend = build()
        for call in (backend.engine, backend.stack_record, backend.inventory,
                     lambda: backend.encode("x")):
            with self.assertRaises(S.SchemaError):          # the backend is not started
                call()

    def test_module_keeps_the_optional_libraries_out_of_its_import(self):
        source = (REPO / "rsi" / "torch_backend.py").read_text(encoding="utf-8")
        top_level = [line for line in source.split("\n")
                     if line.startswith(("import ", "from "))]
        for line in top_level:
            self.assertNotIn(line.split()[1].split(".")[0], OPTIONAL, line)
        self.assertGreater(TB.observed_clock_step_ns(samples=20), 0)
        self.assertEqual(TB.MAX_CLOCK_STEP_NS, 1000)


@unittest.skipIf(torch is None, NO_TORCH)
class CpuTier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = started(torch_doubles.SeededDecoder(), "cpu")
        cls.engine = cls.backend.engine()
        cls.runs = run_layouts(cls.engine)

    def test_segmented_bits_equal_across_layouts(self):
        bits = {name: all_bits(blocks) for name, blocks in self.runs.items()}
        self.assertEqual(len(bits["recompute"]), len(WORK.requests()))
        self.assertEqual(bits["recompute"], bits["on_demand"])
        self.assertEqual(bits["on_demand"], bits["prefetch_deps"])
        self.assertEqual(all_bits(run_layouts(self.engine, ("on_demand",))["on_demand"]),
                         bits["on_demand"])                 # and across passes
        for rows in bits["recompute"].values():
            for row in rows:
                for pattern in row:
                    self.assertTrue(0x80000000 <= pattern < 1 << 32)   # a negative 32-bit float
        self.assertEqual(len(set(bits["recompute"].values())), len(WORK.requests()))
        # the planted executor faults change bits on this engine too
        for fault in ("candidate_state_not_renewed", "positions_shifted",
                      "previous_task_state_reused", "library_keyed_by_index"):
            faulty = all_bits(run_layouts(self.engine, ("on_demand",), FAULTS[fault])["on_demand"])
            self.assertNotEqual(faulty, bits["on_demand"], fault)

    def test_segmented_values_match_one_uncached_pass_within_tolerance(self):
        probe = WORK.requests()[1]
        record = self.backend.self_test(probe, WORK.deps)
        self.assertTrue(record["passed"])
        self.assertEqual((record["status"], record["tolerance"], record["within_tolerance"],
                          record["retained_unchanged"], record["order_independent"],
                          record["chunk_equal"], record["accepted_state_kind"]),
                         ("measured", "1/4", True, True, True, True, True))
        S.canonical_json(record)                           # plain data without floats
        # two faulty model objects are refused: one numbers positions from
        # zero again in every pass, one writes the state it continues
        for faulty, check in ((torch_doubles.ShiftedDecoder(), "within_tolerance"),
                              (torch_doubles.WritingDecoder(), "retained_unchanged")):
            backend = started(faulty, "cpu")
            with self.assertRaises(BackendUnavailable) as caught:
                backend.self_test(probe, WORK.deps)
            self.assertEqual(caught.exception.code, "adapter_selftest")
            self.assertEqual((caught.exception.record["passed"],
                              caught.exception.record[check]), (False, False))

    def test_retained_tensors_are_unchanged(self):
        executor = LayoutExecutor(self.engine, layout_named("on_demand"), WORK.deps)
        executor.reset()
        requests = WORK.requests("seq_a")
        executor.decide(requests[0])
        states = executor.retained_states()
        digests = [self.engine.state_digest(state) for state in states]
        copies = [[(keys.clone(), values.clone()) for keys, values in state.pairs]
                  for state in states]
        for request in requests[1:3]:
            executor.decide(request)
            executor.sentinel(request)
        self.assertEqual([self.engine.state_digest(state) for state in states], digests)
        for state, saved in zip(states, copies):
            for (keys, values), (old_keys, old_values) in zip(state.pairs, saved):
                self.assertTrue(torch.equal(keys, old_keys) and torch.equal(values, old_values))
                # tensors made in inference mode keep no version counter
                self.assertTrue(keys.is_inference() and values.is_inference())
        self.assertEqual(self.engine.state_positions(states[0]),
                         len(WORK.deps[WORK.env_key].ids))
        self.assertEqual(self.engine.state_bytes(states[0]),
                         sum(k.numel() * k.element_size() + v.numel() * v.element_size()
                             for k, v in states[0].pairs))
        self.assertEqual(self.engine.state_bytes(self.engine.empty_state()), 0)

    def test_candidate_order_does_not_change_bits(self):
        request = [r for r in WORK.requests() if len(r.candidate_ids) >= 3][0]
        executor = LayoutExecutor(self.engine, layout_named("recompute"), WORK.deps)
        forward = executor.decide(request).logprob_bits
        order = list(reversed(range(len(request.candidate_ids))))
        swapped = type(request)(request.request_id, request.env_key, request.lib_key,
                                request.task_ids,
                                tuple(request.candidate_ids[i] for i in order))
        backward = executor.decide(swapped).logprob_bits
        self.assertEqual(tuple(backward[order.index(i)] for i in range(len(order))), forward)
        alone = type(request)(request.request_id, request.env_key, request.lib_key,
                              request.task_ids, request.candidate_ids[-1:])
        self.assertEqual(executor.decide(alone).logprob_bits, forward[-1:])

    def test_byte_and_call_counters_match_shapes(self):
        by_id = {r.request_id: r for r in WORK.requests()}
        for name, blocks in self.runs.items():
            for results in blocks.values():
                for r in results:
                    if r.kind == "prefetch":
                        self.assertEqual((r.h2d_calls, r.d2h_calls, r.d2h_bytes), (1, 0, 0))
                        self.assertEqual(r.h2d_bytes, 8 * r.positions)
                        continue
                    request = by_id[r.request_id]
                    tokens = sum(len(c) for c in request.candidate_ids)
                    cold = sum(len(WORK.deps[key].ids) for (_, load), key
                               in zip(r.deps, (request.env_key, request.lib_key))
                               if load == "cold")
                    self.assertEqual(r.h2d_bytes, 8 * (cold + len(request.task_ids) + tokens),
                                     name)                  # 8 bytes per id in
                    self.assertEqual(r.d2h_bytes, 4 * tokens)    # 4 per candidate token out
                    self.assertEqual((r.h2d_calls, r.d2h_calls), (1, 1))
        self.assertEqual(list(self.engine.counters()),
                         ["h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls", "forward_calls",
                          "positions"])

    def test_forward_calls_per_decision(self):
        by_id = {r.request_id: r for r in WORK.requests()}
        for name, blocks in self.runs.items():
            for results in blocks.values():
                for r in results:
                    if r.kind != "decision":
                        self.assertEqual(r.forward_calls,
                                         sum(1 for _, load in r.deps if load == "prefetch"))
                        continue
                    request = by_id[r.request_id]
                    cold = [key for (_, load), key
                            in zip(r.deps, (request.env_key, request.lib_key)) if load == "cold"]
                    longer = [c for c in request.candidate_ids if len(c) > 1]
                    self.assertEqual(r.forward_calls, len(cold) + 1 + len(longer), name)
                    self.assertEqual(r.positions, sum(len(WORK.deps[key].ids) for key in cold)
                                     + len(request.task_ids) + sum(len(c) - 1 for c in longer))

    def test_spans_are_none_on_the_cpu_device(self):
        for blocks in self.runs.values():
            for results in blocks.values():
                for r in results:
                    self.assertIsNone(r.device_span_ns)
                    self.assertIsNone(r.dep_span_ns)
                    self.assertEqual(r.pre_sync_ns + r.prep_ns + r.launch_ns + r.wait_ns,
                                     r.end_ns - r.start_ns)
        engine = self.engine
        self.assertEqual((engine.kind, engine.number_status, engine.clock),
                         ("torch_cpu", "measured", "perf_counter_ns"))
        self.assertIsNone(engine.mark())
        self.assertIsNone(engine.span_ns(None, None))
        self.assertEqual(engine.memory(), dict.fromkeys(MEMORY_KEYS))
        self.assertIsNone(engine.sensors())
        self.assertIsInstance(engine.host_sentinel_ns(), int)
        now = engine.now_ns()
        self.assertGreaterEqual(engine.wait_until(now + 3_000_000), now + 3_000_000)
        self.assertEqual(self.backend.sync_check(WORK.requests()[0], WORK.deps)["status"],
                         "not_applicable")
        floors = self.backend.floors()
        self.assertEqual((floors["status"], floors["repetitions"]),
                         ("measured", TB.FLOOR_REPETITIONS))
        for name in ("sync_ns", "kernel_sync_ns", "one_token_pass_ns"):
            self.assertGreaterEqual(floors[name]["max"], floors[name]["median"])
        for record in (self.backend.model_record(), self.backend.stack_record(),
                       self.backend.inventory(), self.backend.setup_record(), floors,
                       self.backend.close()):
            S.canonical_json(record)                       # no float anywhere
            for text in strings(record):                   # and nothing that looks like a path
                self.assertNotIn("\\", text)
                if "/" in text:
                    self.assertTrue(text == TB.ADAPTER_VERSION or text.replace("/", "").isdigit(),
                                    text)
        self.assertEqual(self.backend.close()["model_files_unchanged"], True)
        self.assertEqual(self.backend.setup_record()["memory_guard"]["applied"], False)
        self.assertEqual(self.backend.encode("a≤"), list("a≤".encode("utf-8")))

    def test_library_errors_are_converted_without_their_text(self):
        model = torch_doubles.RaisingDecoder()
        backend = started(model, "cpu")
        engine = backend.engine()
        dev = engine.h2d(engine.host_ids((1, 2, 3)))
        state, last = engine.extend(engine.empty_state(), dev, want_last=True)
        model.armed = True
        calls = (lambda: engine.extend(engine.empty_state(), dev, want_last=True),
                 lambda: engine.score(state, last, dev),
                 lambda: engine.reference(dev, dev),
                 lambda: LayoutExecutor(engine, layout_named("on_demand"),
                                        WORK.deps).decide(WORK.requests()[0]))
        for call in calls:
            with self.assertRaises(ExecutionError) as caught:
                call()
            error = caught.exception
            self.assertEqual((error.code, error.cause, str(error)),
                             ("device_error", "ValueError", "device_error (ValueError)"))
            self.assertIsNone(error.__cause__)
            self.assertTrue(error.__suppress_context__)
            for leak in ("/srv", "models", "123456", "cannot read"):
                self.assertNotIn(leak, repr(error))
        with self.assertRaises(BackendUnavailable) as caught:
            backend.self_test(WORK.requests()[0], WORK.deps)
        self.assertEqual(str(caught.exception), "adapter_selftest")
        # a host object where a device object belongs
        model.armed = False
        for call in (lambda: engine.extend(engine.empty_state(), engine.host_ids((1,)),
                                           want_last=False),
                     lambda: engine.h2d(dev), lambda: engine.d2h_bits(dev),
                     lambda: engine.view(dev, 2, 9),
                     lambda: engine.host_ids(((1, 2), (3, 4)))):
            with self.assertRaises(ExecutionError) as caught:
                call()
            self.assertEqual(str(caught.exception), "state_fault")
        # an armed model at start is a refusal, not a traceback
        armed = torch_doubles.RaisingDecoder()
        armed.armed = True
        with self.assertRaises(BackendUnavailable) as caught:
            backend_for(armed, "cpu").start()
        self.assertEqual(str(caught.exception), "device_unavailable")


@unittest.skipUnless(device_tests_on(), NO_DEVICE)
class DeviceTier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = started(torch_doubles.SeededDecoder().half(), "cuda")
        cls.engine = cls.backend.engine()
        cls.runs = run_layouts(cls.engine)

    def test_pass_invariance_on_the_device(self):
        first = all_bits(self.runs["on_demand"])
        for _ in range(3):
            self.assertEqual(all_bits(run_layouts(self.engine, ("on_demand",))["on_demand"]),
                             first)
        self.assertEqual(all_bits(run_layouts(self.engine, ("recompute",))["recompute"]),
                         all_bits(self.runs["recompute"]))

    def test_bits_equal_across_layouts_on_the_device(self):
        bits = {name: all_bits(blocks) for name, blocks in self.runs.items()}
        self.assertEqual(bits["recompute"], bits["on_demand"])
        self.assertEqual(bits["on_demand"], bits["prefetch_deps"])
        self.assertEqual(len(set(bits["recompute"].values())), len(WORK.requests()))
        record = self.backend.self_test(WORK.requests()[1], WORK.deps)
        self.assertTrue(record["passed"])

    def test_event_span_is_positive_and_not_above_the_host_window(self):
        for blocks in self.runs.values():
            for results in blocks.values():
                for r in results:
                    self.assertEqual(r.pre_sync_ns + r.prep_ns + r.launch_ns + r.wait_ns,
                                     r.end_ns - r.start_ns)
                    self.assertGreater(r.device_span_ns, 0)
                    self.assertGreaterEqual(r.device_span_ns, r.dep_span_ns)
                    # the marks lie between the transfer in and the end of the chunk
                    self.assertLessEqual(r.device_span_ns, r.launch_ns + r.wait_ns)

    def test_one_blocking_point_per_chunk(self):
        record = self.backend.sync_check(WORK.requests()[1], WORK.deps)
        self.assertEqual((record["status"], record["mode"]), ("measured", "warn"))
        # tolerant: the runtime calls this mode experimental; the count is recorded
        self.assertGreaterEqual(record["warnings"], record["declared_warnings"])
        self.assertEqual(record["undeclared_warnings"],
                         record["warnings"] - record["declared_warnings"])
        self.assertEqual(torch.cuda.get_sync_debug_mode(), 0)

    def test_clock_step(self):
        step = self.backend.setup_record()["clock_step_ns"]
        self.assertEqual(step["status"], "measured")
        self.assertTrue(0 < step["value"] <= TB.MAX_CLOCK_STEP_NS)

    def test_memory_cap_turns_exhaustion_into_an_error(self):
        self.addCleanup(torch.cuda.set_per_process_memory_fraction, 1.0, 0)
        tight = dict(BUDGET, device_fraction_of_free="1/64")
        backend = started(torch_doubles.SeededDecoder().half(), "cuda", budget=tight)
        guard = backend.setup_record()["memory_guard"]
        self.assertTrue(guard["applied"])
        self.assertEqual(guard["cap_bytes"], guard["free_bytes"] // 64)
        engine = backend.engine()
        too_many = (guard["cap_bytes"] // 8) * 2            # ids of twice the cap, 8 bytes each
        host = engine.host_ids(torch.zeros(too_many, dtype=torch.int64))
        with self.assertRaises(ExecutionError) as caught:
            engine.h2d(host)
        self.assertEqual((caught.exception.code, caught.exception.cause),
                         ("device_memory", "OutOfMemoryError"))
        self.assertGreaterEqual(engine.memory()["num_ooms"], 1)
        # a cap that cannot hold the weights with the margin is refused at the guard
        with self.assertRaises(BackendUnavailable) as caught:
            started(torch_doubles.SeededDecoder().half(), "cuda",
                    budget=dict(BUDGET, device_fraction_of_free="1/1000000000"))
        self.assertEqual(caught.exception.code, "device_memory")

    def test_allocated_peak_is_at_least_the_start_value(self):
        engine = self.engine
        engine.sync()
        engine.reset_peaks()
        start = engine.memory()
        self.assertEqual(tuple(start), MEMORY_KEYS)
        executor = LayoutExecutor(engine, layout_named("on_demand"), WORK.deps)
        results = run_block(executor, WORK.sequences["seq_a"])
        end = engine.memory()
        self.assertGreaterEqual(end["allocated_peak_bytes"], start["allocated_bytes"])
        self.assertGreaterEqual(end["allocated_peak_bytes"], end["allocated_bytes"])
        self.assertGreaterEqual(end["reserved_bytes"], end["allocated_bytes"])
        self.assertGreater(results[-1].state_bytes, 0)       # the states are still held
        self.assertGreaterEqual(end["allocated_bytes"], results[-1].state_bytes)
        self.assertEqual(end["device_total_bytes"], start["device_total_bytes"])
        self.assertEqual(self.backend.inventory()["class"], "cuda")
        self.assertEqual(self.backend.stack_record()["allocator"], "native")


@unittest.skipUnless(device_tests_on() and pin_file() is not None, NO_PIN)
class PinnedModelTier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = load_model_pin(pin_file())
        cls.attempts = []
        real_connect = socket.socket.connect

        def counted(sock, address):
            cls.attempts.append(type(address).__name__)
            return real_connect(sock, address)

        patcher = mock.patch.object(socket.socket, "connect", counted)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.backend = TB.TorchBackend(cls.pin, device="cuda", execution=EXECUTION,
                                      budget=BUDGET, repo_root=REPO)
        cls.record = cls.backend.model_record()
        cls.backend.start()
        cls.engine = cls.backend.engine()

    def workload(self):
        """The synthetic workload of the executor tests, in this model's token ids."""
        encode = self.backend.encode
        prefix = tuple(self.backend.prepend_ids()) + tuple(encode(Workload.PREAMBLE))
        from rsi.backend import DecisionInput, DependencyInput
        from tests.executor_faults import key_of
        libraries = [tuple(encode(text)) for text in Workload.LIBRARIES]
        env_key = key_of(prefix)
        deps = {env_key: DependencyInput(env_key, "env", None, prefix)}
        lib_keys = [key_of(prefix + ids) for ids in libraries]
        for key, ids in zip(lib_keys, libraries):
            deps[key] = DependencyInput(key, "lib", env_key, ids)
        requests = []
        for number in range(4):
            task = tuple(encode(f"theorem rsi_check_target (n : Nat) : n + {number} = "
                                f"{number} + n\nState: open\nNext step:\n"))
            candidates = tuple(tuple(encode(text)) for text in
                               ("omega\n", "simp [Nat.add_comm]\n", "rfl\n", "exact h\n"))
            requests.append(DecisionInput(f"req-{number:03d}", env_key, lib_keys[number % 2],
                                          task, candidates))
        return deps, requests

    def test_load_is_offline_with_matching_digests(self):
        self.assertEqual(self.attempts, [])                 # no connection attempt during the load
        self.assertEqual(self.record["kind"], "causal_lm")
        self.assertEqual(self.record["weights_sha256"],
                         [e["sha256"] for n, e in self.pin.files.items()
                          if n.endswith(".safetensors")][0])
        self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), "1")
        stack = self.backend.stack_record()
        self.assertEqual(sorted(stack["libraries"]), sorted(OPTIONAL))
        self.assertEqual(self.backend.close()["model_files_unchanged"], True)
        setup = self.backend.setup_record()
        self.assertTrue(setup["memory_guard"]["applied"])
        for part in setup["components"].values():
            self.assertEqual(part["status"], "measured")
        for record in (self.record, stack, setup):
            text = S.canonical_json(record)
            self.assertNotIn("\\", text)
            self.assertNotIn(self.pin.model_dir.name, text)
            self.assertNotIn(self.pin.expected_model_type, text)

    def test_adapter_self_test_passes(self):
        deps, requests = self.workload()
        record = self.backend.self_test(requests[0], deps)
        self.assertTrue(record["passed"])
        self.assertTrue(record["accepted_state_kind"])
        check = self.backend.sync_check(requests[0], deps)
        self.assertEqual(check["status"], "measured")
        # identical passes, with and without retained states
        runs = {}
        for name in LAYOUT_TABLE:
            executor = LayoutExecutor(self.engine, layout_named(name), deps)
            for _ in range(2):
                executor.reset()
                runs.setdefault(name, []).append(
                    [executor.decide(request).logprob_bits for request in requests])
        self.assertEqual(runs["recompute"][0], runs["recompute"][1])
        self.assertEqual(runs["on_demand"][0], runs["on_demand"][1])
        self.assertEqual(runs["recompute"][0], runs["on_demand"][0])
        self.assertEqual(runs["on_demand"][0], runs["prefetch_deps"][0])
        self.assertEqual(self.attempts, [])

    def test_smoke_session_writes_a_verdict(self):
        # a reduced configuration (two sequences, one soak round) keeps this
        # test short; the committed config is run by the command, not here
        import json
        from rsi import physical
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads((REPO / "configs" / "physical.json").read_text(encoding="utf-8"))
            cfg["workload"]["sequences"] = cfg["workload"]["sequences"][:2]
            cfg["schedule"].update({"soak_min_rounds": 1, "soak_max_rounds": 1})
            config = Path(tmp) / "physical.json"
            config.write_text(json.dumps(cfg, indent=2) + chr(10), encoding="utf-8")
            backend = TB.TorchBackend(self.pin, device="cuda", execution=cfg["execution"],
                                      budget=cfg["budget"], repo_root=REPO)
            result = physical.run_session(config, backend, repo_root=REPO,
                                          runs_root=Path(tmp) / "runs", smoke=True)
            self.assertIn(result.label, S.IDENTITY_LABELS)   # either verdict is accepted
            self.assertTrue((result.session_dir / "summary.json").is_file())


if __name__ == "__main__":
    unittest.main()
