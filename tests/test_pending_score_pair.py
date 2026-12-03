"""Synthetic event and accounting controls for a single non-preemptible scorer."""
import unittest

from examples.pending_score_pair import replay_pair


def run(policy="coalesce", **changes):
    inputs = dict(policy=policy, arrivals=(0, 10), deadlines=(None, None),
                  keys=("bound-a", "bound-a"), services=(100, 70))
    return replay_pair(**dict(inputs, **changes))


class PendingScorePairTest(unittest.TestCase):
    def check_accounting(self, result, starts, service_ns, deliveries):
        self.assertEqual(result["starts"], starts)
        self.assertEqual(result["completions"], starts)
        self.assertEqual(result["service_ns"], service_ns)
        self.assertGreaterEqual(result["worker_busy_ns"], service_ns)
        self.assertEqual([r["delivered_ns"] for r in result["rows"]], deliveries)
        trace = result["events"]
        times = [e["ns"] for e in trace]
        self.assertEqual(times, sorted(times))
        self.assertEqual(sum(e["event"] == "launch" for e in trace), starts)
        self.assertEqual(sum(e["event"] == "publish" for e in trace), starts)
        for index, row in enumerate(result["rows"]):
            local = [(e["event"], e["ns"]) for e in trace if e["subscriber"] == index]
            for event, field in (("submit", "submitted_ns"), ("attach", "joined_ns"),
                                 ("launch", "started_ns"), ("deliver", "delivered_ns")):
                when = [at for kind, at in local if kind == event]
                self.assertEqual(when, [] if row[field] is None else [row[field]])
            self.assertEqual([at for kind, at in local if kind == "expire"],
                             [row["deadline_ns"]] if row["expired"] else [])
            self.assertEqual(row["delivered_ns"] is None, row["expired"])
            if row["dropped_before_dispatch"]:
                self.assertIsNone(row["started_ns"])
            if row["delivered_ns"] is not None:
                self.assertLessEqual(row["service_started_ns"], row["delivered_ns"])
            if row["joined"]:
                self.assertIsNone(row["started_ns"])
                self.assertLessEqual(row["service_started_ns"], row["joined_ns"])
                self.assertLessEqual(row["ready_ns"], row["joined_ns"])

    def test_deadlines_charge_the_launched_service_in_both_policies(self):
        for policy in ("fifo", "coalesce"):
            with self.subTest(policy=policy):
                result = run(policy, deadlines=(40, 50))
                self.check_accounting(result, 1, 100, [None, None])
                self.assertEqual(result["empty_completions"], 1)
                source, target = result["rows"]
                self.assertEqual(source["started_ns"], 0)
                self.assertTrue(source["late_ignored"])
                self.assertEqual(target["joined"], policy == "coalesce")
                self.assertEqual(target["dropped_before_dispatch"], policy == "fifo")
                self.assertEqual(target["late_ignored"], policy == "coalesce")

    def test_unlimited_wait_saves_one_service_for_an_exact_key(self):
        fifo = run("fifo")
        shared = run()
        self.check_accounting(fifo, 2, 170, [100, 170])
        self.check_accounting(shared, 1, 100, [100, 100])
        self.assertEqual(fifo["empty_completions"], 0)
        self.assertEqual(shared["empty_completions"], 0)
        self.assertFalse(fifo["rows"][1]["joined"])
        self.assertTrue(shared["rows"][1]["joined"])
        self.assertEqual([r["started_ns"] for r in fifo["rows"]], [0, 100])
        self.assertEqual([r["started_ns"] for r in shared["rows"]], [0, None])
        self.assertEqual(shared["rows"][1]["service_started_ns"], 0)
        self.assertEqual(shared["rows"][1]["joined_ns"], 10)

    def test_one_subscriber_expiring_preserves_the_other(self):
        for deadlines, deliveries in (((40, 150), [None, 100]), ((130, 35), [100, None])):
            with self.subTest(deadlines=deadlines):
                result = run(deadlines=deadlines)
                self.check_accounting(result, 1, 100, deliveries)
                self.assertTrue(result["rows"][1]["joined"])
                self.assertEqual(result["empty_completions"], 0)
                self.assertEqual([r["late_ignored"] for r in result["rows"]], [t is None for t in deliveries])

    def test_source_publication_boundary(self):
        for target_ready, joined, starts, delivery in ((99, True, 1, 100), (100, False, 2, 170),
                                                      (101, False, 2, 171)):
            with self.subTest(target_ready=target_ready):
                result = run(arrivals=(0, 10), preparations=(0, target_ready - 10))
                self.check_accounting(result, starts, 100 if joined else 170, [100, delivery])
                self.assertEqual(result["rows"][1]["joined"], joined)

    def test_publication_follows_readback_and_the_source_host_selection(self):
        for target_ready, joined, delivery in ((100, True, 110), (101, True, 110), (102, True, 110),
                                               (103, False, 178), (104, False, 179)):
            with self.subTest(target_ready=target_ready):
                result = run(preparations=(0, target_ready - 10), selections=(3, 5), joined_selection=7)
                self.check_accounting(result, 1 if joined else 2, 100 if joined else 170, [103, delivery])
                self.assertEqual(result["worker_busy_ns"], 103 if joined else 178)
                self.assertEqual(result["rows"][1]["joined"], joined)

    def test_each_subscriber_selection_must_finish_by_its_deadline(self):
        for deadline, delivered in ((109, None), (110, 110), (111, 110)):
            with self.subTest(deadline=deadline):
                result = run(deadlines=(120, deadline), selections=(3, 5), joined_selection=7)
                self.check_accounting(result, 1, 100, [103, delivered])
                self.assertTrue(result["rows"][1]["joined"])
        for source_deadline, source_delivery in ((102, None), (103, 103), (104, 103)):
            with self.subTest(source_deadline=source_deadline):
                result = run(deadlines=(source_deadline, 110), selections=(3, 5), joined_selection=7)
                self.check_accounting(result, 1, 100, [source_delivery, 110])
                self.assertTrue(result["rows"][1]["joined"])

    def test_binding_mismatch_allocates_a_new_physical_service(self):
        result = run(keys=("bound-a", "bound-b"))
        self.check_accounting(result, 2, 170, [100, 170])
        self.assertFalse(result["rows"][1]["joined"])
        self.assertEqual(result["rows"][1]["started_ns"], 100)
