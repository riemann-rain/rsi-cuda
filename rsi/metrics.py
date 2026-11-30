"""Intent-to-treat outcomes, paired gains/losses, cluster bootstrap, costs, flags.
See docs/architecture.md, section 7.

Every rate uses all arrivals of the selected split as denominator. Rates are
exact Fractions serialised 'n/d' plus a 4-decimal display string. Simulated
quantities carry status 'simulated' and a simulated evidence label
('sim_check' for checker-derived quantities, 'sim_attempt' for quantities the
simulator reports about itself on the fake clock); metrics that do not apply
are 'not_measured' with value null. Simulated and real evidence are never
aggregated together (schema.assert_single_evidence_family).

Splits: held-out (primary), train, and diag_same_source each get their own
rows. diag_same_source (same-source variants) is never pooled: the secondary
pooled row is 'independent_arrivals' (train + heldout), and diag stays out of
every pooled outcome row, paired contrast and bootstrap interval. The
required metric all_arrived still counts every arrival, diag included, and
says so. Run-level resource totals (verifier_cpu_ms, queued_ms, planning_ms,
cold and hot cost, the frontier), the macro counts (which have a per-split
column) and the infeasible-task list include diag tasks as well.

Diag and held-out tasks arrive in the same eval phase and share the prover
and verifier queues, so a diag task can delay a held-out check. Held-out
timing (queued time, and the held-out span behind deliveries per simulated
second) can therefore depend on diag arrivals, while outcome rows, paired
contrasts and intervals never pool diag. Removing the diag arrivals can
therefore change held-out outcomes too: a delayed held-out check can miss its
deadline.

Labels (split, family, source group) are joined from the fixture catalog after
the run; routers never saw them. Nothing here starts a process or reads
hidden material except ``infeasible_under_budget``, a simulator diagnostic
that opens goal graphs with the 'metrics_diagnostic' capability.
"""

from __future__ import annotations

import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import schema as S
from .schema import MetricValue

CONTRASTS: Tuple[Tuple[str, str], ...] = (("A1", "A0"), ("A2", "A1"), ("A3", "A2"))
PRIMARY_CONTRAST = ("A3", "A2")      # heldout split, timely independently checked / arrivals

REPO_ROOT = Path(__file__).resolve().parents[1]
# Count of every arrival (diag included); used only by the all_arrived metric,
# never as an outcome row or a contrast.
ALL_ARRIVALS = "all_arrivals"
# Secondary pooled row: every independent arrival (train + heldout). The
# same-source variants (diag_same_source) are never pooled with other splits.
INDEPENDENT_ARRIVALS = "independent_arrivals"
INDEPENDENT_SPLITS: Tuple[str, ...] = ("train", "heldout")
REPORT_SPLITS: Tuple[str, ...] = ("heldout", "train", "diag_same_source", INDEPENDENT_ARRIVALS)
# Splits with paired contrasts and bootstrap intervals (diag has its own table only).
CONTRAST_SPLITS: Tuple[str, ...] = ("heldout", "train", INDEPENDENT_ARRIVALS)
EVAL_SPLITS = frozenset({"heldout", "diag_same_source"})
COST_KEYS: Tuple[str, ...] = ("queued_ns", "prover_service_ns", "verifier_service_ns",
                              "planning_ns", "cold_ns", "hot_ns", "index_delay_ns")
UNRESOLVED_OUTCOMES: Tuple[str, ...] = ("pending", "not_attempted", "cancelled")
# Censored kinds: zero for Y_t, unknown for correctness, never negatives
# beyond their deadlines.
TIMEOUT_KINDS: Tuple[str, ...] = ("timed_out", "cancelled", "not_attempted", "pending")
# Deadline misses that were checked late: Y_t = 0 but correctness positive.
# Reported in their own column, never merged with the censored kinds.
LATE_KIND = "late_checked"
LATE_LABEL = "deadline miss, checked late: Y_t = 0, correctness positive"
NOT_MEASURED_METRICS: Tuple[str, ...] = ("gpu_ms", "bytes_h2d", "bytes_d2h", "peak_hbm_bytes",
                                         "peak_host_bytes")
# experiment contract, "disallowed_claims" (verbatim)
DISALLOWED_CLAIMS: Tuple[str, ...] = (
    "benchmark variants from the same source are cross-family transfer",
    "successful historical endpoint establishes recursive rollout gains",
    "latency improvements imply increased reasoning ability",
    "unattempted/censored labels are negative outcomes beyond their deadlines",
)
EXTRA_NOT_CLAIMED: Tuple[str, ...] = (
    "any verified recursive improvement (stage fixture_fake_clock has no Lean run)",
    "any project result (every number is a simulated fixture outcome)",
)
# lines of summary.md that use one of these words must also say 'simulated' or 'not claimed'
QUALIFIED_WORDS: Tuple[str, ...] = ("verified", "recursive improvement", "learned")
# summary.md paragraph on the eval-phase queues that diag and held-out tasks share
SHARED_QUEUE_NOTE = (
    "diag_same_source and held-out tasks arrive in the same eval phase and share the prover "
    "and verifier queues, so a diag_same_source task can delay a held-out check: held-out "
    "timing (queued time, and the held-out span behind deliveries per simulated second) can "
    "depend on diag_same_source arrivals, while outcome rows, paired contrasts and intervals "
    "never pool diag_same_source. Removing the diag_same_source arrivals can therefore change "
    "held-out outcomes too: a delayed held-out check can miss its deadline.")


class NotIdentifiable(RuntimeError):
    """Offline evaluation requested for actions without logging support (T11)."""


class MetricsError(ValueError):
    """Inconsistent or incomplete run data for a metric."""


@dataclass(frozen=True)
class TaskOutcome:
    arm: str
    seq_id: str
    task_id: str
    split: str
    family_id: str
    source_group: str
    operation_id: str
    outcome: str                      # schema.TASK_OUTCOMES
    y: int
    c_ns: Optional[int]               # completion of the first accepted check, else None
    arrival_ns: int
    deadline_ns: int
    # Label of the checker verdict behind the outcome (accept, kernel_reject,
    # infra_error); None when no checker verdict decided it (inapplicable,
    # censored, admission_reject). Never replaced by 'sim_attempt'.
    evidence_label: Optional[str]
    used_macro_ids: Tuple[str, ...]
    costs: Dict[str, int]             # queued_ns, prover_service_ns, verifier_service_ns,
                                      # planning_ns, cold_ns, hot_ns, index_delay_ns
    phase: str = ""                   # 'train' | 'eval' (from the arrival manifest)
    closed_ns: Optional[int] = None   # when the task's outcome became final
    index_visible_ns: Optional[int] = None   # index visibility of the accept (T14), separate


@dataclass(frozen=True)
class PairedResult:
    x: str
    y: str
    split: str
    n_pairs: int
    gains: int                        # Y_x = 1, Y_y = 0
    losses: int                       # Y_x = 0, Y_y = 1
    ties_success: int
    ties_fail: int
    diff: Fraction                    # (gains - losses) / n_pairs
    ci_by_source_group: Tuple[str, str]
    ci_by_sequence: Tuple[str, str]
    by_family: Dict[str, Dict[str, int]]
    n_source_groups: int = 0          # number of clusters behind ci_by_source_group
    n_sequences: int = 0              # number of clusters behind ci_by_sequence


# ---------------------------------------------------------------- small helpers
def frac_str(value: Fraction) -> str:
    """Signed exact fraction 'n/d' (or '-n/d'); never a float."""
    value = Fraction(value)
    return f"{value.numerator}/{value.denominator}"


def parse_signed_fraction(text: str) -> Fraction:
    if not isinstance(text, str) or "/" not in text:
        raise MetricsError(f"bad fraction {text!r}")
    return Fraction(text)


def decimal_str(value: Fraction, places: int = 4) -> str:
    """Round-half-up decimal display of an exact fraction (display only)."""
    value = Fraction(value)
    sign = "-" if value < 0 else ""
    v = abs(value)
    scale = 10 ** places
    q = (v.numerator * scale * 2 + v.denominator) // (2 * v.denominator)
    whole, rest = divmod(q, scale)
    if places == 0:
        return f"{sign}{whole}"
    if q == 0:
        sign = ""
    return f"{sign}{whole}.{rest:0{places}d}"


def ms_str(ns: int) -> str:
    return decimal_str(Fraction(ns, 1_000_000), 3)


def _no_float(text: str) -> Any:
    raise MetricsError(f"float value {text} in a run record")


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """Complete lines of a run JSONL file (a torn final line is ignored)."""
    path = Path(path)
    if not path.exists():
        return []
    lines = path.read_bytes().decode("utf-8").split("\n")
    lines = lines[:-1]                 # '' after the last LF, or a torn tail
    return [json.loads(line, parse_float=_no_float) for line in lines]


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_float=_no_float)


