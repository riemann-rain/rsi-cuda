from collections import defaultdict
from types import SimpleNamespace as NS
import unittest

from examples.native_completed_failures import earlier_matches, mask, record_completion
from rsi.schema import Step


class CompletedFailuresTest(unittest.TestCase):
    def test_completed_same_goal_only(self):
        step = Step(action_id="decide_close", binding={"N": 5})
        outcome = NS(applied=False)
        att = NS(task_id="t", token=3, status="running", stop_pending=False, segment_macro=None,
                 applied=[], used_macro_id=None, state="start", attempt_no=2, decision_ids=["d"],
                 segment=[(step, outcome, "open")])
        arrival = NS(phase="eval")
        sq = NS(attempts={"a": att}, tasks={"t": NS(task_id="t", arrival=arrival)}, seq_id="seq", now=9)
        sim = NS(sq=sq, arm="A2", env="env", _graph=lambda task: NS(start="start"))
        key = ("A2", "seq", "t", "env", "start")
        failures = defaultdict(list)
        for obj, field, value in ((att, "token", 4), (att, "status", "cancelled"),
                                  (att, "stop_pending", True), (att, "segment_macro", "m"),
                                  (att, "applied", [step]), (att, "state", "later"),
                                  (outcome, "applied", True), (arrival, "phase", "train")):
            with self.subTest(field=field):
                prior = getattr(obj, field)
                setattr(obj, field, value)
                record_completion(failures, sim, "a", 3)
                setattr(obj, field, prior)
                self.assertFalse(failures)
        record_completion(failures, sim, "a", 3)
        self.assertEqual(set(failures), {key})
        bound = step.to_dict()
        self.assertEqual(earlier_matches(failures[key], bound, 3, 10), ["d"])
        for binding, attempt, now in ((bound, 2, 10), (bound, 3, 9), (bound, 3, 8),
                                      (dict(bound, binding={"N": 7}), 3, 10)):
            self.assertFalse(earlier_matches(failures[key], binding, attempt, now))
        for i in range(len(key)):
            other = list(key)
            other[i] = "different"
            self.assertFalse(earlier_matches(failures[tuple(other)], bound, 3, 10))

    def test_mask_preserves_survivors_and_allows_empty(self):
        a, b = NS(option_id="a"), NS(option_id="b")
        excluded = {"c": "over_budget"}
        self.assertEqual(mask([a, b], excluded, {"b": ["d"]}), [a])
        self.assertEqual(excluded, {"c": "over_budget", "b": "completed_bound_failure"})
        self.assertEqual(mask([a], {}, {"a": ["d"]}), [])
