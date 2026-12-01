"""Router/scorer agreement on unique scored decisions of a frozen trace."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples import router_agreement as agreement
from rsi import physical, physmetrics, schema
from rsi.backend import make_backend
from tests import physical_fakes as F


def pair(index, menu, router, scorer):
    seq_id = "seq_00"
    request_id = f"request-{index}"
    candidates = []
    for option, kind in menu:
        actions = [option] if kind == "base" else ["intro", "finish"]
        steps = [{"action_id": action, "binding": {}, "macro_id": option if kind == "macro" else None,
                  "macro_step_index": i if kind == "macro" else None}
                 for i, action in enumerate(actions)]
        candidates.append({"option_id": option, "kind": kind, "steps": steps})
    request = {"request_id": request_id, "seq_id": seq_id,
               "source_decision_id": f"decision-{index}", "logic_choice": router,
               "candidates": candidates}
    choice = {"request_id": request_id, "seq_id": seq_id,
              "choice_id": scorer, "option_ids": [option for option, kind in menu]}
    return request, choice


class AgreementCountsTests(unittest.TestCase):
    def test_exact_choice_agreement_within_each_menu_type(self):
        # Labels deliberately look unlike their option kinds.
        base = [("macro_like", "base"), ("other", "base")]
        macros = [("first", "macro"), ("second", "macro")]
        mixed = base[:1] + macros
        requests, choices = zip(
            pair(0, base[:1], "macro_like", "macro_like"),
            pair(1, base, "other", "macro_like"),
            pair(2, mixed, "first", "second"),       # distinct macros
            pair(3, mixed, "second", "macro_like"),
            pair(4, mixed, "macro_like", "second"),
            pair(5, macros, "first", "first"),       # multiple, all macros
            pair(6, mixed, "second", "second"),
            pair(7, mixed, "macro_like", "first"),
        )
        counts = agreement.count_agreement(requests, list(reversed(choices)))
        for label, (n_requests, n_agree) in {
                "overall": (8, 3), "forced": (1, 1), "multi_option": (7, 2),
                "mixed_base_macro": (5, 1)}.items():
            with self.subTest(label=label):
                self.assertEqual(counts[label]["n_requests"], n_requests)
                self.assertEqual(counts[label]["n_agree"], n_agree)
        mixed_counts = counts["mixed_base_macro"]
        self.assertEqual((mixed_counts["router_macro"], mixed_counts["scorer_macro"]), (3, 4))

    def test_scorer_base_prefix_uses_bound_steps_and_counts_each_request_once(self):
        menu = [("intro", "base"), ("one", "macro"), ("two", "macro")]
        request, choice = pair(0, menu, "one", "intro")
        candidates = request["candidates"]
        candidates[0]["steps"][0]["binding"] = {"x": "n"}
        for macro in candidates[1:]:
            macro["steps"][0]["binding"] = {"x": "n"}

        def prefix_count():
            return agreement.count_agreement([request], [choice])["mixed_base_macro"][
                "scorer_base_prefix_of_macro"]

        self.assertEqual(prefix_count(), 1)   # two matching options, one decision
        candidates[0]["steps"][0]["binding"] = {"x": "m"}
        self.assertEqual(prefix_count(), 0)   # same action, different bound argument
        candidates[0]["steps"][0]["binding"] = {"x": "n"}
        choice["choice_id"] = "one"
        self.assertEqual(prefix_count(), 0)   # the scorer itself selected a macro

    def test_missing_extra_or_duplicate_rows_fail(self):
        r1, c1 = pair(1, [("base", "base")], "base", "base")
        r2, c2 = pair(2, [("other", "base")], "other", "other")
        for name, requests, choices in (
                ("missing", [r1, r2], [c1]), ("extra", [r1], [c1, c2]),
                ("duplicate request", [r1, r1], [c1]),
                ("duplicate choice", [r1, r2], [c1, c1]),
                ("repeated decision", [r1, dict(r2, source_decision_id=r1["source_decision_id"])],
                 [c1, c2])):
            with self.subTest(name=name), self.assertRaises(physmetrics.SessionError):
                agreement.count_agreement(requests, choices)

    def test_choice_must_belong_to_the_same_sequence_and_menu(self):
        request, choice = pair(1, [("a", "base"), ("b", "base")], "a", "b")
        for fields in ({"seq_id": "seq_01"}, {"choice_id": "outside"},
                       {"option_ids": ["b", "a"]}):
            with self.subTest(fields=fields), self.assertRaises(physmetrics.SessionError):
                agreement.count_agreement([request], [dict(choice, **fields)])


def run_cli(session):
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "examples/router_agreement.py",
                           str(session)], cwd=F.REPO, capture_output=True, encoding="utf-8")


class AgreementCliTests(unittest.TestCase):
    def test_toy_smoke_counts_only_scored_requests_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = physical.load_physical_config(F.CONFIG)
            backend = make_backend("toy", execution=cfg["execution"], budget=cfg["budget"],
                                   toy=cfg["toy"], repo_root=F.REPO)
            session = physical.run_session(F.CONFIG, backend, repo_root=F.REPO,
                                           runs_root=Path(tmp), smoke=True).session_dir
            call = run_cli(session)
            self.assertEqual(call.returncode, 0, call.stderr)
            report = json.loads(call.stdout)
            self.assertEqual(report["banner"], schema.SIMULATED_PHYSICAL_BANNER)
            self.assertEqual(report["number_status"], "simulated")
            choices = F.jsonl(session / "on_demand" / "choices.jsonl")
            requests = {r["request_id"]: r for r in F.jsonl(session / "workload.text.jsonl")}
            self.assertGreater(len(requests), len(choices))
            self.assertGreater(len(choices), 0)
            counts = report["counts"]["overall"]
            self.assertEqual(counts["n_requests"], len(choices))
            self.assertEqual(counts["n_agree"], sum(
                c["choice_id"] == requests[c["request_id"]]["logic_choice"] for c in choices))

            (session / "on_demand" / "choices.jsonl").write_bytes(b"")
            failed = run_cli(session)
            self.assertNotEqual(failed.returncode, 0)
            self.assertTrue(failed.stderr.strip())
            self.assertEqual(failed.stdout, "")

    def test_missing_session_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_cli(Path(tmp))
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(result.stderr.strip())
            self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
