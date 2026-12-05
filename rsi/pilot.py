"""The pilot of stage ``fixed_library_online``: the check files of every plan
the visible menu, grammar and binder allow, the verdict table and gate G1,
the score table and gate G2, calibration, the budget, the per-option
estimates, the prediction on the virtual clock, the schedule size and the
audit of a block.

Nothing here starts a process or reads hidden material: Lean-backed checkers
and the scorer are built by the command line and passed in. Every time in a
table, a calibration or a prediction is measured or derived from measured
values on one machine; such files live under the runs root and are never
committed. The prediction runs the live core on a virtual clock with table
workers, so its numbers are labelled predicted (simulated from measured
tables).
"""

from __future__ import annotations

import json
import random
import statistics
import threading
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .liveproto import Budget, CheckOutcome, CheckRequest, LiveScore, LiveScoreRequest
from .schema import (Artifact, SchemaError, Step, TaskArrival, _exact_fraction, canonical_json,
                     sha256_hex, sha256_text)

if TYPE_CHECKING:
    from .grammar import MenuGrammar
    from .live import BlockResult
    from .liveproto import Checker, Scorer
    from .scorer import WTable, WTableRow
    from .theorem import ActionMenu, FixtureStore

UNIT_RULE = "unit_rule/0.1.0"
ESTIMATE_RULE = "estimate_rule/0.1.0"
PREDICT_RULE = "predict/0.1.0"
SCHEDULE_RULE = "robust_difference/0.1.0"
G1_FIELDS = ("verdict", "reason", "axioms", "failing_step", "messages_digest")
PREDICTED_BANNER = ("PREDICTED (simulated from measured tables): the live core on a virtual "
                    "clock with table workers; not a measurement and not a result beyond these "
                    "fixtures, this model and this machine.")
PILOT_FILES = {"table": "verdict_table.json", "messages": "messages.jsonl",
               "calibration": "calibration.json", "overlap": "overlap.json",
               "estimates": "estimates.json", "g1": "g1.json", "g2": "g2.json",
               "prediction": "prediction.json", "prediction_md": "prediction.md"}


class PilotError(SchemaError):
    """A pilot input is missing, inconsistent or invalid."""


@dataclass(frozen=True)
class PlanFile:
    task_id: str
    split: str
    steps: Tuple[Step, ...]
    tactic_text: str
    check_file_sha256: str
    theorem_fingerprint: str = ""

    def action_ids(self) -> Tuple[str, ...]:
        return tuple(s.action_id for s in self.steps)


@dataclass(frozen=True)
class GateResult:
    gate: str
    passed: bool
    problems: Tuple[str, ...]
    counts: Dict[str, int] = field(default_factory=dict)


def _median(values: Sequence[int]) -> int:
    """The lower median of integer samples (an integer, so rules stay exact)."""
    if not values:
        raise PilotError("a median needs at least one sample")
    return int(statistics.median_low(sorted(int(v) for v in values)))


def _frac(text: str) -> Fraction:
    return _exact_fraction(text, "fraction") if "/" in str(text) else Fraction(int(text))


def _write_json(path: Path, obj: Any) -> str:
    text = json.dumps(json.loads(canonical_json(obj)), indent=1, sort_keys=True,
                      ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return sha256_text(text)


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"),
                          parse_float=lambda s: (_ for _ in ()).throw(PilotError(
                              f"{what} contains a float")))
    except OSError as exc:
        raise PilotError(f"{what} is missing or unreadable ({type(exc).__name__})") from None
    except ValueError as exc:
        raise PilotError(f"{what} is not valid JSON: {exc}") from None


# ---------------------------------------------------------------- verdict table
ROW_KEYS = ("task_id", "split", "steps", "check_file_sha256", "verdict", "reason", "axioms",
            "failing_step", "blame_kind", "first_error", "messages_digest", "type_hash",
            "replay", "passes", "service_ns")


class VerdictTable:
    """Rows keyed by ``check_file_sha256``: the consensus verdict fields of a
    check file, the per-pass fields (``passes``: p1, p2, fresh_p1 and, for
    accepts, fresh_p2) and the pooled persistent service samples (measured,
    integer ns). ``steps`` are the plan's action ids; a plan is identified by
    (task_id, steps) because the binder is deterministic."""

    def __init__(self, rows: Sequence[Mapping[str, Any]], *,
                 meta: Optional[Mapping[str, Any]] = None) -> None:
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._by_plan: Dict[Tuple[str, Tuple[str, ...]], str] = {}
        for raw in rows:
            row = json.loads(canonical_json(dict(raw)))
            missing = [k for k in ROW_KEYS if k not in row]
            if missing:
                raise PilotError(f"verdict-table row lacks {missing}")
            sha = row["check_file_sha256"]
            if sha in self._rows:
                raise PilotError(f"duplicate check file {sha[:12]} in the verdict table")
            self._rows[sha] = row
            self._by_plan[(row["task_id"], tuple(row["steps"]))] = sha
        self.meta = json.loads(canonical_json(dict(meta or {})))

    def __len__(self) -> int:
        return len(self._rows)

    def lookup(self, check_file_sha256: str) -> Dict[str, Any]:
        try:
            return dict(self._rows[check_file_sha256])
        except KeyError:
            raise PilotError(f"check file {str(check_file_sha256)[:12]} is not in the verdict "
                             "table") from None

    def get(self, check_file_sha256: Optional[str]) -> Optional[Dict[str, Any]]:
        row = self._rows.get(check_file_sha256) if check_file_sha256 else None
        return dict(row) if row is not None else None

    def by_plan(self, task_id: str, action_ids: Sequence[str]) -> Optional[Dict[str, Any]]:
        sha = self._by_plan.get((task_id, tuple(action_ids)))
        return self.get(sha)

    def rows(self) -> List[Dict[str, Any]]:
        return [dict(self._rows[s]) for s in sorted(
            self._rows, key=lambda s: (self._rows[s]["task_id"], self._rows[s]["steps"]))]

    def allowlist(self) -> Dict[str, str]:
        """check_file_sha256 -> task_id."""
        return {sha: row["task_id"] for sha, row in sorted(self._rows.items())}

    def digest(self) -> str:
        return sha256_hex({"rows": self.rows(), "meta": self.meta})

    def to_dict(self) -> Dict[str, Any]:
        return {"meta": self.meta, "rows": self.rows(), "digest": self.digest()}


