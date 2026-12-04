"""Host-thread controls for the one-worker asynchronous score measurement."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns, sleep
import json
import unittest

from examples.async_score_pair import (can_attach_inflight, cuda_measurement_lock, launch_allowed,
                                       run_pair_async, SCORING_COUNTERS, write_measurement)
from examples.async_score_pair_summary import distribution, summarize
from examples.heldout_cuda_grouped import cuda_reference
from rsi.schema import sha256_hex


def outcome(role, delay=0.02):
    start = perf_counter_ns()
    sleep(delay)
    scored = perf_counter_ns()
    selection_start = perf_counter_ns()
    selected = dict(chosen="same", ranking=[0, 1], bits_sha256="bits")
    selection_complete = perf_counter_ns()
    return dict(words=((1, 2), (3, 4)), selected=selected,
                score_complete_ns=scored, selection_start_ns=selection_start,
                selection_complete_ns=selection_complete, published_ns=perf_counter_ns(),
                role=role, start_ns=start,
                counters=dict(forward_calls=8, h2d_bytes=32, d2h_bytes=8,
                              h2d_calls=2, d2h_calls=1, positions=64))


def run(policy, deadlines=(None, None), keys=("same", "same")):
    return run_pair_async(policy=policy, gap_ns=1_000_000, deadline_offsets=deadlines,
                          prepare=lambda role: keys[role], score=outcome,
                          select_shared=lambda words, role: dict(chosen="same", ranking=[0, 1],
                                                                 bits_sha256="bits"))


class AsyncScorePairTest(unittest.TestCase):
    def test_output_is_reserved_before_measurement_and_failures_are_cleaned(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "measurement.json"
            lock = Path(temporary) / "cuda.lock"

            def succeeds():
                self.assertTrue(output.exists())
                self.assertEqual(output.read_bytes(), b"")
                self.assertTrue(lock.exists())
                return {"model_files_unchanged": True}

            result = write_measurement(output, succeeds, lock_path=lock)
            self.assertEqual(json.loads(output.read_bytes()), result)
            self.assertFalse(lock.exists())
            with self.assertRaises(FileExistsError):
                write_measurement(output, lambda: self.fail("existing output must block measurement"),
                                  lock_path=lock)
            self.assertEqual(json.loads(output.read_bytes()), result)
            self.assertFalse(lock.exists())

            lock.write_text("active\n", encoding="utf-8")
            other = Path(temporary) / "other.json"
            with self.assertRaises(FileExistsError):
                write_measurement(other, lambda: self.fail("active lock must block measurement"),
                                  lock_path=lock)
            self.assertFalse(other.exists())
            self.assertEqual(lock.read_text(encoding="utf-8"), "active\n")
            lock.unlink()

            failed = Path(temporary) / "failed.json"

            def fails():
                self.assertTrue(failed.exists())
                raise RuntimeError("controlled measurement failure")

            with self.assertRaisesRegex(RuntimeError, "controlled measurement failure"):
                write_measurement(failed, fails, lock_path=lock)
            self.assertFalse(failed.exists())
            self.assertFalse(lock.exists())

    def test_cuda_lock_uses_physical_identity_not_logical_index(self):
        device = dict(index=0, name="GPU", total_bytes=8_000, capability="8.9")
        renumbered = dict(device, index=7)
        self.assertEqual(cuda_measurement_lock(device), cuda_measurement_lock(renumbered))
        self.assertNotEqual(cuda_measurement_lock(device),
                            cuda_measurement_lock(dict(device, total_bytes=16_000)))
        self.assertNotIn(device["name"], cuda_measurement_lock(device).name)
        with self.assertRaises(ValueError):
            cuda_measurement_lock(dict(index=0, name="GPU"))

    def test_empty_physical_distribution_is_an_explicit_zero_not_an_error(self):
        self.assertEqual(distribution([]), dict(count=0, min=None, median=None, max=None))

    def test_inflight_exact_key_shares_one_physical_call(self):
        result = run("coalesce")
        self.assertEqual(len(result["jobs"]), 1)
        self.assertTrue(result["subscribers"][1]["joined"])
        self.assertTrue(all(row["delivered_ns"] is not None for row in result["subscribers"]))
        self.assertEqual(sum(e["event"] == "launch" for e in result["events"]), 1)
        self.assertEqual(sum(e["event"] == "attach" for e in result["events"]), 1)
        self.assertEqual(sum(e["event"] == "select_owner" for e in result["events"]), 1)
        json.dumps(result)

    def test_fifo_never_delivers_an_expired_target(self):
        result = run("fifo", deadlines=(5_000_000, 6_000_000))
        target = result["subscribers"][1]
        self.assertFalse(target["joined"])
        self.assertIsNotNone(target["expired_ns"])
        self.assertIsNone(target["delivered_ns"])
        if target["job"] is not None:
            target_job = result["jobs"][target["job"]]
            self.assertEqual(target_job["subscribers"], [1])
            if target_job["launch_ns"] is None:
                self.assertTrue(target["cancel_succeeded"] or target["skipped_before_launch"])
            if target["cancel_succeeded"]:
                self.assertIsNone(target_job["outcome"])
        self.assertEqual(sum(e["event"] == "launch" for e in result["events"]),
                         sum(job["launch_ns"] is not None for job in result["jobs"]))

    def test_binding_mismatch_runs_both_requests(self):
        result = run("coalesce", keys=("source", "target"))
        self.assertEqual(len(result["jobs"]), 2)
        self.assertFalse(result["subscribers"][1]["joined"])
        self.assertEqual(sum(e["event"] == "launch" for e in result["events"]), 2)

    def test_a_published_result_is_not_a_late_attachment(self):
        job = dict(key="same", published_ns=None)
        self.assertTrue(can_attach_inflight("coalesce", 1, "same", job))
        job["published_ns"] = 0
        self.assertFalse(can_attach_inflight("coalesce", 1, "same", job))
        self.assertFalse(can_attach_inflight("fifo", 1, "same", job))
        self.assertFalse(can_attach_inflight("coalesce", 1, "other", job))
        self.assertFalse(can_attach_inflight("coalesce", 0, "same", job))

    def test_rejects_a_deadline_before_its_arrival(self):
        with self.assertRaises(ValueError):
            run_pair_async(policy="fifo", gap_ns=10, deadline_offsets=(0, 9),
                           prepare=lambda role: "key", score=outcome,
                           select_shared=lambda words, role: {})

    def test_dispatch_requires_strictly_positive_time_before_deadline(self):
        self.assertTrue(launch_allowed(9, 10))
        self.assertFalse(launch_allowed(10, 10))
        self.assertFalse(launch_allowed(11, 10))
        self.assertTrue(launch_allowed(100, None))

    def test_anonymous_summary_verifies_each_physical_and_delivered_score(self):
        manifest = dict(source=dict(historical_bits_sha256="bits", historical_choice="same",
                                    decision_ns=0, deadline_ns=100_000_000),
                        target=dict(historical_bits_sha256="bits", historical_choice="same",
                                    decision_ns=1_000_000, deadline_ns=100_000_000))
        blocks = []
        warmups = []
        for position, policy in enumerate(("fifo", "coalesce")):
            row = run(policy)
            row.update(position=position, regime="warmup")
            warmups.append(row)
        for block in range(6):
            position = 0
            for regime, deadlines in (("per_request_40ms", (40_000_000, 41_000_000)),
                                      ("native_task", (100_000_000, 100_000_000)),
                                      ("always_wait", (None, None))):
                for policy in ("fifo", "coalesce"):
                    row = run(policy, deadlines=deadlines)
                    row.update(block=block, position=position, regime=regime)
                    blocks.append(row)
                    position += 1
        reference = cuda_reference()
        counter_delta = {name: sum(job["outcome"]["counters"][name]
                                   for row in warmups+blocks for job in row["jobs"]
                                   if job["outcome"] is not None)
                         for name in SCORING_COUNTERS}
        report = dict(model_files_unchanged=True, input_manifest_sha256=sha256_hex(manifest),
                      model=reference["model"], stack=reference["stack"],
                      device={"devices": reference["device"]["devices"]},
                      native_gap_ns=1_000_000, native_deadline_offset_ns=100_000_000,
                      scoring_counter_delta=counter_delta, warmups=warmups, blocks=blocks)
        result = summarize(report, manifest)
        self.assertEqual(result["blocks"], 6)
        self.assertEqual(result["pair_runs"], 38)
        self.assertEqual(result["warmups"]["fifo"]["physical_jobs"], 2)
        self.assertEqual(result["warmups"]["coalesce"]["physical_jobs"], 1)
        expected_jobs = sum(job["launch_ns"] is not None
                            for row in warmups+blocks for job in row["jobs"])
        self.assertEqual(result["run_physical_totals"]["physical_jobs"], expected_jobs)
        self.assertEqual(result["run_physical_totals"]["forward_calls"], 8*expected_jobs)
        self.assertEqual({name: result["run_physical_totals"][name]
                          for name in SCORING_COUNTERS}, counter_delta)
        self.assertEqual(result["cells"]["always_wait"]["fifo"]["physical_jobs"], 12)
        self.assertEqual(result["cells"]["always_wait"]["coalesce"]["physical_jobs"], 6)
        self.assertIn("pair_wall_ns", result["cells"]["native_task"]["fifo"])
        self.assertIn("owner_selection_ns", result["cells"]["native_task"]["fifo"])
        self.assertGreater(result["cells"]["always_wait"]["fifo"]["physical_worker_busy_ns"], 0)
        shared = [event for event in warmups[1]["events"] if event["event"] == "select_shared"]
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0]["completed_ns"], warmups[1]["subscribers"][1]["delivered_ns"])
        changed = deepcopy(report)
        changed["scoring_counter_delta"]["forward_calls"] += 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["warmups"][0]["policy"] = "coalesce"
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["warmups"][0]["jobs"][0]["outcome"]["counters"]["h2d_bytes"] = -1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["warmups"][0]["jobs"][0]["outcome"]["counters"].pop("positions")
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["deadline_offsets"][0] += 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["position"] = changed["blocks"][1]["position"]
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["finished_ns"] = changed["blocks"][0]["origin_ns"] - 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["device"]["devices"][0]["total_bytes"] += 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["jobs"][0]["selection_complete_ns"] = \
            changed["blocks"][0]["jobs"][0]["published_ns"] + 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["events"] = [event for event in changed["blocks"][0]["events"]
                                                if event["event"] != "select_owner"]
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        # The untimed coalesce warmup always publishes; a timed trial may
        # legitimately miss its deadline under a loaded CI host.
        existing_delivery = next(event for event in changed["warmups"][1]["events"]
                                 if event["event"] == "deliver")
        duplicate_delivery = dict(existing_delivery,
                                  sequence=max(event["sequence"]
                                               for event in changed["warmups"][1]["events"]) + 1)
        changed["warmups"][1]["events"].append(duplicate_delivery)
        changed["warmups"][1]["events"].sort(key=lambda event: (event["at_ns"], event["sequence"]))
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["warmups"][1]["events"] = [event for event in changed["warmups"][1]["events"]
                                               if event["event"] != "select_shared"]
        for sequence, event in enumerate(changed["warmups"][1]["events"], 1):
            event["sequence"] = sequence
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        shared_event = next(event for event in changed["warmups"][1]["events"]
                            if event["event"] == "select_shared")
        shared_event["completed_ns"] += 1
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        publish_event = next(event for event in changed["warmups"][1]["events"]
                             if event["event"] == "publish")
        publish_event["owner"] = 1 - publish_event["owner"]
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["warmups"][1]["events"][0]["sequence"] = 999
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][0]["events"].append(
            dict(sequence=max(event["sequence"] for event in changed["blocks"][0]["events"]) + 1,
                 at_ns=changed["blocks"][0]["finished_ns"],
                 event="unregistered", role=0))
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][1]["jobs"][0]["subscribers"] = [0]
        with self.assertRaises(ValueError):
            summarize(changed, manifest)
        changed = deepcopy(report)
        changed["blocks"][1]["events"] = [event for event in changed["blocks"][1]["events"]
                                                if event["event"] != "attach"]
        with self.assertRaises(ValueError):
            summarize(changed, manifest)


if __name__ == "__main__":
    unittest.main()
