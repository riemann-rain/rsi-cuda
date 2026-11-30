"""Identity verdict, contrasts, required metrics and the summary of a
physical session, computed from its files. The sessions are scripted
(tests/physical_fakes.py); every number is a made-up cost on a fake clock."""

import json
import shutil
import tempfile
import unittest
from fractions import Fraction as Fr
from pathlib import Path

from rsi import metrics as Mx
from rsi import physmetrics as PM
from rsi import schema as S
from tests import physical_fakes as F

_TMP = None
RUNS = {}


def run(name, *, smoke=False, **kw):
    script = kw.pop("script", None) or F.Script()
    backend = kw.pop("backend", None) or F.ScriptedBackend(script)
    with F.patched_memory():
        return F.write_session(Path(_TMP.name) / name, config=RUNS["config"], script=script,
                               backend=backend, smoke=smoke, **kw).session_dir


def setUpModule():
    global _TMP
    _TMP = tempfile.TemporaryDirectory()
    RUNS["config"] = F.write_config(Path(_TMP.name) / "cfg", **F.SMALL)
    RUNS["full"] = run("full")
    RUNS["plain"] = run("plain", smoke=True, session_index=1)
    RUNS["between"] = run("between", smoke=True,
                          script=F.Script(flip={"cell": "prefetch_deps", "block": None}))
    RUNS["within"] = run("within", smoke=True,
                         script=F.Script(flip={"cell": "on_demand", "block": 3}))
    for kind in ("torch_cuda", "torch_cpu"):
        script = F.Script()
        RUNS[kind] = run(kind, smoke=True, script=script,
                         backend=F.ScriptedBackend(script, kind=kind))


def tearDownModule():
    _TMP.cleanup()


def summary(name):
    return json.loads((RUNS[name] / "summary.json").read_text(encoding="utf-8"))


class ArithmeticTests(unittest.TestCase):
    def test_unit_values_and_medians_are_exact(self):
        blocks = [{"regime": "asap", "unit": 0, "cell": "a", "wall_ns": 3, "complete": True},
                  {"regime": "asap", "unit": 0, "cell": "a", "wall_ns": 4, "complete": True},
                  {"regime": "asap", "unit": 0, "cell": "b", "wall_ns": 10, "complete": True},
                  {"regime": "asap", "unit": 1, "cell": "b", "wall_ns": 1, "complete": False},
                  {"regime": "paced", "unit": 2, "cell": "a", "wall_ns": 10, "complete": True}]
        vals = PM.unit_values(blocks, regime="asap", statistic="block_wall_ns")
        self.assertEqual(vals["0"], {"a": Fr(7, 2), "b": Fr(10)})
        self.assertNotIn("2", vals)
        self.assertFalse(vals.get("1"))
        self.assertEqual(PM.median([Fr(1), Fr(4)]), Fr(5, 2))
        self.assertEqual(PM.median([Fr(3), Fr(1), Fr(2)]), Fr(2))
        self.assertEqual(PM.frac(Fr(-6, 4)), "-3/2")
        self.assertEqual(PM.parse("-3/2"), Fr(-3, 2))

    def test_classification_rule(self):
        seven_eighths = Fr(7, 8)

        def label(diffs, floor):
            return PM.classify(diffs, floor, min_units=8, sign_min=seven_eighths)["label"]

        self.assertEqual(label([Fr(3)] * 8, [Fr(1), Fr(-1)] * 4), "outside_noise")
        self.assertEqual(label([Fr(-3)] * 8, [Fr(1)] * 8), "outside_noise")
        self.assertEqual(label([Fr(1)] * 8, [Fr(2)] * 8), "within_noise")      # inside F
        self.assertEqual(label([Fr(3)] * 6 + [Fr(-3)] * 2, [Fr(0)] * 8), "within_noise")
        self.assertEqual(label([Fr(3)] * 7 + [Fr(-3)], [Fr(0)] * 8), "outside_noise")
        self.assertEqual(label([Fr(0)] * 8, [Fr(0)] * 8), "within_noise")      # zero median
        self.assertEqual(label([Fr(3)] * 7, [Fr(0)] * 7), "not_classified")    # too few
        out = PM.classify([Fr(3)] * 8, [Fr(1), Fr(-2)] * 4, min_units=8, sign_min=seven_eighths)
        self.assertEqual((out["floor"], out["sign_count"], out["n_units"]), (Fr(2), 8, 8))

    def test_tails_are_order_statistics(self):
        values = [5, 1, 9, 3]
        for q in (Fr(1, 10), Fr(1, 2), Fr(9, 10), Fr(1)):
            self.assertIn(PM.quantile(values, q), values)
        self.assertEqual(PM.quantile(values, Fr(9, 10)), 9)
        self.assertEqual(PM.quantile(values, Fr(1, 2)), 3)
        chunks = F.jsonl(RUNS["full"] / "chunks.jsonl")
        res = summary("full")["resources"]
        for cell, regimes in res.items():
            for regime, table in regimes.items():
                service = [c["service_ns"] for c in chunks if c["cell"] == cell
                           and c["regime"] == regime and c["kind"] == "decision"]
                tails = table["tails"]
                self.assertEqual(tails["count"], len(service))
                self.assertIn(tails["p90"], service)
                self.assertEqual(tails["max"], max(service))