def write_verdict_table(path: Path, table: VerdictTable) -> str:
    _write_json(Path(path), table.to_dict())
    return table.digest()


def read_verdict_table(path: Path) -> VerdictTable:
    data = _read_json(Path(path), "the verdict table")
    if not isinstance(data, dict) or "rows" not in data:
        raise PilotError("the verdict table has no rows")
    table = VerdictTable(data["rows"], meta=data.get("meta"))
    if data.get("digest") not in (None, table.digest()):
        raise PilotError("the verdict table's digest does not match its rows")
    return table


def enumerate_check_files(store: FixtureStore, menu: ActionMenu, g: MenuGrammar
                          ) -> Tuple[Tuple[PlanFile, ...],
                                     Tuple[Tuple[str, Tuple[Step, ...]], ...]]:
    """The check files and the plans that the lexical layer refuses (a plan
    with a step of a ``forbidden`` menu action). Visible material only: the
    menu, the grammar, the binder and the challenge statements."""
    from . import grammar as G
    from .verifier import check_file_text
    files: List[PlanFile] = []
    refused: List[Tuple[str, Tuple[Step, ...]]] = []
    for task in store.tasks():
        view = store.view_of(task.task_id)
        spec = store.spec(task.task_id)
        for plan in G.enumerate_plans(menu, g, view):
            plan = tuple(plan)
            if any(menu.get(s.action_id).forbidden for s in plan):
                refused.append((task.task_id, plan))
                continue
            text = menu.render_steps(plan)
            files.append(PlanFile(task.task_id, task.split, plan, text,
                                  sha256_text(check_file_text(spec, text)),
                                  task.theorem_fingerprint))
    return tuple(files), tuple(refused)


def _pass_fields(o: CheckOutcome) -> Dict[str, Any]:
    return {"verdict": o.verdict, "reason": o.reason, "axioms": list(o.axioms),
            "failing_step": o.failing_step, "blame_kind": o.blame_kind,
            "first_error": list(o.first_error) if o.first_error else None,
            "messages_digest": o.messages_digest, "type_hash": o.target_type_hash,
            "replay": o.replay, "service_ns": o.service_ns, "cpu_ns": o.cpu_ns,
            "restarted": o.restarted}


def _fresh_p2(o: CheckOutcome) -> Optional[Dict[str, Any]]:
    """The second fresh process of a table check: the table checker reports
    the message digests of process 1 and, for an accept, process 2 as its
    message lines."""
    if o.verdict != "accept" or len(o.message_lines) < 2:
        return None
    return {"verdict": o.verdict, "reason": o.reason, "axioms": list(o.axioms),
            "failing_step": o.failing_step, "messages_digest": o.message_lines[1]}


def _artifact(f: PlanFile, env: str) -> Artifact:
    return Artifact(task_id=f.task_id, theorem_fingerprint=f.theorem_fingerprint,
                    env_fingerprint=env, steps=tuple(s.to_dict() for s in f.steps),
                    tactic_text=f.tactic_text)


def _run_pass(checker: Checker, files: Sequence[PlanFile], tag: str,
              clock: Callable[[], int]) -> Dict[str, CheckOutcome]:
    out: Dict[str, CheckOutcome] = {}
    env = checker.env_fingerprint()
    for k, f in enumerate(files):
        req = CheckRequest(job_id=f"{tag}-{k:04d}", role=checker.role,
                           artifact=_artifact(f, env), submitted_ns=clock())
        out[f.check_file_sha256] = checker.check(req)
    return out


