"""Tests for rsi.backend: the reason codes and error types, the chunk types,
the two interfaces and the backend factory. The factory is exercised with
stand-in modules, so no backend runs here and no optional library is needed."""

import ast
import dataclasses
import inspect
import sys
import tempfile
import traceback
import types
import unittest
from pathlib import Path
from unittest import mock

from rsi import backend as B
from rsi import resource as R
from rsi import schema as S

REPO = Path(__file__).resolve().parents[1]
ENGINE_ATTRIBUTES = {"kind", "number_status", "clock"}
ENGINE_METHODS = {
    "now_ns", "wait_until", "host_work", "sync", "mark", "span_ns", "host_ids", "h2d", "view",
    "empty_state", "extend", "score", "reference", "join", "d2h_bits", "state_positions",
    "state_bytes", "state_digest", "counters", "memory", "reset_peaks", "host_sentinel_ns",
    "sensors"}
BACKEND_ATTRIBUTES = {"kind", "number_status", "device_class"}
BACKEND_METHODS = {
    "start", "encode", "prepend_ids", "max_positions", "model_record", "stack_record",
    "inventory", "setup_record", "engine", "self_test", "floors", "sync_check",
    "storage_read_bytes", "close"}
CHUNK_RESULT_FIELDS = (
    "kind", "request_id", "logprob_bits", "start_ns", "end_ns", "pre_sync_ns", "prep_ns",
    "launch_ns", "wait_ns", "device_span_ns", "dep_span_ns", "h2d_bytes", "d2h_bytes",
    "h2d_calls", "d2h_calls", "forward_calls", "positions", "deps", "state_bytes")


def members(protocol):
    """(annotated attributes, methods) that a protocol class declares itself."""
    methods = {n for n, v in vars(protocol).items()
               if inspect.isfunction(v) and not n.startswith("_")}
    return set(protocol.__annotations__), methods


def chunk_result(**over):
    values = dict(kind="decision", request_id="req-0", logprob_bits=((3, 4), (5,)), start_ns=10,
                  end_ns=40, pre_sync_ns=1, prep_ns=2, launch_ns=20, wait_ns=7,
                  device_span_ns=25, dep_span_ns=None, h2d_bytes=64, d2h_bytes=12, h2d_calls=1,
                  d2h_calls=1, forward_calls=4, positions=8, deps=(("env", "hot"), ("lib", "cold")),
                  state_bytes=0)
    values.update(over)
    return B.ChunkResult(**values)


class _Untouched(types.ModuleType):
    """A stand-in module that fails the test when anything is read from it."""

    def __getattr__(self, name):
        raise AssertionError(f"{self.__name__} was used ({name})")


def stand_ins(calls):
    """Stand-in modules for the two backends and the model pin; every call is
    appended to ``calls``."""
    toy, torch_side, pin = (types.ModuleType("rsi." + n)
                            for n in ("toy_backend", "torch_backend", "modelpin"))

    class ToyBackend:
        def __init__(self, *args, **kwargs):
            calls.append(("ToyBackend", args, kwargs))

    class TorchBackend:
        def __init__(self, *args, **kwargs):
            calls.append(("TorchBackend", args, kwargs))

    def load_model_pin(path):
        calls.append(("load_model_pin", (path,), {}))
        return ("pin-of", path)

    toy.ToyBackend, torch_side.TorchBackend, pin.load_model_pin = ToyBackend, TorchBackend, \
        load_model_pin
    return {"rsi.toy_backend": toy, "rsi.torch_backend": torch_side, "rsi.modelpin": pin}


