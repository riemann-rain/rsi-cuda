"""Outcomes, clusters, contrasts and the summary of the live blocks of stage
``fixed_library_online``.

Every count here comes from measured live blocks (outcomes of real Lean
checks under real deadlines on one machine) or from the prediction
(simulated from measured tables), and each output says which. No p-values;
intervals are descriptive, with their cluster counts.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import schema as S
from .events import read_jsonl
from .metrics import TaskOutcome

if TYPE_CHECKING:
    from .live import BlockSpec

AA_RULE = "aa_floor/0.2.0"
SPREAD_RULE = "spread_rule/0.1.0"
CLUSTER_RULE = "clusters/0.1.0"
FIXED_HISTORY_RULE = "fixed_history/0.1.0"
LEARNER_FLAGS = ("fixed_rule_reproduces", "underpowered", "reportable")
SUMMARY_LINES = (
    "Timely means independently checked at or before the deadline: accepted by checker A and "
    "rechecked on identical bytes by a separate persistent process of the same pinned checker "
    "that received only final plans; fresh-process verdicts of the same bytes come from the "
    "pilot table.",
    "Every check file was checked in the pilot, so live runs add real timing, queues and "
    "resources, not new verdicts.",
    "The scorer's choices are the frozen scorer's order, not task-conditioned skill.",
    "Any A2 - A1 difference is read as use of failure history, never as a learner gain; the "
    "fixed-history diagnosis says whether a fixed rule over the same counts reproduces A2's "
    "greedy choices, and the learner flag repeats it only when at least 3 merged clusters are "
    "informative.",
    "With at most 2 informative merged clusters, no interval supports a statement beyond these "
    "fixtures.",
    "With grace = 2.5 D the budget filter acts essentially after the deadline: A1 - A0 is a "
    "history contrast plus post-deadline stopping, not a live-state contrast.",
    "The sequence interval is order sensitivity: all four sequences replay the same tasks.",
    "The cumulative delivery curve under the 4u policy is descriptive; the counterfactual curve "
    "is the prediction's.",
)
NOT_CLAIMED = (
    "no verified recursive improvement, cross-family transfer or change of the scorer's "
    "ability is claimed",
    "no learner gain is claimed where a fixed rule over the same visible history gives the "
    "same choices",
    "nothing is claimed beyond these fixtures, this model, this machine and this budget",
)


class SummaryRefused(RuntimeError):
    """The schedule is incomplete, or the blocks mix configs, verdict tables
    or calibrations, or the blocks of one model role mix score tables or
    scorer records."""


def _events(block_dir: Path) -> List[Dict[str, Any]]:
    return read_jsonl(Path(block_dir) / "events.jsonl")


def block_outcomes(block_dir: Path, *,
                   catalog: Mapping[str, Mapping[str, Any]]) -> List[TaskOutcome]:
    """One TaskOutcome per arrival (intent to treat: admission rejects,
    not_attempted and censored outcomes included)."""
    info_path = Path(block_dir) / "block.json"
    arm = json.loads(info_path.read_text(encoding="utf-8"))["spec"]["arm"] \
        if info_path.is_file() else "A0"
    arrived: Dict[str, Dict[str, Any]] = {}
    out = []
    for ev in _events(block_dir):
        if ev["type"] == "task_arrived":
            arrived[ev["task_id"]] = ev["payload"]
        elif ev["type"] == "task_closed":
            a, row, p = arrived[ev["task_id"]], catalog[ev["task_id"]], ev["payload"]
            out.append(TaskOutcome(
                arm=arm, seq_id=ev["seq_id"], task_id=ev["task_id"], split=row["split"],
                family_id=row["family_id"], source_group=row["source_group"],
                operation_id=row["operation_id"], outcome=p["outcome"], y=p["y"],
                c_ns=p["c_ns"], arrival_ns=a["arrival_ns"], deadline_ns=a["deadline_ns"],
                evidence_label="lean_session" if p["outcome"] in (
                    "timely_checked", "late_checked", "kernel_reject") else None,
                used_macro_ids=(), costs={}, phase=a["phase"], closed_ns=p["closed_ns"]))
    return out


def merged_clusters(catalog: Mapping[str, Mapping[str, Any]],
                    config: Mapping[str, Any]) -> Dict[str, str]:
    """task_id -> merged cluster (clusters/0.1.0): the source groups of one
    merge-table row form one cluster; a source group outside the table is
    its own cluster."""
    merge = config["metrics"]["clusters"]["merge"]
    of_group = {g: "+".join(row) for row in merge for g in row}
    return {t: of_group.get(r["source_group"], r["source_group"]) for t, r in catalog.items()}


def informative_clusters(catalog: Mapping[str, Mapping[str, Any]], config: Mapping[str, Any],
                         keys: Sequence[str], split: Optional[str] = None) -> int:
    clusters = merged_clusters(catalog, config)
    return len({clusters[k.split("|")[-1]] for k in keys
                if split is None or catalog[k.split("|")[-1]]["split"] == split})


def _nondiag(o: TaskOutcome) -> bool:
    return o.split != "diag_same_source"


def aa_floor(blocks: Mapping[BlockSpec, Sequence[TaskOutcome]]) -> Dict[str, Any]:
    """aa_floor/0.2.0: F = max over A0 and A1 of the number of non-diag keys
    whose Y differs between the fixed and the alt block of a sequence; the
    flipping keys are timing-ambiguous by observation."""
    by: Dict[Tuple[str, str, str], Dict[str, int]] = {}
    for spec, outs in blocks.items():
        if spec.arm in ("A0", "A1"):
            by[(spec.arm, spec.seq_id, spec.seed_set)] = {
                f"{o.seq_id}|{o.task_id}": o.y for o in outs if _nondiag(o)}
    per_arm: Dict[str, List[str]] = {"A0": [], "A1": []}
    for (arm, seq, ss), ys in by.items():
        if ss != "fixed" or (arm, seq, "alt") not in by:
            continue
        alt = by[(arm, seq, "alt")]
        per_arm[arm] += [k for k in sorted(ys) if k in alt and ys[k] != alt[k]]
    return {"rule": AA_RULE, "F": max(len(v) for v in per_arm.values()),
            "flipping_keys": sorted(set(per_arm["A0"]) | set(per_arm["A1"])),
            "per_arm": {a: len(v) for a, v in per_arm.items()}, "label": "measured"}


def decision_paths(block_dir: Path) -> Dict[Tuple[str, str], Tuple[Tuple[str, ...], ...]]:
    """(seq_id, task_id) -> the chosen actions of each attempt, in order."""
    paths: Dict[Tuple[str, str], Dict[str, List[str]]] = {}
    for d in read_jsonl(Path(block_dir) / "decisions.jsonl"):
        paths.setdefault((d["seq_id"], d["task_id"]), {}).setdefault(
            d["attempt_id"], []).append(d["chosen"])
    return {k: tuple(tuple(v[a]) for a in sorted(v, key=lambda a: int(a.rsplit(".a", 1)[1])))
            for k, v in paths.items()}


def _pred(prediction: Mapping[str, Any], arm: str, key: str, units: str) -> Optional[Fraction]:
    text = prediction.get("p_y", {}).get(f"primary|{units}|{arm}|{key}")
    return S.parse_fraction(text) if text is not None else None


def classify_pairs(x: str, y: str, blocks: Mapping[BlockSpec, Path],
                   prediction: Mapping[str, Any], *,
                   deadline_units: str = "4/1") -> Dict[str, Any]:
    """spread_rule/0.1.0 for the pair (x, y): a non-diag key is a confirmed
    difference iff the prediction calls it robust for both arms with
    different Y, both seed sets' live Y equal the prediction, and the two
    arms' decision paths differ; a difference with equal paths is
    queue-caused; live differences on robust-equal keys are prediction
    failures; differences on ambiguous keys are timing-decided."""
    robust = S.parse_fraction(prediction.get("robust", "19/20"))
    live: Dict[Tuple[str, str, str], int] = {}
    paths: Dict[Tuple[str, str, str], Any] = {}
    catalog_split: Dict[str, str] = {}
    for spec, bdir in blocks.items():
        if spec.arm not in (x, y):
            continue
        for ev in _events(bdir):
            if ev["type"] == "task_arrived":
                catalog_split[ev["task_id"]] = ev["payload"]["split"]
            if ev["type"] == "task_closed":
                live[(spec.arm, spec.seed_set, f"{ev['seq_id']}|{ev['task_id']}")] = \
                    ev["payload"]["y"]
        for (seq, task), path in decision_paths(bdir).items():
            paths[(spec.arm, spec.seed_set, f"{seq}|{task}")] = path
    out: Dict[str, List[str]] = {"confirmed": [], "queue_caused": [], "ambiguous": [],
                                 "prediction_failures": [], "unpredicted": []}
    keys = sorted({k for (_, _, k) in live})
    for key in keys:
        if catalog_split.get(key.split("|")[1]) == "diag_same_source":
            continue
        px, py = _pred(prediction, x, key, deadline_units), _pred(prediction, y, key,
                                                                  deadline_units)
        seeds = sorted({ss for (arm, ss, k) in live if k == key})
        ys = {(arm, ss): live.get((arm, ss, key)) for arm in (x, y) for ss in seeds}
        differs = any(ys.get((x, ss)) != ys.get((y, ss)) for ss in seeds)
        if px is None or py is None:
            if differs:
                out["unpredicted"].append(key)
            continue
        rob = all(p >= robust or p <= 1 - robust for p in (px, py))
        if not rob:
            if differs:
                out["ambiguous"].append(key)
            continue
        want = {x: 1 if px >= robust else 0, y: 1 if py >= robust else 0}
        if want[x] == want[y]:
            if differs:
                out["prediction_failures"].append(key)
            continue
        match = all(ys.get((arm, ss)) == want[arm] for arm in (x, y) for ss in seeds)
        if not match:
            out["prediction_failures"].append(key)
            continue
        same_path = all(paths.get((x, ss, key)) == paths.get((y, ss, key)) for ss in seeds)
        out["queue_caused" if same_path else "confirmed"].append(key)
    out_any: Dict[str, Any] = dict(out)
    out_any.update({"rule": SPREAD_RULE, "pair": [x, y], "spread": bool(out["confirmed"])})
    return out_any


def fixed_history_diagnosis(a2_blocks: Sequence[Path], *, config: Mapping[str, Any],
                            repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """T17 offline: every logged A2 decision's context is rebuilt from the
    logs and the fixed rules r1, r2 and r3 are run on it; each rule's choice
    is compared with A2's greedy choice (the most probable action of the
    logged table). Decisions whose drawn action is not the greedy one are
    counted as exploration draws."""
    from . import router as R
    from .livereplay import decision_contexts
    from .theorem import FixtureStore
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parent.parent
    menu = FixtureStore(root / config["fixtures_root"]).actions()
    feats = tuple(config["routers"]["bucket_features"])
    n = explore = 0
    agree = {rule: 0 for rule in R.FIXED_HISTORY_RULES}
    for bdir in a2_blocks:
        for d, ctx in decision_contexts(Path(bdir), repo_root=root):
            probs = {a: Fraction(p) for a, p in d["probabilities"].items()}
            if d["chosen"] == S.STOP_ACTION or not probs:
                continue
            greedy = min(probs, key=lambda a: (-probs[a], a))
            n += 1
            explore += d["chosen"] != greedy
            for rule in R.FIXED_HISTORY_RULES:
                agree[rule] += R.fixed_history_choice(rule, ctx, feats, menu) == greedy
    r3 = agree["r3_r2_w_ties"]
    return {"rule": FIXED_HISTORY_RULE, "status": "run", "decisions": n,
            "exploration_draws": explore, "agree": agree, "r3_reproduces": r3,
            "reproduces": r3 == n}


def learner_flag(t17: Mapping[str, Any], n_informative_clusters: int) -> str:
    if n_informative_clusters < 3:
        return "underpowered"
    if t17.get("reproduces", True):
        return "fixed_rule_reproduces"
    return "reportable"


def itt_counts(outcomes: Sequence[TaskOutcome], split: Optional[str] = None) -> Dict[str, Any]:
    rows = [o for o in outcomes if (split is None and _nondiag(o)) or o.split == split]
    counts: Dict[str, int] = {}
    for o in rows:
        counts[o.outcome] = counts.get(o.outcome, 0) + 1
    y = sum(o.y for o in rows)
    return {"arrivals": len(rows), "timely": y, "rate": f"{y}/{len(rows)}" if rows else None,
            "outcomes": counts}


def summarize_live(root: Path, out: Path, *, repo_root: Path) -> Dict[str, Any]:
    """The summary of a complete schedule: per arm and split the ITT counts
    (held-out first, diag never pooled), the spread classification of each
    contrast, the A/A floor, the fixed-history diagnosis, the learner flag,
    the banner, the wording lines and the "Not claimed" lines."""
    from .live import BlockSpec
    from .theorem import FixtureStore
    root, out = Path(root), Path(out)
    sched_path, session_path = root / "schedule.json", root / "session.json"
    if not sched_path.is_file() or not session_path.is_file():
        raise SummaryRefused("no schedule or session record")
    sched = json.loads(sched_path.read_text(encoding="utf-8"))
    session = json.loads(session_path.read_text(encoding="utf-8"))
    blocks: Dict[Any, Path] = {}
    digests = set()
    scorers: Dict[str, set] = {}
    for b in sched["blocks"]:
        spec = BlockSpec(**b)
        runs = session["blocks"].get(spec.key(), {}).get("runs", [])
        first = next((r for r in runs if r["status"] == "complete"), None)
        if first is None:
            raise SummaryRefused(f"block {spec.key()} has no complete run")
        bdir = root / "blocks" / first["dir"]
        man = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
        digests.add((man["config_digest"], man["tables"]["verdict_table"],
                     man["resource_budget"]["calibration_digest"]))
        scorers.setdefault(spec.model_role, set()).add((man["tables"]["w_table"],
                                                        man["model"]["record_digest"]))
        blocks[spec] = bdir
    if len(digests) != 1 or any(len(x) != 1 for x in scorers.values()):
        raise SummaryRefused("the blocks mix configs, tables, scorer records or calibrations")
    config = json.loads((next(iter(blocks.values())) / "config.json").read_text(encoding="utf-8"))
    store = FixtureStore(Path(repo_root) / config["fixtures_root"])
    catalog = {t.task_id: t.to_dict() for t in store.tasks()}
    outcomes = {spec: block_outcomes(b, catalog=catalog) for spec, b in blocks.items()}
    pred_path = root / "pilot" / "prediction.json"
    prediction = json.loads(pred_path.read_text(encoding="utf-8")) if pred_path.is_file() else {}
    arms = list(config["arms"])
    splits = [config["metrics"]["primary_split"], "train", None]
    table = {}
    for arm in arms:
        rows = [o for spec, outs in outcomes.items() if spec.arm == arm for o in outs]
        table[arm] = {str(sp or "non_diag"): itt_counts(rows, sp) for sp in splits}
        table[arm]["diag_same_source"] = itt_counts(rows, "diag_same_source")
    contrasts = {f"{x}-{y}": classify_pairs(x, y, blocks, prediction)
                 for x, y in config["metrics"]["contrasts"]}
    keys = [k for c in contrasts.values() for k in c["confirmed"]]
    t17 = fixed_history_diagnosis([b for s, b in blocks.items() if s.arm == "A2"],
                                  config=config, repo_root=repo_root)
    summary = {"banner": S.MEASURED_LIVE_BANNER, "blocks": len(blocks), "itt": table,
               "contrasts": contrasts, "aa_floor": aa_floor(outcomes), "t17": t17,
               "learner_flag": learner_flag(t17, informative_clusters(catalog, config, keys)),
               "wording": list(SUMMARY_LINES), "not_claimed": list(NOT_CLAIMED),
               "prediction_hash": prediction.get("hash"), "label": "measured"}
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "summary.json", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(json.loads(S.canonical_json(summary)), indent=1, sort_keys=True)
                 + "\n")
    with open(out / "summary.md", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(summary_markdown(summary))
    return summary


def summary_markdown(summary: Mapping[str, Any]) -> str:
    """The banner first, then the wording lines, the tables, the A/A floor
    with the learner flag and the fixed-history diagnosis; the "Not claimed"
    list closes the text."""
    lines = [f"# {summary['banner']}", ""]
    lines += [f"- {w}" for w in summary["wording"]] + [""]
    lines += ["| arm | split | arrivals | timely (measured) |", "|---|---|---|---|"]
    for arm, rows in summary["itt"].items():
        for split, r in rows.items():
            lines.append(f"| {arm} | {split} | {r['arrivals']} | {r['timely']} |")
    lines += ["", "| contrast | confirmed | queue-caused | timing-decided | prediction failures |",
              "|---|---|---|---|---|"]
    for name, c in summary["contrasts"].items():
        lines.append(f"| {name} | {len(c['confirmed'])} | {len(c['queue_caused'])} | "
                     f"{len(c['ambiguous'])} | {len(c['prediction_failures'])} |")
    aa = summary["aa_floor"]
    lines += ["", f"A/A floor F = {aa['F']} (rule {aa['rule']}); learner flag "
              f"{summary['learner_flag']}.", ""]
    t17 = summary["t17"]
    lines += [f"Fixed-history diagnosis (rule {t17['rule']}): the fixed rule r3_r2_w_ties gives "
              f"A2's greedy choice in {t17['r3_reproduces']} of the {t17['decisions']} logged A2 "
              "decisions that are not stops (measured).", ""]
    lines += ["Not claimed:"] + [f"- {w}" for w in summary["not_claimed"]] + [""]
    return "\n".join(lines)
