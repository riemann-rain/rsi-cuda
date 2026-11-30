"""Unit tests for rsi.manifest: config loading, seeds, digests, arrivals,
manifest assembly and validation.

The fixture tree built here is a small synthetic stand-in (labelled
synthetic) written to a temporary directory; it never enters fixtures/.
"""

import json
import tempfile
import unittest
from pathlib import Path

from rsi import manifest as M
from rsi import schema as S

REPO = Path(__file__).resolve().parents[1]
STAGE1 = REPO / "configs" / "stage1.json"


def hexd(c):
    return c * 64


def synthetic_catalog():
    rows = []

    def row(tid, split, fam, src, tpl, op, vg, same=None):
        rows.append({"task_id": tid, "split": split, "source_group": src, "template_group": tpl,
                     "family_id": fam, "operation_id": op, "variant_group": vg,
                     "statement_hash": hexd("1"), "context_hash": hexd("2"),
                     "theorem_fingerprint": hexd("3"), "skeleton_hash": hexd("4"),
                     "references_hidden": True, "lean_check": "verifier_and_direct",
                     "same_source_of": same})

    for i in range(1, 4):
        row(f"syn_tr_{i:02d}", "train", "fam_a", "src_a", "tpl_a", "op_x", "vg_a")
    row("syn_dev_01", "dev", "fam_d", "src_d", "tpl_d", "op_x", "vg_d")
    for i in range(1, 3):
        row(f"syn_ho_{i:02d}", "heldout", "fam_h", "src_h", "tpl_h", "op_x", "vg_h")
    row("syn_diag_01", "diag_same_source", "fam_a", "src_a", "tpl_a", "op_x", "vg_a", "vg_a")
    return rows


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class MiniRepo:
    """Synthetic repository: configs/, rsi/ (one stub file), fixtures/, arrivals."""

    def __init__(self, root: Path):
        self.root = root
        self.config = M.load_config(STAGE1)
        write_json(root / "configs" / "stage1.json", self.config)
        write_text(root / "rsi" / "__init__.py", '"""synthetic stub"""\n')
        fx = root / "fixtures"
        self.catalog = synthetic_catalog()
        write_json(fx / "catalog.json", self.catalog)
        write_json(fx / "actions.json", {"version": "actions-0.1.0", "actions": [
            {"action_id": "ring_close"}, {"action_id": "omega_close"}]})
        write_text(fx / "lean" / "RsiLean" / "Common.lean", "-- synthetic stub\n")
        write_text(fx / "tasks" / "train" / "syn_tr_01" / "Challenge.lean", "-- synthetic\n")
        write_text(fx / "tasks" / "train" / ".gitkeep", "")
        write_json(fx / "sim" / "syn_tr_01.json", {"synthetic": True})
        write_text(fx / "README.md", "synthetic\n")
        M.generate_arrivals(root / "configs" / "stage1.json", root)

    def manifest(self, arm="A2", seed_set="fixed"):
        return M.build_manifest(self.config, arm, repo_root=self.root, seed_set=seed_set)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cfg = M.load_config(STAGE1)

    def tearDown(self):
        self._tmp.cleanup()

    def write_cfg(self, cfg, raw=None):
        p = self.tmp / "c.json"
        if raw is not None:
            p.write_bytes(raw)
        else:
            write_json(p, cfg)
        return p

    def test_stage1_loads(self):
        self.assertEqual(self.cfg["stage"], "fixture_fake_clock")
        self.assertEqual(self.cfg["verification"]["evidence_label"], "sim_check")

    def test_digest_ignores_formatting(self):
        p = self.write_cfg(None, raw=json.dumps(self.cfg, sort_keys=True).encode("utf-8"))
        self.assertEqual(M.config_digest(M.load_config(p)), M.config_digest(self.cfg))

    def test_rejections(self):
        bad = []
        c = dict(self.cfg, extra=1)
        bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["costs"]["jitter_pct"] = 0.2; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["budget"]["deadline_ns"] = 8.0e7; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["seed_sets"]["fixed"]["router"] = 1.5; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["stage"] = "pinned_lean"; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["stage"] = "no_such_stage"; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["lean"]["enabled"] = True; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["verification"]["evidence_label"] = "lean_kernel"; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); del c["budget"]; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["sequences"]["ids"] = ["seq_00", "seq_00"]; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["arrivals_path"] = "../outside.json"; bad.append(c)
        c = json.loads(json.dumps(self.cfg)); c["concurrency"]["prover_slots"] = 0; bad.append(c)
        for cfg in bad:
            with self.assertRaises(M.ManifestError):
                M.load_config(self.write_cfg(cfg))
        with self.assertRaises(M.ManifestError):
            M.load_config(self.write_cfg(None, raw=b"\xef\xbb\xbf" + STAGE1.read_bytes()))

    def test_derive_seed(self):
        s = M.derive_seed(23, "syn_t1", 1, 0)
        self.assertEqual(s, M.derive_seed(23, "syn_t1", 1, 0))
        self.assertNotEqual(s, M.derive_seed(23, "syn_t1", 1, 1))
        self.assertNotEqual(s, M.derive_seed(24, "syn_t1", 1, 0))
        self.assertTrue(0 <= s < 2 ** 63)
        self.assertEqual(s, int(S.sha256_hex([23, "syn_t1", 1, 0])[:16], 16) >> 1)
        with self.assertRaises(M.ManifestError):
            M.derive_seed(1.0, "x")

    def test_run_id(self):
        d = hexd("c")
        self.assertEqual(M.make_run_id("A3", "fixed", d), "A3-fixed-cccccccccccc")
        self.assertEqual(M.run_dir_name("A3-fixed-cccccccccccc", 1), "A3-fixed-cccccccccccc-r1")
        with self.assertRaises(M.ManifestError):
            M.make_run_id("A9", "fixed", d)
        with self.assertRaises(M.ManifestError):
            M.make_run_id("A3", "fixed", "abc")

    def test_allowed_axioms_match_verifier(self):
        from rsi.verifier import ALLOWED_AXIOMS
        self.assertEqual(tuple(M.SIM_ALLOWED_AXIOMS), tuple(ALLOWED_AXIOMS))


class DigestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_tree_digest_detects_byte_change(self):
        a = self.tmp / "a"
        write_text(a / "x" / "f.txt", "one\n")
        write_text(a / "g.py", "two\n")
        d0 = M.tree_digest(a)
        write_text(a / "__pycache__" / "junk.pyc", "zz")
        write_text(a / "x" / ".gitkeep", "")
        self.assertEqual(M.tree_digest(a), d0)
        write_text(a / "x" / "f.txt", "onE\n")
        self.assertNotEqual(M.tree_digest(a), d0)

    def test_tree_digest_independent_of_creation_order_and_location(self):
        a, b = self.tmp / "a", self.tmp / "b"
        write_text(a / "1.txt", "p\n"); write_text(a / "2.txt", "q\n")
        write_text(b / "2.txt", "q\n"); write_text(b / "1.txt", "p\n")
        self.assertEqual(M.tree_digest(a), M.tree_digest(b))
        write_text(b / "3.txt", "")
        self.assertNotEqual(M.tree_digest(a), M.tree_digest(b))

    def test_code_digest_only_py(self):
        a = self.tmp / "pkg"
        write_text(a / "m.py", "x = 1\n")
        d0 = M.code_digest(a)
        write_text(a / "notes.txt", "ignored\n")
        self.assertEqual(M.code_digest(a), d0)

    def test_fixtures_digest_scope(self):
        fx = self.tmp / "fixtures"
        write_json(fx / "catalog.json", [])
        write_json(fx / "actions.json", [])
        write_text(fx / "hidden" / "t" / "Solution.lean", "-- s\n")
        d0 = M.fixtures_digest(fx)
        write_json(fx / "expected" / "contrast_fixtures.json", {"fixtures_digest": d0})
        write_text(fx / "README.md", "changed\n")
        self.assertEqual(M.fixtures_digest(fx), d0)
        write_text(fx / "hidden" / "t" / "Solution.lean", "-- S\n")
        self.assertNotEqual(M.fixtures_digest(fx), d0)

    def test_family_split_hash(self):
        cat = synthetic_catalog()
        h = M.family_split_hash(cat)
        self.assertEqual(h, M.family_split_hash(list(reversed(cat))))
        cat2 = json.loads(json.dumps(cat))
        cat2[0]["split"] = "heldout"
        self.assertNotEqual(M.family_split_hash(cat2), h)
        cat3 = json.loads(json.dumps(cat))
        cat3[0]["statement_hash"] = hexd("9")  # not a split field
        self.assertEqual(M.family_split_hash(cat3), h)
        with self.assertRaises(M.ManifestError):
            M.family_split_hash(cat + [cat[0]])

    def test_env_and_toolchain(self):
        repo = MiniRepo(self.tmp / "repo")
        d1 = M.sim_env_descriptor(repo.config, repo_root=repo.root)
        self.assertEqual(d1["kind"], "simulated")
        alt = json.loads(json.dumps(repo.config))
        alt["verification"]["sim_semantics_version"] = "0.1.0-alt"
        d2 = M.sim_env_descriptor(alt, repo_root=repo.root)
        self.assertNotEqual(M.env_fingerprint(d1), M.env_fingerprint(d2))
        tc = M.toolchain_digest(repo.config, repo_root=repo.root)
        self.assertNotEqual(tc, M.env_fingerprint(d1))
        self.assertNotEqual(tc, M.toolchain_digest(repo.config, toolchain_record={"x": "y"}))
        write_text(repo.root / "fixtures" / "lean" / "RsiLean" / "Common.lean", "-- other\n")
        self.assertNotEqual(M.env_fingerprint(M.sim_env_descriptor(repo.config,
                                                                    repo_root=repo.root)),
                            M.env_fingerprint(d1))
        (repo.root / "fixtures" / "actions.json").unlink()
        with self.assertRaises(M.ManifestError):
            M.sim_env_descriptor(repo.config, repo_root=repo.root)


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        self.cfg = M.load_config(STAGE1)
        self.cat = synthetic_catalog()
        self.arr = M.build_arrivals(self.cfg, self.cat, 20261129)

    def test_shape_and_rules(self):
        seqs = self.cfg["sequences"]
        self.assertEqual([s["seq_id"] for s in self.arr["sequences"]], seqs["ids"])
        gaps_ok = {seqs["gap_ns"] * (1 + r) for r in range(seqs["gap_spread"] + 1)}
        for s in self.arr["sequences"]:
            arrs = s["arrivals"]
            ids = [a["task_id"] for a in arrs]
            self.assertNotIn("syn_dev_01", ids)                  # dev never arrives
            self.assertEqual(len(ids), 6)
            tr = [a for a in arrs if a["phase"] == "train"]
            ev = [a for a in arrs if a["phase"] == "eval"]
            self.assertEqual({a["task_id"] for a in tr}, {"syn_tr_01", "syn_tr_02", "syn_tr_03"})
            self.assertEqual({a["task_id"] for a in ev}, {"syn_ho_01", "syn_ho_02", "syn_diag_01"})
            self.assertEqual(arrs[:3], tr)
            self.assertEqual(tr[0]["arrival_ns"], 0)
            self.assertEqual(ev[0]["arrival_ns"], tr[-1]["arrival_ns"] + seqs["phase_gap_ns"])
            for phase in (tr, ev):
                for x, y in zip(phase, phase[1:]):
                    self.assertIn(y["arrival_ns"] - x["arrival_ns"], gaps_ok)
            for a in arrs:
                self.assertEqual(a["deadline_ns"] - a["arrival_ns"], self.cfg["budget"]["deadline_ns"])
                self.assertIsInstance(a["arrival_ns"], int)

    def test_deterministic_and_seeded(self):
        self.assertEqual(M.arrival_manifest_hash(self.arr),
                         M.arrival_manifest_hash(M.build_arrivals(self.cfg, self.cat, 20261129)))
        self.assertEqual(M.build_arrivals(self.cfg, list(reversed(self.cat)), 20261129), self.arr)
        other = M.build_arrivals(self.cfg, self.cat, 7)
        self.assertNotEqual(M.arrival_manifest_hash(other), M.arrival_manifest_hash(self.arr))

    def test_write_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "arr.json"
            M.write_arrivals(p, self.arr)
            data = p.read_bytes()
            self.assertTrue(data.endswith(b"\n") and b"\r" not in data)
            M.write_arrivals(p, self.arr)                       # identical: no-op
            with self.assertRaises(M.ManifestError):
                M.write_arrivals(p, M.build_arrivals(self.cfg, self.cat, 7))
            loaded = M.load_arrivals(p)
            self.assertEqual(list(loaded), self.cfg["sequences"]["ids"])
            for seq_id, arrs in loaded.items():
                keys = [(a.arrival_ns, a.task_id) for a in arrs]
                self.assertEqual(keys, sorted(keys))
                self.assertTrue(all(isinstance(a, S.TaskArrival) for a in arrs))
            bad = json.loads(json.dumps(self.arr))
            bad["sequences"][0]["arrivals"][0]["arrival_ns"] = 10 ** 12   # train after eval
            write_json(p, bad)
            with self.assertRaises(M.ManifestError):
                M.load_arrivals(p)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = MiniRepo(Path(self._tmp.name) / "repo")

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_contract_keys_and_values(self):
        m = self.repo.manifest("A2")
        d = m.to_dict()
        for k in S.MANIFEST_KEYS:
            self.assertIn(k, d)
        self.assertEqual(d["model"], {"kind": "none", "sampling": None,
                                      "note": "stage 1 has no language model"})
        self.assertEqual(d["verification_scope"]["evidence_label"], "sim_check")
        self.assertTrue(d["verification_scope"]["simulated"])
        self.assertEqual(d["action_menu"], ["ring_close", "omega_close"])
        self.assertEqual(d["seeds"], {"router": 11, "sim": 23, "bootstrap": 37,
                                      "arrivals": 20261129})
        self.assertEqual(set(d["rule_digests"]), {"admission", "A0", "A1", "A2", "A3",
                                                  "macro_gate", "costs"})
        self.assertEqual(d["run_id"], M.make_run_id("A2", "fixed", d["config_digest"]))
        self.assertNotIn("cancel_after_ns", d["resource_budget"])
        text = S.canonical_json(d)
        self.assertNotIn(str(self.repo.root), text)
        self.assertNotIn(self.repo.root.as_posix(), text)

    def test_pairs_differ_only_in_factors(self):
        ms = {a: self.repo.manifest(a) for a in S.IMPLEMENTED_ARMS}
        for a in ms:
            for b in ms:
                self.assertEqual(M.compare_pair(ms[a], ms[b]), ())
        self.assertEqual(len({m.run_id for m in ms.values()}), 4)
        alt = self.repo.manifest("A2", "alt")
        self.assertEqual(M.compare_pair(ms["A2"], alt), ("seeds",))

    def test_repeat_index_not_in_manifest(self):
        a = M.build_manifest(self.repo.config, "A1", repo_root=self.repo.root, seed_set="fixed",
                             repeat_index=0)
        b = M.build_manifest(self.repo.config, "A1", repo_root=self.repo.root, seed_set="fixed",
                             repeat_index=1)
        self.assertEqual(a.manifest_hash(), b.manifest_hash())

    def test_reserved_and_unknown_arms(self):
        for arm in S.RESERVED_ARMS:
            with self.assertRaises(NotImplementedError):
                self.repo.manifest(arm)
        with self.assertRaises(M.ManifestError):
            self.repo.manifest("A9")
        with self.assertRaises(M.ManifestError):
            self.repo.manifest("A2", "nope")

    def test_write_read_validate(self):
        m = self.repo.manifest("A3")
        run_dir = self.repo.root / "runs" / M.run_dir_name(m.run_id, 0)
        run_dir.mkdir(parents=True)
        p = M.write_manifest(run_dir, m)
        data = p.read_bytes()
        self.assertTrue(data.endswith(b"\n") and b"\r" not in data
                        and not data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(M.write_manifest(run_dir, m), p)       # identical: no-op
        with self.assertRaises(M.ManifestError):
            M.write_manifest(run_dir, self.repo.manifest("A2"))
        self.assertEqual(M.read_manifest(p), m)
        self.assertEqual(M.validate_manifest_file(p, repo_root=self.repo.root), [])
        self.assertEqual(M.validate_manifest_file(
            p, repo_root=self.repo.root,
            config_path=self.repo.root / "configs" / "stage1.json"), [])

    def _validated_after(self, mutate):
        m = self.repo.manifest("A0")
        run_dir = self.repo.root / "runs" / "r"
        run_dir.mkdir(parents=True, exist_ok=True)
        p = M.write_manifest(run_dir, m)
        mutate(self.repo.root)
        return " | ".join(M.validate_manifest_file(p, repo_root=self.repo.root))

    def test_validate_detects_fixture_byte(self):
        out = self._validated_after(lambda r: write_json(r / "fixtures" / "sim" / "syn_tr_01.json",
                                                         {"synthetic": False}))
        self.assertIn("fixtures_digest", out)

    def test_validate_detects_code_change(self):
        out = self._validated_after(lambda r: write_text(r / "rsi" / "__init__.py", "# x\n"))
        self.assertIn("code_digest", out)

    def test_validate_detects_arrivals_and_catalog(self):
        def mutate(r):
            arr = json.loads((r / "configs" / "arrivals" / "stage1_sequences.json").read_text("utf-8"))
            arr["sequences"][0]["arrivals"][0]["deadline_ns"] += 1
            write_json(r / "configs" / "arrivals" / "stage1_sequences.json", arr)
        out = self._validated_after(mutate)
        self.assertIn("arrival_manifest_hash", out)

    def test_validate_detects_split_relabel(self):
        def mutate(r):
            cat = synthetic_catalog()
            cat[0]["split"] = "dev"
            write_json(r / "fixtures" / "catalog.json", cat)
        out = self._validated_after(mutate)
        self.assertIn("family_split_hash", out)

    def test_validate_without_matching_config(self):
        out = self._validated_after(lambda r: (r / "configs" / "stage1.json").unlink())
        self.assertIn("config_digest", out)

    def test_validate_tampered_manifest(self):
        m = self.repo.manifest("A1")
        run_dir = self.repo.root / "runs" / "t"
        run_dir.mkdir(parents=True)
        p = M.write_manifest(run_dir, m)
        d = json.loads(p.read_text("utf-8"))
        d["resource_budget"]["deadline_ns"] = 1
        p.write_text(S.canonical_json(d) + "\n", encoding="utf-8", newline="\n")
        out = " | ".join(M.validate_manifest_file(p, repo_root=self.repo.root))
        self.assertIn("resource_budget", out)
        d["arm"] = "A4"
        d["factors"] = {"arm": "A4"}
        p.write_text(S.canonical_json(d) + "\n", encoding="utf-8", newline="\n")
        out = M.validate_manifest_file(p, repo_root=self.repo.root)
        self.assertTrue(out and out[0].startswith("schema"))


if __name__ == "__main__":
    unittest.main()