class ErrorTests(unittest.TestCase):
    def test_reason_codes(self):
        self.assertEqual(len(B.UNAVAILABLE_CODES), 15)
        self.assertEqual(B.EXECUTION_CODES,
                         ("device_memory", "device_error", "state_fault", "model_changed"))
        for codes in (B.UNAVAILABLE_CODES, B.EXECUTION_CODES):
            self.assertEqual(len(set(codes)), len(codes))
            for code in codes:
                self.assertRegex(code, r"^[a-z]+(_[a-z]+)*$")
        # the two codes that exist before and after measurement begins
        self.assertEqual(set(B.UNAVAILABLE_CODES) & set(B.EXECUTION_CODES),
                         {"device_memory", "model_changed"})
        for code in ("backend_missing", "model_config_missing", "adapter_selftest",
                     "workload_ceiling"):
            self.assertIn(code, B.UNAVAILABLE_CODES)

    def test_backend_unavailable_is_its_code(self):
        for code in B.UNAVAILABLE_CODES:
            exc = B.BackendUnavailable(code)
            self.assertEqual((str(exc), exc.code, exc.args), (code, code, (code,)))
        self.assertTrue(issubclass(B.BackendUnavailable, RuntimeError))
        self.assertFalse(issubclass(B.BackendUnavailable, NotImplementedError))
        text = "no weights under /srv/models/abc"
        for bad in (text, "device_error", "state_fault", "", None, 3, ("backend_missing",)):
            with self.assertRaises(ValueError) as caught:
                B.BackendUnavailable(bad)
            self.assertNotIn("/srv", str(caught.exception))
            self.assertNotIn("abc", str(caught.exception))

    def test_execution_error_keeps_a_class_name_and_no_message(self):
        exc = B.ExecutionError("device_error", "ValueError")
        self.assertEqual((str(exc), exc.code, exc.cause),
                         ("device_error (ValueError)", "device_error", "ValueError"))
        bare = B.ExecutionError("state_fault")
        self.assertEqual((str(bare), bare.code, bare.cause), ("state_fault", "state_fault", ""))
        self.assertTrue(issubclass(B.ExecutionError, RuntimeError))
        for code in B.EXECUTION_CODES:
            self.assertEqual(str(B.ExecutionError(code, "OSError")), f"{code} (OSError)")
        # a converted exception: only its class name travels
        try:
            raise OSError("cannot map /srv/models/abc: 123456 bytes short")
        except OSError as original:
            converted = B.ExecutionError("device_error", type(original).__name__)
        self.assertEqual(str(converted), "device_error (OSError)")
        # the message of another exception, a path or a figure is refused as a cause
        for bad in ("cannot map /srv/models/abc", "a b", "x.y", "12 bytes", "a\nb", "(E)", None,
                    7, ValueError):
            with self.assertRaises(ValueError) as caught:
                B.ExecutionError("device_error", bad)
            self.assertNotIn("srv", str(caught.exception))
            self.assertNotIn("12", str(caught.exception))
        for bad in ("backend_missing", "adapter_selftest", "boom at /srv/x", "", None):
            with self.assertRaises(ValueError) as caught:
                B.ExecutionError(bad, "ValueError")
            self.assertNotIn("srv", str(caught.exception))

    def test_tracebacks_do_not_show_the_replaced_exception(self):
        def shown(make):
            try:
                try:
                    raise OSError("cannot map /srv/models/abc: 123456 bytes short")
                except OSError:
                    raise make()                # the raise site names no cause
            except RuntimeError as exc:
                return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        for make, last in ((lambda: B.BackendUnavailable("model_refused"), "model_refused"),
                           (lambda: B.ExecutionError("device_error", "OSError"),
                            "device_error (OSError)")):
            text = shown(make)
            self.assertTrue(text.rstrip().endswith(last), text)
            for leak in ("/srv/models", "123456", "During handling", "cannot map"):
                self.assertNotIn(leak, text)
        # an ordinary error raised the same way does show what it replaced
        self.assertIn("cannot map /srv/models", shown(lambda: RuntimeError("plain")))


class ChunkTypeTests(unittest.TestCase):
    def test_chunk_result_fields_and_partition(self):
        self.assertEqual(tuple(f.name for f in dataclasses.fields(B.ChunkResult)),
                         CHUNK_RESULT_FIELDS)
        self.assertFalse(any(f.default is not dataclasses.MISSING
                             or f.default_factory is not dataclasses.MISSING
                             for f in dataclasses.fields(B.ChunkResult)))
        res = chunk_result()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.end_ns = 41
        self.assertEqual(res, chunk_result())
        self.assertEqual(hash(res), hash(chunk_result()))
        # the result holds the four engine-side intervals of the partition; the
        # fifth, the selection, is added by the harness after end_ns
        names = {f.name for f in dataclasses.fields(B.ChunkResult)}
        self.assertEqual([n for n in R.PHYSICAL_PARTITION if n not in names], ["select_ns"])
        self.assertEqual(sum(getattr(res, n) for n in R.PHYSICAL_PARTITION if n in names),
                         res.end_ns - res.start_ns)
        # every counter of an engine is a field, and every other integer
        # field is a component or names a clock reading
        counted = [n for n, unit in R.PHYSICAL_COMPONENTS.items() if unit != "ns"]
        self.assertTrue(set(counted) <= names)
        for name in names - {"kind", "request_id", "logprob_bits", "deps", "start_ns", "end_ns",
                             "state_bytes"}:
            self.assertIn(name, R.PHYSICAL_COMPONENTS)
        # the words of a result come from the fixed vocabularies
        self.assertIn(res.kind, S.CHUNK_KINDS)
        for kind, load in res.deps:
            self.assertIn(kind, S.DEPENDENCY_KINDS)
            self.assertIn(load, S.DEPENDENCY_LOADS)

    def test_chunk_types_have_no_text_field(self):
        # Fields are ids, keys, integers and words of fixed vocabularies. The
        # only string-typed fields are the ones listed here; none of them can
        # hold a prompt, a candidate rendering or a message.
        string_fields = {
            B.ChunkResult: {"kind", "request_id", "deps"},
            B.DecisionInput: {"request_id", "env_key", "lib_key"},
            B.DependencyInput: {"key", "kind", "parent"},
        }
        for cls, allowed in string_fields.items():
            fields = dataclasses.fields(cls)
            self.assertEqual({f.name for f in fields if "str" in str(f.type)}, allowed, cls)
            for f in fields:
                self.assertNotRegex(f.name, r"text|prompt|message|detail|note|label|name", cls)
                self.assertNotIn("Any", str(f.type), (cls, f.name))
                self.assertNotIn("Dict", str(f.type), (cls, f.name))
        self.assertEqual([f.name for f in dataclasses.fields(B.DecisionInput)],
                         ["request_id", "env_key", "lib_key", "task_ids", "candidate_ids"])
        self.assertEqual([f.name for f in dataclasses.fields(B.DependencyInput)],
                         ["key", "kind", "parent", "ids"])
        dep = B.DependencyInput(key="k", kind="env", parent=None, ids=(1, 2))
        req = B.DecisionInput(request_id="req-0", env_key="k", lib_key="l", task_ids=(3,),
                              candidate_ids=((4, 5), (6,)))
        for obj in (dep, req):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                obj.ids = ()
            hash(obj)
        self.assertIn(dep.kind, S.DEPENDENCY_KINDS)


