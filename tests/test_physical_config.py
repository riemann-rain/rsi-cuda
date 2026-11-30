"""The physical config: its own loader, its digest, and the effective config
that names a session. Synthetic configs are written to a temporary folder."""

import json
import tempfile
import unittest
from pathlib import Path

from rsi import manifest as M
from rsi import physical as P
from rsi.schema import sha256_hex
from tests.physical_fakes import CONFIG, REPO, ScriptedBackend


def write(root, cfg, name="physical.json", indent=2):
    path = Path(root) / name
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(cfg, indent=indent) + "\n")
    return path


class PhysicalConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.raw = json.loads(CONFIG.read_text(encoding="utf-8"))

    def test_committed_config_loads(self):
        cfg = P.load_physical_config(CONFIG)
        self.assertEqual(tuple(cfg), P.PHYSICAL_CONFIG_KEYS)
        self.assertEqual(cfg["stage"], "physical_factorial")
        self.assertEqual(cfg["logic"], {"config": "configs/stage1.json", "arm": "A3",
                                        "seed_set": "fixed"})
        self.assertEqual(cfg["cells"]["asap"],
                         ["recompute", "on_demand", "on_demand-twin", "prefetch_deps"])
        self.assertEqual(len(P.physical_config_digest(cfg)), 64)

    def test_selftest_tolerance_is_a_gross_error_guard(self):
        # segmented against one uncached pass: a bound that catches offset
        # errors with room for 16-bit rounding; bit identity across layouts
        # is the equality check, not this bound
        self.assertEqual(P.load_physical_config(CONFIG)["execution"]["selftest_tolerance"],
                         "1/4")

    def test_floats_unknown_keys_and_absolute_paths_are_refused(self):
        drive = chr(67) + ":" + "/models/x.json"
        cases = [("schedule", "soak_tolerance", 0.02), ("toy", "per_call_ns", 2.0e6),
                 ("budget", "device_fraction_of_free", 0.75), ("logic", "config", drive),
                 ("logic", "config", "/" + "abs/stage1.json"), ("workload", "colour", 1)]
        for k, (section, key, value) in enumerate(cases):
            cfg = json.loads(json.dumps(self.raw))
            cfg[section][key] = value
            with self.assertRaises(P.PhysicalError, msg=(section, key)):
                P.load_physical_config(write(self.tmp, cfg, f"c{k}.json"))
        cfg = dict(self.raw, extra_section={})
        with self.assertRaises(P.PhysicalError):
            P.load_physical_config(write(self.tmp, cfg, "extra.json"))

    def test_digest_ignores_file_formatting(self):
        a = P.load_physical_config(write(self.tmp, self.raw, "a.json", indent=None))
        b = P.load_physical_config(write(self.tmp, self.raw, "b.json", indent=4))
        self.assertEqual(P.physical_config_digest(a), P.physical_config_digest(b))
        self.assertEqual(P.physical_config_digest(a),
                         P.physical_config_digest(P.load_physical_config(CONFIG)))
        changed = json.loads(json.dumps(self.raw))
        changed["schedule"]["seed"] += 1
        c = P.load_physical_config(write(self.tmp, changed, "c.json"))
        self.assertNotEqual(P.physical_config_digest(a), P.physical_config_digest(c))

    def test_effective_digest_changes_with_backend_and_model_record(self):
        cfg = P.load_physical_config(CONFIG)
        record = ScriptedBackend().model_record()
        base = P.effective_config(cfg, model_record=record, backend_kind="toy",
                                  device_class="toy")
        digest = sha256_hex(base)
        other_model = dict(record, weights_sha256="1" * 64)
        variants = [P.effective_config(cfg, model_record=other_model, backend_kind="toy",
                                       device_class="toy"),
                    P.effective_config(cfg, model_record=record, backend_kind="torch_cuda",
                                       device_class="cuda"),
                    P.effective_config(cfg, model_record=record, backend_kind="torch_cpu",
                                       device_class="cpu")]
        digests = {sha256_hex(v) for v in variants}
        self.assertEqual(len(digests), 3)
        self.assertNotIn(digest, digests)
        self.assertEqual(digest, sha256_hex(P.effective_config(
            cfg, model_record=dict(record), backend_kind="toy", device_class="toy")))

    def test_stage1_loader_still_rejects_the_physical_config(self):
        with self.assertRaises(M.ManifestError):
            M.load_config(CONFIG)
        found, _ = M.find_config(REPO, P.physical_config_digest(P.load_physical_config(CONFIG)))
        self.assertIsNone(found)
        with self.assertRaises(P.PhysicalError):
            P.load_physical_config(REPO / "configs" / "stage1.json")


if __name__ == "__main__":
    unittest.main()