class IdentityTests(unittest.TestCase):
    def test_identity_positive_control(self):
        rep = PM.identity_report(RUNS["full"])
        self.assertEqual(rep["label"], "physical")
        self.assertTrue(rep["logical_identical"])
        self.assertGreater(rep["n_requests"], 0)
        self.assertEqual(rep["mismatched"], [])

    def test_identity_negative_control_between_cells(self):
        rep = PM.identity_report(RUNS["between"])
        self.assertEqual(rep["label"], "logical_difference")
        self.assertFalse(rep["logical_identical"])
        self.assertTrue(rep["mismatched"])
        rows = F.jsonl(RUNS["between"] / "workload.text.jsonl")
        ids = {r["request_id"] for r in rows}
        self.assertEqual(rep["mismatched"], ["cell:prefetch_deps"])
        listed = {d["request_id"] for d in rep["differences"]}
        self.assertTrue(listed and listed <= ids)
        self.assertTrue((RUNS["between"] / "prefetch_deps" / "mismatch.jsonl").is_file())
        s = summary("between")
        self.assertNotIn("physical", {r.get("timing_label") for r in s["contrasts"]})
        self.assertEqual({r["label"] for r in s["contrasts"]}, {"not_classified"})

    def test_identity_negative_control_within_a_cell(self):
        rep = PM.identity_report(RUNS["within"])
        self.assertEqual(rep["label"], "nondeterministic_device")
        self.assertFalse(rep["pass_invariant"]["on_demand"])


class MetricTests(unittest.TestCase):
    EXPECTED = {
        "toy": {"gpu_ms": "simulated", "bytes_h2d": "simulated", "bytes_d2h": "simulated",
                "peak_hbm_bytes": "simulated", "peak_host_bytes": "not_measured",
                "planning_ms": "simulated", "queued_ms": "simulated",
                "verifier_cpu_ms": "not_measured", "storage_read_bytes": "measured",
                "storage_write_bytes": "measured", "all_arrived": "measured"},
        "torch_cpu": {"gpu_ms": "not_measured", "bytes_h2d": "not_measured",
                      "bytes_d2h": "not_measured", "peak_hbm_bytes": "not_measured",
                      "peak_host_bytes": "measured", "planning_ms": "measured",
                      "queued_ms": "not_measured", "verifier_cpu_ms": "not_measured",
                      "storage_read_bytes": "measured", "storage_write_bytes": "measured",
                      "all_arrived": "measured"},
        "torch_cuda": {"gpu_ms": "measured", "bytes_h2d": "measured", "bytes_d2h": "measured",
                       "peak_hbm_bytes": "measured", "peak_host_bytes": "measured",
                       "planning_ms": "measured", "queued_ms": "not_measured",
                       "verifier_cpu_ms": "not_measured", "storage_read_bytes": "measured",
                       "storage_write_bytes": "measured", "all_arrived": "measured"}}

    def test_required_metric_statuses_per_backend(self):
        # queued_ms is measured in paced blocks only; the two device sessions
        # here are smoke sessions without paced blocks.
        for name, run_name in (("toy", "full"), ("torch_cpu", "torch_cpu"),
                               ("torch_cuda", "torch_cuda")):
            rm = summary(run_name)["required_metrics"]
            for cell, metrics in rm.items():
                self.assertEqual(set(metrics), set(S.REQUIRED_METRICS), (name, cell))
                self.assertEqual(len(metrics), 20)
                for metric, status in self.EXPECTED[name].items():
                    if metric == "queued_ms" and cell == "recompute":
                        status = "not_measured"         # no paced cell
                    self.assertEqual(metrics[metric]["status"], status, (name, metric))
                for metric in PM.OUTCOME_METRICS:
                    self.assertEqual(metrics[metric]["status"], "not_measured", metric)

    def test_simulated_rows_carry_a_simulated_label(self):
        for cell, metrics in summary("full")["required_metrics"].items():
            for metric in metrics.values():
                mv = Mx.MetricValue.from_dict(metric) if hasattr(Mx, "MetricValue") \
                    else S.MetricValue.from_dict(metric)
                mv.validate()
                if metric["status"] == "simulated":
                    self.assertEqual(metric["evidence_label"], "sim_attempt")
                    self.assertIn("device_class", metric["value"])


