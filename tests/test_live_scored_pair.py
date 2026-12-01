"""Exercise fresh per-decision scoring and check its inputs against offline replay."""
import tempfile
import unittest
from pathlib import Path

from examples.live_scored_pair import ROOT, run_pair
from rsi import backend, executor, physical, schema, theorem, workload


class LiveScoringTests(unittest.TestCase):
    def test_rebuild_and_rescore_both_observed_trajectories(self):
        pivot = "dec-ed037db7543a6d7dea53e87a"
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "pair"
            report = run_pair(pivot, out, "toy")
            cfg = physical.load_physical_config(ROOT / "configs/physical.json")
            model = backend.make_backend("toy", execution=cfg["execution"], budget=cfg["budget"],
                                         toy=cfg["toy"], repo_root=ROOT)
            model.start()
            try:
                for label, arm in report["arms"].items():
                    with self.subTest(label=label):
                        directory, = (out / label).iterdir()
                        seq = arm["pivot"]["seq_id"]
                        trace = workload.build_text_workload(directory, theorem.FixtureStore(
                            ROOT / "fixtures"), [seq])
                        tokens = workload.tokenize_workload(trace, model.encode, encoder="toy",
                                    prepend_ids=model.prepend_ids(), max_positions=model.max_positions(),
                                    ceilings={k: cfg["workload"][k] for k in workload.CEILING_KEYS})
                        decisions = {r.source_decision_id: r for r in trace.requests}
                        self.assertEqual(arm["scored"][0]["decision_id"], pivot)
                        self.assertGreater(len({x["state_kind"] for x in arm["scored"]}), 1)
                        for row in arm["scored"]:
                            logged = decisions[row["decision_id"]]
                            inp = tokens.decision_input(logged)
                            self.assertEqual(schema.sha256_hex([inp.env_key, inp.lib_key,
                                list(inp.task_ids), inp.candidate_ids]), row["input_digest"])
                            sel = workload.select(executor.reference_bits(model.engine(), inp,
                                                                         tokens.dependencies()))
                            self.assertEqual(sel.bits_sha256, row["bits_digest"])
                            self.assertEqual(logged.candidates[sel.choice_index]["option_id"],
                                             logged.logic_choice)
                            self.assertEqual(logged.logic_choice, row["chosen"])
                            if label == "base_only":
                                self.assertTrue(all(c["kind"] == "base" for c in logged.candidates))
                available = report["arms"]["available"]["scored"][0]["menu"]
                masked = report["arms"]["base_only"]["scored"][0]["menu"]
                self.assertEqual(len(available), len(masked) + 1)
            finally:
                model.close()

    def test_later_macro_choice_changes_fixture_outcome(self):
        pivot = "dec-e31cb89fbbff87f64e32f89f"
        with tempfile.TemporaryDirectory() as temp:
            arms = run_pair(pivot, Path(temp) / "pair", "toy")["arms"]
        available, masked = arms["available"], arms["base_only"]
        self.assertEqual(available["scored"][0]["chosen"], masked["scored"][0]["chosen"])
        later_macros = [r for r in available["scored"][1:] if r["chosen"].startswith("mac-")]
        macro, = later_macros
        alternative = next(r for r in masked["scored"] if r["decision_id"] == macro["decision_id"])
        self.assertEqual(macro["completed_steps"][0], alternative["completed_steps"][0])
        self.assertEqual([(s["action_id"], s["applied"]) for s in macro["completed_steps"]],
                         [("inv_intro", True), ("inv_step", True), ("inv_conclude", True)])
        next_row = masked["scored"][masked["scored"].index(alternative) + 1]
        next_step, = next_row["completed_steps"]
        self.assertEqual((next_step["action_id"], next_step["applied"]), ("simp_close", False))
        self.assertEqual(available["closed"]["outcome"], "late_checked")
        self.assertTrue(any(t["certificate"] and t["certificate"]["kernel_verdict"] == "accept"
                            for t in available["attempts"]))
        self.assertEqual(masked["closed"]["outcome"], "inapplicable")
        self.assertTrue(all(t["artifact_hash"] is None for t in masked["attempts"]))