class InterfaceTests(unittest.TestCase):
    def test_engine_interface_carries_no_text(self):
        attributes, methods = members(B.Engine)
        self.assertEqual(attributes, ENGINE_ATTRIBUTES)
        self.assertEqual(methods, ENGINE_METHODS)
        returns_str = set()
        for name in methods:
            signature = inspect.signature(getattr(B.Engine, name))
            for parameter in signature.parameters.values():
                self.assertNotIn("str", str(parameter.annotation), (name, parameter.name))
            if "str" in str(signature.return_annotation):
                returns_str.add(name)
        # no method takes a string; the only strings that come back are a
        # state digest and the keys of three dictionaries of integers
        self.assertEqual(returns_str, {"state_digest", "counters", "memory", "sensors"})
        self.assertEqual(str(inspect.signature(B.Engine.state_digest).return_annotation), "str")
        # the dictionary keys are declared: counters by the component table,
        # memory by MEMORY_KEYS
        self.assertEqual(len([u for u in R.PHYSICAL_COMPONENTS.values() if u != "ns"]), 6)
        self.assertEqual(len(R.MEMORY_KEYS), 9)

    def test_engine_and_backend_signatures(self):
        def parameters(function):
            return [(p.name, p.kind.name) for p in inspect.signature(function).parameters.values()
                    if p.name != "self"]
        positional, keyword = "POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY"
        self.assertEqual(parameters(B.Engine.extend),
                         [("state", positional), ("dev_ids", positional), ("want_last", keyword)])
        self.assertEqual(parameters(B.Engine.score),
                         [("state", positional), ("last", positional),
                          ("dev_candidate_ids", positional)])
        self.assertEqual(parameters(B.Engine.reference),
                         [("dev_prompt_ids", positional), ("dev_candidate_ids", positional)])
        self.assertEqual(parameters(B.Engine.view),
                         [("dev_ids", positional), ("start", positional), ("stop", positional)])
        self.assertEqual(parameters(B.Engine.span_ns), [("start", positional), ("end", positional)])
        for name in ("now_ns", "sync", "mark", "empty_state", "counters", "memory", "reset_peaks",
                     "host_sentinel_ns", "sensors"):
            self.assertEqual(parameters(getattr(B.Engine, name)), [], name)
        attributes, methods = members(B.Backend)
        self.assertEqual(attributes, BACKEND_ATTRIBUTES)
        self.assertEqual(methods, BACKEND_METHODS)
        for name in ("self_test", "sync_check"):
            self.assertEqual(parameters(getattr(B.Backend, name)),
                             [("probe", positional), ("deps", positional)], name)
        self.assertEqual(parameters(B.Backend.encode), [("text", positional)])
        for name in BACKEND_METHODS - {"self_test", "sync_check", "encode"}:
            self.assertEqual(parameters(getattr(B.Backend, name)), [], name)

    def test_module_imports_the_standard_library_only(self):
        tree = ast.parse((REPO / "rsi" / "backend.py").read_text(encoding="utf-8"))
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                top.add("." * node.level + (node.module or ""))
        self.assertEqual(top, {"__future__", "dataclasses", "pathlib", "typing"})
        # every other import is inside make_backend and names a module of this package
        inner = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Import):
                        inner.setdefault(node.name, set()).update(a.name for a in sub.names)
                    elif isinstance(sub, ast.ImportFrom):
                        inner.setdefault(node.name, set()).add("." * sub.level + (sub.module or ""))
        self.assertEqual(inner, {"make_backend": {".toy_backend", ".modelpin", ".torch_backend"}})