def build_verdict_table(files: Sequence[PlanFile], *, persistent: Tuple[Checker, Checker],
                        fresh: Checker, order_seed: int, parallel: int, out_dir: Path,
                        clock: Optional[Callable[[], int]] = None) -> VerdictTable:
    """P1: persistent pass 1 (a new process, sorted order), persistent pass 2
    (another new process, order shuffled with ``order_seed``) and the fresh
    side (the table checker, ``parallel`` jobs at once). Writes the table
    and, for diagnosis only, the message lines under ``out_dir``."""
    if parallel < 1:
        raise PilotError("parallel must be at least 1")
    tick = clock or (lambda: 0)
    ordered = sorted(files, key=lambda f: (f.task_id, f.action_ids()))
    shuffled = list(ordered)
    random.Random(order_seed).shuffle(shuffled)
    passes: Dict[str, Dict[str, CheckOutcome]] = {}
    for tag, checker, order in (("p1", persistent[0], ordered), ("p2", persistent[1], shuffled)):
        checker.start()
        try:
            passes[tag] = _run_pass(checker, order, tag, tick)
        finally:
            checker.close()
    fresh_out: Dict[str, CheckOutcome] = {}
    lock = threading.Lock()
    work = list(enumerate(ordered))

    def worker() -> None:
        env = fresh.env_fingerprint()
        while True:
            with lock:
                if not work:
                    return
                k, f = work.pop(0)
            o = fresh.check(CheckRequest(job_id=f"fresh-{k:04d}", role="table",
                                         artifact=_artifact(f, env), submitted_ns=tick()))
            with lock:
                fresh_out[f.check_file_sha256] = o

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(parallel)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / PILOT_FILES["messages"], "w", encoding="utf-8", newline="\n") as fh:
        for f in ordered:
            sha = f.check_file_sha256
            p1, p2, fr = passes["p1"][sha], passes["p2"][sha], fresh_out[sha]
            row = {"task_id": f.task_id, "split": f.split, "steps": list(f.action_ids()),
                   "check_file_sha256": sha}
            row.update({k: v for k, v in _pass_fields(p1).items()
                        if k not in ("service_ns", "cpu_ns", "restarted")})
            row["passes"] = {"p1": _pass_fields(p1), "p2": _pass_fields(p2),
                             "fresh_p1": _pass_fields(fr), "fresh_p2": _fresh_p2(fr)}
            row["service_ns"] = [p1.service_ns, p2.service_ns]
            rows.append(row)
            fh.write(canonical_json({"check_file_sha256": sha, "p1": list(p1.message_lines),
                                     "p2": list(p2.message_lines)}) + "\n")
    table = VerdictTable(rows, meta={"order_seed": order_seed, "parallel": parallel,
                                     "files": len(rows), "label": "measured"})
    write_verdict_table(out_dir / PILOT_FILES["table"], table)
    return table


def gate_g1(table: VerdictTable) -> GateResult:
    """G1: for every check file, both persistent passes and the first fresh
    process (and the second, for accepts) agree in verdict, reason, axioms,
    failing step and messages digest; every task's files report one target
    type hash."""
    problems: List[str] = []
    counts = {"files": 0, "accept": 0, "reject": 0, "infra_error": 0, "differences": 0}
    hashes: Dict[str, set] = {}
    for row in table.rows():
        counts["files"] += 1
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
        base = row["passes"].get("p1")
        names = ["p2", "fresh_p1"] + (["fresh_p2"] if row["verdict"] == "accept" else [])
        for name in names:
            other = row["passes"].get(name)
            if other is None:
                problems.append(f"{row['task_id']} {row['check_file_sha256'][:12]}: {name} "
                                "missing")
                counts["differences"] += 1
                continue
            for k in G1_FIELDS:
                if k in other and base.get(k) != other.get(k):
                    problems.append(f"{row['task_id']} {row['check_file_sha256'][:12]}: {k} "
                                    f"differs between p1 and {name}")
                    counts["differences"] += 1
        for name in ("p1", "p2"):
            th = row["passes"][name].get("type_hash")
            if th is not None:
                hashes.setdefault(row["task_id"], set()).add(th)
    for task_id, seen in sorted(hashes.items()):
        if len(seen) > 1:
            problems.append(f"{task_id}: {len(seen)} different target type hashes")
    return GateResult("G1", not problems, tuple(problems), counts)


def overlap_probe(a: Checker, b: Checker, files: Sequence[PlanFile]) -> Dict[str, Any]:
    """Both checkers run the files alone, then at the same time; the factor
    is the ratio of the median service at the same time to the median
    service alone, as an exact fraction (measured)."""
    if not files:
        raise PilotError("the overlap probe needs at least one file")
    solo = [o.service_ns for c in (a, b) for o in _run_pass(c, files, f"solo{c.role}",
                                                              lambda: 0).values()]
    both: Dict[str, Dict[str, CheckOutcome]] = {}

    def run(c: Checker) -> None:
        both[c.role] = _run_pass(c, files, f"both{c.role}", lambda: 0)

    threads = [threading.Thread(target=run, args=(c,), daemon=True) for c in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    conc = [o.service_ns for res in both.values() for o in res.values()]
    s, c = max(1, _median(solo)), _median(conc)
    f = Fraction(c, s)
    return {"factor": f"{f.numerator}/{f.denominator}", "solo_p50_ns": s, "both_p50_ns": c,
            "files": len(files), "label": "measured"}


# ---------------------------------------------------------------- score table
def decision_points(store: FixtureStore, menu: ActionMenu,
                    g: MenuGrammar) -> Tuple[LiveScoreRequest, ...]:
    """Every distinct decision point of every plan, in catalog and plan
    order: the scorer request of (task, state kind, prefix)."""
    from . import grammar as G
    from . import scorer as SC
    seen: Dict[str, LiveScoreRequest] = {}
    for task in store.tasks():
        view = store.view_of(task.task_id)
        spec = store.spec(task.task_id)
        for plan in G.enumerate_plans(menu, g, view):
            for k in range(len(plan)):
                prefix = tuple(plan[:k])
                state = G.state_after(menu, g, prefix)
                req = SC.make_request(spec, view, menu, g, state, prefix)
                seen.setdefault(req.request_id, req)
    return tuple(seen.values())


def build_w_table(points: Sequence[LiveScoreRequest], scorer: Scorer, *,
                  passes: int = 2) -> Sequence[WTableRow]:
    from .scorer import WTableRow
    rows = []
    for p in range(passes):
        for req in points:
            s = scorer.score(req)
            rows.append(WTableRow(
                request_id=req.request_id, task_id=req.task_id, state_kind=req.state_kind,
                prefix=tuple(x.action_id for x in req.prefix),
                options=tuple(x.action_id for x in req.options), n_tokens=s.n_tokens,
                sums=s.sums, means=s.means, bits_sha256=s.bits_sha256,
                request_bits_sha256=s.request_bits_sha256, ranking=s.ranking,
                margin=s.margin, pass_index=p, latency_ns=s.service_ns))
    return rows


def gate_g2(rows: Sequence[WTableRow]) -> GateResult:
    """G2: every pass of a point has identical per-option bit digests."""
    by_id: Dict[str, List[Any]] = {}
    for r in rows:
        by_id.setdefault(r.request_id, []).append(r)
    problems = []
    for rid, rs in sorted(by_id.items()):
        keys = {(tuple(r.bits_sha256), r.request_bits_sha256, tuple(r.ranking)) for r in rs}
        if len({r.pass_index for r in rs}) < 2:
            problems.append(f"{rid}: fewer than two passes")
        elif len(keys) != 1:
            problems.append(f"{rid}: bits differ between passes")
    return GateResult("G2", not problems, tuple(problems),
                      {"points": len(by_id), "rows": len(rows)})


# ---------------------------------------------------------------- calibration and budget
def _timeline(config: Mapping[str, Any], repo_root: Optional[Path] = None) -> Dict[str, int]:
    """The stage-1 times that the budget rule scales (deadline, grace, phase
    gap, horizon), read from the config named by ``timeline_from``."""
    base = config.get("timeline_base")
    if base is None:
        root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]
        stage1 = _read_json(root / config["timeline_from"], "the stage-1 config")
        b = stage1["budget"]
        base = {"deadline_ns": b["deadline_ns"], "grace_ns": b["late_grace_ns"],
                "horizon_ns": b["horizon_after_last_deadline_ns"],
                "phase_gap_ns": stage1["sequences"]["phase_gap_ns"]}
    return {k: int(v) for k, v in base.items()}


