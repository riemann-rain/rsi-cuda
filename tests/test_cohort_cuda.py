"""CPU-only checks of the CUDA cohort aggregation."""
import json
from pathlib import Path
import unittest

from examples.cohort_cuda_inputs import coverage
from examples.cohort_cuda_summary import aggregate
from examples.heldout_cuda_grouped_summary import FIELDS, MODES


PUBLIC_RESULT = Path(__file__).resolve().parents[1] / "examples/results/cohort_cuda_public.json"


def example_member(state, change, delta):
    cells = {mode: dict(on_path_by_40ms=3, cutoff_counts=dict(below=2, equal=1, above=3))
             for mode in MODES}
    cells["grouped"].update(same_ranking_as_serial=5 if change else 6,
                            same_winner_as_serial=6, same_bits_as_serial=5 if change else 6)
    contrasts = {field: {"grouped_minus_serial": {"median": delta}} for field in FIELDS}
    return dict(state=state, cells=cells, paired_contrasts=contrasts)


class CohortAggregationTest(unittest.TestCase):
    def test_forward_coverage_on_mixed_candidate_lengths(self):
        requests = [{"n_tokens": [1, 2, 2, 2, 2, 2, 4, 3, 4]}, {"n_tokens": [1, 1, 3]}]
        self.assertEqual(coverage(requests), dict(requests=2, requests_reduced=1,
                         serial_candidate_forwards=9, grouped_candidate_forwards=5))

    def test_each_measured_input_votes_once(self):
        members = [(example_member("measured", False, -8), 9),
                   (example_member("unresolved_serial", True, 2), 1),
                   ({"state": "missing"}, 2)]
        result = aggregate(members)
        self.assertEqual((result["unique_inputs"], result["occurrences"]), (3, 12))
        self.assertEqual((result["measured_inputs"], result["reproduced_inputs"]), (2, 1))
        self.assertEqual((result["inputs_with_rank_change"], result["inputs_with_winner_change"],
                          result["inputs_with_bit_change"]), (1, 0, 1))
        self.assertEqual(result["median_of_input_medians"], dict.fromkeys(FIELDS, -3))
        for mode in MODES:
            self.assertEqual(result["on_path_by_40ms"][mode], 6)
            self.assertEqual(result["cutoff_counts"][mode], dict(below=4, equal=2, above=6))

    def test_missing_measurements_have_no_timing_estimate(self):
        result = aggregate([({"state": "incomplete_trials"}, 3)])
        self.assertEqual(result["measured_inputs"], 0)
        self.assertEqual(result["median_of_input_medians"], dict.fromkeys(FIELDS))
        self.assertEqual(result["on_path_by_40ms"], dict.fromkeys(MODES, 0))

    def test_archived_result_contains_only_aggregates(self):
        from examples.cohort_cuda_summary import archived_aggregate

        result = json.loads(PUBLIC_RESULT.read_bytes())
        self.assertEqual(archived_aggregate(), result)
        self.assertEqual(set(result), {"scope", "design", "historical_coverage", "numerical",
                                       "paired_timing_and_memory", "deadline"})
        def check_aggregate(value):
            if isinstance(value, dict):
                for item in value.values():
                    check_aggregate(item)
            else:
                self.assertTrue(value is None or type(value) in (int, float))
        for key, value in result.items():
            if key != "scope":
                check_aggregate(value)
        counts = result["design"]
        self.assertEqual(counts["unique_inputs"], counts["measured_inputs"] + counts["inputs_missing"]
                         + counts["inputs_with_incomplete_trials"])
        self.assertEqual(counts["measured_inputs"], counts["reproduced_inputs"] + counts["inputs_with_divergent_serial"])
        self.assertLessEqual(counts["unique_inputs"], counts["occurrences"])
        self.assertGreater(counts["measured_inputs"], 0)
        self.assertEqual(counts["complete_blocks"], 6 * counts["measured_inputs"])
        self.assertEqual(counts["measured_trials"], len(MODES) * counts["complete_blocks"])
        blocks = counts["complete_blocks"]
        numerical = result["numerical"]
        self.assertLessEqual(numerical["occurrences_reproduced"], numerical["occurrences_checked"])
        self.assertLessEqual(numerical["matching_serial_controls_by_occurrence"],
                             numerical["serial_controls_per_occurrence"] * numerical["occurrences_checked"])
        for mode in MODES:
            agreement = numerical["trials_matching_paired_serial"][mode]
            self.assertLessEqual(agreement["same_bits_as_serial"], agreement["same_ranking_as_serial"])
            self.assertLessEqual(agreement["same_ranking_as_serial"], agreement["same_winner_as_serial"])
            self.assertLessEqual(agreement["same_winner_as_serial"], blocks)
            cutoff = result["deadline"]["counts"][mode]
            self.assertEqual(cutoff["below"] + cutoff["equal"] + cutoff["above"], blocks)
            self.assertEqual(cutoff["below"] + cutoff["equal"], result["deadline"]["on_path_by_40ms"][mode])
        for contrast in result["paired_timing_and_memory"].values():
            self.assertEqual(set(contrast), set(FIELDS))
            for field in contrast.values():
                self.assertEqual(field["negative"] + field["zero"] + field["positive"], blocks)
