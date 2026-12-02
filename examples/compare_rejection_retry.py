"""Compare original and intervened native runs using their durable event records."""
import argparse
from collections import Counter
import json
from pathlib import Path

from examples.heldout_retraction.pair import read_jsonl
from rsi import replay
from examples.native_verification_reuse import audit


def load(root):
    pair, = json.loads((root / "pair.json").read_text()).values()
    run = root / pair["run"]
    rebuilt = replay.replay_log(run, repo_root=root)
    if not rebuilt["ok"]:
        raise ValueError(f"invalid event log: {rebuilt['violations']}")
    return {k: read_jsonl(run / (k + ".jsonl")) for k in
            ("events", "decisions", "attempts", "artifacts", "feedback", "library")}


def collect(rows, cohort):
    events = rows["events"]
    closes = {(e["seq_id"], e["task_id"]): e["payload"] for e in events if e["type"] == "task_closed"}
    starts = [e for e in events if e["type"] == "validation_started" and e["payload"]["subject"] == "task_proof"]
    jobs = [e for e in events if e["type"] == "validation_finished" and e["payload"]["subject"] == "task_proof"]
    retries = [a for a in rows["attempts"] if (a["seq_id"], a["task_id"]) in cohort and a["attempt_no"] > 1]
    return closes, dict(outcomes=dict(Counter(p["outcome"] for p in closes.values())), starts=len(starts),
                        finishes=len(jobs), verifier_service_ns=sum(e["payload"]["service_ns"] for e in jobs),
                        retry_prover_ns=sum(a["service_ns"] for a in retries),
                        retry_planning_ns=sum(a["planning_ns"] for a in retries))