def calibration_arrivals(store: FixtureStore, config: Mapping[str, Any],
                         u0_ns: int) -> Dict[str, List[TaskArrival]]:
    """The calibration blocks: the train and dev tasks, each once, in catalog
    order, spaced ``spacing_units`` * u0 apart; deadline = the next arrival."""
    cal = config["calibration"]
    gap = int(_frac(cal["spacing_units"]) * u0_ns)
    if gap <= 0:
        raise PilotError("u0 must be positive")
    tasks = [t for t in store.tasks() if t.split in tuple(cal["splits"])]
    out = {}
    for b in range(int(cal["blocks"])):
        seq = f"cal_{b:02d}"
        out[seq] = [TaskArrival(seq_id=seq, task_id=t.task_id, phase="train",
                                arrival_ns=k * gap, deadline_ns=(k + 1) * gap)
                    for k, t in enumerate(tasks)]
    return out


def _block_samples(block_dir: Path) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    from .events import read_jsonl
    w = [(r["task_id"], int(r["service_ns"])) for r in read_jsonl(block_dir / "scores.jsonl")
         if not r.get("discarded")]
    a = [(r["task_id"], int(r["service_ns"])) for r in read_jsonl(block_dir / "checks.jsonl")
         if r.get("role") == "A"]
    return w, a


def calibrate(blocks: Sequence[BlockResult], *, config: Mapping[str, Any]) -> Dict[str, Any]:
    """unit_rule/0.1.0: u = median scorer latency per decision + median
    checker-A service per check, over all calibration samples (integer ns,
    lower medians); leave-one-task-out values are reported, not used."""
    w: List[Tuple[str, int]] = []
    a: List[Tuple[str, int]] = []
    for b in blocks:
        if b.block_dir is None:
            raise PilotError("a calibration block has no records")
        bw, ba = _block_samples(Path(b.block_dir))
        w += bw
        a += ba
    if not w or not a:
        raise PilotError("calibration needs scorer and checker samples")
    w50, a50 = _median([v for _, v in w]), _median([v for _, v in a])
    loto = {}
    for task in sorted({t for t, _ in w} | {t for t, _ in a}):
        ww = [v for t, v in w if t != task]
        aa = [v for t, v in a if t != task]
        if ww and aa:
            loto[task] = _median(ww) + _median(aa)
    return {"rule": UNIT_RULE, "label": "measured", "w_p50_ns": w50, "a_p50_ns": a50,
            "unit_ns": w50 + a50, "loto": loto,
            "samples": {"w": [v for _, v in w], "a": [v for _, v in a]},
            "blocks": len(blocks)}


def calibration_digest(calibration: Mapping[str, Any]) -> str:
    return sha256_hex(dict(calibration))


def derive_budget(calibration: Mapping[str, Any], config: Mapping[str, Any], *,
                  deadline_units: str = "4/1", repo_root: Optional[Path] = None) -> Budget:
    """budget_rule/0.2.0: D = units * u; grace, phase gap and horizon are the
    stage-1 values scaled by D over the stage-1 deadline; the persistent
    checkers' wall backstop is max(floor, 10u) and their CPU cap 4 backstops."""
    unit = int(calibration["unit_ns"])
    if unit <= 0:
        raise PilotError("the unit must be positive")
    rule = config["budget_rule"]
    base = _timeline(config, repo_root)
    deadline = int(_frac(deadline_units) * unit)
    scale = Fraction(deadline, base["deadline_ns"])
    ver = config["verification"]
    backstop = max(int(ver["backstop"]["floor_ns"]), int(_frac(ver["backstop"]["units"]) * unit))
    budget = Budget(
        unit_ns=unit, deadline_ns=deadline, grace_ns=int(base["grace_ns"] * scale),
        horizon_ns=int(base["horizon_ns"] * scale),
        scale=f"{scale.numerator}/{scale.denominator}", backstop_ns=backstop,
        cpu_cap_ns=int(_frac(ver["cpu_cap"]["backstop_units"]) * backstop),
        watermark_ns=int(rule["watermark_ns"]), max_attempts=int(rule["max_attempts_per_task"]),
        max_decisions=int(rule["max_decisions_per_attempt"]), max_queue=int(rule["max_queue"]),
        rule=rule["version"])
    budget.validate(base_deadline_ns=base["deadline_ns"])
    return budget