class FactoryTests(unittest.TestCase):
    ARGS = dict(execution={"dtype": "float16"}, budget={"min_free_bytes": 1},
                toy={"per_call_ns": 5}, repo_root=Path("checkout"))

    def test_factory_signature(self):
        signature = inspect.signature(B.make_backend)
        self.assertEqual([(p.name, p.kind.name, p.default is inspect.Parameter.empty)
                          for p in signature.parameters.values()],
                         [("kind", "POSITIONAL_OR_KEYWORD", True),
                          ("device", "KEYWORD_ONLY", False),
                          ("model_config", "KEYWORD_ONLY", False),
                          ("execution", "KEYWORD_ONLY", True), ("budget", "KEYWORD_ONLY", True),
                          ("toy", "KEYWORD_ONLY", True), ("repo_root", "KEYWORD_ONLY", True)])
        self.assertEqual(signature.parameters["device"].default, "cuda")
        self.assertIsNone(signature.parameters["model_config"].default)

    def test_toy_is_built_from_its_costs_and_touches_nothing_else(self):
        calls = []
        modules = stand_ins(calls)
        for name in ("rsi.torch_backend", "rsi.modelpin"):
            modules[name] = _Untouched(name)
        with mock.patch.dict(sys.modules, modules):
            made = B.make_backend("toy", **self.ARGS)
            also = B.make_backend("toy", device="cpu", model_config=Path("absent.json"),
                                  **self.ARGS)
        self.assertEqual(calls, [("ToyBackend", (self.ARGS["toy"],), {})] * 2)
        self.assertIs(calls[0][1][0], self.ARGS["toy"])
        self.assertEqual({type(made).__name__, type(also).__name__}, {"ToyBackend"})

    def test_torch_needs_a_model_config_before_anything_is_imported(self):
        untouched = {name: _Untouched(name)
                     for name in ("rsi.toy_backend", "rsi.torch_backend", "rsi.modelpin")}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, untouched):
            for model_config in (None, Path(tmp) / "model.local.json", Path(tmp)):
                for device in ("cuda", "cpu"):
                    with self.assertRaises(B.BackendUnavailable) as caught:
                        B.make_backend("torch", device=device, model_config=model_config,
                                       **self.ARGS)
                    self.assertEqual(caught.exception.code, "model_config_missing")
                    self.assertEqual(str(caught.exception), "model_config_missing")
            pin_file = Path(tmp) / "pin.json"
            pin_file.write_text("{}\n", encoding="utf-8")
            # an unknown kind or device is refused first, without naming the value
            for kind, device in (("torch", "cuda:0"), ("torch", "gpu"), ("torch", None),
                                 ("torch_cuda", "cuda"), ("Toy", "cpu"), ("", "cpu"),
                                 (None, "cpu")):
                with self.assertRaises(ValueError) as caught:
                    B.make_backend(kind, device=device, model_config=pin_file, **self.ARGS)
                self.assertNotIsInstance(caught.exception, B.BackendUnavailable)
                self.assertNotIn("cuda:0", str(caught.exception))

    def test_torch_is_built_from_the_pin_and_is_not_started(self):
        calls = []
        modules = stand_ins(calls)
        modules["rsi.toy_backend"] = _Untouched("rsi.toy_backend")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, modules):
            pin_file = Path(tmp) / "pin.json"
            pin_file.write_text("{}\n", encoding="utf-8")
            for device in ("cuda", "cpu"):
                del calls[:]
                made = B.make_backend("torch", device=device, model_config=str(pin_file),
                                      **self.ARGS)
                self.assertEqual(type(made).__name__, "TorchBackend")
                self.assertEqual(calls, [
                    ("load_model_pin", (pin_file,), {}),
                    ("TorchBackend", (("pin-of", pin_file),),
                     {"device": device, "execution": self.ARGS["execution"],
                      "budget": self.ARGS["budget"], "repo_root": self.ARGS["repo_root"]})])
            self.assertIsInstance(calls[0][1][0], Path)
            # the default device is cuda
            del calls[:]
            B.make_backend("torch", model_config=pin_file, **self.ARGS)
            self.assertEqual(calls[1][2]["device"], "cuda")


if __name__ == "__main__":
    unittest.main()