def _events(run_dir: Path) -> List[Dict[str, Any]]:
    return _read_jsonl(Path(run_dir) / "events.jsonl")


def _manifest(run_dir: Path) -> Dict[str, Any]:
    p = Path(run_dir) / "manifest.json"
    if not p.is_file():
        raise MetricsError(f"{Path(run_dir).name}: manifest.json missing")
    return _read_json(p)


def _config(run_dir: Path) -> Dict[str, Any]:
    p = Path(run_dir) / "config.json"
    return _read_json(p) if p.is_file() else {}


def load_catalog(run_dir: Path, repo_root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """task_id -> catalog row, from <repo_root>/<config fixtures_root>/catalog.json."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    fixtures = _config(run_dir).get("fixtures_root", "fixtures")
    rows = _read_json(root / fixtures / "catalog.json")
    if isinstance(rows, Mapping):
        rows = rows.get("tasks", [])
    return {r["task_id"]: dict(r) for r in rows}


def _select(outcomes: Sequence[TaskOutcome], split: Optional[str]) -> List[TaskOutcome]:
    """Outcomes of one split; INDEPENDENT_ARRIVALS = train + heldout (diag
    excluded); None or ALL_ARRIVALS = every outcome passed in (arrival counts
    and caller-selected lists only, never a pooled summary row)."""
    if split is None or split == ALL_ARRIVALS:
        return list(outcomes)
    if split == INDEPENDENT_ARRIVALS:
        return [o for o in outcomes if o.split in INDEPENDENT_SPLITS]
    if split not in S.SPLITS:
        raise MetricsError(f"unknown split {split!r}")
    return [o for o in outcomes if o.split == split]


def _in_eval_phase(o: TaskOutcome) -> bool:
    return o.phase == "eval" if o.phase else o.split in EVAL_SPLITS


# ---------------------------------------------------------------- outcomes
def task_outcomes(run_dir: Path, *, repo_root: Optional[Path] = None,
                  catalog: Optional[Mapping[str, Mapping[str, Any]]] = None) -> List[TaskOutcome]:
    """From task_closed events + catalog metadata (labels joined after the run).

    Every arrival must have exactly one task_closed event (intent-to-treat:
    nothing is dropped); otherwise MetricsError. ``catalog`` overrides the
    fixture catalog (synthetic tests)."""
    run_dir = Path(run_dir)
    arm = _manifest(run_dir)["arm"]
    cat = dict(catalog) if catalog is not None else load_catalog(run_dir, repo_root)
    events = _events(run_dir)
    arrived = Counter((e["seq_id"], e["task_id"]) for e in events if e["type"] == "task_arrived")
    out: List[TaskOutcome] = []
    seen = set()
    for e in events:
        if e["type"] != "task_closed":
            continue
        key = (e["seq_id"], e["task_id"])
        if key in seen:
            raise MetricsError(f"{run_dir.name}: {key} closed twice")
        seen.add(key)
        meta = cat.get(e["task_id"])
        if meta is None:
            raise MetricsError(f"{run_dir.name}: {e['task_id']} is not in the catalog")
        p = e["payload"]
        res = p.get("resources") or {}
        out.append(TaskOutcome(
            arm=arm, seq_id=e["seq_id"], task_id=e["task_id"], split=meta["split"],
            family_id=meta["family_id"], source_group=meta["source_group"],
            operation_id=meta["operation_id"], outcome=p["outcome"], y=int(p["y"]),
            c_ns=p.get("c_ns"), arrival_ns=int(p.get("arrival_ns", 0)),
            deadline_ns=int(p.get("deadline_ns", 0)),
            evidence_label=p.get("evidence_label"),
            used_macro_ids=tuple(p.get("used_macro_ids") or ()),
            costs={k: int(res.get(k, 0)) for k in COST_KEYS},
            phase=str(p.get("phase") or ""), closed_ns=p.get("closed_ns"),
            index_visible_ns=p.get("index_visible_ns")))
    missing = sorted(set(arrived) - seen)
    if missing or any(n != 1 for n in arrived.values()):
        raise MetricsError(f"{run_dir.name}: arrivals without exactly one task_closed: "
                           f"{missing[:5]}")
    if seen - set(arrived):
        raise MetricsError(f"{run_dir.name}: task_closed without task_arrived")
    out.sort(key=lambda o: (o.seq_id, o.arrival_ns, o.task_id))
    return out


def itt_rate(outcomes: Sequence[TaskOutcome], *, split: Optional[str] = None,
             field: str = "timely_checked") -> Tuple[int, int, Fraction]:
    """(count, all_arrived, count/all_arrived) for one outcome kind (T09).

    The denominator is every arrival of the split, including admission
    rejects, not_attempted and pending tasks (intent to treat)."""
    S.check_in(field, S.TASK_OUTCOMES, "field")
    sel = _select(outcomes, split)
    if not sel:
        raise MetricsError(f"no arrivals in split {split!r}")
    count = sum(1 for o in sel if o.outcome == field)
    return count, len(sel), Fraction(count, len(sel))


def outcome_counts(outcomes: Sequence[TaskOutcome]) -> Dict[str, int]:
    c = Counter(o.outcome for o in outcomes)
    return {k: c.get(k, 0) for k in S.TASK_OUTCOMES}


def by_family(outcomes: Sequence[TaskOutcome]) -> Dict[str, Dict[str, int]]:
    """family_id -> {'all_arrived': n, 'y': timely count, <outcome>: count}."""
    groups: Dict[str, List[TaskOutcome]] = defaultdict(list)
    for o in outcomes:
        groups[o.family_id].append(o)
    out = {}
    for fam in sorted(groups):
        rows = groups[fam]
        d = {"all_arrived": len(rows), "y": sum(o.y for o in rows)}
        d.update(outcome_counts(rows))
        out[fam] = d
    return out


def unresolved_interval(outcomes: Sequence[TaskOutcome]) -> Tuple[Fraction, Fraction]:
    """T10: [timely / n, (timely + unresolved) / n] with unresolved = pending,
    not_attempted, cancelled (censored before their deadline)."""
    n = len(outcomes)
    if n == 0:
        raise MetricsError("no arrivals")
    timely = sum(1 for o in outcomes if o.outcome == "timely_checked")
    unresolved = sum(1 for o in outcomes if o.outcome in UNRESOLVED_OUTCOMES)
    return Fraction(timely, n), Fraction(timely + unresolved, n)


def dominates(a: Sequence[TaskOutcome], b: Sequence[TaskOutcome]) -> bool:
    """True only if a's lower bound exceeds b's upper bound (T10)."""
    return unresolved_interval(a)[0] > unresolved_interval(b)[1]


# ---------------------------------------------------------------- paired contrasts
def cluster_bootstrap(diffs: Sequence[Tuple[str, int]], *, n_boot: int, seed: int,
                      level: Fraction = Fraction(95, 100)) -> Tuple[Fraction, Fraction]:
    """Percentile CI of the mean paired difference resampling whole clusters
    (cluster_key, d in {-1, 0, 1}) with random.Random(seed).

    Each replicate draws as many clusters as exist, with replacement, and takes
    the mean of d over every pair in the drawn clusters. Endpoints are the order
    statistics floor(a/2 * B) and ceil((1 - a/2) * B) - 1 (a = 1 - level)."""
    if not diffs:
        raise MetricsError("no pairs to bootstrap")
    if isinstance(n_boot, bool) or not isinstance(n_boot, int) or n_boot < 1:
        raise MetricsError("n_boot must be a positive int")
    level = Fraction(level)
    if not 0 < level < 1:
        raise MetricsError("level must lie in (0, 1)")
    sums: Dict[str, int] = defaultdict(int)
    counts: Dict[str, int] = defaultdict(int)
    for key, d in diffs:
        if d not in (-1, 0, 1) or isinstance(d, bool):
            raise MetricsError(f"paired difference must be -1, 0 or 1, got {d!r}")
        sums[str(key)] += d
        counts[str(key)] += 1
    keys = sorted(sums)
    k = len(keys)
    rng = random.Random(seed)
    stats: List[Fraction] = []
    for _ in range(n_boot):
        tot = cnt = 0
        for _j in range(k):
            c = keys[rng.randrange(k)]
            tot += sums[c]
            cnt += counts[c]
        stats.append(Fraction(tot, cnt))
    stats.sort()
    half = (1 - level) / 2
    lo = math.floor(half * n_boot)
    hi = math.ceil((1 - half) * n_boot) - 1
    lo = min(max(lo, 0), n_boot - 1)
    hi = min(max(hi, lo), n_boot - 1)
    return stats[lo], stats[hi]


def bootstrap_seed(base: int, x: str, y: str, split: str, cluster_kind: str) -> int:
    """random.Random seed for one interval: derive_seed(bootstrap, contrast, split, kind)."""
    from .manifest import derive_seed
    return derive_seed(int(base), f"{x}-{y}", split, cluster_kind)


def paired(xs: Sequence[TaskOutcome], ys: Sequence[TaskOutcome], *, split: str,
           n_boot: int, seed: int, level: Fraction = Fraction(95, 100)) -> PairedResult:
    """Pairs by (seq_id, task_id); both arms must contain exactly the same pairs.

    ``split`` is one split or INDEPENDENT_ARRIVALS (train + heldout); a split
    that would pool diag_same_source with other splits (ALL_ARRIVALS) is
    refused. ``seed`` is the bootstrap base seed of the seed set; each
    interval uses random.Random(bootstrap_seed(seed, x, y, split, cluster_kind))."""
    if split is None or split == ALL_ARRIVALS:
        raise MetricsError("diag_same_source is never pooled: use a single split or "
                           f"{INDEPENDENT_ARRIVALS!r} (train + heldout)")
    arms_x = {o.arm for o in xs}
    arms_y = {o.arm for o in ys}
    if len(arms_x) != 1 or len(arms_y) != 1:
        raise MetricsError("each side of a contrast must hold exactly one arm")
    x, y = arms_x.pop(), arms_y.pop()
    sx = {(o.seq_id, o.task_id): o for o in _select(xs, split)}
    sy = {(o.seq_id, o.task_id): o for o in _select(ys, split)}
    if set(sx) != set(sy):
        diff = sorted(set(sx) ^ set(sy))
        raise MetricsError(f"{x} and {y} do not share the same arrivals: {diff[:5]}")
    if not sx:
        raise MetricsError(f"no pairs in split {split!r}")
    gains = losses = ties_s = ties_f = 0
    fam: Dict[str, Dict[str, int]] = {}
    by_src: List[Tuple[str, int]] = []
    by_seq: List[Tuple[str, int]] = []
    for key in sorted(sx):
        a, b = sx[key], sy[key]
        if (a.family_id, a.source_group) != (b.family_id, b.source_group):
            raise MetricsError(f"catalog labels differ between arms for {key}")
        d = a.y - b.y
        row = fam.setdefault(a.family_id, {"n_pairs": 0, "gains": 0, "losses": 0,
                                           "ties_success": 0, "ties_fail": 0})
        row["n_pairs"] += 1
        if d == 1:
            gains += 1
            row["gains"] += 1
        elif d == -1:
            losses += 1
            row["losses"] += 1
        elif a.y == 1:
            ties_s += 1
            row["ties_success"] += 1
        else:
            ties_f += 1
            row["ties_fail"] += 1
        by_src.append((a.source_group, d))
        by_seq.append((a.seq_id, d))
    n = len(sx)
    ci_src = cluster_bootstrap(by_src, n_boot=n_boot, level=level,
                               seed=bootstrap_seed(seed, x, y, split, "source_group"))
    ci_seq = cluster_bootstrap(by_seq, n_boot=n_boot, level=level,
                               seed=bootstrap_seed(seed, x, y, split, "seq_id"))
    return PairedResult(
        x=x, y=y, split=split, n_pairs=n, gains=gains, losses=losses, ties_success=ties_s,
        ties_fail=ties_f, diff=Fraction(gains - losses, n),
        ci_by_source_group=(frac_str(ci_src[0]), frac_str(ci_src[1])),
        ci_by_sequence=(frac_str(ci_seq[0]), frac_str(ci_seq[1])),
        by_family={k: fam[k] for k in sorted(fam)},
        n_source_groups=len({k for k, _ in by_src}), n_sequences=len({k for k, _ in by_seq}))


def paired_to_dict(pr: PairedResult) -> Dict[str, Any]:
    return {
        "contrast": f"{pr.x}-{pr.y}", "x": pr.x, "y": pr.y, "split": pr.split,
        "primary": (pr.x, pr.y) == PRIMARY_CONTRAST and pr.split == "heldout",
        "metric": "timely_independently_checked / all arrivals (simulated)",
        "n_pairs": pr.n_pairs, "gains": pr.gains, "losses": pr.losses,
        "ties_success": pr.ties_success, "ties_fail": pr.ties_fail,
        "diff": frac_str(pr.diff), "diff_display": decimal_str(pr.diff),
        "ci_by_source_group": list(pr.ci_by_source_group),
        "ci_by_source_group_display": [decimal_str(Fraction(v)) for v in pr.ci_by_source_group],
        "n_source_groups": pr.n_source_groups,
        "ci_by_sequence": list(pr.ci_by_sequence),
        "ci_by_sequence_display": [decimal_str(Fraction(v)) for v in pr.ci_by_sequence],
        "n_sequences": pr.n_sequences,
        "by_family": pr.by_family, "label": "simulated",
    }


def _ci_contains_zero(ci: Tuple[str, str]) -> bool:
    lo, hi = Fraction(ci[0]), Fraction(ci[1])
    return lo <= 0 <= hi


# ---------------------------------------------------------------- off-policy (T11)
def offline_value(logged: Sequence[Mapping[str, Any]],
                  target: Callable[[Mapping[str, Any]], Mapping[str, Fraction]]) -> Fraction:
    """Inverse-propensity value of a target policy over logged decisions; raises
    NotIdentifiable when the target puts mass on an action whose logged
    probability is 0 or absent (e.g. a macro the logging policy could not pick, T11).

    Each logged record needs 'chosen', 'probabilities' ('n/d' strings) and an
    integer 'reward' in {0, 1}; censored rewards (None) are refused, never
    imputed."""
    from .router import support_gaps
    if not logged:
        raise MetricsError("no logged decisions")
    gaps = support_gaps(logged, target)
    if gaps:
        raise NotIdentifiable(f"target puts mass on unsupported actions, e.g. {gaps[0]}; "
                              "an off-policy value is not identifiable from this log")
    total = Fraction(0)
    for rec in logged:
        reward = rec.get("reward")
        if reward not in (0, 1) or isinstance(reward, bool):
            raise MetricsError(f"logged decision {rec.get('decision_id')} has no 0/1 reward "
                               "(censored rewards are not imputed)")
        probs = {a: Fraction(p) for a, p in (rec.get("probabilities") or {}).items()}
        chosen = rec["chosen"]
        p_log = probs.get(chosen, Fraction(0))
        if p_log == 0:
            raise MetricsError(f"logged choice {chosen!r} has zero logged probability")
        p_tgt = Fraction(target(rec).get(chosen, Fraction(0)))
        total += p_tgt / p_log * reward
    return total / len(logged)


# ---------------------------------------------------------------- labels (T05)
def label_at(outcome: TaskOutcome, horizon_ns: int) -> str:
    """'timely' | 'late' | 'negative' | 'unknown' at an absolute horizon (T05).

    Censored outcomes (pending, timed_out, cancelled, not_attempted) and
    outcomes that never reached a checker (admission_reject, infra_error) stay
    'unknown' for correctness at every horizon: they are zeros for Y_t, never
    negatives beyond the deadline. Evidence that is not in yet at the horizon
    is also 'unknown'."""
    S.check_ns(horizon_ns, "horizon_ns")
    if outcome.c_ns is not None and horizon_ns < outcome.c_ns:
        return "unknown"
    if outcome.y == 1:
        return "timely"
    if outcome.outcome == "late_checked":
        return "late"
    if outcome.outcome in ("kernel_reject", "inapplicable"):
        if outcome.closed_ns is not None and horizon_ns < outcome.closed_ns:
            return "unknown"
        return "negative"
    return "unknown"


# ---------------------------------------------------------------- costs
def cold_hot_costs(run_dir: Path) -> Dict[str, Any]:
    """Cold vs hot dependency loads (env and macro): counts and ns per
    sequence and in total, from simulation.json, plus the attempt-level cold/hot
    ns from attempt_ended events. The cold path is charged on the task path and
    never replaced by a cheaper local step cost (T15)."""
    run_dir = Path(run_dir)
    rep_path = run_dir / "simulation.json"
    rep = _read_json(rep_path) if rep_path.is_file() else {}
    per_seq: Dict[str, Dict[str, int]] = {}
    totals = Counter()
    for s in rep.get("sequences", []):
        cache = {k: int(v) for k, v in (s.get("cache") or {}).items()}
        per_seq[s["seq_id"]] = cache
        totals.update(cache)
    att_cold = att_hot = n_cold = n_hot = 0
    for e in _events(run_dir):
        if e["type"] != "attempt_ended":
            continue
        c = int(e["payload"].get("cold_ns") or 0)
        h = int(e["payload"].get("hot_ns") or 0)
        att_cold += c
        att_hot += h
        n_cold += 1 if c else 0
        n_hot += 1 if h else 0
    keys = ("cold_loads", "hot_loads", "cold_ns", "hot_ns", "prefetch_ns")
    return {
        "label": "simulated", "status": "simulated", "clock": "fake", "unit": "ns",
        "per_sequence": per_seq, "totals": {k: int(totals.get(k, 0)) for k in keys},
        "attempts_with_cold_path": n_cold, "attempts_with_hot_path": n_hot,
        "attempt_cold_ns": att_cold, "attempt_hot_ns": att_hot,
        "cold_path_rule": "a dependency not yet loaded pays the cold load on the task path; "
                          "a cheaper local step cost never replaces it",
    }


def timeout_negatives(outcomes: Sequence[TaskOutcome]) -> Dict[str, Any]:
    """Deadline misses per arm, family and split, in separate columns.

    ``late_checked`` (LATE_LABEL: deadline miss, checked late; Y_t = 0,
    correctness positive) is its own column. The censored kinds timed_out /
    cancelled / not_attempted / pending are zeros for Y_t but unknown for
    correctness and are never counted as negatives beyond their deadlines.
    Summaries pass train + heldout outcomes only (diag_same_source is never
    pooled; its counts are in its own outcome table)."""
    kinds = (LATE_KIND,) + TIMEOUT_KINDS
    by_arm: Dict[str, Dict[str, int]] = {}
    by_fam: Dict[str, Dict[str, Dict[str, int]]] = {}
    by_split: Dict[str, Dict[str, Dict[str, int]]] = {}
    for o in outcomes:
        a = by_arm.setdefault(o.arm, {k: 0 for k in kinds})
        f = by_fam.setdefault(o.arm, {}).setdefault(o.family_id, {k: 0 for k in kinds})
        sp = by_split.setdefault(o.arm, {}).setdefault(o.split, {k: 0 for k in kinds})
        if o.outcome in kinds:
            a[o.outcome] += 1
            f[o.outcome] += 1
            sp[o.outcome] += 1
    sort = lambda d: {k: d[k] for k in sorted(d)}
    return {
        "label": "simulated", "kinds": list(kinds),
        "late_kind": LATE_KIND, "late_label": LATE_LABEL,
        "censored_kinds": list(TIMEOUT_KINDS),
        "note": "late_checked: deadline miss, checked late (Y_t = 0, correctness positive); "
                "timed_out, cancelled, not_attempted and pending are censored: zero for Y_t, "
                "unknown for correctness, never negatives beyond the deadline",
        "by_arm": sort(by_arm),
        "by_arm_family": {a: sort(v) for a, v in sorted(by_fam.items())},
        "by_arm_split": {a: sort(v) for a, v in sorted(by_split.items())},
    }


def index_visibility(outcomes: Sequence[TaskOutcome]) -> Dict[str, Any]:
    """T14 report: index-visibility delay of accepted tasks, kept apart from
    the completion time c_ns and never charged to the deadline. Summaries pass
    train + heldout outcomes (diag_same_source is never pooled)."""
    delays = [o.index_visible_ns - o.c_ns for o in outcomes
              if o.c_ns is not None and o.index_visible_ns is not None]
    after_deadline = sum(1 for o in outcomes if o.y == 1 and o.index_visible_ns is not None
                         and o.index_visible_ns > o.deadline_ns)
    return {"label": "simulated", "n_accepted_with_index": len(delays),
            "total_delay_ns": sum(delays), "max_delay_ns": max(delays) if delays else 0,
            "timely_tasks_visible_after_deadline": after_deadline,
            "rule": "c_ns is the accepted check's completion; index visibility is later and "
                    "is not charged to the deadline"}


def timely_per_sim_second(outcomes: Sequence[TaskOutcome]) -> Dict[str, Any]:
    """Timely count of eval-phase arrivals / simulated eval-phase span (summed
    over sequences; span = first eval arrival to last eval close). Summaries
    pass held-out outcomes only, so diag_same_source deliveries are never
    pooled with held-out ones."""
    span = 0
    count = 0
    by_seq: Dict[str, List[TaskOutcome]] = defaultdict(list)
    for o in outcomes:
        if _in_eval_phase(o):
            by_seq[o.seq_id].append(o)
    for rows in by_seq.values():
        start = min(o.arrival_ns for o in rows)
        end = max((o.closed_ns if o.closed_ns is not None else o.deadline_ns) for o in rows)
        span += max(end - start, 0)
        count += sum(o.y for o in rows)
    value = Fraction(count * 1_000_000_000, span) if span else Fraction(0)
    return {"label": "simulated", "timely_eval": count, "eval_span_ns": span,
            "per_sim_second": frac_str(value), "display": decimal_str(value, 3)}


def _sim_report(run_dir: Path) -> Dict[str, Any]:
    p = Path(run_dir) / "simulation.json"
    return _read_json(p) if p.is_file() else {}


def _split_values(outcomes: Sequence[TaskOutcome], field: str) -> Dict[str, Any]:
    out = {}
    for split in REPORT_SPLITS:
        sel = _select(outcomes, split)
        if not sel:
            continue
        c = sum(1 for o in sel if o.outcome == field)
        r = Fraction(c, len(sel))
        out[split] = {"count": c, "all_arrived": len(sel), "rate": frac_str(r),
                      "display": decimal_str(r)}
    return out


def required_metrics(run_dir: Path, *, repo_root: Optional[Path] = None,
                     catalog: Optional[Mapping[str, Mapping[str, Any]]] = None,
                     paired_results: Sequence[PairedResult] = ()) -> Dict[str, MetricValue]:
    """Every schema.REQUIRED_METRICS name -> MetricValue.

    all_arrived counts every arrival: one entry per split, the train + heldout
    pool ('independent_arrivals') and 'all_arrivals' (every arrival, diag
    included). Outcome metrics have one entry per split plus the train +
    heldout pool; diag_same_source is never pooled. paired_gains /
    paired_losses are contrasts between two runs; they are filled from
    ``paired_results`` (contrasts involving this run's arm) and are
    'not_measured' when none are given."""
    run_dir = Path(run_dir)
    outcomes = task_outcomes(run_dir, repo_root=repo_root, catalog=catalog)
    arm = _manifest(run_dir)["arm"]
    rep = _sim_report(run_dir)
    totals = {k: int(v) for k, v in (rep.get("totals") or {}).items()}
    attempts = _read_jsonl(run_dir / "attempts.jsonl")
    m: Dict[str, MetricValue] = {}

    def put(name: str, status: str, value: Any, unit: str, label: Optional[str],
            note: str = "") -> None:
        mv = MetricValue(name=name, status=status, value=value, unit=unit,
                         evidence_label=label, note=note)
        mv.validate()
        m[name] = mv

    arrived = {s: len(_select(outcomes, s)) for s in REPORT_SPLITS if _select(outcomes, s)}
    arrived[ALL_ARRIVALS] = len(outcomes)
    put("all_arrived", "measured", arrived, "tasks", None,
        "arrival count per split from the frozen arrival manifest (intent-to-treat "
        "denominator); independent_arrivals = train + heldout; all_arrivals = every "
        "arrival, diag_same_source included (a count only: diag is never pooled into an "
        "outcome row or contrast)")
    split_of = {(o.seq_id, o.task_id): o.split for o in outcomes}
    rejected_attempts: Dict[str, int] = {}
    for split in REPORT_SPLITS:
        if not _select(outcomes, split):
            continue
        members = {k for k, s in split_of.items()
                   if (s in INDEPENDENT_SPLITS if split == INDEPENDENT_ARRIVALS else s == split)}
        rejected_attempts[split] = sum(1 for a in attempts if a.get("status") == "kernel_reject"
                                       and (a.get("seq_id"), a.get("task_id")) in members)
    put("timely_independently_checked", "simulated", _split_values(outcomes, "timely_checked"),
        "tasks", "sim_check", "y = 1: accepted by the stage-1 checker by the deadline (simulated)")
    put("late_independently_checked", "simulated", _split_values(outcomes, "late_checked"),
        "tasks", "sim_check", "accepted after the deadline; y = 0, correctness positive "
                              "(attempts run until the grace horizon, deadline + "
                              "late_grace_ns; checks are never stopped)")
    put("admission_reject", "simulated", _split_values(outcomes, "admission_reject"), "tasks",
        "sim_attempt")
    put("cancelled", "simulated", _split_values(outcomes, "cancelled"), "tasks", "sim_attempt",
        "censored: zero for Y_t, unknown for correctness")
    put("infra_error", "simulated", _split_values(outcomes, "infra_error"), "tasks", "sim_check")
    put("kernel_reject", "simulated",
        {"tasks": _split_values(outcomes, "kernel_reject"), "attempts": rejected_attempts},
        "tasks", "sim_check", "stage-1 checker rejects (not a Lean kernel); attempts per split")
    put("by_family", "simulated",
        {s: by_family(_select(outcomes, s)) for s in REPORT_SPLITS if _select(outcomes, s)},
        "tasks", "sim_check")
    mine = [p for p in paired_results if arm in (p.x, p.y)]
    if mine:
        put("paired_gains", "simulated",
            {f"{p.x}-{p.y}:{p.split}": p.gains for p in mine}, "pairs", "sim_check")
        put("paired_losses", "simulated",
            {f"{p.x}-{p.y}:{p.split}": p.losses for p in mine}, "pairs", "sim_check")
    else:
        for name in ("paired_gains", "paired_losses"):
            put(name, "not_measured", None, "pairs", None,
                "a contrast between two runs; see the summary contrasts")
    for name in NOT_MEASURED_METRICS:
        note = {"gpu_ms": "no GPU and no model in stage fixture_fake_clock",
                "peak_host_bytes": "host-dependent; would break determinism"}.get(
            name, "no device in stage fixture_fake_clock")
        put(name, "not_measured", None, "ms" if name.endswith("_ms") else "bytes", None, note)
    put("verifier_cpu_ms", "simulated",
        frac_str(Fraction(totals.get("verifier_service_ns", 0), 1_000_000)), "ms", "sim_check",
        "fake-clock verifier service time (task checks and macro gate checks)")
    put("queued_ms", "simulated", frac_str(Fraction(totals.get("queued_ns", 0), 1_000_000)),
        "ms", "sim_attempt", "fake-clock prover and verifier queue waits")
    put("planning_ms", "simulated", frac_str(Fraction(totals.get("planning_ns", 0), 1_000_000)),
        "ms", "sim_attempt", "fake-clock decision planning time")
    put("storage_read_bytes", "measured", totals.get("storage_read_bytes", 0), "bytes", None,
        "file sizes of fixture/config files read by this run")
    put("storage_write_bytes", "measured", totals.get("storage_write_bytes", 0), "bytes", None,
        "file sizes of run files written by this run")
    missing = [n for n in S.REQUIRED_METRICS if n not in m]
    if missing:
        raise MetricsError(f"required metrics not produced: {missing}")
    return {n: m[n] for n in S.REQUIRED_METRICS}


# ---------------------------------------------------------------- flags
def learner_gain_flag(a1: Optional[PairedResult], a2_vs_a1: PairedResult) -> str:
    """T17: 'not_reported' when the fixed A1 rule with the same visible history
    matches A2 (gains == losses == 0, or CI contains 0).

    ``a2_vs_a1`` is the A2-A1 contrast and decides the flag; ``a1`` (the
    A1-A0 contrast on the same split, optional) must cover the same pairs.
    'not_reported' whenever gains <= losses (no gain to report; a loss shows
    in the contrast table) or either cluster interval contains 0; otherwise
    'reportable_simulated' (stage 1 stays simulated)."""
    if (a2_vs_a1.x, a2_vs_a1.y) != ("A2", "A1"):
        raise MetricsError("learner gain needs the A2-A1 contrast")
    if a1 is not None and (a1.split != a2_vs_a1.split or a1.n_pairs != a2_vs_a1.n_pairs):
        raise MetricsError("A1-A0 and A2-A1 contrasts cover different pairs")
    if a2_vs_a1.gains <= a2_vs_a1.losses or _ci_contains_zero(a2_vs_a1.ci_by_sequence) \
            or _ci_contains_zero(a2_vs_a1.ci_by_source_group):
        return "not_reported"
    return "reportable_simulated"


def _by_seq(rows: Iterable[Mapping[str, Any]]) -> Dict[str, List[Mapping[str, Any]]]:
    out: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        out[r.get("seq_id", "")].append(r)
    return out


MACRO_USE_LINES: Dict[str, Tuple[str, str]] = {
    "cross_task": ("cross-task", "a held-out task from a source group no origin trace came "
                                 "from (the only kind counted toward cross_task_learning)"),
    "same_source": ("same-source reuse", "a diag_same_source variant or a task of an origin "
                                         "trace's source group (not transfer)"),
    "in_split": ("in-split reuse", "a train task from another source group (not held-out)"),
    "origin_task": ("origin task", "one of the macro's own origin tasks"),
    "unlabelled": ("unlabelled", "no catalog label, or the origin tasks could not be resolved"),
}


def macro_stats(run_dir: Path, *, catalog: Optional[Mapping[str, Mapping[str, Any]]] = None,
                repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """Macro counts per run (summed over sequences): candidates, gate decisions,
    published macros, decisions with used_macro_id after visibility, invoked
    tasks, accepted invocations by kind (proposer.macro_use_summary per
    sequence: cross-task, same-source, in-split) and by split. ``catalog``
    defaults to the fixture catalog of the run's config under ``repo_root``.
    cross_task_learning is 'reportable_simulated' only when some sequence has
    an accepted use on a held-out task whose source group differs from every
    origin trace's source group."""
    from .proposer import MACRO_USE_KINDS, macro_use_summary
    run_dir = Path(run_dir)
    if catalog is None:
        catalog = load_catalog(run_dir, repo_root)
    library = _read_jsonl(run_dir / "library.jsonl")
    decisions = _read_jsonl(run_dir / "decisions.jsonl")
    certs = _read_jsonl(run_dir / "certificates.jsonl")
    macros_by_seq: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in library:
        if r.get("record_type") == "macro":
            macros_by_seq[r.get("seq_id", "")].append(r["record"])
    dec_by_seq = _by_seq(decisions)
    cert_by_seq = _by_seq(certs)
    agg = Counter()
    kinds = Counter({k: 0 for k in MACRO_USE_KINDS})
    reportable = False
    for seq in sorted(set(macros_by_seq) | set(dec_by_seq)):
        s = macro_use_summary(macros_by_seq.get(seq, []), dec_by_seq.get(seq, []),
                              cert_by_seq.get(seq, []), catalog=catalog)
        for k in ("published", "invocation_decisions", "invoked_tasks", "accepted_invocations"):
            agg[k] += int(s[k])
        kinds.update(s["accepted_by_kind"])
        reportable = reportable or s["cross_task_learning"] == "reportable_simulated"
    by_split: Counter = Counter()
    for c in certs:
        if c.get("used_macro_id") and c.get("kernel_verdict") == "accept" \
                and c.get("subject") == "task_proof":
            by_split[catalog.get(c.get("task_id"), {}).get("split", "unknown")] += 1
    return {
        "label": "simulated",
        "candidates": sum(1 for r in library if r.get("record_type") == "candidate"),
        "gate_decisions": sum(1 for r in library if r.get("record_type") == "gate_decision"),
        "published": agg["published"],
        "invocation_decisions": agg["invocation_decisions"],
        "invoked_tasks": agg["invoked_tasks"],
        "accepted_invocations": agg["accepted_invocations"],
        "accepted_invocations_by_kind": {k: int(kinds[k]) for k in MACRO_USE_KINDS},
        "accepted_invocations_by_split": {k: by_split[k] for k in sorted(by_split)},
        "cross_task_learning": "reportable_simulated" if reportable else "not_reportable",
        "note": "only held-out uses from a source group no origin trace came from count toward "
                "cross_task_learning; same-source (diag variants, origin source groups) and "
                "in-split reuse are reported on their own lines and are not transfer",
    }


def cross_task_learning_flag(run_dir: Path, *,
                             catalog: Optional[Mapping[str, Mapping[str, Any]]] = None,
                             repo_root: Optional[Path] = None) -> str:
    """T16: 'not_reportable' unless a published macro was accepted on a
    held-out task from a source group that none of its origin traces came
    from (same-source and in-split reuse never count)."""
    return macro_stats(run_dir, catalog=catalog, repo_root=repo_root)["cross_task_learning"]


# ---------------------------------------------------------------- T18 diagnostic
def min_delivery_ns(graph: Any, *, verify_base_ns: int, verify_per_step_ns: int) -> Optional[int]:
    """Cheapest closing path (step costs + per-step verification) + verification
    base on a goal graph; None if no closing path exists. Trap edges flagged
    checker_rejects never count. Planning, queueing and cold loads are left out,
    so this is a lower bound on the time a timely delivery needs."""
    import heapq
    start = graph.start
    dist = {start: 0}
    heap = [(0, start)]
    edges = graph.edges()
    while heap:
        d, s = heapq.heappop(heap)
        if d > dist.get(s, d):
            continue
        kind = graph.kind(s)
        if kind == "closed":
            return d + verify_base_ns
        if kind == "stuck":
            continue
        for e in edges:
            if e["from"] != s or e.get("checker_rejects"):
                continue
            nd = d + int(e["cost_ns"]) + verify_per_step_ns
            if nd < dist.get(e["to"], nd + 1):
                dist[e["to"]] = nd
                heapq.heappush(heap, (nd, e["to"]))
    return None


def infeasible_tasks(graphs: Mapping[str, Any], *, deadline_ns: int, verify_base_ns: int,
                     verify_per_step_ns: int) -> List[str]:
    """Task ids whose min_delivery_ns exceeds the deadline budget (or that have
    no closing path). Such tasks stay in every denominator."""
    out = []
    for tid in sorted(graphs):
        need = min_delivery_ns(graphs[tid], verify_base_ns=verify_base_ns,
                               verify_per_step_ns=verify_per_step_ns)
        if need is None or need > deadline_ns:
            out.append(tid)
    return out


def infeasible_under_budget(run_dir: Path, *, repo_root: Path) -> List[str]:
    """T18 diagnostic (simulator ground truth): tasks whose cheapest closing path
    plus verification exceeds the deadline budget. Kept in the denominator."""
    from .theorem import FixtureStore
    run_dir = Path(run_dir)
    cfg = _config(run_dir)
    man = _manifest(run_dir)
    budget = dict(cfg.get("budget", {}))
    budget.update(man.get("resource_budget", {}))
    costs = cfg.get("costs", {})
    store = FixtureStore(Path(repo_root) / cfg.get("fixtures_root", "fixtures"))
    access = store.grant_hidden("metrics_diagnostic")
    arrived = sorted({e["task_id"] for e in _events(run_dir) if e["type"] == "task_arrived"})
    graphs = {t: store.goal_graph(t, access) for t in arrived}
    return infeasible_tasks(graphs, deadline_ns=int(budget["deadline_ns"]),
                            verify_base_ns=int(costs.get("verify_base_ns", 0)),
                            verify_per_step_ns=int(costs.get("verify_per_step_ns", 0)))


# ---------------------------------------------------------------- T08
def _logical_projection(run_dir: Path) -> Dict[str, Any]:
    run_dir = Path(run_dir)
    attempts = {a["attempt_id"]: a for a in _read_jsonl(run_dir / "attempts.jsonl")}
    decisions = []
    for d in _read_jsonl(run_dir / "decisions.jsonl"):
        att = attempts.get(d.get("attempt_id")) if d.get("attempt_id") else None
        decisions.append((d["seq_id"], d["task_id"], att["attempt_no"] if att else 0,
                          d["step_index"], d["chosen"],
                          json.dumps(d.get("binding", {}), sort_keys=True)))
    certs = [(c.get("seq_id", ""), c["certificate_id"], c["kernel_verdict"], c.get("reason_code"))
             for c in _read_jsonl(run_dir / "certificates.jsonl")]
    cands = [r["record"]["candidate_id"] for r in _read_jsonl(run_dir / "library.jsonl")
             if r.get("record_type") == "candidate"]
    return {"decisions": decisions, "certificates": certs, "candidates": cands}


def physical_vs_logical(run_a: Path, run_b: Path) -> Dict[str, Any]:
    """T08: same decision/candidate ids and verdicts required; time deltas are
    labelled 'physical'.

    The logical projection is (seq, task, attempt_no, step_index, chosen,
    binding) per decision, plus certificate ids and verdicts and candidate ids.
    If it is identical, the per-task completion deltas are reported with label
    'physical'; otherwise the label is 'logical_difference' and the mismatching
    parts are listed (a layout factor then changed more than timing)."""
    pa, pb = _logical_projection(run_a), _logical_projection(run_b)
    mismatched = [k for k in ("decisions", "certificates", "candidates") if pa[k] != pb[k]]
    out: Dict[str, Any] = {"logical_identical": not mismatched, "mismatched": mismatched,
                           "n_decisions": len(pa["decisions"])}
    if mismatched:
        out["label"] = "logical_difference"
        return out

    def closes(run_dir: Path) -> Dict[Tuple[str, str], Dict[str, Any]]:
        return {(e["seq_id"], e["task_id"]): e["payload"] for e in _events(run_dir)
                if e["type"] == "task_closed"}
    ca, cb = closes(run_a), closes(run_b)
    deltas = {}
    for key in sorted(ca):
        a, b = ca[key], cb.get(key, {})
        if a.get("c_ns") is not None and b.get("c_ns") is not None:
            deltas[f"{key[0]}:{key[1]}"] = int(b["c_ns"]) - int(a["c_ns"])
    out.update({"label": "physical", "c_ns_delta_by_task": deltas,
                "total_c_ns_delta": sum(deltas.values()),
                "outcomes_equal": all(ca[k].get("outcome") == cb.get(k, {}).get("outcome")
                                      for k in ca)})
    return out


# ---------------------------------------------------------------- summary
def split_table(outcomes: Sequence[TaskOutcome]) -> Dict[str, Any]:
    counts = outcome_counts(outcomes)
    n = len(outcomes)
    lo, hi = unresolved_interval(outcomes)
    t = Fraction(counts["timely_checked"], n)
    l = Fraction(counts["late_checked"], n)
    return {"all_arrived": n, "counts": counts,
            "rates": {"timely_independently_checked": frac_str(t),
                      "timely_display": decimal_str(t),
                      "late_independently_checked": frac_str(l),
                      "late_display": decimal_str(l)},
            "unresolved_interval": [frac_str(lo), frac_str(hi)],
            "unresolved_interval_display": [decimal_str(lo), decimal_str(hi)]}


def summary_from_outcomes(outcomes_by_arm: Mapping[str, Sequence[TaskOutcome]], *,
                          n_boot: int, seed: int, level: Fraction = Fraction(95, 100),
                          primary_split: str = "heldout") -> Dict[str, Any]:
    """The outcome part of the summary (pure): split tables (diag_same_source
    in its own table; the pooled row is train + heldout), by-family tables,
    paired contrasts and bootstrap intervals on CONTRAST_SPLITS (diag never
    enters one), timeout negatives (train + heldout, late_checked in its own
    column), index delay (train + heldout), held-out deliveries per simulated
    second and the learner_gain flag."""
    arms = [a for a in S.IMPLEMENTED_ARMS if a in outcomes_by_arm]
    splits: Dict[str, Dict[str, Any]] = {}
    fams: Dict[str, Dict[str, Any]] = {}
    for split in REPORT_SPLITS:
        for arm in arms:
            sel = _select(outcomes_by_arm[arm], split)
            if not sel:
                continue
            splits.setdefault(split, {})[arm] = split_table(sel)
            fams.setdefault(split, {})[arm] = by_family(sel)
    contrasts: List[PairedResult] = []
    for x, y in CONTRASTS:
        if x not in outcomes_by_arm or y not in outcomes_by_arm:
            continue
        for split in CONTRAST_SPLITS:
            if not _select(outcomes_by_arm[x], split):
                continue
            contrasts.append(paired(outcomes_by_arm[x], outcomes_by_arm[y], split=split,
                                    n_boot=n_boot, seed=seed, level=level))
    flags: Dict[str, str] = {}
    a21 = [c for c in contrasts if (c.x, c.y) == ("A2", "A1") and c.split == primary_split]
    a10 = [c for c in contrasts if (c.x, c.y) == ("A1", "A0") and c.split == primary_split]
    flags["learner_gain"] = (learner_gain_flag(a10[0] if a10 else None, a21[0])
                             if a21 else "not_reported")
    independent = {arm: _select(outcomes_by_arm[arm], INDEPENDENT_ARRIVALS) for arm in arms}
    return {
        "splits": splits, "by_family": fams,
        "contrasts": contrasts,
        "timeout_negatives": timeout_negatives([o for arm in arms for o in independent[arm]]),
        "index_visibility": {arm: index_visibility(independent[arm]) for arm in arms},
        "timely_per_sim_second": {arm: timely_per_sim_second(
            _select(outcomes_by_arm[arm], "heldout")) for arm in arms},
        "flags": flags,
    }


def summarize(run_dirs: Sequence[Path], out_dir: Path, *, repo_root: Path) -> Dict[str, Any]:
    """Entry point ``summarize``: summary.json + summary.md. The markdown starts
    with schema.SIMULATED_BANNER whenever any evidence label is simulated.

    The runs must be one per arm and paired: their manifests may differ only
    in factor fields (arm, run_id, rule choice), so every contrast compares the
    same arrivals, seeds, budget and fixtures."""
    from .proposer import macro_use_summary  # noqa: F401  (import check: proposer present)
    repo_root = Path(repo_root)
    run_dirs = [Path(r) for r in run_dirs]
    if not run_dirs:
        raise MetricsError("summarize needs at least one run directory")
    manifests = {}
    for rd in run_dirs:
        man = S.RunManifest.from_dict(_manifest(rd))
        if man.arm not in S.IMPLEMENTED_ARMS:
            raise MetricsError(f"{rd.name}: arm {man.arm} is reserved for a later stage")
        if man.arm in manifests:
            raise MetricsError(f"two runs of arm {man.arm}; summarize takes one run per arm")
        manifests[man.arm] = (rd, man)
    ref_rd, ref = next(iter(manifests.values()))
    for arm, (rd, man) in manifests.items():
        diff = ref.non_factor_diff(man)
        if diff:
            raise MetricsError(f"{rd.name} is not paired with {ref_rd.name}: differs in {diff}")
    cfg = _config(ref_rd)
    mcfg = cfg.get("metrics", {})
    n_boot = int(mcfg.get("n_boot", 2000))
    level = Fraction(mcfg.get("ci_level", "95/100"))
    primary_split = mcfg.get("primary_split", "heldout")
    seed = int(ref.seeds["bootstrap"])
    catalog = load_catalog(ref_rd, repo_root)
    outcomes = {arm: task_outcomes(rd, catalog=catalog) for arm, (rd, _m) in manifests.items()}
    labels = {o.evidence_label for rows in outcomes.values() for o in rows
              if o.evidence_label is not None} | {"sim_check"}
    family = S.assert_single_evidence_family(labels)
    core = summary_from_outcomes(outcomes, n_boot=n_boot, seed=seed, level=level,
                                 primary_split=primary_split)
    contrasts: List[PairedResult] = core["contrasts"]
    runs = []
    req: Dict[str, Dict[str, Any]] = {}
    cold: Dict[str, Any] = {}
    macros: Dict[str, Any] = {}
    frontier = []
    for arm in [a for a in S.IMPLEMENTED_ARMS if a in manifests]:
        rd, man = manifests[arm]
        hp = rd / "hashes.json"
        runs.append({"arm": arm, "run_id": man.run_id, "run_dir": rd.name,
                     "manifest_hash": man.manifest_hash(),
                     "hashes": _read_json(hp) if hp.is_file() else {}})
        metrics = required_metrics(rd, catalog=catalog, paired_results=contrasts)
        req[arm] = {k: v.to_dict() for k, v in metrics.items()}
        cold[arm] = cold_hot_costs(rd)
        macros[arm] = macro_stats(rd, catalog=catalog, repo_root=repo_root)
        prim = core["splits"].get(primary_split, {}).get(arm)
        frontier.append({
            "arm": arm, "label": "simulated",
            "verifier_cpu_ms": metrics["verifier_cpu_ms"].value,
            "queued_ms": metrics["queued_ms"].value,
            "planning_ms": metrics["planning_ms"].value,
            "timely_rate_primary": prim["rates"]["timely_independently_checked"] if prim else None,
        })
    flags = dict(core["flags"])
    flags["cross_task_learning"] = macros["A3"]["cross_task_learning"] if "A3" in macros \
        else "not_reportable"
    flags["offline_value"] = "not_computed: an off-policy gain for macros is not identifiable " \
                             "from logs that never gave a macro probability"
    flags["gain_type"] = "logical (fewer or cheaper search decisions); stage 1 has no " \
                         "physical arms"
    try:
        infeasible = infeasible_under_budget(ref_rd, repo_root=repo_root)
    except Exception as exc:          # synthetic runs have no goal-graph files
        infeasible = [f"not_available: {type(exc).__name__}"]
    summary = {
        "label": "simulated", "evidence_family": family, "banner": S.SIMULATED_BANNER,
        "stage": ref.stage, "lean": "not_run",
        "primary_contrast": {"x": PRIMARY_CONTRAST[0], "y": PRIMARY_CONTRAST[1],
                             "split": primary_split,
                             "metric": "timely independently checked / all arrivals "
                                       "(simulated sim_check)"},
        "bootstrap": {"n_boot": n_boot, "level": frac_str(level), "seed": seed,
                      "clusters": ["source_group", "seq_id"]},
        "pooling": {INDEPENDENT_ARRIVALS: list(INDEPENDENT_SPLITS),
                    "never_pooled": ["diag_same_source"],
                    "contrast_splits": list(CONTRAST_SPLITS),
                    "all_arrived": "counts every arrival per split; all_arrivals = every "
                                   "arrival, diag_same_source included"},
        "runs": runs,
        "splits": core["splits"], "by_family": core["by_family"],
        "contrasts": [paired_to_dict(c) for c in contrasts],
        "required_metrics": req, "cold_hot": cold,
        "timeout_negatives": core["timeout_negatives"],
        "index_visibility": core["index_visibility"],
        "timely_per_sim_second": core["timely_per_sim_second"],
        "macros": macros, "infeasible_under_budget": infeasible,
        "frontier": frontier, "flags": flags,
        "not_claimed": list(DISALLOWED_CLAIMS) + list(EXTRA_NOT_CLAIMED),
    }
    S.canonical_json(summary)          # rejects floats
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "summary.json", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    with open(out_dir / "summary.md", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_markdown(summary))
    return summary


# ---------------------------------------------------------------- markdown
def _row(cells: Sequence[Any]) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    return [_row(head), _row(["---"] * len(head))] + [_row(r) for r in rows]


def _arrival_counts_line(summary: Mapping[str, Any]) -> str:
    """What the all_arrived metric counts, from the first arm's value (every
    arm of a paired summary has the same arrivals)."""
    req = summary.get("required_metrics") or {}
    if not req:
        return ""
    value = (next(iter(req.values())).get("all_arrived") or {}).get("value") or {}
    parts = []
    for key, name in (("heldout", "heldout"), ("train", "train"),
                      ("diag_same_source", "diag_same_source"),
                      (INDEPENDENT_ARRIVALS, f"{INDEPENDENT_ARRIVALS} (train + heldout)"),
                      (ALL_ARRIVALS, f"{ALL_ARRIVALS} (every arrival, diag_same_source "
                                     "included)")):
        if key in value:
            parts.append(f"{name} {value[key]}")
    if not parts:
        return ""
    return ("Arrivals per arm (required metric all_arrived, a count of every arrival from the "
            "frozen arrival manifest): " + ", ".join(parts) + ".")


def render_markdown(summary: Mapping[str, Any]) -> str:
    L: List[str] = [summary["banner"], ""]
    L.append("# Simulated summary, stage fixture_fake_clock")
    L.append("")
    L.append("Every number below is a simulated fixture outcome (fake clock, stage-1 checker "
             "label sim_check). Lean was not run. These are pipeline checks, not project "
             "results.")
    L.append("")
    L.append("## Runs (simulated)")
    L.append("")
    L += _table(["arm", "run dir", "events hash", "decisions hash"],
                [[r["arm"], r["run_dir"], r["hashes"].get("events", "")[:16],
                  r["hashes"].get("decisions", "")[:16]] for r in summary["runs"]])
    L.append("")
    pc = summary["primary_contrast"]
    prim = [c for c in summary["contrasts"] if c["primary"]]
    L.append(f"## Primary contrast (simulated): {pc['x']} - {pc['y']}, split {pc['split']}")
    L.append("")
    L.append("Metric: timely independently checked (simulated) / all arrivals of the split. "
             f"Cluster bootstrap, B = {summary['bootstrap']['n_boot']}, level "
             f"{summary['bootstrap']['level']}, percentile intervals.")
    L.append("")
    if prim:
        c = prim[0]
        L += _table(["n pairs", "gains", "losses", "ties (1,1)", "ties (0,0)", "diff",
                     "CI by source group", "CI by sequence"],
                    [[c["n_pairs"], c["gains"], c["losses"], c["ties_success"], c["ties_fail"],
                      f"{c['diff']} ({c['diff_display']})",
                      f"[{', '.join(c['ci_by_source_group_display'])}] "
                      f"({c['n_source_groups']} clusters)",
                      f"[{', '.join(c['ci_by_sequence_display'])}] "
                      f"({c['n_sequences']} clusters)"]])
    else:
        L.append("Not available: the primary contrast needs runs of both arms.")
    L.append("")
    names = {"heldout": "heldout (primary)", "train": "train (learning-phase arrivals)",
             "diag_same_source": "diag_same_source (same-source variants; own table only, "
                                 "never pooled with any other split; not transfer evidence)",
             INDEPENDENT_ARRIVALS: "all independent arrivals (train + heldout; secondary row; "
                                   "diag_same_source excluded)"}
    L.append("## Outcomes by split (simulated, intent to treat)")
    L.append("")
    counts_line = _arrival_counts_line(summary)
    if counts_line:
        L.append(counts_line)
        L.append("")
    L.append("diag_same_source tasks count as arrivals of their own split and are never pooled "
             "into an outcome row, a paired contrast or a bootstrap interval; their outcomes "
             "appear only in their own table. Run-level resource totals (the resource vector, "
             "cold and hot cost, verifier_cpu_ms, queued_ms, planning_ms and the frontier in "
             "summary.json), the macro counts (which have a per-split column) and the "
             "infeasible-task list include diag_same_source tasks as well.")
    L.append("")
    L.append(SHARED_QUEUE_NOTE)
    for split in REPORT_SPLITS:
        if split not in summary["splits"]:
            continue
        L.append("")
        L.append(f"### {names[split]}")
        L.append("")
        rows = []
        for arm, t in summary["splits"][split].items():
            c = t["counts"]
            rows.append([arm, t["all_arrived"], c["timely_checked"], c["late_checked"],
                         c["pending"], c["timed_out"], c["cancelled"], c["not_attempted"],
                         c["kernel_reject"], c["inapplicable"], c["infra_error"],
                         c["admission_reject"],
                         f"{t['rates']['timely_independently_checked']} "
                         f"({t['rates']['timely_display']})",
                         f"[{', '.join(t['unresolved_interval_display'])}]"])
        L += _table(["arm", "arrived", "timely", "late", "pending", "timed_out", "cancelled",
                     "not_attempted", "kernel_reject", "inapplicable", "infra_error",
                     "admission_reject", "timely rate", "unresolved interval"], rows)
    L.append("")
    L.append("## Paired contrasts (simulated)")
    L.append("")
    L += _table(["contrast", "split", "n pairs", "gains", "losses", "ties (1,1)", "ties (0,0)",
                 "diff", "CI by source group", "CI by sequence"],
                [[c["contrast"], c["split"], c["n_pairs"], c["gains"], c["losses"],
                  c["ties_success"], c["ties_fail"], c["diff_display"],
                  f"[{', '.join(c['ci_by_source_group_display'])}] ({c['n_source_groups']})",
                  f"[{', '.join(c['ci_by_sequence_display'])}] ({c['n_sequences']})"]
                 for c in summary["contrasts"]])
    L.append("")
    L.append("Interval columns give the number of clusters in parentheses; with few source "
             "groups the source-group interval is coarse. No p-values are computed. "
             f"{INDEPENDENT_ARRIVALS} = train + heldout; diag_same_source has no paired "
             "contrast or interval.")
    L.append("")
    L.append("## Paired gains and losses by family (simulated)")
    for c in summary["contrasts"]:
        if c["split"] not in ("heldout", INDEPENDENT_ARRIVALS):
            continue
        L.append("")
        L.append(f"### {c['contrast']}, split {c['split']}")
        L.append("")
        L += _table(["family", "n pairs", "gains", "losses", "ties (1,1)", "ties (0,0)"],
                    [[f, r["n_pairs"], r["gains"], r["losses"], r["ties_success"],
                      r["ties_fail"]] for f, r in c["by_family"].items()])
    L.append("")
    L.append("## Cold and hot cost (simulated, fake clock)")
    L.append("")
    L += _table(["arm", "cold loads", "cold ms", "hot loads", "hot ms", "prefetch ms",
                 "attempts with cold path"],
                [[arm, v["totals"]["cold_loads"], ms_str(v["totals"]["cold_ns"]),
                  v["totals"]["hot_loads"], ms_str(v["totals"]["hot_ns"]),
                  ms_str(v["totals"]["prefetch_ns"]), v["attempts_with_cold_path"]]
                 for arm, v in summary["cold_hot"].items()])
    L.append("")
    L.append("## Timeout negatives (simulated; train + heldout)")
    L.append("")
    L.append(f"{LATE_KIND}: {LATE_LABEL}. The censored kinds ({', '.join(TIMEOUT_KINDS)}) are "
             "zero for Y_t, unknown for correctness and never negatives beyond the deadline; "
             "they are never merged with late_checked. diag_same_source counts are in its own "
             "outcome table.")
    L.append("")
    tn = summary["timeout_negatives"]
    kinds = (LATE_KIND,) + TIMEOUT_KINDS
    rows = []
    for arm, fams in tn["by_arm_family"].items():
        for fam, v in fams.items():
            if any(v.get(k, 0) for k in kinds):
                rows.append([arm, fam] + [v.get(k, 0) for k in kinds])
        rows.append([arm, "(train + heldout)"] + [tn["by_arm"][arm].get(k, 0) for k in kinds])
    L += _table(["arm", "family", f"{LATE_KIND} ({LATE_LABEL})"] + list(TIMEOUT_KINDS), rows)
    L.append("")
    L.append("## Resource vector (simulated fake-clock ms; components are never summed)")
    L.append("")
    rows = []
    for arm, m in summary["required_metrics"].items():
        rows.append([arm, decimal_str(Fraction(m["verifier_cpu_ms"]["value"]), 3),
                     decimal_str(Fraction(m["queued_ms"]["value"]), 3),
                     decimal_str(Fraction(m["planning_ms"]["value"]), 3),
                     m["storage_read_bytes"]["value"], m["storage_write_bytes"]["value"],
                     "not measured"])
    L += _table(["arm", "verifier ms", "queued ms", "planning ms", "storage read bytes "
                 "(measured)", "storage write bytes (measured)", "gpu / device / peak memory"],
                rows)
    L.append("")
    L.append("## Deliveries per simulated second and index delay (simulated)")
    L.append("")
    L.append("Deliveries: timely held-out arrivals over the held-out span (first held-out "
             "arrival to last held-out close, summed over sequences). Index delay: accepted "
             "train + heldout tasks. diag_same_source is not pooled into either.")
    L.append("")
    L += _table(["arm", "timely held-out arrivals", "held-out span ms",
                 "timely per simulated second", "accepted with index", "total index delay ms",
                 "timely tasks indexed after deadline"],
                [[arm, v["timely_eval"], ms_str(v["eval_span_ns"]), v["display"],
                  summary["index_visibility"][arm]["n_accepted_with_index"],
                  ms_str(summary["index_visibility"][arm]["total_delay_ns"]),
                  summary["index_visibility"][arm]["timely_tasks_visible_after_deadline"]]
                 for arm, v in summary["timely_per_sim_second"].items()])
    L.append("")
    L.append("## Macros (simulated)")
    L.append("")

    def kind(v: Mapping[str, Any], k: str) -> int:
        return int((v.get("accepted_invocations_by_kind") or {}).get(k, 0))
    L += _table(["arm", "candidates", "published", "invocation decisions", "invoked tasks",
                 "accepted: cross-task", "accepted: same-source reuse",
                 "accepted: in-split reuse", "accepted by split"],
                [[arm, v["candidates"], v["published"], v["invocation_decisions"],
                  v["invoked_tasks"], kind(v, "cross_task"), kind(v, "same_source"),
                  kind(v, "in_split"),
                  ", ".join(f"{k} {n}" for k, n in v["accepted_invocations_by_split"].items())
                  or "-"] for arm, v in summary["macros"].items()])
    L.append("")
    for k in ("cross_task", "same_source", "in_split"):
        label, text = MACRO_USE_LINES[k]
        L.append(f"- {label}: {text}.")
    L.append("")
    L.append("Only the cross-task column can set the cross_task_learning flag. Same-source "
             "reuse (diag_same_source variants, tasks of an origin trace's source group) and "
             "in-split reuse are not cross-family transfer.")
    L.append("")
    L.append("## Infeasible under budget (simulator diagnostic)")
    L.append("")
    inf = summary["infeasible_under_budget"]
    L.append("Cheapest closing path plus checking exceeds the deadline budget; these tasks "
             "stay in every denominator: " + (", ".join(inf) if inf else "none") + ".")
    L.append("")
    L.append("## Flags (simulated)")
    L.append("")
    for k, v in summary["flags"].items():
        L.append(f"- {k}: {v}")
    L.append("")
    L.append("## Not claimed")
    L.append("")
    for c in summary["not_claimed"]:
        L.append(f"- not claimed: {c}")
    L.append("")
    return "\n".join(L)


def lint_summary_text(text: str) -> List[str]:
    """Problems in summary.md: banner first, every contract disallowed claim
    present as a 'not claimed' line, and no unqualified 'verified',
    'recursive improvement' or 'learned'."""
    problems = []
    lines = text.split("\n")
    if not lines or lines[0] != S.SIMULATED_BANNER:
        problems.append("first line is not the simulated banner")
    for c in DISALLOWED_CLAIMS:
        if f"- not claimed: {c}" not in lines:
            problems.append(f"missing not-claimed line: {c}")
    for i, line in enumerate(lines):
        low = line.lower()
        if any(w in low for w in QUALIFIED_WORDS) and "simulated" not in low \
                and "not claimed" not in low:
            problems.append(f"line {i + 1} uses a qualified word without 'simulated'")
    return problems
