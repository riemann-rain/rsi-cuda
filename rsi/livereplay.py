"""Replay of one live block of stage ``fixed_library_online``: the invariants
I1-I16 re-derived from the block's records and the pilot tables, and the
logical projection of a block (decisions without times, and outcomes) for
A/A comparison.

Timings are measured facts and are taken as logged; Lean verdicts are
checked only against the verdict table and scorer bits only against the
score table; no other timeline is re-derived (``NOT_DERIVABLE``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from . import schema as S
from .events import read_jsonl

if TYPE_CHECKING:
    from .pilot import VerdictTable
    from .replay import Violation
    from .scorer import WTable

LIVE_INVARIANTS = tuple(f"I{k}" for k in range(1, 17))
HASHED_RECORDS = ("events", "decisions", "attempts", "feedback", "certificates", "artifacts",
                  "library", "checks", "scores")
NOT_DERIVABLE = ("timings (measured facts, taken as logged)",
                 "Lean verdicts without the verdict table",
                 "scorer bits without the score table",
                 "any timeline other than the logged one")
INVARIANT_TEXT = {
    "I1": "events are valid contract events with contiguous sequence numbers",
    "I2": "every attempt starts after its task arrived; attempt ids are unique",
    "I3": "each feedback row is consumed at most once per consumer, never before it is "
          "effective",
    "I4": "every decision record is valid (exact probabilities over its menu)",
    "I5": "every proved attempt has a valid, non-simulated certificate",
    "I6": "checker B received only plans that checker A accepted",
    "I7": "y = 1 iff A and B accepted and B's stamp is at or before the deadline",
    "I8": "every task outcome is the highest-precedence outcome of its attempts",
    "I9": "every check record is valid and times are ordered",
    "I10": "feedback is written back exactly in the train phase",
    "I11": "decisions read only feedback that was effective at the decision time",
    "I12": "hashes.json holds exactly the recomputed hashes of the nine record files",
    "I13": "every decision is re-derived from its logged context by the router",
    "I14": "logged scores equal the score table",
    "I15": "certificates agree with the verdict table",
    "I16": "the processing order equals the (stamp, priority) order",
}


def _violation(inv: str, detail: str) -> Violation:
    from .replay import Violation
    return Violation(inv, detail)


def _records(block_dir: Path, name: str) -> List[Dict[str, Any]]:
    path = Path(block_dir) / f"{name}.jsonl"
    return read_jsonl(path) if path.is_file() else []


def _feedback_of(rec: Dict[str, Any]) -> S.Feedback:
    fields = set(S.Feedback.__dataclass_fields__)
    return S.Feedback.from_dict({k: v for k, v in rec.items() if k in fields})


def _decision_of(rec: Dict[str, Any]) -> S.Decision:
    fields = set(S.Decision.__dataclass_fields__)
    return S.Decision.from_dict({k: v for k, v in rec.items() if k in fields})


def _context(d: Dict[str, Any], store: Any, fb: Dict[str, Dict[str, Any]],
             dec_by_id: Dict[str, Dict[str, Any]], arrivals: Dict[str, Any]) -> Any:
    """The LiveDecisionContext of one logged decision, rebuilt from the logs:
    the visible feedback, the decisions it names, the blame map, the logged
    budget, queue state, estimates and scores."""
    from . import router as R
    from .theorem import resolve_binding
    live = d["live"]
    a = arrivals[d["task_id"]]
    view = store.view_of(d["task_id"], phase=a["phase"], arrival_ns=a["arrival_ns"],
                         deadline_ns=a["deadline_ns"])
    menu = store.actions()
    opts = tuple(S.Step(x, resolve_binding(menu.get(x), view) or {}) for x in live["options"])
    prefix = tuple(S.Step(x, resolve_binding(menu.get(x), view) or {}) for x in live["prefix"])
    visible = tuple(_feedback_of(fb[x]) for x in live["feedback_ids"])
    return R.LiveDecisionContext(
        run_id=d["run_id"], seq_id=d["seq_id"], view=view, attempt_id=d["attempt_id"],
        attempt_no=int(d["attempt_id"].rsplit(".a", 1)[1]), step_index=d["step_index"],
        state_kind=d["state_kind"], prefix=prefix, now_ns=d["decision_ns"],
        deadline_ns=d["deadline_ns"], budget_remaining_ns=d["budget_remaining_ns"],
        options=opts, engine_excluded=dict(live["engine_excluded"]),
        w_rank={x: int(r) for x, r in live["w_rank"].items()}, w_means=dict(live["w_means"]),
        estimates_ns={x: int(e) for x, e in live["estimates_ns"].items()},
        queue_wait_ns=int(live["queue_wait_ns"]), feedback=visible,
        feedback_decisions=tuple(_decision_of(dec_by_id[x]) for f in visible
                                 for x in f.decision_ids if x in dec_by_id),
        blamed={f.event_id: fb[f.event_id].get("blamed_decision_id") for f in visible},
        phase=a["phase"])


def decision_contexts(block_dir: Path, *, repo_root: Path) -> List[Tuple[Dict[str, Any], Any]]:
    """Every logged decision of a block with its context rebuilt from the
    logs, in decision order (the block's config.json names the fixtures)."""
    from .theorem import FixtureStore
    block_dir = Path(block_dir)
    config = json.loads((block_dir / "config.json").read_text(encoding="utf-8"))
    store = FixtureStore(Path(repo_root) / config["fixtures_root"])
    decisions = _records(block_dir, "decisions")
    fb = {f["event_id"]: f for f in _records(block_dir, "feedback")}
    dec_by_id = {d["decision_id"]: d for d in decisions}
    arrivals = {ev["task_id"]: ev["payload"] for ev in _records(block_dir, "events")
                if ev["type"] == "task_arrived"}
    ordered = sorted(decisions, key=lambda d: (d["decision_ns"], d["attempt_id"],
                                               d["step_index"]))
    return [(d, _context(d, store, fb, dec_by_id, arrivals)) for d in ordered]


def replay_block(block_dir: Path, *, repo_root: Path, table: Optional[VerdictTable] = None,
                 wtable: Optional[WTable] = None,
                 router_factory: Optional[Callable[[], Any]] = None
                 ) -> Tuple[List[Violation], Dict[str, Any]]:
    """Re-derive I1-I16 from the block's records. ``table`` and ``wtable``
    default to the pilot files of the block's stage root when present;
    ``router_factory`` builds a fresh router for I13 (default: the factory of
    the router module with the block's arm and seed set). An invariant whose
    input is missing (hashes.json, the block's config.json or block.json,
    processing.jsonl, a pilot table) is reported as not checked; the report
    is ``ok`` only when every invariant was checked and none is violated.
    I12 needs all nine hashes of HASHED_RECORDS in hashes.json (a record file
    that is absent is hashed as an empty log), so a record that hashes.json
    does not name fails it; a decision or closed task whose arrival or
    feedback is not in the logs is a violation, not an error."""
    block_dir = Path(block_dir)
    v: List[Violation] = []
    checked: Dict[str, str] = {}
    events = _records(block_dir, "events")
    decisions = _records(block_dir, "decisions")
    feedback = _records(block_dir, "feedback")
    checks = _records(block_dir, "checks")
    certs = _records(block_dir, "certificates")
    attempts = _records(block_dir, "attempts")
    scores = _records(block_dir, "scores")
    info_path = block_dir / "block.json"
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.is_file() else {}
    if not isinstance(info, dict):      # not a block record: I13 is not checked
        info = {}
    pilot = block_dir.parent.parent / "pilot"
    if table is None and (pilot / "verdict_table.json").is_file():
        from .pilot import read_verdict_table
        table = read_verdict_table(pilot / "verdict_table.json")
    wpath = pilot / f"wtable_{(info.get('spec') or {}).get('model_role', 'primary')}.json"
    if wtable is None and wpath.is_file():
        from .scorer import read_w_table
        wtable = read_w_table(wpath)

    # I1
    for k, ev in enumerate(events):
        try:
            S.validate_event(ev)
        except S.SchemaError as exc:
            v.append(_violation("I1", f"event {k}: {exc}"))
        if ev.get("event_seq") != k:
            v.append(_violation("I1", f"event {k} has event_seq {ev.get('event_seq')}"))
        if ev.get("type") not in S.EVENT_KINDS:
            v.append(_violation("I1", f"event {k} has a kind outside the contract"))
    checked["I1"] = "checked"
    # I2
    arrived, started = {}, set()
    for ev in events:
        if ev["type"] == "task_arrived":
            arrived[ev["task_id"]] = ev["payload"]["arrival_ns"]
        if ev["type"] == "attempt_started":
            aid = ev["payload"]["attempt_id"]
            if aid in started:
                v.append(_violation("I2", f"attempt {aid} started twice"))
            started.add(aid)
            if ev["task_id"] not in arrived or ev["payload"]["started_ns"] < arrived[ev["task_id"]]:
                v.append(_violation("I2", f"attempt {aid} starts before its task arrived"))
    checked["I2"] = "checked"
    # I3, I11
    fb_by_id = {f["event_id"]: f for f in feedback}
    consumed = set()
    for ev in events:
        if ev["type"] != "feedback_consumed":
            continue
        p = ev["payload"]
        key = (p["consumer"], p["feedback_event_id"])
        if key in consumed:
            v.append(_violation("I3", f"feedback {key[1]} consumed twice by {key[0]}"))
        consumed.add(key)
        f = fb_by_id.get(p["feedback_event_id"])
        if f is None or f["effective_ns"] > p["decision_ns"]:
            v.append(_violation("I3", f"feedback {key[1]} consumed before it was effective"))
    checked["I3"] = "checked"
    for d in decisions:
        for fid in d.get("live", {}).get("feedback_ids", []):
            f = fb_by_id.get(fid)
            if f is None or f["effective_ns"] > d["decision_ns"] or not f["writeback"]:
                v.append(_violation("I11", f"decision {d['decision_id']} read feedback {fid} "
                                           "that was not visible"))
    checked["I11"] = "checked"
    # I4
    for d in decisions:
        try:
            _decision_of(d).validate()
        except (S.SchemaError, TypeError) as exc:
            v.append(_violation("I4", f"decision {d.get('decision_id')}: {exc}"))
    checked["I4"] = "checked"
    # I5, I15
    cert_ids = {c["certificate_id"]: c for c in certs}
    for a in attempts:
        if a["status"] == "proved":
            c = cert_ids.get(a.get("certificate_id"))
            if c is None:
                v.append(_violation("I5", f"proved attempt {a['attempt_id']} has no certificate"))
                continue
            try:
                S.Certificate.from_dict({k: x for k, x in c.items() if k != "cert_key"}).validate()
            except (S.SchemaError, TypeError) as exc:
                v.append(_violation("I5", f"certificate {c['certificate_id']}: {exc}"))
            if c.get("simulated") is not False:
                v.append(_violation("I5", f"certificate {c['certificate_id']} is simulated"))
    checked["I5"] = "checked"
    if table is not None:
        for c in certs:
            row = table.get(c.get("diagnostic", {}).get("check_file_sha256"))
            if row is None or row["verdict"] != "accept":
                v.append(_violation("I15", f"certificate {c['certificate_id']} is not an "
                                           "accepted file of the verdict table"))
        checked["I15"] = "checked"
    else:
        checked["I15"] = "not_checked (no verdict table)"
    # I6, I9
    a_accepts = {c["artifact_hash"]: c for c in checks if c["role"] == "A"
                 and c["verdict"] == "accept"}
    for c in checks:
        try:
            S.CheckRecord.from_dict(c).validate()
        except (S.SchemaError, TypeError) as exc:
            v.append(_violation("I9", f"check {c.get('job_id')}: {exc}"))
        if c["role"] == "B":
            a = a_accepts.get(c["artifact_hash"])
            if a is None or a["finished_ns"] > c["submitted_ns"]:
                v.append(_violation("I6", f"check {c['job_id']} reached B without an earlier "
                                          "accept by A"))
    checked["I6"] = checked["I9"] = "checked"
    # I7, I8
    deadlines = {ev["task_id"]: ev["payload"]["deadline_ns"] for ev in events
                 if ev["type"] == "task_arrived"}
    by_task: Dict[str, List[Dict[str, Any]]] = {}
    for a in attempts:
        by_task.setdefault(a["task_id"], []).append(a)
    b_ok = {c["subscribers"][0]: c for c in checks if c["role"] == "B"
            and c["verdict"] == "accept" and not c["discarded"]}
    for ev in events:
        if ev["type"] != "task_closed":
            continue
        tid, p = ev["task_id"], ev["payload"]
        if tid not in deadlines:
            v.append(_violation("I7", f"{tid}: closed without an arrival event"))
        timely = any(a["status"] == "proved" and a["attempt_id"] in b_ok
                     and b_ok[a["attempt_id"]]["finished_ns"] <= deadlines.get(tid, -1)
                     for a in by_task.get(tid, []))
        if (p["y"] == 1) != timely:
            v.append(_violation("I7", f"{tid}: y={p['y']} but the A/B stamps say "
                                      f"{'timely' if timely else 'not timely'}"))
        kinds = []
        for a in by_task.get(tid, []):
            if a["status"] == "proved":
                c = b_ok.get(a["attempt_id"])
                kinds.append("timely_checked" if c and c["finished_ns"] <= deadlines.get(tid, -1)
                             else "late_checked")
            elif a["status"] in S.TASK_OUTCOMES:
                kinds.append(a["status"])
            elif a["status"] == "running":
                kinds.append("cancelled")
            else:
                kinds.append("not_attempted")
        if kinds and p["outcome"] != "admission_reject" \
                and p["outcome"] != min(kinds, key=S.TASK_OUTCOMES.index):
            v.append(_violation("I8", f"{tid}: outcome {p['outcome']} is not the highest of "
                                      f"its attempts"))
    checked["I7"] = checked["I8"] = "checked"
    # I10
    phase = {ev["task_id"]: ev["payload"]["phase"] for ev in events
             if ev["type"] == "task_arrived"}
    for f in feedback:
        if f["writeback"] != (phase.get(f["task_id"]) == "train"):
            v.append(_violation("I10", f"feedback {f['event_id']} writeback does not follow "
                                       "the phase"))
    checked["I10"] = "checked"
    # I12
    hp = block_dir / "hashes.json"
    if hp.is_file():
        want = json.loads(hp.read_text(encoding="utf-8"))
        if not isinstance(want, dict):
            v.append(_violation("I12", "hashes.json is not an object"))
            want = {}
        got = {"events": S.events_hash(events)}
        for name in HASHED_RECORDS[1:]:
            got[name] = S.records_hash(_records(block_dir, name))
        for name in HASHED_RECORDS:
            if name not in want:
                v.append(_violation("I12", f"hashes.json has no {name} hash"))
            elif want[name] != got[name]:
                v.append(_violation("I12", f"{name} hash differs from hashes.json"))
        for name in sorted(set(want) - set(HASHED_RECORDS)):
            v.append(_violation("I12", f"hashes.json names {name}, which is not a record "
                                       "file"))
        checked["I12"] = "checked"
    else:
        checked["I12"] = "not_checked (no hashes.json)"
    # I13
    checked["I13"] = _rederive(block_dir, info, decisions, feedback, events, v,
                               router_factory, repo_root)
    # I14
    if wtable is not None:
        for s in scores:
            try:
                row = wtable.lookup(s["request_id"])
            except Exception:
                v.append(_violation("I14", f"score {s['request_id']} is not in the score table"))
                continue
            if list(row.bits_sha256) != list(s["bits_sha256"]):
                v.append(_violation("I14", f"score {s['request_id']} bits differ from the "
                                           "score table"))
        checked["I14"] = "checked"
    else:
        checked["I14"] = "not_checked (no score table)"
    # I16
    proc = _records(block_dir, "processing")
    keys = [(r["t_ns"], r["prio"]) for r in proc]
    if any(tuple(a) > tuple(b) for a, b in zip(keys, keys[1:])):
        v.append(_violation("I16", "the processing order differs from the (stamp, priority) "
                                   "order"))
    checked["I16"] = "checked" if proc else "not_checked (no processing log)"
    unchecked = [k for k in LIVE_INVARIANTS if checked.get(k) != "checked"]
    report = {"ok": not v and not unchecked, "invariants": checked, "not_checked": unchecked,
              "violations": [{"invariant": x.code, "detail": x.detail} for x in v],
              "not_derivable": list(NOT_DERIVABLE), "label": "measured"}
    return v, report


def _rederive(block_dir: Path, info: Dict[str, Any], decisions: List[Dict[str, Any]],
              feedback: List[Dict[str, Any]], events: List[Dict[str, Any]],
              v: List[Any], router_factory: Optional[Callable[[], Any]],
              repo_root: Path) -> str:
    """I13: rebuild every decision's context from the logs and rerun a fresh
    router; consumed feedback is observed in the logged order first."""
    from . import router as R
    from .theorem import FixtureStore
    if router_factory is None:
        cfg_path = block_dir / "config.json"
        if not (cfg_path.is_file() and info and hasattr(R, "make_live_router")):
            return "not_checked (no config, block info or live router)"
        config = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return "not_checked (no config, block info or live router)"
        spec = info["spec"]
        seeds = config["seed_sets"].get(spec["seed_set"], {"router": spec["position"]})
        store = FixtureStore(Path(repo_root) / config["fixtures_root"])
        menu = store.actions()
        router_factory = lambda: R.make_live_router(spec["arm"], menu, config,  # noqa: E731
                                                    int(seeds["router"]))
    else:
        cfg_path = block_dir / "config.json"
        config = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
        if not isinstance(config, dict):
            config = {}
        store = FixtureStore(Path(repo_root) / config.get("fixtures_root", "fixtures"))
    router = router_factory()
    router.reset_sequence(info.get("seq_id", decisions[0]["seq_id"] if decisions else "seq"))
    fb = {f["event_id"]: f for f in feedback}
    dec_by_id = {d["decision_id"]: d for d in decisions}
    arrivals = {ev["task_id"]: ev["payload"] for ev in events if ev["type"] == "task_arrived"}
    consumed = [ev["payload"] for ev in events if ev["type"] == "feedback_consumed"]
    k = 0
    for d in sorted(decisions, key=lambda d: (d["decision_ns"], d["attempt_id"],
                                              d["step_index"])):
        while k < len(consumed) and consumed[k]["decision_ns"] <= d["decision_ns"]:
            p = consumed[k]
            k += 1
            f = fb.get(p["feedback_event_id"])
            if f is None:       # already an I3 violation; nothing to observe
                continue
            router.observe(_feedback_of(f), tuple(_decision_of(dec_by_id[x])
                                                  for x in f["decision_ids"] if x in dec_by_id),
                           decision_ns=p["decision_ns"],
                           blamed_decision_id=f.get("blamed_decision_id"))
        if d["task_id"] not in arrivals or any(x not in fb for x in d["live"]["feedback_ids"]):
            v.append(_violation("I13", f"decision {d['decision_id']} is not re-derived (its "
                                       "task's arrival or its feedback is not in the logs)"))
            continue
        ctx = _context(d, store, fb, dec_by_id, arrivals)
        c = router.choose(ctx)
        probs = {x: f"{p.numerator}/{p.denominator}" for x, p in c.probabilities.items()}
        if c.chosen != d["chosen"] or tuple(c.menu) != tuple(d["menu"]) or probs != d[
                "probabilities"]:
            v.append(_violation("I13", f"decision {d['decision_id']} is not re-derived "
                                       f"(logged {d['chosen']}, router {c.chosen})"))
    return "checked"


def logical_projection(block_dir: Path) -> Dict[str, Any]:
    """Decisions without times (task, attempt number, step, state, chosen) and
    outcomes (task, outcome, y), in log order."""
    decisions = _records(Path(block_dir), "decisions")
    events = _records(Path(block_dir), "events")
    return {"decisions": [[d["task_id"], int(d["attempt_id"].rsplit(".a", 1)[1]),
                           d["step_index"], d["state_kind"], d["chosen"]] for d in decisions],
            "outcomes": [[ev["task_id"], ev["payload"]["outcome"], ev["payload"]["y"]]
                         for ev in events if ev["type"] == "task_closed"]}


def projection_digest(block_dir: Path) -> str:
    return S.sha256_hex(logical_projection(block_dir))


__all__ = ["LIVE_INVARIANTS", "NOT_DERIVABLE", "INVARIANT_TEXT", "replay_block",
           "logical_projection", "projection_digest"]
