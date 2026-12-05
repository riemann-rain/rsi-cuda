"""The ``live`` command line and the stage-3 refusals of the other entry
points, without Lean or a scorer model (fakes; simulated times)."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rsi import cli
from rsi import live as L
from rsi.events import RunDir, read_jsonl
from rsi.schema import canonical_json
from tests import live_fakes as F
from tests.test_live_core import _pilot

ENV_KEYS = ("RSI_LEAN_TOOLCHAIN_FILE", "RSI_LEAN_SESSION_FILE")
TASKS = ["tr_affine_01", "tr_ring_01", "tr_ring_02", "ho_det_01", "ho_norm_01"]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--repo-root", str(F.REPO), *argv])
    return code, out.getvalue(), err.getvalue()


class CliLive(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="clil-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = mock.patch.dict(os.environ, {k: "" for k in ENV_KEYS})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_exit_3_without_toolchain_or_session_record(self):
        for action in ("table", "calibrate"):
            code, _, err = run_cli("live", action, "--runs-root", str(self.tmp))
            self.assertEqual(code, 3, (action, err))
            self.assertIn("toolchain_missing", err)

    def test_exit_3_for_A3_A4(self):
        for arm in ("A3", "A4", "B0", "M1"):
            code, out, _ = run_cli("live", "run", "--arms", arm, "--runs-root", str(self.tmp))
            self.assertEqual(code, 3, arm)
        self.assertFalse(any(self.tmp.iterdir()))

    def test_exit_2_usage(self):
        self.assertEqual(run_cli("live", "run", "--arms", "A9", "--runs-root",
                                 str(self.tmp))[0], 2)
        self.assertEqual(run_cli("live", "table", "--parallel", "9", "--runs-root",
                                 str(self.tmp))[0], 2)
        self.assertEqual(run_cli("live", "predict", "--config", "configs/none.json")[0], 2)
        self.assertEqual(run_cli("live")[0], 2)

    def test_stage1_commands_refuse_stage3_exit_2(self):
        code, _, err = run_cli("run-arm", "--config", "configs/stage3.json", "--arm", "A0",
                               "--runs-root", str(self.tmp))
        self.assertEqual(code, 2)
        self.assertIn("rsi live", err)
        blk = self.tmp / "blk"
        blk.mkdir()
        (blk / "manifest.json").write_text(json.dumps({"stage": "fixed_library_online"}),
                                           encoding="utf-8")
        for argv in (("validate-manifest", str(blk / "manifest.json")),
                     ("summarize", str(blk), "--out", str(self.tmp / "s"))):
            code, _, err = run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("rsi live", err)

    def test_replay_dispatches_on_stage(self):
        with F.interfaces():
            d = self.tmp / "stage3" / "x" / "blocks" / "A0-fixed-seq_00-r0"
            d.mkdir(parents=True)
            res = F.make_core(["tr_affine_01"], out=RunDir(d), router=F.FakeRouter()).run()
            (d / "hashes.json").write_text(json.dumps(res.hashes), encoding="utf-8")
            (d / "manifest.json").write_text(json.dumps({"stage": "fixed_library_online"}),
                                             encoding="utf-8")
            with mock.patch("rsi.livereplay.replay_block",
                            return_value=([], {"ok": True})) as rb:
                code, out, _ = run_cli("replay", str(d))
        self.assertEqual(code, 0)
        self.assertTrue(rb.called)
        self.assertIn("live block", out)

    def test_replay_of_a_live_block_without_its_inputs_exits_1(self):
        # a manifest alone: hashes.json, config.json, block.json, the
        # processing log and the pilot tables are missing, so I12-I16 cannot
        # be checked and the replay fails although no checked invariant does
        d = self.tmp / "stage3" / "x" / "blocks" / "A0-fixed-seq_00-r0"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"stage": "fixed_library_online"}),
                                         encoding="utf-8")
        code, out, _ = run_cli("replay", str(d))
        self.assertEqual(code, 1)
        self.assertIn("FAILED (live block; not checked: I12, I13, I14, I15, I16)", out)
        self.assertEqual(json.loads(out[:out.rindex("}") + 1])["violations"], [])

    def _virtual_root(self, specs):
        """A stage-3 root with the synthetic pilot tables and one block per
        spec, run on the virtual clock with fake workers and the stage's own
        routers (simulated times); manifest, config and hashes as a live
        block holds them, and the schedule and session records."""
        from rsi import pilot as P
        from rsi import scorer as SC
        root = self.tmp / "stage3" / "x"
        (root / "pilot").mkdir(parents=True)
        P.write_verdict_table(root / "pilot" / P.PILOT_FILES["table"],
                              F.synthetic_verdict_table())
        SC.write_w_table(root / "pilot" / "wtable_primary.json", F.synthetic_w_table().rows())
        manifest = {"stage": "fixed_library_online", "config_digest": "c" * 64,
                    "tables": {"verdict_table": "a" * 64, "w_table": "b" * 64},
                    "model": {"record_digest": "d" * 64},
                    "resource_budget": {"calibration_digest": "e" * 64}}
        runs = {}
        for spec in specs:
            d = root / "blocks" / f"{spec.key()}-r0"
            d.mkdir(parents=True)
            res = F.make_core(TASKS, arm=spec.arm, out=RunDir(d)).run()
            for name, data in (("hashes.json", res.hashes), ("manifest.json", manifest),
                               ("config.json", F.STAGE3)):
                (d / name).write_text(json.dumps(data), encoding="utf-8")
            runs[spec.key()] = {"runs": [{"status": "complete", "dir": d.name}]}
        (root / "schedule.json").write_text(json.dumps(
            {"blocks": [dict(s.__dict__) for s in specs]}), encoding="utf-8")
        (root / "session.json").write_text(json.dumps({"blocks": runs}), encoding="utf-8")
        return root

    def test_replay_and_audit_of_a_complete_block_exit_0(self):
        with F.interfaces():
            root = self._virtual_root([L.BlockSpec("A2", "fixed", "seq_00", 0, 0)])
            block = root / "blocks" / "A2-fixed-seq_00-r0"
            code, out, err = run_cli("replay", str(block))             # nothing mocked
            self.assertEqual(code, 0, out + err)
            report = json.loads(out[:out.rindex("}") + 1])
            self.assertEqual((report["ok"], report["not_checked"], report["violations"]),
                             (True, [], []))
            self.assertEqual(set(report["invariants"].values()), {"checked"})
            self.assertTrue(out.rstrip("\n").endswith(": ok (live block)"), out[-200:])
            self.assertGreater(len(read_jsonl(block / "decisions.jsonl")), 0)
            self.assertGreater(len(read_jsonl(block / "certificates.jsonl")), 0)
            code, out, _ = run_cli("live", "audit", str(block))
            self.assertEqual(code, 0, out)
            # a record that hashes.json no longer names fails the replay (I12)
            hp = block / "hashes.json"
            hashes = json.loads(hp.read_text(encoding="utf-8"))
            del hashes["decisions"]
            hp.write_text(json.dumps(hashes), encoding="utf-8")
            code, out, _ = run_cli("replay", str(block))
            self.assertEqual(code, 1)
            self.assertIn("hashes.json has no decisions hash", out)
            self.assertIn("FAILED (live block)", out)
            # hashes.json and block.json that are not objects: a report, no traceback
            hp.write_text("[]", encoding="utf-8")
            saved = (block / "block.json").read_bytes()
            (block / "block.json").write_text("[]", encoding="utf-8")
            code, out, err = run_cli("replay", str(block))
            self.assertEqual((code, err), (1, ""))
            self.assertIn("FAILED (live block; not checked: I13)", out)
            (block / "block.json").write_bytes(saved)
            # audit without one of the two record files does not pass
            (block / "certificates.jsonl").unlink()
            code, out, _ = run_cli("live", "audit", str(block))
            self.assertEqual(code, 1)
            self.assertIn("problem: certificates.jsonl is missing", out)

    def test_replay_refuses_a_block_without_a_manifest_and_a_stage3_root(self):
        with F.interfaces():
            root = self._virtual_root([L.BlockSpec("A0", "fixed", "seq_00", 0, 0)])
            block = root / "blocks" / "A0-fixed-seq_00-r0"
            (block / "manifest.json").unlink()              # as a crashed block is written
            code, _, err = run_cli("replay", str(block))
            self.assertEqual(code, 2)
            self.assertIn("is a live block without a manifest (a calibration block or a "
                          "crashed block)", err)
            # the root holds a session.json, as a session of the physical
            # command does: the answer points to the live command
            for argv in (("replay", str(root)),
                         ("summarize", str(root), "--out", str(self.tmp / "s"))):
                code, _, err = run_cli(*argv)
                self.assertEqual(code, 2, argv)
                self.assertIn("is a root of stage fixed_library_online", err)
                self.assertIn("python -m rsi live summarize <stage3 root> --out <dir>", err)
                self.assertNotIn("physical", err)
            self.assertFalse((self.tmp / "s").exists())

    def test_summarize_writes_the_diagnosis_and_refuses_mixed_tables(self):
        with F.interfaces():
            specs = [L.BlockSpec(arm, ss, "seq_00", 0, k) for k, (arm, ss) in enumerate(
                (a, s) for a in ("A0", "A1", "A2") for s in ("fixed", "alt"))]
            root = self._virtual_root(specs)
            out_dir = self.tmp / "summary"
            code, out, err = run_cli("live", "summarize", str(root), "--out", str(out_dir))
            self.assertEqual(code, 0, out + err)
            self.assertIn("(6 blocks)", out)
            md = (out_dir / "summary.md").read_text(encoding="utf-8")
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            t17 = summary["t17"]
            self.assertGreater(t17["decisions"], 0)
            self.assertIn(f"gives A2's greedy choice in {t17['r3_reproduces']} of the "
                          f"{t17['decisions']} logged A2 decisions that are not stops "
                          "(measured).", md)
            self.assertTrue(md.rstrip("\n").endswith(f"- {summary['not_claimed'][-1]}"))
            # one block whose manifest names another score table, scorer
            # record, verdict table, calibration or config: refused
            path = root / "blocks" / "A1-alt-seq_00-r0" / "manifest.json"
            saved = path.read_bytes()
            for keys in (("tables", "w_table"), ("model", "record_digest"),
                         ("tables", "verdict_table"), ("resource_budget", "calibration_digest"),
                         ("config_digest",)):
                man = json.loads(saved)
                if len(keys) == 2:
                    man[keys[0]][keys[1]] = "0" * 64
                else:
                    man[keys[0]] = "0" * 64
                path.write_text(json.dumps(man), encoding="utf-8")
                code, _, err = run_cli("live", "summarize", str(root), "--out", str(out_dir))
                self.assertEqual(code, 1, keys)
                self.assertIn("refused: the blocks mix configs, tables, scorer records or "
                              "calibrations", err)
            path.write_bytes(saved)
            self.assertEqual(run_cli("live", "summarize", str(root), "--out",
                                     str(out_dir))[0], 0)

    def test_predict_on_synthetic_tables_exit_0(self):
        from rsi import scorer as SC
        with F.interfaces():
            cfg = json.loads(json.dumps(F.STAGE3))
            cfg["sequences"]["ids"] = ["seq_00"]
            cfg["prediction"]["draws"] = 1
            cfg_path = self.tmp / "stage3.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            s3 = L.stage3_root(self.tmp / "runs", cfg)
            _pilot(s3, F.synthetic_verdict_table())
            rows = F.synthetic_w_table().rows()
            SC.write_w_table(s3 / "pilot" / "wtable_primary.json", rows)
            hashes = []
            for _ in range(2):
                code, out, err = run_cli("live", "predict", "--config", str(cfg_path),
                                         "--runs-root", str(self.tmp / "runs"))
                self.assertEqual(code, 0, err)
                hashes.append(json.loads((s3 / "pilot" / "prediction.json").read_text(
                    encoding="utf-8"))["hash"])
            self.assertEqual(hashes[0], hashes[1])
            self.assertIn("PREDICTED", out)

    def test_run_continue_and_max_blocks_with_fakes(self):
        with F.interfaces():
            st = F.store()
            table = F.synthetic_verdict_table(st)
            root = self.tmp / "s3"
            _pilot(root, table)
            (root / "pilot" / "prediction.json").write_bytes(
                (canonical_json({"contrasts": {}}) + "\n").encode("utf-8"))

            def workers(spec):
                return (F.fake_scorer(), F.FakeChecker(table, st.actions(), role="A"),
                        F.FakeChecker(table, st.actions(), role="B"))

            kw = dict(config=F.STAGE3, repo_root=F.REPO, make_workers=workers,
                      guards=lambda: None)
            first = L.run_schedule(root, max_blocks=2, cont=False, **kw)
            self.assertEqual(len(first["ran"]), 2)
            self.assertEqual(first["remaining"], 4)
            with self.assertRaises(L.LiveRefused):
                L.run_schedule(root, max_blocks=1, cont=False, **kw)
            second = L.run_schedule(root, max_blocks=10, cont=True, **kw)
            self.assertEqual((len(second["ran"]), second["remaining"]), (4, 0))
            sched = json.loads((root / "schedule.json").read_text(encoding="utf-8"))
            self.assertEqual(sched["size"], 6)
            self.assertEqual(sorted({b["arm"] for b in sched["blocks"]}), ["A0", "A1", "A2"])


if __name__ == "__main__":
    unittest.main()
