"""Measure two real arrivals against one CUDA scoring worker.

The first request starts a physical score.  The second request arrives on the
recorded native clock.  Under ``fifo`` it queues its own score and may be
cancelled before dispatch.  Under ``coalesce`` it subscribes to an identical
score that is still running.  A score becomes visible only after its owner has
finished host selection.  Subscriber deadlines do not preempt launched work.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import permutations
import json
from pathlib import Path
from threading import Lock
from tempfile import gettempdir
from time import perf_counter_ns, sleep

from examples.heldout_cuda_grouped import cuda_reference
from examples.heldout_layout_request import ROOT
from examples.score_reuse_inputs import live_key, load
from rsi import backend, executor, physical, resource, schema, workload


POLICIES = ("fifo", "coalesce")
REGIMES = ("per_request_40ms", "native_task", "always_wait")
CUTOFF_NS = 40_000_000
SCORING_COUNTERS = ("h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls",
                    "forward_calls", "positions")


def launch_allowed(start_ns, deadline_ns):
    """A queued physical call must begin strictly before its deadline."""
    return deadline_ns is None or start_ns < deadline_ns


def can_attach_inflight(policy, role, key, source_job):
    """Return whether the target may subscribe to an unpublished exact job."""
    return (role == 1 and policy == "coalesce" and source_job is not None and
            source_job["key"] == key and source_job["published_ns"] is None)


def _wait_until(target_ns, clock=perf_counter_ns):
    while True:
        remaining = target_ns - clock()
        if remaining <= 0:
            return
        sleep(remaining / 1_000_000_000)


def run_pair_async(*, policy, gap_ns, deadline_offsets, prepare, score, select_shared,
                   clock=perf_counter_ns, wait_until=_wait_until):
    """Run one pair and return its physical jobs, subscribers and event trace.

    ``prepare(role)`` computes the live key on the caller.  ``score(role)`` is
    invoked by the sole worker and returns words plus the owner's selected
    result.  ``select_shared(words, role)`` repeats selection for a subscriber.
    Deadline offsets are relative to the source's scheduled arrival; ``None``
    means that the subscriber waits for a result.
    """
    if policy not in POLICIES or type(gap_ns) is not int or gap_ns < 0:
        raise ValueError("invalid policy or arrival gap")
    if len(deadline_offsets) != 2 or any(d is not None and (type(d) is not int or d < 0)
                                         for d in deadline_offsets):
        raise ValueError("two nonnegative deadline offsets are required")
    if deadline_offsets[1] is not None and deadline_offsets[1] < gap_ns:
        raise ValueError("target deadline precedes its scheduled arrival")

    lock = Lock()
    trace = []
    sequence = 0
    jobs = []
    subscribers = [dict(role=role, scheduled_arrival_ns=None, arrived_ns=None, arrival_jitter_ns=None,
                        key_ready_ns=None, deadline_ns=None, joined=False, joined_ns=None,
                        job=None, delivered_ns=None, expired_ns=None, cancel_succeeded=False,
                        skipped_before_launch=False, selected=None) for role in ("source", "target")]

    def record(event, role, at_ns=None, **fields):
        nonlocal sequence
        with lock:
            sequence += 1
            trace.append(dict(sequence=sequence, at_ns=clock() if at_ns is None else at_ns,
                              event=event, role=role, **fields))

    def launch(role, key):
        job = dict(owner=role, key=key, subscribers=[role], launch_ns=None,
                   score_complete_ns=None, selection_start_ns=None,
                   selection_complete_ns=None, published_ns=None, outcome=None, future=None)
        jobs.append(job)

        def work():
            start = clock()
            deadline = subscribers[role]["deadline_ns"]
            # Future cancellation normally removes an expired queued target.
            # This second gate closes the race where the worker dequeues it at
            # the same instant that the caller processes its expiry.
            if not launch_allowed(start, deadline):
                with lock:
                    subscribers[role]["skipped_before_launch"] = True
                record("skip", role, start, owner=role, scheduled_ns=deadline)
                return None
            job["launch_ns"] = start
            record("launch", role, job["launch_ns"], owner=role)
            outcome = score(role)
            score_complete = outcome.get("score_complete_ns", clock())
            selection_start = outcome.get("selection_start_ns", score_complete)
            selection_complete = outcome.get("selection_complete_ns", outcome.get("published_ns", clock()))
            published = outcome.get("published_ns", clock())
            if not (job["launch_ns"] <= score_complete <= selection_start <=
                    selection_complete <= published):
                raise ValueError("physical score timestamps are not monotone")
            with lock:
                job.update(score_complete_ns=score_complete, selection_start_ns=selection_start,
                           selection_complete_ns=selection_complete,
                           published_ns=published, outcome=outcome)
            record("score_complete", role, score_complete, owner=role)
            record("select_owner", role, selection_start, owner=role,
                   completed_ns=selection_complete)
            record("publish", role, published, owner=role)
            return outcome

        job["future"] = pool.submit(work)
        return job

    origin = clock()
    schedule = (origin, origin + gap_ns)
    for role, offset in enumerate(deadline_offsets):
        subscribers[role]["scheduled_arrival_ns"] = schedule[role]
        subscribers[role]["deadline_ns"] = None if offset is None else origin + offset

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="rsi-score") as pool:
        def arrive(role):
            arrived = clock()
            sub = subscribers[role]
            sub.update(arrived_ns=arrived, arrival_jitter_ns=arrived-schedule[role])
            record("arrive", role, arrived, scheduled_ns=schedule[role])
            key = prepare(role)
            ready = clock()
            sub["key_ready_ns"] = ready
            record("key_ready", role, ready)
            if sub["deadline_ns"] is not None and ready > sub["deadline_ns"]:
                sub["expired_ns"] = ready
                record("expire", role, ready, scheduled_ns=sub["deadline_ns"])
                return
            source_job = subscribers[0]["job"]
            with lock:
                can_join = can_attach_inflight(policy, role, key, source_job)
                if can_join:
                    sub.update(joined=True, joined_ns=ready, job=source_job)
                    source_job["subscribers"].append(role)
            if can_join:
                record("attach", role, ready, owner=source_job["owner"])
            else:
                sub["job"] = launch(role, key)

        arrive(0)
        wait_until(schedule[1])
        arrive(1)

        pending = {i for i, sub in enumerate(subscribers) if sub["job"] is not None}
        while pending or any(not job["future"].done() for job in jobs):
            now = clock()
            for role in tuple(pending):
                sub, job = subscribers[role], subscribers[role]["job"]
                deadline = sub["deadline_ns"]
                if job["future"].done() and not job["future"].cancelled():
                    outcome = job["future"].result()
                    if outcome is None:
                        sub["expired_ns"] = clock()
                        if not any(e["event"] == "expire" and e["role"] == role for e in trace):
                            record("expire", role, sub["expired_ns"], scheduled_ns=deadline)
                        pending.remove(role)
                        continue
                    if role == job["owner"]:
                        selected = outcome["selected"]
                        delivered = job["published_ns"]
                    else:
                        if deadline is not None and clock() > deadline:
                            delivered = None
                            selected = None
                        else:
                            selection_start = clock()
                            selected = select_shared(outcome["words"], role)
                            delivered = clock()
                            record("select_shared", role, selection_start, owner=job["owner"],
                                   completed_ns=delivered)
                    if delivered is not None and (deadline is None or delivered <= deadline):
                        sub.update(delivered_ns=delivered, selected=selected)
                        record("deliver", role, delivered, owner=job["owner"])
                    else:
                        sub["expired_ns"] = clock()
                        record("ignore", role, sub["expired_ns"], owner=job["owner"])
                    pending.remove(role)
                elif deadline is not None and now >= deadline:
                    sub["expired_ns"] = now
                    record("expire", role, now, scheduled_ns=deadline)
                    if not sub["joined"] and job["owner"] == role:
                        sub["cancel_succeeded"] = job["future"].cancel()
                        if sub["cancel_succeeded"]:
                            record("skip", role, now, owner=role)
                    pending.remove(role)
            futures = [job["future"] for job in jobs if not job["future"].done()]
            if futures:
                future_deadlines = [sub["deadline_ns"] for i, sub in enumerate(subscribers)
                                    if i in pending and sub["deadline_ns"] is not None]
                timeout_ns = 5_000_000
                if future_deadlines:
                    timeout_ns = max(0, min(timeout_ns, min(future_deadlines)-clock()))
                wait(futures, timeout=timeout_ns / 1_000_000_000)
            elif not pending:
                break

        for job in jobs:
            if not job["future"].cancelled():
                job["future"].result()
        for role, sub in enumerate(subscribers):
            job = sub["job"]
            if sub["delivered_ns"] is None and job is not None and job["published_ns"] is not None:
                if not any(e["event"] == "ignore" and e["role"] == role for e in trace):
                    record("ignore", role, job["published_ns"], owner=job["owner"])
        finished = clock()

    trace.sort(key=lambda event: (event["at_ns"], event["sequence"]))
    job_ids = {id(job): index for index, job in enumerate(jobs)}
    public_subscribers = [dict(sub, job=None if sub["job"] is None else job_ids[id(sub["job"])])
                          for sub in subscribers]
    public_jobs = [{k: value for k, value in job.items() if k != "future"} for job in jobs]
    return dict(policy=policy, origin_ns=origin, finished_ns=finished,
                gap_ns=gap_ns, deadline_offsets=list(deadline_offsets),
                subscribers=public_subscribers, jobs=public_jobs, events=trace)


def _physical_scorer(engine, member, request, deps):
    engine.reset_peaks()
    before = engine.counters()
    runner = executor.LayoutExecutor(engine, resource.layout_named("on_demand"), deps)
    runner.reset()
    start = perf_counter_ns()
    try:
        chunk = runner.decide(request)
        words = tuple(tuple(candidate) for candidate in chunk.logprob_bits)
        score_complete = perf_counter_ns()
        selection_start = perf_counter_ns()
        result = workload.select(words)
        chosen = member["menu"][result.choice_index]
        selection_complete = perf_counter_ns()
        published = perf_counter_ns()
    finally:
        runner.release()
    after = engine.counters()
    return dict(words=words, selected=dict(chosen=chosen, ranking=list(result.ranking),
                                           bits_sha256=result.bits_sha256),
                start_ns=start, score_complete_ns=score_complete, published_ns=published,
                selection_start_ns=selection_start, selection_complete_ns=selection_complete,
                device_span_ns=chunk.device_span_ns,
                counters={k: after[k]-before[k] for k in SCORING_COUNTERS},
                peak_allocated_bytes=engine.memory()["allocated_peak_bytes"])


def measure(pin, source_session):
    tokenizer = Path(json.loads(pin.read_bytes())["model_dir"]) / "tokenizer.json"
    manifest, pair = load(source_session, tokenizer)
    source, target = manifest["source"], manifest["target"]
    gap = target["decision_ns"] - source["decision_ns"]
    native_deadline = source["deadline_ns"] - source["decision_ns"]
    if gap <= 0 or native_deadline < gap:
        raise ValueError("invalid registered native times")
    ref = cuda_reference()
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    model = backend.make_backend("torch", device="cuda", model_config=pin, repo_root=ROOT,
                                 execution=cfg["execution"], budget=cfg["budget"], toy=cfg["toy"])
    report = dict(input_manifest_sha256=schema.sha256_hex(manifest), model_files_unchanged=False,
                  native_gap_ns=gap, native_deadline_offset_ns=native_deadline,
                  warmups=[], blocks=[])
    try:
        model.start()
        hardware = model.inventory()
        identity = model.model_record(), model.stack_record(), hardware["devices"]
        if identity != (ref["model"], ref["stack"], ref["device"]["devices"]):
            raise ValueError("model, stack or device differs from the frozen CUDA reference")
        report.update(model=identity[0], stack=identity[1], device=hardware)
        import torch
        engine = model.engine()
        scoring_before = engine.counters()

        def prepare(role):
            member = manifest[("source", "target")[role]]
            request, deps = pair[("source", "target")[role]]
            return live_key(request, deps, member, *identity, "serial")

        def score(role):
            name = ("source", "target")[role]
            request, deps = pair[name]
            # The CUDA device context is thread-local, and physical work is
            # deliberately confined to the single executor thread.
            with torch.cuda.device(cfg["execution"]["device_index"]):
                return _physical_scorer(engine, manifest[name], request, deps)

        def select_shared(words, role):
            result = workload.select(words)
            member = manifest[("source", "target")[role]]
            return dict(chosen=member["menu"][result.choice_index], ranking=list(result.ranking),
                        bits_sha256=result.bits_sha256)

        # Warm both scheduling paths, but retain their physical work separately
        # from the randomized measurement cells.
        for position, policy in enumerate(POLICIES):
            result = run_pair_async(policy=policy, gap_ns=gap, deadline_offsets=(None, None),
                                    prepare=prepare, score=score,
                                    select_shared=select_shared)
            result.update(position=position, regime="warmup")
            report["warmups"].append(result)

        cells = [(regime, policy) for regime in REGIMES for policy in POLICIES]
        for block in range(len(cells)):
            order = cells[block:] + cells[:block]
            for position, (regime, policy) in enumerate(order):
                if regime == "per_request_40ms":
                    deadlines = (CUTOFF_NS, gap+CUTOFF_NS)
                elif regime == "native_task":
                    deadlines = (native_deadline, native_deadline)
                else:
                    deadlines = (None, None)
                result = run_pair_async(policy=policy, gap_ns=gap, deadline_offsets=deadlines,
                                        prepare=prepare, score=score, select_shared=select_shared)
                result.update(block=block, position=position, regime=regime)
                report["blocks"].append(result)
        scoring_after = engine.counters()
        report["scoring_counter_delta"] = {
            name: scoring_after[name]-scoring_before[name] for name in SCORING_COUNTERS
        }
    finally:
        closed = model.close()
    report["model_files_unchanged"] = closed["model_files_unchanged"]
    return report


def cuda_measurement_lock(device):
    """Return the host-wide reservation for one frozen physical device identity.

    The logical index is deliberately excluded: CUDA visibility can renumber a
    device between processes.  The public reference does not retain a UUID, so
    identical cards conservatively share one lock rather than risk overlap.
    """
    keys = ("name", "total_bytes", "capability")
    if (type(device) is not dict or type(device.get("name")) is not str or
            not device["name"] or type(device.get("total_bytes")) is not int or
            device["total_bytes"] <= 0 or type(device.get("capability")) is not str or
            not device["capability"]):
        raise ValueError("a frozen CUDA device identity is required")
    identity = {key: device[key] for key in keys}
    digest = schema.sha256_hex(identity)[:24]
    return Path(gettempdir()) / f"rsi-cuda-async-score-pair-physical-{digest}.lock"


def write_measurement(output, measurement, *, lock_path=None):
    """Reserve the fresh output before hardware work, then commit its report.

    The optional host-wide lock prevents two invocations with different output
    names from occupying the same registered CUDA slot.  Exclusive output
    creation separately prevents accidental replacement.  Python-level
    failures release both reservations; a hard process failure intentionally
    leaves them behind for inspection rather than silently permitting an
    expensive duplicate run.
    """
    lock_reserved = False
    output_reserved = False
    try:
        if lock_path is not None:
            with lock_path.open("x", encoding="utf-8", newline="\n") as reservation:
                lock_reserved = True
                reservation.write(f"output={output}\n")
        with output.open("x", encoding="utf-8", newline="\n") as destination:
            output_reserved = True
            result = measurement()
            json.dump(result, destination, indent=2)
            destination.write("\n")
    except BaseException:
        if output_reserved:
            output.unlink(missing_ok=True)
        raise
    finally:
        if lock_reserved:
            lock_path.unlink(missing_ok=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source-session", type=Path, required=True)
    args = parser.parse_args()
    cfg = physical.load_physical_config(ROOT / "configs/physical.json")
    device_index = cfg["execution"]["device_index"]
    expected = [device for device in cuda_reference()["device"]["devices"]
                if device["index"] == device_index]
    if len(expected) != 1:
        parser.error("configured CUDA device has no unique frozen identity")
    lock_path = cuda_measurement_lock(expected[0])
    try:
        result = write_measurement(args.output, lambda: measure(args.pin, args.source_session),
                                   lock_path=lock_path)
    except FileExistsError as error:
        if error.filename is not None and Path(error.filename) == lock_path:
            parser.error(f"CUDA measurement lock already exists: {lock_path}")
        parser.error("output file already exists")
    raise SystemExit(int(not result["model_files_unchanged"]))