def scaled_arrivals(arrivals: Mapping[str, Sequence[TaskArrival]],
                    budget: Budget) -> Dict[str, List[TaskArrival]]:
    """Arrival offsets times D over the stage-1 deadline (floor; order and
    ratios kept); every deadline is the scaled arrival plus D."""
    scale = _frac(budget.scale)
    out = {}
    for seq, rows in arrivals.items():
        out[seq] = [TaskArrival(seq_id=a.seq_id, task_id=a.task_id, phase=a.phase,
                                arrival_ns=a.arrival_ns * scale.numerator // scale.denominator,
                                deadline_ns=a.arrival_ns * scale.numerator // scale.denominator
                                + budget.deadline_ns)
                    for a in rows]
    return out


def arrivals_hash(arrivals: Mapping[str, Sequence[TaskArrival]]) -> str:
    return sha256_hex({seq: [a.to_dict() for a in rows] for seq, rows in sorted(arrivals.items())})


# ---------------------------------------------------------------- estimates
class EstimateTable:
    """estimate_rule/0.1.0 per action: w * d + 2 * s(action), with w the
    calibration median scorer latency, d = 1 + the fewest further decisions to
    a terminal action, s the median persistent service of the train and dev
    check files whose plan contains the action (0 for a forbidden action).
    ``w_ns`` and ``s_ns`` (median checker-A service) give expected queue
    waits. Verdicts play no role."""

    def __init__(self, per_action: Mapping[str, int], *, w_ns: int, s_ns: int) -> None:
        self._per_action = {str(k): int(v) for k, v in per_action.items()}
        self.w_ns = int(w_ns)
        self.s_ns = int(s_ns)

    def estimate_ns(self, step: Step, state_kind: str) -> int:
        try:
            return self._per_action[step.action_id]
        except KeyError:
            raise PilotError(f"no estimate for {step.action_id}") from None

    def to_dict(self) -> Dict[str, Any]:
        return {"rule": ESTIMATE_RULE, "per_action": dict(sorted(self._per_action.items())),
                "w_ns": self.w_ns, "s_ns": self.s_ns}

    def digest(self) -> str:
        return sha256_hex(self.to_dict())


def estimate_table(table: VerdictTable, files: Sequence[PlanFile],
                   calibration: Mapping[str, Any], menu: ActionMenu,
                   g: MenuGrammar) -> EstimateTable:
    from . import grammar as G
    w = int(calibration["w_p50_ns"])
    per_action = {}
    pooled: Dict[str, List[int]] = {}
    for f in files:
        if f.split not in ("train", "dev"):
            continue
        row = table.get(f.check_file_sha256)
        if row is None:
            continue
        for aid in set(f.action_ids()):
            pooled.setdefault(aid, []).extend(int(v) for v in row["service_ns"])
    for spec in menu.all():
        d = G.remaining_decisions(menu, g, Step(spec.action_id, {}))
        s = 0 if spec.forbidden or not pooled.get(spec.action_id) \
            else _median(pooled[spec.action_id])
        per_action[spec.action_id] = w * d + 2 * s
    return EstimateTable(per_action, w_ns=w, s_ns=int(calibration["a_p50_ns"]))


# ---------------------------------------------------------------- table workers
class TableChecker:
    """liveproto.Checker answering from the verdict table (prediction and
    tests): the row of the plan, its service from ``service(row, request)``.
    A plan with a forbidden menu action is refused before any file, as the
    lexical layer does; a plan outside the table is an infra_error."""

    def __init__(self, table: VerdictTable, menu: ActionMenu, *, role: str,
                 service: Callable[[Mapping[str, Any], CheckRequest], int],
                 env: str = "0" * 64, instance: int = 0) -> None:
        self.role = role
        self._table, self._menu, self._service = table, menu, service
        self._env, self._instance = env, instance

    def env_fingerprint(self) -> str:
        return self._env

    def start(self) -> Dict[str, Any]:
        return {"role": self.role, "ready": True}

    def close(self) -> Dict[str, Any]:
        return {"role": self.role}

    def check(self, request: CheckRequest) -> CheckOutcome:
        art = request.artifact
        ids = tuple(s["action_id"] for s in art.steps)
        t = request.submitted_ns
        for k, aid in enumerate(ids):
            if self._menu.get(aid).forbidden:
                return CheckOutcome(request.job_id, self.role, art.task_id, None, "reject",
                                    "forbidden_token", (), k, "in_step", None, "not_run", None,
                                    None, (), t, t, t, 0, None, None, False, self._instance)
        row = self._table.by_plan(art.task_id, ids)
        if row is None:
            return CheckOutcome(request.job_id, self.role, art.task_id, None, "infra_error",
                                "not_allowlisted", (), None, "none", None, "not_run", None,
                                None, (), t, t, t, 0, None, None, False, self._instance)
        svc = int(self._service(row, request))
        fe = tuple(row["first_error"]) if row["first_error"] else None
        return CheckOutcome(request.job_id, self.role, art.task_id, row["check_file_sha256"],
                            row["verdict"], row["reason"], tuple(row["axioms"]),
                            row["failing_step"], row["blame_kind"], fe,
                            row["replay"] if row["verdict"] != "accept" else "ok",
                            row["type_hash"], sha256_text(""), (), t, t, t + svc, svc, None,
                            None, False, self._instance)