def compare(control, intervention, *, original=None, positive=False):
    old, new = load(control), load(intervention)
    def training(rows):
        return [f for f in rows["feedback"] if f["writeback"]]
    if training(old) != training(new):
        raise ValueError("training feedback changed")
    def learned(rows):
        return [r for r in rows["library"] if r["record_type"] != "index_version"]
    if learned(old) != learned(new):
        raise ValueError("trained library changed")
    reference = load(original) if original is not None else old
    cohort = {(f["seq_id"], f["task_id"]) for f in reference["feedback"] if
              f["status"] == "kernel_reject" and f["service_ns"] == 0 and not f["writeback"]}
    before, totals_old = collect(old, cohort)
    after, totals_new = collect(new, cohort)
    if before.keys() != after.keys():
        raise ValueError("unpaired task arrivals")
    changes = []
    for key, a in before.items():
        b = after[key]
        if (a["arrival_ns"], a["deadline_ns"]) != (b["arrival_ns"], b["deadline_ns"]):
            raise ValueError("task timing changed")
        if (a["outcome"], a["c_ns"]) != (b["outcome"], b["c_ns"]):
            changes.append(dict(sequence=key[0], task=key[1], before=a["outcome"], after=b["outcome"],
                                delivery_before=a["c_ns"], delivery_after=b["c_ns"]))
    for change in changes:
        if change["before"] == change["after"]:
            continue
        key = change["sequence"], change["task"]
        for name, rows in (("before", old), ("after", new)):
            att = next(a for a in reversed(rows["attempts"]) if (a["seq_id"], a["task_id"]) == key)
            if att["artifact_hash"] is None:
                change[name + "_proof"] = None
                continue
            art = next(x for x in rows["artifacts"] if x["artifact_hash"] == att["artifact_hash"])
            change[name + "_proof"] = dict(attempt=att["attempt_id"], steps=art["steps"], artifact=att["artifact_hash"])
    reason = "unchanged_goal_rejection" if original is not None else "prior_bound_rejection"
    masked = [d for d in new["decisions"] if reason in d["excluded"].values()]
    if positive:
        by_id = {d["decision_id"]: d for d in new["decisions"]}
        votes = [r for r in json.loads((intervention.parent / "interventions.json").read_text())
                 if r["arm"] == intervention.name]
        masked = [by_id[r["decision"]] for r in votes if len(r["leaders"]) == 1]
    observed_steps = json.loads((intervention / "retry_steps.json").read_text()) if original is not None else []
    firsts = []
    for seq in sorted({d["seq_id"] for d in masked}):
        d = next(d for d in masked if d["seq_id"] == seq)
        prefixes = []
        paths = []
        for rows in (old, new):
            decisions = [x for x in rows["decisions"] if x["seq_id"] == seq]
            i = next(i for i,x in enumerate(decisions) if x["decision_id"] == d["decision_id"])
            prefixes.append(decisions[:i])
            a, = [a for a in rows["attempts"] if a["attempt_id"] == d["attempt_id"]]
            art = next((x for x in rows["artifacts"] if x["artifact_hash"] == a["artifact_hash"]), None)
            paths.append(dict(first=decisions[i]["chosen"], choices=[x["chosen"] for x in decisions
                              if x["attempt_id"] == d["attempt_id"]], applied=art["steps"] if art else None,
                              artifact=a["artifact_hash"], status=a["status"]))
        if original is not None:
            paths[1]["completed_steps"] = [s for s in observed_steps if s["attempt"] == d["attempt_id"]]
        if prefixes[0] != prefixes[1]:
            raise ValueError("decisions already differ before first exclusion")
        firsts.append(dict(sequence=seq, task=d["task_id"], decision=d["decision_id"], prefix_decisions=len(prefixes[0]),
                           before=paths[0], after=paths[1]))
    report = dict(baseline=totals_old, intervention=totals_new, filtered_decisions=len(masked),
                empty_menu=sum(not d["menu"] for d in masked), first_divergences=firsts,
                changed_deliveries=changes, changed_outside_cohort=sum(
                    (c["sequence"], c["task"]) not in cohort for c in changes))
    if original is not None:
        _, report["original"] = collect(reference, cohort)
        report["cohort_size"] = len(cohort)
        report["empty_choices"] = dict(Counter(d["chosen"] for d in masked if not d["menu"]))
        for label, rows in (("original", reference), ("baseline", old), ("intervention", new)):
            # Distinguish shared completed jobs from repeated attempt feedback.
            root = {"original": original, "baseline": control, "intervention": intervention}[label]
            jobs = audit(root)
            report[label]["deliveries_by_verdict_and_reuse"] = jobs["deliveries"]
            report[label]["stop_choices"] = dict(Counter(d["reason_code"] for d in rows["decisions"]
                                                         if d["chosen"] == "STOP"))
    if positive:
        old_decisions = {d["decision_id"]: d for d in old["decisions"]}
        old_steps = json.loads((control / "retry_steps.json").read_text())
        paired_choices = []
        for r in votes:
            if len(r["leaders"]) != 1:
                continue
            d = by_id[r["decision"]]
            if d["menu"] != r["leaders"] or d["chosen"] != r["leaders"][0]:
                raise ValueError("unique positive support did not drive the selection")
            b = old_decisions.get(d["decision_id"])
            if b is None or b["chosen"] == d["chosen"]:
                continue
            def completed(steps):
                return [x for x in steps if x["decision"] == d["decision_id"]]
            paired_choices.append(dict(decision=d["decision_id"], task=d["task_id"], sequence=d["seq_id"],
                                       before=b["chosen"], after=d["chosen"], votes=r["votes"],
                                       before_steps=completed(old_steps), after_steps=completed(observed_steps)))
        report["support_counts"] = dict(Counter(len(r["leaders"]) for r in votes))
        report["aligned_changed_choices"] = paired_choices
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("intervention", type=Path)
    p.add_argument("--original", type=Path, help="use the original #38 cohort to compare #42 against #44")
    p.add_argument("--positive", action="store_true", help="compare #46 unique-leader interventions against #44")
    args = p.parse_args()
    if args.positive and not args.original:
        p.error("--positive requires --original")
    print(json.dumps({a: compare(args.baseline/a, args.intervention/a, original=args.original/a if args.original else None, positive=args.positive) for a in ("A2", "A3")}, indent=2))
