"""Sessions of the physical command, run with the scripted stand-ins of
tests/physical_fakes.py and with the toy backend. Every number is a modelled
cost on a fake clock (simulated); nothing here measures anything."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

from rsi import cli
from rsi import physical as P
from rsi import schema as S
from rsi.backend import make_backend
from rsi.events import JsonlWriter
from tests import physical_fakes as F
from tests.executor_faults import faulty_factory

_TMP = None
FRACTION = re.compile(r"-?[0-9]+/[0-9]+")
VERSION_TAG = re.compile(r"[a-z][a-z0-9_.-]*/[0-9]+[.][0-9]+[.][0-9]+")
RUNS = {}


def toy_backend(cfg, scale=1):
    costs = dict(cfg["toy"])
    for key in ("per_call_ns", "per_position_ns", "launch_ns_per_call", "prep_ns_per_token",
                "select_ns_per_token", "h2d_ns_per_byte", "d2h_ns_per_byte"):
        costs[key] *= scale
    return make_backend("toy", execution=cfg["execution"], budget=cfg["budget"], toy=costs,
                        repo_root=F.REPO)


def toy_session(name, *, config=None, scale=1, session_index=0, **kw):
    root = Path(_TMP.name) / name
    config = config or F.write_config(root / "cfg", **F.SMALL)
    backend = toy_backend(P.load_physical_config(config), scale)
    return P.run_session(config, backend, repo_root=F.REPO, runs_root=root / "runs",
                         session_index=session_index, **kw)


def setUpModule():
    global _TMP
    _TMP = tempfile.TemporaryDirectory()
    root = Path(_TMP.name)
    small = F.write_config(root / "small", **F.SMALL)
    RUNS["small"] = small
    script = F.Script()
    lines = []
    writes = []
    real = JsonlWriter.append_batch

    def logged(self, rows):
        script.calls.append(("writer", "append", 0))
        writes.append(len(rows))
        return real(self, rows)

    with F.patched_memory(), mock.patch.object(JsonlWriter, "append_batch", logged):
        RUNS["full"] = F.write_session(root / "full", config=small, script=script,
                                       notify=lines.append)
    RUNS["full_calls"] = list(script.calls)
    RUNS["full_lines"] = lines
    slow = F.Script(extra_ns={"prefetch": 5_000_000})
    with F.patched_memory():
        RUNS["slow"] = F.write_session(root / "slow", config=small, script=slow)
    for k in (0, 1):
        RUNS[f"toy{k}"] = toy_session(f"toy{k}", config=small, session_index=k, smoke=True)
    RUNS["toy10"] = toy_session("toy10", config=small, scale=10, smoke=True)


def tearDownModule():
    _TMP.cleanup()


def text_files(d):
    return {k: v for k, v in F.session_files(d).items()}


class SessionFilesTests(unittest.TestCase):
    def test_session_writes_every_file_and_manifests_validate(self):
        res = RUNS["full"]
        self.assertEqual((res.status, res.reason, res.label), ("complete", None, "physical"))
        d = res.session_dir
        self.assertEqual(d.parent.name, "physical")
        names = set(F.session_files(d))
        for name in ("config.json", "session.json", "schedule.json", "host.json",
                     "workload.json", "workload.text.jsonl", "tokens.json",
                     "workload.tokens.jsonl", "chunks.jsonl", "blocks.jsonl", "summary.json",
                     "summary.md"):
            self.assertIn(name, names)
        self.assertTrue(any(n.startswith("logic/") and n.endswith("/manifest.json")
                            for n in names))
        cells = ("recompute", "on_demand", "on_demand-twin", "prefetch_deps")
        for cell in cells:
            for name in ("manifest.json", "choices.jsonl", "hashes.json"):
                self.assertIn(f"{cell}/{name}", names)
            self.assertNotIn(f"{cell}/mismatch.jsonl", names)
            m = S.RunManifest.from_dict(json.loads((d / cell / "manifest.json").read_text(
                encoding="utf-8")))
            self.assertEqual((m.stage, m.arm), ("physical_factorial", "A3"))
            self.assertEqual(m.factors["layout"], cell.replace("-twin", ""))
        self.assertEqual(json.loads((d / "on_demand" / "manifest.json").read_text(
            encoding="utf-8"))["factors"]["physical_arm"], "B0")
        session = json.loads((d / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["status"], session["stage"]),
                         ("complete", "physical_factorial"))
        self.assertEqual([c["cell"] for c in session["cells"]], list(cells))

    def test_cell_manifests_differ_only_in_run_id_and_factors(self):
        d = RUNS["full"].session_dir
        manifests = {}
        for cell in ("recompute", "on_demand", "on_demand-twin", "prefetch_deps"):
            m = json.loads((d / cell / "manifest.json").read_text(encoding="utf-8"))
            manifests[cell] = {k: v for k, v in m.items() if k not in ("run_id", "factors")}
            self.assertTrue(m["run_id"].endswith("-" + cell))
        first = manifests["recompute"]
        for cell, rest in manifests.items():
            self.assertEqual(rest, first, cell)

    def test_logical_files_are_byte_identical_across_cells(self):
        for run in ("full", "toy0"):
            d = RUNS[run].session_dir
            ref = (d / "recompute" / "choices.jsonl").read_bytes()
            self.assertTrue(ref)
            for cell in ("on_demand", "on_demand-twin", "prefetch_deps"):
                self.assertEqual((d / cell / "choices.jsonl").read_bytes(), ref, (run, cell))

    def test_two_toy_sessions_have_identical_files(self):
        a = F.session_files(RUNS["toy0"].session_dir)
        b = F.session_files(RUNS["toy1"].session_dir)
        self.assertEqual(set(a), set(b))
        differ = sorted(n for n in a if a[n] != b[n])
        self.assertTrue(all(n == "session.json" or n.endswith("host.json") for n in differ),
                        differ)
        self.assertEqual(RUNS["toy0"].label, "physical")

    def test_records_hold_no_floats(self):
        d = RUNS["full"].session_dir
        for name, raw in F.session_files(d).items():
            if not name.endswith(".jsonl"):
                continue
            for line in raw.decode("utf-8").split("\n"):
                if line:
                    self.assertEqual(S.canonical_json(json.loads(line)), line, name)
        for row in F.jsonl(d / "chunks.jsonl"):
            S.ChunkRecord.from_dict(row)
        for row in F.jsonl(d / "blocks.jsonl"):
            S.BlockRecord.from_dict(row)

    def test_toy_numbers_are_labelled_simulated(self):
        d = RUNS["toy0"].session_dir
        session = json.loads((d / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["number_status"], session["clock"], session["backend_kind"]),
                         ("simulated", "fake", "toy"))
        for name in ("chunks.jsonl", "blocks.jsonl"):
            for row in F.jsonl(d / name):
                self.assertEqual((row["status"], row["clock"]), ("simulated", "fake"))
        md = (d / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(md.split("\n")[0], S.SIMULATED_PHYSICAL_BANNER)

    def test_no_host_fact_outside_host_json(self):
        d = RUNS["full"].session_dir
        for name, raw in F.session_files(d).items():
            text = raw.decode("utf-8")
            for mark in F.INVENTORY_MARKS:
                if name == "host.json":
                    continue
                self.assertNotIn(mark, text, name)
        self.assertIn(F.INVENTORY_MARKS[0], (d / "host.json").read_text(encoding="utf-8"))
        for line in RUNS["full_lines"]:
            for mark in F.INVENTORY_MARKS:
                self.assertNotIn(mark, line)

    def test_host_json_key_set_and_no_path_separator(self):
        for run in ("full", "toy0"):
            host = json.loads((RUNS[run].session_dir / "host.json").read_text(encoding="utf-8"))
            self.assertEqual(sorted(host), sorted(P.HOST_KEYS))

            def strings(obj):
                if isinstance(obj, str):
                    yield obj
                elif isinstance(obj, dict):
                    for k, v in obj.items():
                        yield k
                        yield from strings(v)
                elif isinstance(obj, list):
                    for v in obj:
                        yield from strings(v)

            for s in strings(host):
                if FRACTION.fullmatch(s) or VERSION_TAG.fullmatch(s):   # n/d, name/x.y.z
                    continue
                self.assertNotIn("/", s, run)
                self.assertNotIn("\\", s, run)


class RefusalAfterStartTests(unittest.TestCase):
    """A refusal after the backend has started: the session directory is
    written with status refused and its reason code, host.json is present,
    no block is measured, and the command line exits 3."""

    def assert_refused(self, res, code):
        self.assertEqual((res.status, res.reason, res.label), ("refused", code, None))
        session = json.loads((res.session_dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["status"], session["reason"]), ("refused", code))
        host = json.loads((res.session_dir / "host.json").read_text(encoding="utf-8"))
        self.assertTrue(host["status"].startswith("refused"), host["status"])
        for name in ("chunks.jsonl", "blocks.jsonl", "summary.json", "summary.md"):
            path = res.session_dir / name
            self.assertFalse(path.is_file() and path.read_text(encoding="utf-8").strip(),
                             name)

    def test_workload_over_a_ceiling_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = F.write_config(Path(tmp) / "cfg",
                                    workload={"sequences": ["seq_02"], "max_candidates": 2},
                                    schedule=F.SMALL["schedule"])
            backend = toy_backend(P.load_physical_config(config))
            res = P.run_session(config, backend, repo_root=F.REPO,
                                runs_root=Path(tmp) / "runs", smoke=True)
            self.assert_refused(res, "workload_ceiling")

    def test_failed_selftest_on_the_toy_backend_is_refused(self):
        from rsi.backend import BackendUnavailable
        from rsi.toy_backend import ToyBackend
        with tempfile.TemporaryDirectory() as tmp:
            backend = toy_backend(P.load_physical_config(RUNS["small"]))
            with mock.patch.object(ToyBackend, "self_test",
                                   side_effect=BackendUnavailable("adapter_selftest")):
                res = P.run_session(RUNS["small"], backend, repo_root=F.REPO,
                                    runs_root=Path(tmp) / "runs", smoke=True)
            self.assert_refused(res, "adapter_selftest")


class SessionProtocolTests(unittest.TestCase):
    def test_records_are_written_only_between_blocks(self):
        calls = RUNS["full_calls"]
        self.assertTrue(any(c[0] == "writer" for c in calls))
        for i, call in enumerate(calls):
            if call[0] != "writer":
                continue
            nxt = next((c for c in calls[i + 1:] if c[0] != "writer"), None)
            self.assertTrue(nxt is None or nxt[1] in ("reset", "sentinel"), (i, nxt))

    def test_block_reset_and_gap(self):
        calls = [c for c in RUNS["full_calls"] if c[0] != "writer"]
        last = {}
        for cell, call, _ in calls:
            if call in ("decide", "prefetch"):
                self.assertIn(last.get(cell), ("reset", "decide", "prefetch"), cell)
            last[cell] = call
        d = RUNS["full"].session_dir
        gap = json.loads((d / "schedule.json").read_text(encoding="utf-8"))["block_gap_ns"]
        blocks = sorted(F.jsonl(d / "blocks.jsonl"), key=lambda b: b["start_ns"])
        for a, b in zip(blocks, blocks[1:]):
            self.assertGreaterEqual(b["start_ns"] - a["end_ns"], gap)
        self.assertEqual({b["gap_overrun_ns"] for b in blocks}, {0})

    def test_no_retained_state_outlives_its_block(self):
        blocks = F.jsonl(RUNS["toy0"].session_dir / "blocks.jsonl")
        self.assertEqual(len({b["hbm_allocated_start_bytes"] for b in blocks}), 1)
        self.assertTrue(any(b["state_bytes_peak"] > 0 for b in blocks))

    def test_soak_rows_are_recorded_and_excluded_by_rule(self):
        d = RUNS["full"].session_dir
        blocks = F.jsonl(d / "blocks.jsonl")
        self.assertTrue([b for b in blocks if b["regime"] == "soak"])
        schedule = json.loads((d / "schedule.json").read_text(encoding="utf-8"))
        self.assertNotIn("soak", {b["regime"] for b in schedule["blocks"]})
        summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        cfg = P.load_physical_config(RUNS["small"])
        for row in summary["contrasts"]:
            expected = cfg["schedule"][row["regime"] + "_cycles"] * 2
            self.assertEqual(row["n_units"], expected, row["contrast"])

    def test_paced_queue_waits_are_exact_on_the_fake_clock(self):
        rows = [c for c in F.jsonl(RUNS["full"].session_dir / "chunks.jsonl")
                if c["regime"] == "paced" and c["kind"] == "decision"]
        self.assertTrue(rows)
        for c in rows:
            self.assertEqual(c["queue_wait_ns"], c["start_ns"] - c["release_ns"])
            self.assertGreaterEqual(c["queue_wait_ns"], 0)
        for c in F.jsonl(RUNS["full"].session_dir / "chunks.jsonl"):
            if c["regime"] != "paced":
                self.assertIsNone(c["queue_wait_ns"])

    def test_prefetch_overrun_is_charged_as_queue_time(self):
        def event_waits(run):
            by_block = defaultdict(list)
            for c in F.jsonl(RUNS[run].session_dir / "chunks.jsonl"):
                if c["regime"] == "paced" and c["cell"] == "prefetch_deps":
                    by_block[c["block_no"]].append(c)
            waits = []
            for chunks in by_block.values():
                for a, b in zip(chunks, chunks[1:]):
                    if a["kind"] == "prefetch" and b["kind"] == "decision":
                        waits.append(b["queue_wait_ns"])
            return waits
        slow, plain = event_waits("slow"), event_waits("full")
        self.assertTrue(slow)
        self.assertEqual(len(slow), len(plain))
        self.assertGreater(sum(slow), sum(plain))
        self.assertTrue(all(w > 0 for w in slow))

    def test_interrupted_session_is_incomplete(self):
        for error, reason in (("interrupt", "interrupted"), ("execution", "device_error")):
            with tempfile.TemporaryDirectory() as tmp:
                script = F.Script(stop={"cell": "on_demand", "block": 2, "after": 1,
                                        "error": error})
                with F.patched_memory():
                    res = F.write_session(Path(tmp), script=script, smoke=True)
                self.assertEqual((res.status, res.reason), ("incomplete", reason))
                session = json.loads((res.session_dir / "session.json").read_text(
                    encoding="utf-8"))
                self.assertEqual((session["status"], session["reason"]),
                                 ("incomplete", reason))
                host = json.loads((res.session_dir / "host.json").read_text(encoding="utf-8"))
                self.assertTrue(host["status"].startswith("incomplete"), host["status"])
                self.assertEqual(cli.physical_exit_code(res.status, res.label), 1)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = cli.main(["--repo-root", str(F.REPO), "physical", "compare",
                                     str(res.session_dir)])
                self.assertEqual(code, 1, out.getvalue())

    def test_existing_session_directory_is_refused(self):
        root = RUNS["toy0"].session_dir.parents[2]
        before = F.session_files(RUNS["toy0"].session_dir)
        with self.assertRaises(P.SessionDirError):
            toy_session("toy0", config=RUNS["small"], session_index=0, smoke=True)
        self.assertEqual(F.session_files(RUNS["toy0"].session_dir), before)
        self.assertTrue(root.is_dir())

    def test_runs_root_inside_the_repository_must_be_under_runs(self):
        target = F.REPO / "physical-sessions-here"
        self.assertFalse(target.exists())
        with self.assertRaises(P.SessionDirError):
            P.run_session(F.CONFIG, F.ScriptedBackend(), repo_root=F.REPO, runs_root=target,
                          smoke=True, executor_factory=F.scripted_factory(F.Script()))
        self.assertFalse(target.exists())

    def test_overrides_mark_the_session(self):
        full = json.loads((RUNS["full"].session_dir / "session.json").read_text(
            encoding="utf-8"))
        self.assertTrue(full["preregistered"])
        smoke = json.loads((RUNS["toy0"].session_dir / "session.json").read_text(
            encoding="utf-8"))
        self.assertFalse(smoke["preregistered"])
        self.assertTrue(smoke["overrides"])
        self.assertFalse(json.loads((RUNS["toy0"].session_dir / "summary.json").read_text(
            encoding="utf-8"))["session"]["preregistered"])

    def test_speed_does_not_change_logical_records(self):
        a, b = RUNS["toy0"].session_dir, RUNS["toy10"].session_dir
        logical = ["workload.json", "workload.text.jsonl", "tokens.json",
                   "workload.tokens.jsonl"]
        for cell in ("recompute", "on_demand", "on_demand-twin", "prefetch_deps"):
            logical.append(f"{cell}/choices.jsonl")
        for name in logical:
            self.assertEqual((a / name).read_bytes(), (b / name).read_bytes(), name)
        self.assertNotEqual((a / "chunks.jsonl").read_bytes(),
                            (b / "chunks.jsonl").read_bytes())
        for name in ("recompute", "prefetch_deps"):
            ha = json.loads((a / name / "hashes.json").read_text(encoding="utf-8"))
            hb = json.loads((b / name / "hashes.json").read_text(encoding="utf-8"))
            self.assertEqual(ha["logical_hash"], hb["logical_hash"])

    def test_planted_state_faults_give_logical_difference(self):
        # library_keyed_by_index is left out here: on the committed trace the
        # libraries at equal positions of first use carry the same macros, so
        # that fault changes no bit in a session (tests/test_executor.py plants
        # it on a workload where it does).
        root = Path(_TMP.name) / "faults"
        config = F.write_config(root / "cfg", workload={"sequences": ["seq_02", "seq_03"]},
                                schedule={"asap_cycles": 1, "paced_cycles": 1,
                                          "block_gap_ns": 1000})
        for fault in ("candidate_state_not_renewed", "previous_task_state_reused",
                      "positions_shifted"):
            res = toy_session(f"fault-{fault}", config=config,
                              layouts=["on_demand", "prefetch_deps"],
                              executor_factory=faulty_factory(fault, "prefetch_deps"))
            self.assertEqual((res.status, res.label), ("complete", "logical_difference"), fault)
            self.assertEqual(cli.physical_exit_code(res.status, res.label), 1)
            self.assertTrue((res.session_dir / "prefetch_deps" / "mismatch.jsonl").is_file())
            summary = json.loads((res.session_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["identity"]["mismatched"])
            self.assertEqual({r["label"] for r in summary["contrasts"]}, {"not_classified"})


if __name__ == "__main__":
    unittest.main()