class RowScorer:
    """liveproto.Scorer answering from a score table (``lookup(request_id)``
    gives the row of pass 0); latency from ``latency(request)``."""

    def __init__(self, table: Any, latency: Callable[[LiveScoreRequest], int],
                 record: Optional[Mapping[str, Any]] = None) -> None:
        self._table, self._latency = table, latency
        self._record = dict(record or {})

    def start(self) -> Dict[str, Any]:
        return {"ready": True}

    def reset(self) -> None:
        return None

    def record(self) -> Dict[str, Any]:
        return dict(self._record)

    def score(self, request: LiveScoreRequest) -> LiveScore:
        row = self._table.lookup(request.request_id)
        svc = int(self._latency(request))
        return LiveScore(request.request_id, tuple(row.ranking), tuple(row.means),
                         tuple(row.sums), tuple(row.n_tokens), tuple(row.bits_sha256),
                         row.request_bits_sha256, row.margin, 0, svc, svc, None, 0, 0, True)


# ---------------------------------------------------------------- prediction
def table_rows(wtable: Any) -> List[Any]:
    """The rows of a score table (a ``rows`` attribute or method)."""
    rows = getattr(wtable, "rows", ())
    return list(rows() if callable(rows) else rows)


def _uniform(rng: random.Random, lo: Fraction, hi: Fraction) -> Fraction:
    den = 1000 * lo.denominator * hi.denominator
    return lo + Fraction(rng.randrange(int((hi - lo) * den) + 1), den) if hi > lo else lo


