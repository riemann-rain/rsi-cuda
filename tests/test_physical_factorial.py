"""Paired open-loop costs on a scripted clock, including synthetic CPU records."""

import contextlib
import io
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

from rsi import cli, factorial, physical, physmetrics, schema
from tests import physical_fakes as F


A2_CONFIG = F.REPO / "configs" / "physical_a2.json"
# The median of these paired differences differs from the difference of medians.
LAYOUT_DELAY = {"A2": [10, 20, 80, 90], "A3": [50, 10, 200, 15]}
TWIN_DELAY = {"A2": 3, "A3": 8}


def timed_session(root, arm):
    """Plant a known per-cell delay in the first decision of each block."""
    script = F.Script()
    run_block = physical.run_block

    def block(*args, meta, **kwargs):
        delay = 0
        if meta["cell"] == "prefetch_deps":
            sequence = int(meta["seq_id"].split("_")[1])
            delay = LAYOUT_DELAY[arm][sequence]
            if arm == "A3" and meta["row"] == 0:
                delay += 1  # one of four Williams-square rows; mean adds 1/4 ns
        elif meta["cell"] == "on_demand-twin":
            delay = TWIN_DELAY[arm]
        script.extra_ns[("decision", 0)] = delay
        return run_block(*args, meta=meta, **kwargs)

    with mock.patch.object(physical, "run_block", block):
        result = F.write_session(root, config=A2_CONFIG if arm == "A2" else F.CONFIG,
                                 script=script, smoke=True)
    if result.label != "physical":
        raise AssertionError(f"{arm} scripted session failed: {result.reason or result.label}")
    return result.session_dir


@contextlib.contextmanager
def replace_bytes(path, data):
    """Temporarily change one file in the class's disposable sessions."""
    original = path.read_bytes()
    path.write_bytes(data)
    try:
        yield
    finally:
        path.write_bytes(original)


class FactorialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.a2 = timed_session(cls.root, "A2")
        cls.a3 = timed_session(cls.root, "A3")

    def test_paired_interaction_and_controls(self):
        report = factorial.compare_factorial([self.a3, self.a2], repo_root=F.REPO)
        self.assertEqual(report["banner"], schema.SIMULATED_PHYSICAL_BANNER)
        self.assertEqual(report["number_status"], "simulated")
        self.assertEqual(set(report["sessions"]), {"A2", "A3"})
        row = next(r for r in report["rows"] if r["regime"] == "asap"
                   and r["statistic"] == "block_wall_ns")
        self.assertEqual((row["status"], row["unit"], row["n_units"]), ("available", "ns", 4))
        self.assertTrue(row["primary"])
        units = {(u["cycle"], u["seq_id"]): u for u in row["units"]}
        self.assertEqual(set(units), {(0, f"seq_{i:02}") for i in range(4)})
        for i, (a2, a3) in enumerate(zip(LAYOUT_DELAY["A2"], LAYOUT_DELAY["A3"])):
            with self.subTest(sequence=i):
                unit = units[0, f"seq_{i:02}"]
                self.assertEqual(Fraction(unit["a2_layout_diff"]), a2)
                self.assertEqual(Fraction(unit["a3_layout_diff"]), a3 + Fraction(1, 4))
                self.assertEqual(Fraction(unit["interaction"]), a3 - a2 + Fraction(1, 4))
                self.assertEqual(Fraction(unit["a2_twin_diff"]), TWIN_DELAY["A2"])
                self.assertEqual(Fraction(unit["a3_twin_diff"]), TWIN_DELAY["A3"])
        self.assertEqual(row["median_interaction"], "61/4")

    def test_cli_writes_labelled_reports(self):
        out = self.root / "report"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            code = cli.main(["--repo-root", str(F.REPO), "physical", "factorial", str(self.a2),
                             str(self.a3), "--out", str(out)])
        self.assertEqual(code, cli.EXIT_OK, stdout.getvalue())
        self.assertEqual(stdout.getvalue().splitlines()[0], schema.SIMULATED_PHYSICAL_BANNER)
        self.assertEqual((out / "factorial.md").read_text(encoding="utf-8").splitlines()[0],
                         schema.SIMULATED_PHYSICAL_BANNER)
        report = json.loads((out / "factorial.json").read_text(encoding="utf-8"))
        self.assertEqual(report["number_status"], "simulated")
        self.assertEqual(set(report["sessions"]), {"A2", "A3"})

    def test_duplicate_or_missing_arm_fails(self):
        for inputs in ([self.a2], [self.a2, self.a2], [self.a2, self.root / "missing"]):
            with self.subTest(inputs=inputs), self.assertRaises(physmetrics.SessionError):
                factorial.compare_factorial(inputs, repo_root=F.REPO)

    def test_resource_interaction_keeps_fractional_block_means_and_missing_peaks(self):
        blocks = []
        for cell, readings in ((factorial.B0, (10, 11)), (factorial.B1, (17, 17)),
                               (factorial.TWIN, (10, 10))):
            for value in readings:
                blocks.append(dict(regime="asap", cycle=0, seq_id="s", unit=0, cell=cell,
                                   complete=True, hbm_allocated_peak_bytes=value))
        settings = {"device_class": "cuda", "physical": {"analysis": {"primary": []}}}
        a2 = dict(schedule={"blocks": blocks}, blocks=blocks, settings=settings)
        a3_blocks = [dict(b, hbm_allocated_peak_bytes=20) for b in blocks]
        sessions = {"A2": a2, "A3": dict(a2, blocks=a3_blocks)}
        row = factorial._row(sessions, "asap", "hbm_allocated_peak_bytes")
        self.assertEqual((row["unit"], row["median_interaction"]), ("bytes", "-13/2"))
        self.assertEqual(row["max_abs_twin"]["A2"], "1/2")
        a3_blocks[-1]["hbm_allocated_peak_bytes"] = None
        row = factorial._row(sessions, "asap", "hbm_allocated_peak_bytes")
        self.assertEqual((row["n_units"], row["status"], row["median_interaction"]),
                         (0, "unavailable", None))
        self.assertIsNone(row["max_abs_twin"]["A3"])

    def test_changed_file_fails_without_emitting_report(self):
        records = self.a3 / "on_demand" / "choices.jsonl"
        out = self.root / "bad-report"
        text = io.StringIO()
        with replace_bytes(records, b""), contextlib.redirect_stdout(text), \
                contextlib.redirect_stderr(text):
            code = cli.main(["--repo-root", str(F.REPO), "physical", "factorial", str(self.a2),
                             str(self.a3), "--out", str(out)])
        self.assertEqual(code, cli.EXIT_CHECK_FAILED, text.getvalue())
        self.assertFalse((out / "factorial.json").exists())
        self.assertFalse((out / "factorial.md").exists())

    def test_mixed_evidence_and_incomplete_sessions_fail(self):
        path = self.a3 / "session.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        for fields in ({"number_status": "measured"}, {"status": "incomplete"}):
            with self.subTest(fields=fields):
                payload = schema.canonical_json(dict(original, **fields)).encode() + b"\n"
                with replace_bytes(path, payload), self.assertRaises(physmetrics.SessionError):
                    factorial.compare_factorial([self.a2, self.a3], repo_root=F.REPO)

    def test_unavailable_device_metric_and_mixed_backends(self):
        with F.patched_memory():
            cpu = [F.write_session(self.root, config=config, smoke=True,
                                   backend=F.ScriptedBackend(kind="torch_cpu")).session_dir
                   for config in (A2_CONFIG, F.CONFIG)]
        report = factorial.compare_factorial(cpu, repo_root=F.REPO)
        self.assertTrue(report["banner"].startswith("MEASURED"))
        self.assertEqual(report["number_status"], "measured")
        row = next(r for r in report["rows"] if r["statistic"] == "device_span_ns")
        self.assertEqual((row["status"], row["n_units"], row["expected_units"]),
                         ("unavailable", 0, 4))
        self.assertIsNone(row["median_interaction"])
        self.assertTrue(all(u["interaction"] is None for u in row["units"]))
        byte_rows = [r for r in report["rows"] if r["unit"] == "bytes"]
        self.assertEqual({r["statistic"] for r in byte_rows}, set(factorial.DEVICE_BYTES))
        for resource in byte_rows:
            self.assertEqual((resource["n_units"], resource["median_interaction"]), (0, None))
        with self.assertRaises(physmetrics.SessionError):
            factorial.compare_factorial([self.a2, cpu[1]], repo_root=F.REPO)

    def test_block_must_match_its_scheduled_cycle(self):
        # The old per-session file hash and pass checks alone do not bind cycle.
        blocks = self.a3 / "blocks.jsonl"
        rows = F.jsonl(blocks)
        next(r for r in rows if r["regime"] == "asap")["cycle"] += 1
        data = "".join(schema.canonical_json(r) + "\n" for r in rows).encode()
        path = self.a3 / "session.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["files"][blocks.name] = schema.sha256_bytes(data)
        with replace_bytes(blocks, data), replace_bytes(path, schema.canonical_json(meta).encode()), \
                self.assertRaises(physmetrics.SessionError):
            factorial.compare_factorial([self.a2, self.a3], repo_root=F.REPO)


if __name__ == "__main__":
    unittest.main()