class SummaryTests(unittest.TestCase):
    def test_summary_equals_its_rederivation(self):
        for name in ("full", "torch_cuda"):
            again = PM.summarize_session(RUNS[name], repo_root=F.REPO, write=False)
            self.assertEqual(again, summary(name), name)
            self.assertEqual(PM.render_markdown(again),
                             (RUNS[name] / "summary.md").read_text(encoding="utf-8"))

    def test_summary_lint(self):
        for name, banner in (("full", S.SIMULATED_PHYSICAL_BANNER),
                             ("torch_cuda", S.MEASURED_BANNER)):
            text = (RUNS[name] / "summary.md").read_text(encoding="utf-8")
            self.assertEqual(text.split("\n")[0], banner)
            self.assertEqual(PM.lint_physical_summary_text(text), [], name)
        text = (RUNS["full"] / "summary.md").read_text(encoding="utf-8")
        lines = text.split("\n")
        self.assertTrue(PM.lint_physical_summary_text("\n".join(lines[1:])))
        self.assertTrue(PM.lint_physical_summary_text(text + "\nthis layout is faster\n"))
        self.assertTrue(PM.lint_physical_summary_text(text.replace(PM.PHYSICAL_NOT_CLAIMED[0],
                                                                   "")))
        self.assertTrue(PM.lint_physical_summary_text(text + "\n| a | b |\n"))
        for line in lines:
            if line.startswith("|") and not set(line) <= set("|-: "):
                self.assertTrue(any(s in line for s in ("simulated", "measured", "not_",
                                                        "status", "physical", "noise",
                                                        "classified")), line)

    def test_toy_summary_gives_each_number_one_label(self):
        # On the toy backend every cost is simulated; the only measured rows
        # are the byte counts of files and the arrival counts, and the banner,
        # the header and the not-claimed list say exactly that.
        measured_rows = {"storage_read_bytes", "storage_write_bytes", "all_arrived"}
        for cell, metrics in summary("full")["required_metrics"].items():
            for name, metric in metrics.items():
                if metric["status"] == "measured":
                    self.assertIn(name, measured_rows, (cell, name))
                elif name in measured_rows:
                    self.assertEqual(metric["status"], "not_measured", (cell, name))
        text = (RUNS["full"] / "summary.md").read_text(encoding="utf-8")
        lines = text.split("\n")
        self.assertEqual(lines[0], S.SIMULATED_PHYSICAL_BANNER)
        self.assertIn(PM.STATUS_SENTENCES["simulated"], text)
        self.assertIn(f"- not claimed: {PM.TOY_NOT_CLAIMED}", lines)
        for phrase in ("every number", "any measurement at all", "one session on one machine",
                       "not a measurement"):
            self.assertNotIn(phrase, text.lower(), phrase)
        for line in lines:
            if line.startswith("|") and "| measured |" in line:
                self.assertTrue(any(f"| {n} |" in line for n in measured_rows), line)
        measured = (RUNS["torch_cuda"] / "summary.md").read_text(encoding="utf-8")
        self.assertIn(PM.STATUS_SENTENCES["measured"], measured)
        self.assertNotIn(PM.TOY_NOT_CLAIMED, measured)

    def test_summary_holds_no_session_index_path_or_device_fact(self):
        for name in ("full", "torch_cuda"):
            text = (RUNS[name] / "summary.json").read_text(encoding="utf-8")
            text += (RUNS[name] / "summary.md").read_text(encoding="utf-8")
            self.assertNotIn(RUNS[name].name, text)          # '<digest>-s0'
            self.assertNotIn("session_index", text)
            self.assertNotIn(_TMP.name, text)
            self.assertNotIn(str(F.REPO), text)
            self.assertNotIn("\\", text)
            for mark in F.INVENTORY_MARKS:
                self.assertNotIn(mark, text)

    def test_validate_session_recomputes_digests(self):
        self.assertEqual(PM.validate_session(RUNS["full"], repo_root=F.REPO,
                                             config_path=RUNS["config"]), [])
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / RUNS["full"].name
            shutil.copytree(RUNS["full"], copy)
            chunks = copy / "chunks.jsonl"
            raw = chunks.read_text(encoding="utf-8").split("\n")
            row = json.loads(raw[0])
            row["prep_ns"] += 1
            row["launch_ns"] -= 1
            raw[0] = S.canonical_json(row)
            with open(chunks, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(raw))
            problems = PM.validate_session(copy, repo_root=F.REPO, config_path=RUNS["config"])
            self.assertTrue(problems)
            self.assertTrue(any("chunks.jsonl" in p for p in problems), problems)

    def test_compare_never_pools_sessions(self):
        rep = PM.compare_sessions([RUNS["full"], RUNS["plain"]], repo_root=F.REPO,
                                  config_path=RUNS["config"])
        self.assertEqual(len(rep["sessions"]), 2)
        self.assertTrue(all(e["summary_equal"] for e in rep["sessions"]))
        self.assertTrue(rep["ok"])
        text = PM.render_compare(rep)
        self.assertIn(RUNS["full"].name, text)
        self.assertIn(RUNS["plain"].name, text)
        with self.assertRaises(PM.SessionError):         # simulated and measured apart
            PM.compare_sessions([RUNS["full"], RUNS["torch_cuda"]], repo_root=F.REPO,
                                config_path=RUNS["config"])
        bad = PM.compare_sessions([RUNS["between"]], repo_root=F.REPO,
                                  config_path=RUNS["config"])
        self.assertFalse(bad["ok"])


if __name__ == "__main__":
    unittest.main()