def predict_variants(config: Mapping[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """(cell arm name, router arm, LiveVariant keywords): the declared arms,
    the controls and the A2 variants of the rule."""
    p = config["prediction"]
    out: List[Tuple[str, str, Dict[str, Any]]] = [(a, a, {}) for a in config["arms"]]
    controls = {"A0_static": ("A0", {"order": "static", "name": "A0_static"}),
                "A0_prior": ("A0", {"order": "prior", "name": "A0_prior"}),
                "A1_late_success": ("A1", {"a1_late_success": True, "name": "A1_late_success"})}
    for c in p["controls"]:
        arm, kw = controls[c]
        out.append((c, arm, kw))
    v = p["a2_variants"]
    for late in v["late"]:
        for credit in v["credit"]:
            for eps in v["epsilon_eval"]:
                name = f"A2_late{'null' if late is None else late}_{credit}_eps{eps.replace('/', 'o')}"
                out.append((name, "A2", {"late": late, "credit": credit, "epsilon_eval": eps,
                                         "name": name}))
    return out


def _static_order(wtable: Any, catalog: Mapping[str, Mapping[str, Any]]) -> Dict[str, Tuple[str, ...]]:
    """A0-static: per state kind, actions ordered by their mean W rank over the
    train and dev points (exact), ties by action id."""
    sums: Dict[str, Dict[str, Fraction]] = {}
    counts: Dict[str, Dict[str, int]] = {}
    for row in table_rows(wtable):
        if row.pass_index != 0 or catalog.get(row.task_id, {}).get("split") not in ("train", "dev"):
            continue
        for k, aid in enumerate(row.ranking):
            sums.setdefault(row.state_kind, {}).setdefault(aid, Fraction(0))
            sums[row.state_kind][aid] += k
            counts.setdefault(row.state_kind, {}).setdefault(aid, 0)
            counts[row.state_kind][aid] += 1
    return {sk: tuple(sorted(d, key=lambda a: (d[a] / counts[sk][a], a))) for sk, d in sums.items()}


def draw_timing(config: Mapping[str, Any], calibration: Mapping[str, Any],
                overlap: Mapping[str, Any], draw: int
                ) -> Tuple[Callable[[Mapping[str, Any], CheckRequest], int],
                           Callable[[LiveScoreRequest], int]]:
    """The timing of one draw: a checker factor and a scorer factor, each
    uniform on the configured interval; each check's service is the factor
    times a sample of that file's pooled persistent samples (times the overlap
    factor while the other checker is busy), each scorer latency the factor
    times a calibration sample. Samples are picked by content-derived seeds,
    so a draw gives the same time to the same job in every arm."""
    from .router import derive_seed
    p = config["prediction"]
    seed = int(p["seed"])
    lo, hi = (_frac(x) for x in p["session_factor"])
    rng = random.Random(derive_seed(seed, "factors", draw))
    f_c, f_w = _uniform(rng, lo, hi), _uniform(rng, lo, hi)
    ov = _frac(overlap.get("factor", "1/1"))
    w_samples = [int(v) for v in calibration["samples"]["w"]]

    def svc(row: Mapping[str, Any], req: CheckRequest) -> int:
        samples = row["service_ns"] or [0]
        k = derive_seed(seed, "check", draw, req.job_id, row["check_file_sha256"]) % len(samples)
        return int(f_c * samples[k] * (ov if req.concurrent_jobs else 1))

    def lat(req: LiveScoreRequest) -> int:
        k = derive_seed(seed, "score", draw, req.request_id) % len(w_samples)
        return int(f_w * w_samples[k])

    return svc, lat


def run_draw(*, config: Mapping[str, Any], table: VerdictTable, wtable: Any, store: Any,
             menu: Any, g: Any, budget: Budget, estimates: EstimateTable,
             arrivals: Sequence[TaskArrival], arm: str, variant_kw: Mapping[str, Any],
             name: str, units: str, model: str, draw: int, router_seed: int,
             svc: Callable[..., int], lat: Callable[..., int],
             static: Optional[Mapping[str, Tuple[str, ...]]] = None, out: Any = None,
             cache: Optional[Dict[Any, Any]] = None) -> Any:
    """One virtual block of the prediction (table workers, virtual clock)."""
    from . import live as L
    from . import router as R
    kw = dict(variant_kw)
    variant = R.LiveVariant(**kw) if kw else R.LiveVariant()
    router = R.make_live_router(arm, menu, config, router_seed, variant=variant,
                                static_order=static if kw.get("order") == "static" else None)
    spec = L.BlockSpec(arm=arm, seed_set="predict", seq_id=arrivals[0].seq_id, replicate=0,
                       position=draw, deadline_units=units, variant=name, model_role=model)
    core = L.LiveCore(spec=spec, config=config, budget=budget, arrivals=arrivals, store=store,
                      menu=menu, grammar=g, router=router, scorer=RowScorer(wtable, lat),
                      checker_a=TableChecker(table, menu, role="A", service=svc),
                      checker_b=TableChecker(table, menu, role="B", service=svc),
                      table=table, estimates=estimates, clock=L.VirtualClock(), mode="virtual",
                      out=out)
    if out is None:
        core.light = True
        if cache is not None:
            core.cache = cache
    return core.run()


def predict_cells(config: Mapping[str, Any]) -> List[str]:
    p = config["prediction"]
    return list(config["budget_rule"]["grid_units"]) + [u + "-nodiag" for u in p["drop_diag_at"]]


def predict(*, config: Mapping[str, Any], table: VerdictTable, wtables: Mapping[str, WTable],
            calibration: Mapping[str, Any], overlap: Mapping[str, Any],
            out_dir: Optional[Path], repo_root: Optional[Path] = None,
            draws: Optional[int] = None, cells: Optional[Sequence[str]] = None,
            arms: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """P4: the live core in virtual mode with table workers, ``draws`` draws
    of timing factors and router seeds per cell. P(Y=1) per (model, cell,
    arm, sequence, task) as an exact fraction; the task classes; the robust
    keys per contrast; the schedule size. ``draws``, ``cells`` and ``arms``
    narrow the run (tests); the default is the config's rule."""
    from . import grammar as G
    from . import manifest as M
    from .router import derive_seed
    from .theorem import FixtureStore
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]
    p = config["prediction"]
    n_draws = int(p["draws"] if draws is None else draws)
    store = FixtureStore(root / config["fixtures_root"])
    menu = store.actions()
    g = G.grammar_from_config(config["grammar"])
    catalog = {t.task_id: t.to_dict() for t in store.tasks()}
    base = M.load_arrivals(root / config["arrivals_path"])
    seqs = [s for s in config["sequences"]["ids"] if s in base]
    files = [PlanFile(r["task_id"], r["split"], tuple(Step(a, {}) for a in r["steps"]), "",
                      r["check_file_sha256"]) for r in table.rows()]
    grid = list(config["budget_rule"]["grid_units"])
    cell_names = [(u, False) for u in grid] + [(u, True) for u in p["drop_diag_at"]]
    if cells is not None:
        cell_names = [c for c in cell_names if (c[0] + ("-nodiag" if c[1] else "")) in cells]
    variants = predict_variants(config)
    if arms is not None:
        variants = [v for v in variants if v[0] in arms]
    probs: Dict[str, Dict[str, Fraction]] = {}
    cache: Dict[Any, Any] = {}
    for model, wt in sorted(wtables.items()):
        static = _static_order(wt, catalog)
        model_variants = variants if model == "primary" else \
            [v for v in variants if v[0] in config["arms"]]
        for units, nodiag in cell_names:
            budget = derive_budget(calibration, config, deadline_units=units, repo_root=root)
            arrivals = scaled_arrivals({s: base[s] for s in seqs}, budget)
            if nodiag:
                arrivals = {s: [a for a in rows if catalog[a.task_id]["split"]
                                != "diag_same_source"] for s, rows in arrivals.items()}
            est = estimate_table(table, files, calibration, menu, g)
            cell = units + ("-nodiag" if nodiag else "")
            for name, arm, kw in model_variants:
                for draw in range(n_draws):
                    svc, lat = draw_timing(config, calibration, overlap, draw)
                    seed = derive_seed(int(p["seed"]), draw)
                    for seq in seqs:
                        res = run_draw(config=config, table=table, wtable=wt, store=store,
                                       menu=menu, g=g, budget=budget, estimates=est,
                                       arrivals=arrivals[seq], arm=arm, variant_kw=kw,
                                       name=name, units=units, model=model, draw=draw,
                                       router_seed=seed, svc=svc, lat=lat, static=static,
                                       cache=cache)
                        for o in res.outcomes:
                            key = f"{model}|{cell}|{name}|{seq}|{o.task_id}"
                            probs.setdefault(key, {"n": Fraction(0), "y": Fraction(0)})
                            probs[key]["n"] += 1
                            probs[key]["y"] += o.y
    p_y = {k: v["y"] / v["n"] for k, v in sorted(probs.items())}
    result = summarize_prediction(p_y, config=config, table=table, wtables=wtables,
                                  catalog=catalog, n_draws=n_draws)
    result["hash"] = sha256_hex(result)
    if out_dir is not None:
        out_dir = Path(out_dir)
        _write_json(out_dir / PILOT_FILES["prediction"], result)
        with open(out_dir / PILOT_FILES["prediction_md"], "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(prediction_markdown(result))
    return result


def task_classes(table: VerdictTable, wtable: Any, catalog: Mapping[str, Mapping[str, Any]]
                 ) -> Dict[str, str]:
    """floor: no accepted plan; ceiling: the plan of W's first choices is
    accepted; contested: otherwise."""
    out = {}
    accepted: Dict[str, set] = {}
    for r in table.rows():
        if r["verdict"] == "accept":
            accepted.setdefault(r["task_id"], set()).add(tuple(r["steps"]))
    firsts: Dict[Tuple[str, Tuple[str, ...]], str] = {}
    for row in table_rows(wtable):
        if row.pass_index == 0:
            firsts[(row.task_id, tuple(row.prefix))] = row.ranking[0]
    for task_id in catalog:
        if task_id not in accepted:
            out[task_id] = "floor"
            continue
        plan: Tuple[str, ...] = ()
        while (task_id, plan) in firsts and len(plan) < 4:
            plan = plan + (firsts[(task_id, plan)],)
            if plan in accepted[task_id] or table.by_plan(task_id, plan) is not None:
                break
        out[task_id] = "ceiling" if plan in accepted[task_id] else "contested"
    return out


def summarize_prediction(p_y: Mapping[str, Fraction], *, config: Mapping[str, Any],
                         table: VerdictTable, wtables: Mapping[str, Any],
                         catalog: Mapping[str, Mapping[str, Any]], n_draws: int
                         ) -> Dict[str, Any]:
    robust = _frac(config["prediction"]["robust"])
    keys: Dict[Tuple[str, str, str], Dict[str, Fraction]] = {}
    for k, v in p_y.items():
        model, cell, arm, seq, task = k.split("|")
        keys.setdefault((model, cell, arm), {})[f"{seq}|{task}"] = v
    contrasts = {}
    for x, y in config["metrics"]["contrasts"]:
        for (model, cell, arm), px in sorted(keys.items()):
            if arm != x or (model, cell, y) not in keys:
                continue
            py = keys[(model, cell, y)]
            pos, neg, amb = [], [], []
            for key in sorted(px):
                if catalog[key.split("|")[1]]["split"] == "diag_same_source" or key not in py:
                    continue
                a, b = px[key], py[key]
                ra, rb = a >= robust or a <= 1 - robust, b >= robust or b <= 1 - robust
                if not (ra and rb):
                    amb.append(key)
                elif (a >= robust) and (b <= 1 - robust):
                    pos.append(key)
                elif (a <= 1 - robust) and (b >= robust):
                    neg.append(key)
            contrasts[f"{model}|{cell}|{x}-{y}"] = {
                "robust_positive": pos, "robust_negative": neg, "timing_ambiguous": amb,
                "label": "predicted" if pos else "not testable here (gap)"}
    classes = {m: task_classes(table, wt, catalog) for m, wt in sorted(wtables.items())}
    out = {"rule": PREDICT_RULE, "banner": PREDICTED_BANNER, "draws": n_draws,
           "robust": config["prediction"]["robust"],
           "p_y": {k: f"{v.numerator}/{v.denominator}" for k, v in sorted(p_y.items())},
           "classes": classes, "contrasts": contrasts}
    out["schedule_size"] = schedule_size(out, config)
    return out


def schedule_size(prediction: Mapping[str, Any], config: Mapping[str, Any]) -> int:
    """robust_difference/0.1.0: 24 blocks if some arm pair has at least one
    robustly differing non-diag key at 4u (primary model), otherwise 6."""
    units = config["budget_rule"]["deadline_units"]
    for name, c in prediction.get("contrasts", {}).items():
        model, cell, _ = name.split("|")
        if model == "primary" and cell == units and (c["robust_positive"] or c["robust_negative"]):
            return 24
    return 6


def prediction_markdown(result: Mapping[str, Any]) -> str:
    lines = [f"# {PREDICTED_BANNER}", "", f"Rule {result['rule']}, {result['draws']} draws; "
             f"robust iff P(Y=1) >= {result['robust']} or <= 1 - that.", "",
             f"Schedule size: {result['schedule_size']} blocks.", "",
             "| contrast | robust positive | robust negative | timing-ambiguous | label |",
             "|---|---|---|---|---|"]
    for name, c in sorted(result["contrasts"].items()):
        lines.append(f"| {name} | {len(c['robust_positive'])} | {len(c['robust_negative'])} | "
                     f"{len(c['timing_ambiguous'])} | {c['label']} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- audit
def audit_block(block_dir: Path, table: VerdictTable) -> GateResult:
    """Every check of a block agrees with the verdict table, and every
    certificate names an accepted check file of the table. A block without
    checks.jsonl or certificates.jsonl does not pass (a block writes both,
    empty when unused)."""
    from .events import read_jsonl
    block_dir = Path(block_dir)
    problems = [f"{name}.jsonl is missing" for name in ("checks", "certificates")
                if not (block_dir / f"{name}.jsonl").is_file()]
    checks = read_jsonl(block_dir / "checks.jsonl")
    for c in checks:
        row = table.get(c.get("check_file_sha256"))
        if c.get("check_file_sha256") is None:
            continue
        if row is None:
            problems.append(f"{c['job_id']}: check file not in the table")
        elif row["verdict"] != c["verdict"]:
            problems.append(f"{c['job_id']}: verdict {c['verdict']} but table {row['verdict']}")
    certs = read_jsonl(block_dir / "certificates.jsonl")
    for cert in certs:
        sha = cert.get("diagnostic", {}).get("check_file_sha256")
        row = table.get(sha)
        if row is None or row["verdict"] != "accept":
            problems.append(f"{cert['certificate_id']}: not an accepted file of the table")
    return GateResult("audit", not problems, tuple(problems),
                      {"checks": len(checks), "certificates": len(certs)})
