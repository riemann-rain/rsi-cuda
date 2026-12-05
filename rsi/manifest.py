"""Frozen run manifests: input digests, environment, seeds, budgets, action menu.

Depends on rsi.schema only (plus reading fixture/config files). No network, no
subprocess.

Invariants:
* every digest is SHA-256 over canonical bytes (sorted relative POSIX paths,
  file bytes as stored; text files are UTF-8, LF, no BOM);
* two manifests of one comparison differ only in run_id, arm and factors
  (``RunManifest.non_factor_diff`` must be empty);
* stage ``fixture_fake_clock`` uses evidence label ``sim_check`` and
  ``model = {"kind": "none", "sampling": null}``;
* manifests contain no host data (host facts go to host.json, never hashed).

Config digest: ``sha256_hex(load_config(path))``, i.e. the canonical JSON of
the parsed config, so whitespace and key order in the file do not matter.
Arrival manifest hash: ``sha256_hex`` of the parsed arrival manifest.
"""

from __future__ import annotations

import copy
import json
import os
import random
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .schema import (
    ALL_ARMS,
    IMPLEMENTED_ARMS,
    IMPLEMENTED_STAGES,
    MANIFEST_KEYS,
    PHYSICAL_STAGE,
    RESERVED_ARMS,
    SCHEMA_VERSION,
    SPLITS,
    RunManifest,
    SchemaError,
    TaskArrival,
    canonical_json,
    check_id,
    sha256_bytes,
    sha256_hex,
)


class ManifestError(SchemaError):
    """A manifest or config is invalid, or a recomputed digest does not match."""


# ---------------------------------------------------------------- constants
ARRIVALS_SCHEMA_VERSION = SCHEMA_VERSION
# Stage-1 simulated semantics version; part of the environment fingerprint.
# A config may override it with verification.sim_semantics_version (T01 uses
# a changed value to produce a second environment).
SIM_SEMANTICS_VERSION = "0.1.0"
# Must equal rsi.verifier.ALLOWED_AXIOMS (checked by tests/test_manifest.py);
# duplicated here because this module depends on rsi.schema only.
SIM_ALLOWED_AXIOMS: Tuple[str, ...] = ("propext", "Classical.choice", "Quot.sound")
COMMON_LEAN_PATH = "lean/RsiLean/Common.lean"          # relative to fixtures_root
ACTIONS_PATH = "actions.json"                           # relative to fixtures_root
CATALOG_PATH = "catalog.json"                           # relative to fixtures_root
# Entries of fixtures/ covered by fixtures_digest. fixtures/expected/ is left
# out on purpose: contrast_fixtures.json records the fixtures digest itself.
FIXTURE_DIGEST_ENTRIES: Tuple[str, ...] = (
    "actions.json", "catalog.json", "hidden", "lean", "sim", "tasks",
)
DIGEST_EXCLUDE_NAMES: Tuple[str, ...] = (".gitkeep",)
# Declared verifier limits used in resource_budget when the config has no
# lean.limits section (same values as configs/lean_toolchain.example.json).
DEFAULT_VERIFIER_LIMITS: Dict[str, int] = {
    "timeout_ns": 60_000_000_000,
    "memory_bytes": 4_294_967_296,
    "output_bytes": 1_048_576,
}

REQUIRED_CONFIG_KEYS: Tuple[str, ...] = (
    "schema_version", "stage", "fixtures_root", "arrivals_path", "sequences",
    "seed_sets", "budget", "concurrency", "admission", "costs", "verification",
    "routers",
)
OPTIONAL_CONFIG_KEYS: Tuple[str, ...] = ("proposer", "macro_gate", "metrics", "lean")
KNOWN_CONFIG_KEYS: Tuple[str, ...] = REQUIRED_CONFIG_KEYS + OPTIONAL_CONFIG_KEYS
SEED_KEYS: Tuple[str, ...] = ("router", "sim", "bootstrap")
BUDGET_INT_KEYS: Tuple[str, ...] = (
    "deadline_ns", "late_grace_ns", "max_attempts_per_task", "max_decisions_per_attempt",
)


# ---------------------------------------------------------------- small helpers
def _reject_floats(obj: Any) -> None:
    canonical_json(obj)  # raises SchemaError on any float


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _read_json(path: Path, what: str) -> Any:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise ManifestError(f"cannot read {what} {Path(path).name}: {exc.strerror}") from None
    if data.startswith(b"\xef\xbb\xbf"):
        raise ManifestError(f"{what} {Path(path).name} starts with a BOM")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"{what} {Path(path).name} is not valid UTF-8 JSON: {exc}") from None


def _write_text_lf(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _relpath_under(repo_root: Path, rel: str, what: str) -> Path:
    """Resolve a repository-relative POSIX path; refuse absolute paths and '..'."""
    if not isinstance(rel, str) or not rel:
        raise ManifestError(f"{what} must be a non-empty relative path")
    p = Path(rel)
    if p.is_absolute() or rel.startswith(("/", "\\")) or ".." in p.parts or ":" in rel:
        raise ManifestError(f"{what} must be repository-relative without '..'")
    return Path(repo_root) / p


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- config
def _check_config(cfg: Mapping[str, Any]) -> None:
    if not isinstance(cfg, Mapping):
        raise ManifestError("config must be a JSON object")
    unknown = sorted(set(cfg) - set(KNOWN_CONFIG_KEYS))
    if unknown:
        raise ManifestError(f"config has unknown top-level keys {unknown}")
    missing = [k for k in REQUIRED_CONFIG_KEYS if k not in cfg]
    if missing:
        raise ManifestError(f"config misses keys {missing}")
    try:
        _reject_floats(cfg)
    except SchemaError as exc:
        raise ManifestError(f"config: {exc}") from None
    if cfg["schema_version"] != SCHEMA_VERSION:
        raise ManifestError(f"config schema_version must be {SCHEMA_VERSION}")
    if cfg["stage"] not in IMPLEMENTED_STAGES:
        raise ManifestError(f"stage {cfg['stage']!r} is not implemented in this build")
    for k in ("fixtures_root", "arrivals_path"):
        _relpath_under(Path("."), cfg[k], k)

    seqs = cfg["sequences"]
    if not isinstance(seqs, Mapping):
        raise ManifestError("sequences must be an object")
    ids = seqs.get("ids")
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise ManifestError("sequences.ids must be a non-empty list of unique ids")
    for s in ids:
        try:
            check_id(s, "sequences.ids[]")
        except SchemaError as exc:
            raise ManifestError(str(exc)) from None
    for k in ("arrival_seed", "gap_ns", "gap_spread", "phase_gap_ns"):
        if not _is_int(seqs.get(k)) or seqs[k] < 0:
            raise ManifestError(f"sequences.{k} must be a non-negative int")
    if seqs["gap_ns"] < 1:
        raise ManifestError("sequences.gap_ns must be positive")

    seed_sets = cfg["seed_sets"]
    if not isinstance(seed_sets, Mapping) or not seed_sets:
        raise ManifestError("seed_sets must be a non-empty object")
    for name, seeds in seed_sets.items():
        try:
            check_id(name, "seed set name")
        except SchemaError as exc:
            raise ManifestError(str(exc)) from None
        if not isinstance(seeds, Mapping) or sorted(seeds) != sorted(SEED_KEYS):
            raise ManifestError(f"seed_sets.{name} must have exactly {list(SEED_KEYS)}")
        for k, v in seeds.items():
            if not _is_int(v) or v < 0:
                raise ManifestError(f"seed_sets.{name}.{k} must be a non-negative int")

    budget = cfg["budget"]
    if not isinstance(budget, Mapping):
        raise ManifestError("budget must be an object")
    for k in BUDGET_INT_KEYS:
        if not _is_int(budget.get(k)) or budget[k] < 0:
            raise ManifestError(f"budget.{k} must be a non-negative int")
    if budget["deadline_ns"] < 1:
        raise ManifestError("budget.deadline_ns must be positive")
    for k, v in budget.items():
        if v is None and k == "cancel_after_ns":
            continue
        if not _is_int(v) or v < 0:
            raise ManifestError(f"budget.{k} must be a non-negative int")

    conc = cfg["concurrency"]
    if not isinstance(conc, Mapping) or not conc:
        raise ManifestError("concurrency must be a non-empty object")
    for k, v in conc.items():
        if not _is_int(v) or v < 1:
            raise ManifestError(f"concurrency.{k} must be a positive int")

    def _ints(obj: Any, where: str) -> None:
        if isinstance(obj, Mapping):
            for k, v in obj.items():
                _ints(v, f"{where}.{k}")
        elif not _is_int(obj) or obj < 0:
            raise ManifestError(f"{where} must be a non-negative int")

    if not isinstance(cfg["costs"], Mapping):
        raise ManifestError("costs must be an object")
    _ints(cfg["costs"], "costs")

    ver = cfg["verification"]
    if not isinstance(ver, Mapping):
        raise ManifestError("verification must be an object")
    if cfg["stage"] == "fixture_fake_clock" and ver.get("evidence_label") != "sim_check":
        raise ManifestError("stage fixture_fake_clock uses verification.evidence_label sim_check")
    if "sim_semantics_version" in ver and not isinstance(ver["sim_semantics_version"], str):
        raise ManifestError("verification.sim_semantics_version must be a string")

    lean = cfg.get("lean", {"enabled": False})
    if not isinstance(lean, Mapping):
        raise ManifestError("lean must be an object")
    if cfg["stage"] == "fixture_fake_clock" and lean.get("enabled", False) is not False:
        raise ManifestError("stage fixture_fake_clock runs with lean.enabled false")
    for k in ("routers", "admission"):
        if not isinstance(cfg[k], Mapping):
            raise ManifestError(f"{k} must be an object")


def load_config(path: Path) -> Dict[str, Any]:
    """Read a stage config (configs/*.json), validate known keys, return a dict.

    Rejects unknown top-level keys, float values in identity-bearing sections
    (``costs``, ``budget``, ``seeds``), and stages outside IMPLEMENTED_STAGES.
    (This build rejects floats anywhere in the config: the config digest is a
    canonical hash and fractions are written as "n/d" strings.)
    """
    cfg = _read_json(Path(path), "config")
    _check_config(cfg)
    return copy.deepcopy(cfg)


def config_digest(config: Mapping[str, Any]) -> str:
    """Digest of a loaded config (canonical JSON; independent of file formatting)."""
    return sha256_hex(config)


def derive_seed(base: int, *labels: Any) -> int:
    """Deterministic 63-bit seed: int(sha256(canonical([base, *labels]))[:16], 16) >> 1."""
    if not _is_int(base):
        raise ManifestError(f"seed base must be an int, got {base!r}")
    return int(sha256_hex([base, *labels])[:16], 16) >> 1


# ---------------------------------------------------------------- tree digests
def _tree_pairs(root: Path, include_suffixes: Sequence[str], exclude_dirs: Sequence[str],
                exclude_names: Sequence[str]) -> List[List[str]]:
    root = Path(root)
    pairs: List[List[str]] = []
    if not root.exists():
        return pairs
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in exclude_dirs)
        for d in dirnames:
            if os.path.islink(os.path.join(dirpath, d)):
                raise ManifestError("symbolic links are not allowed in digested trees")
        for name in sorted(filenames):
            if name in exclude_names:
                continue
            if include_suffixes and not any(name.endswith(s) for s in include_suffixes):
                continue
            full = Path(dirpath) / name
            if full.is_symlink():
                raise ManifestError("symbolic links are not allowed in digested trees")
            rel = full.relative_to(root).as_posix()
            pairs.append([rel, sha256_bytes(full.read_bytes())])
    pairs.sort(key=lambda p: p[0])
    return pairs


def tree_digest(root: Path, *, include_suffixes: Sequence[str] = (),
                exclude_dirs: Sequence[str] = ("__pycache__",)) -> str:
    """SHA-256 over sorted (relative POSIX path, sha256(bytes)) pairs under root.

    ``.gitkeep`` placeholder files are skipped. A missing root digests as the
    empty list."""
    return sha256_hex(_tree_pairs(Path(root), tuple(include_suffixes), tuple(exclude_dirs),
                                  DIGEST_EXCLUDE_NAMES))


def code_digest(package_dir: Path) -> str:
    """tree_digest of the rsi/ package restricted to .py files."""
    return tree_digest(Path(package_dir), include_suffixes=(".py",))


def fixtures_digest(fixtures_dir: Path) -> str:
    """tree_digest of fixtures/ (tasks, hidden, sim, lean, actions.json, catalog.json).

    Paths are relative to fixtures_dir; fixtures/expected, README.md and the
    generator are not covered."""
    root = Path(fixtures_dir)
    pairs: List[List[str]] = []
    for entry in FIXTURE_DIGEST_ENTRIES:
        p = root / entry
        if p.is_symlink():
            raise ManifestError("symbolic links are not allowed in digested trees")
        if p.is_file():
            pairs.append([entry, sha256_bytes(p.read_bytes())])
        elif p.is_dir():
            for rel, h in _tree_pairs(p, (), ("__pycache__",), DIGEST_EXCLUDE_NAMES):
                pairs.append([f"{entry}/{rel}", h])
    pairs.sort(key=lambda q: q[0])
    return sha256_hex(pairs)


# ---------------------------------------------------------------- catalog / arrivals
_SPLIT_FIELDS = ("task_id", "split", "source_group", "template_group", "family_id",
                 "operation_id", "variant_group")


def _catalog_rows(catalog: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    if isinstance(catalog, Mapping) and "tasks" in catalog:
        catalog = catalog["tasks"]
    if not isinstance(catalog, (list, tuple)):
        raise ManifestError("catalog must be a list of task entries")
    seen = set()
    for row in catalog:
        if not isinstance(row, Mapping):
            raise ManifestError("catalog entries must be objects")
        missing = [k for k in _SPLIT_FIELDS if k not in row]
        if missing:
            raise ManifestError(f"catalog entry misses {missing}")
        if row["split"] not in SPLITS:
            raise ManifestError(f"catalog task {row['task_id']!r}: unknown split {row['split']!r}")
        if row["task_id"] in seen:
            raise ManifestError(f"catalog lists task {row['task_id']!r} twice")
        seen.add(row["task_id"])
    return list(catalog)


def family_split_hash(catalog: Sequence[Mapping[str, Any]]) -> str:
    """sha256_hex of [(task_id, split, source_group, template_group, family_id,
    operation_id, variant_group)] sorted by task_id. Frozen before any run."""
    rows = [[row[k] for k in _SPLIT_FIELDS] for row in _catalog_rows(catalog)]
    rows.sort(key=lambda r: r[0])
    return sha256_hex(rows)


def _phase_arrivals(seq_id: str, task_ids: List[str], phase: str, rng: random.Random,
                    start_ns: int, gap_ns: int, gap_spread: int,
                    deadline_ns: int) -> List[Dict[str, Any]]:
    order = sorted(task_ids)
    rng.shuffle(order)
    out: List[Dict[str, Any]] = []
    t = start_ns
    for i, task_id in enumerate(order):
        if i > 0:
            t += gap_ns * (1 + rng.randint(0, gap_spread))
        out.append(TaskArrival(seq_id=seq_id, task_id=task_id, phase=phase, arrival_ns=t,
                               deadline_ns=t + deadline_ns).to_dict())
    return out


def build_arrivals(config: Mapping[str, Any], catalog: Sequence[Mapping[str, Any]],
                   seed: int) -> Dict[str, Any]:
    """Build the arrival manifest for config['sequences'].

    Per sequence: train-phase tasks in an order shuffled by
    random.Random(derive_seed(seed, seq_id, "train")), integer gaps
    ``gap_ns * (1 + r)`` with r in [0, gap_spread]; then ``phase_gap_ns``; then
    eval-phase tasks (heldout + diag_same_source) likewise. deadline_ns =
    arrival_ns + budget.deadline_ns. Dev tasks never arrive. Returns
    {"schema_version", "sequences": [{"seq_id", "arrivals": [TaskArrival dicts]}]}.

    Details fixed here: tasks are sorted by task_id before the shuffle; the
    eval phase uses random.Random(derive_seed(seed, seq_id, "eval")); the
    first eval arrival is the last train arrival plus phase_gap_ns.
    """
    rows = _catalog_rows(catalog)
    seqs = config["sequences"]
    deadline = config["budget"]["deadline_ns"]
    train = [r["task_id"] for r in rows if r["split"] == "train"]
    evals = [r["task_id"] for r in rows if r["split"] in ("heldout", "diag_same_source")]
    if not train or not evals:
        raise ManifestError("arrivals need at least one train and one eval-phase task")
    out_seqs = []
    for seq_id in seqs["ids"]:
        rng_t = random.Random(derive_seed(seed, seq_id, "train"))
        tr = _phase_arrivals(seq_id, train, "train", rng_t, 0, seqs["gap_ns"],
                             seqs["gap_spread"], deadline)
        start_eval = tr[-1]["arrival_ns"] + seqs["phase_gap_ns"]
        rng_e = random.Random(derive_seed(seed, seq_id, "eval"))
        ev = _phase_arrivals(seq_id, evals, "eval", rng_e, start_eval, seqs["gap_ns"],
                             seqs["gap_spread"], deadline)
        out_seqs.append({"seq_id": seq_id, "arrivals": tr + ev})
    return {"schema_version": ARRIVALS_SCHEMA_VERSION, "sequences": out_seqs}


def arrival_manifest_hash(arrivals: Mapping[str, Any]) -> str:
    """sha256_hex of the parsed arrival manifest (formatting-independent)."""
    return sha256_hex(arrivals)


def _validate_arrivals(raw: Any) -> Dict[str, List[TaskArrival]]:
    if not isinstance(raw, Mapping) or sorted(raw) != ["schema_version", "sequences"]:
        raise ManifestError("arrival manifest must have exactly schema_version and sequences")
    if raw["schema_version"] != ARRIVALS_SCHEMA_VERSION:
        raise ManifestError("arrival manifest has a different schema_version")
    try:
        _reject_floats(raw)
    except SchemaError as exc:
        raise ManifestError(f"arrival manifest: {exc}") from None
    out: Dict[str, List[TaskArrival]] = {}
    for seq in raw["sequences"]:
        seq_id = seq.get("seq_id")
        if seq_id in out:
            raise ManifestError(f"arrival manifest lists sequence {seq_id!r} twice")
        arrs = []
        seen = set()
        for a in seq.get("arrivals", []):
            try:
                ta = TaskArrival.from_dict(a)
            except SchemaError as exc:
                raise ManifestError(f"arrival manifest: {exc}") from None
            if ta.seq_id != seq_id:
                raise ManifestError(f"arrival of {ta.task_id} filed under the wrong sequence")
            if ta.task_id in seen:
                raise ManifestError(f"task {ta.task_id} arrives twice in {seq_id}")
            seen.add(ta.task_id)
            arrs.append(ta)
        # train phase strictly before eval phase
        last_train = max((a.arrival_ns for a in arrs if a.phase == "train"), default=-1)
        first_eval = min((a.arrival_ns for a in arrs if a.phase == "eval"), default=None)
        if first_eval is not None and first_eval <= last_train:
            raise ManifestError(f"{seq_id}: eval arrivals must follow all train arrivals")
        arrs.sort(key=lambda a: (a.arrival_ns, a.task_id))
        out[seq_id] = arrs
    return out


def load_arrivals(path: Path) -> Dict[str, List[TaskArrival]]:
    """Read a frozen arrival manifest; returns seq_id -> arrivals sorted by
    (arrival_ns, task_id)."""
    return _validate_arrivals(_read_json(Path(path), "arrival manifest"))


def write_arrivals(path: Path, arrivals: Mapping[str, Any], *, overwrite: bool = False) -> Path:
    """Write an arrival manifest (indented JSON, LF). Refuses to replace a
    different existing file unless overwrite is true."""
    _validate_arrivals(arrivals)
    path = Path(path)
    text = json.dumps(arrivals, indent=2, ensure_ascii=False) + "\n"
    if path.exists():
        if path.read_bytes() == text.encode("utf-8"):
            return path
        if not overwrite:
            raise ManifestError(f"{path.name} exists with different content (frozen)")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_text_lf(path, text)
    return path


def generate_arrivals(config_path: Path, repo_root: Path, *, overwrite: bool = False) -> Path:
    """Generate the committed arrival manifest at config['arrivals_path'] from
    fixtures/catalog.json and sequences.arrival_seed (run once, then frozen)."""
    config = load_config(Path(config_path))
    catalog = load_catalog(config, Path(repo_root))
    arrivals = build_arrivals(config, catalog, config["sequences"]["arrival_seed"])
    target = _relpath_under(Path(repo_root), config["arrivals_path"], "arrivals_path")
    return write_arrivals(target, arrivals, overwrite=overwrite)


def load_catalog(config: Mapping[str, Any], repo_root: Path) -> List[Dict[str, Any]]:
    root = _relpath_under(Path(repo_root), config["fixtures_root"], "fixtures_root")
    return _catalog_rows(_read_json(root / CATALOG_PATH, "catalog"))


def load_actions(config: Mapping[str, Any], repo_root: Path) -> Any:
    root = _relpath_under(Path(repo_root), config["fixtures_root"], "fixtures_root")
    return _read_json(root / ACTIONS_PATH, "action menu")


def action_ids(actions: Any) -> Tuple[str, ...]:
    """Action ids in file order from actions.json (a list of action objects or
    an object with an "actions" list)."""
    items = actions.get("actions") if isinstance(actions, Mapping) else actions
    if not isinstance(items, list) or not items:
        raise ManifestError("actions.json must list at least one action")
    ids = []
    for a in items:
        if not isinstance(a, Mapping) or not isinstance(a.get("action_id"), str):
            raise ManifestError("every action needs a string action_id")
        ids.append(a["action_id"])
    if len(set(ids)) != len(ids):
        raise ManifestError("duplicate action_id in actions.json")
    return tuple(ids)


# ---------------------------------------------------------------- library / rules / env
def library_snapshot_hash(actions: Mapping[str, Any], macros: Sequence[Mapping[str, Any]] = ()) -> str:
    """Digest of the base action menu (actions.json content) plus initial macros (empty)."""
    return sha256_hex({"actions": actions, "macros": list(macros)})


def rule_digests(config: Mapping[str, Any]) -> Dict[str, str]:
    """Digest per rule section: admission, A0, A1, A2, A3, macro_gate, costs.
    All arms' digests are present in every manifest so pairs compare equal."""
    routers = config.get("routers", {})
    common = {"bucket_features": routers.get("bucket_features")}
    budget = config.get("budget", {})
    parts = {
        "admission": {"admission": config.get("admission"), "budget": budget},
        "A0": {"rule": "A0", "common": common, "settings": routers.get("A0")},
        "A1": {"rule": "A1", "common": common, "settings": routers.get("A1")},
        "A2": {"rule": "A2", "common": common, "settings": routers.get("A2")},
        "A3": {"rule": "A3", "common": common, "settings": routers.get("A3"),
               "selector": routers.get("A2"), "proposer": config.get("proposer")},
        "macro_gate": {"macro_gate": config.get("macro_gate"), "proposer": config.get("proposer")},
        "costs": {"costs": config.get("costs"), "concurrency": config.get("concurrency"),
                  "verification": config.get("verification")},
    }
    return {k: sha256_hex(v) for k, v in parts.items()}


def sim_env_descriptor(config: Mapping[str, Any], *,
                       repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """Stage-1 environment descriptor: {"kind": "simulated", "sim_semantics_version",
    "actions_digest", "common_lean_digest", "allowed_axioms"}.

    ``repo_root`` defaults to the repository that contains this package; the
    digests are SHA-256 of fixtures/actions.json and
    fixtures/lean/RsiLean/Common.lean as stored (missing files are an error)."""
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    fx = _relpath_under(root, config["fixtures_root"], "fixtures_root")
    digests = {}
    for key, rel in (("actions_digest", ACTIONS_PATH), ("common_lean_digest", COMMON_LEAN_PATH)):
        p = fx / rel
        if not p.is_file():
            raise ManifestError(f"missing fixture file {config['fixtures_root']}/{rel}")
        digests[key] = sha256_bytes(p.read_bytes())
    version = config.get("verification", {}).get("sim_semantics_version", SIM_SEMANTICS_VERSION)
    return {
        "kind": "simulated",
        "sim_semantics_version": version,
        "actions_digest": digests["actions_digest"],
        "common_lean_digest": digests["common_lean_digest"],
        "allowed_axioms": list(SIM_ALLOWED_AXIOMS),
    }


def env_fingerprint(descriptor: Mapping[str, Any]) -> str:
    """sha256_hex of an environment descriptor (stage 1: sim_env_descriptor)."""
    return sha256_hex(descriptor)


def toolchain_digest(config: Mapping[str, Any], *, repo_root: Optional[Path] = None,
                     toolchain_record: Optional[Mapping[str, Any]] = None) -> str:
    """Stage 1: digest of the simulated descriptor. Stage 2: digest of the pinned
    Lean toolchain record (verifier.LeanToolchain.to_record()).

    Stage 1 digests {"toolchain": "simulated", "descriptor": ...} so the value
    is distinct from env_fingerprint. Pass ``toolchain_record`` (a record
    without local paths) for a pinned Lean toolchain."""
    if toolchain_record is not None:
        return sha256_hex({"toolchain": "lean", "record": dict(toolchain_record)})
    if config.get("lean", {}).get("enabled", False):
        raise ManifestError("lean.enabled requires the pinned toolchain record")
    return sha256_hex({"toolchain": "simulated",
                       "descriptor": sim_env_descriptor(config, repo_root=repo_root)})


def make_run_id(arm: str, seed_set: str, config_digest: str) -> str:
    """'<arm>-<seed_set>-<config_digest[:12]>'; deterministic, no time and no
    repeat index (repeats are the same logical run; their directories are
    runs/<run_id>-r<repeat>/)."""
    if arm not in ALL_ARMS:
        raise ManifestError(f"unknown arm {arm!r}")
    try:
        check_id(seed_set, "seed_set")
    except SchemaError as exc:
        raise ManifestError(str(exc)) from None
    if not isinstance(config_digest, str) or len(config_digest) != 64 or \
            any(c not in "0123456789abcdef" for c in config_digest):
        raise ManifestError("config_digest must be 64 lowercase hex characters")
    return f"{arm}-{seed_set}-{config_digest[:12]}"


def run_dir_name(run_id: str, repeat_index: int) -> str:
    """Directory name of one repeat: '<run_id>-r<repeat>'."""
    if not _is_int(repeat_index) or repeat_index < 0:
        raise ManifestError("repeat_index must be a non-negative int")
    return f"{run_id}-r{repeat_index}"


# ---------------------------------------------------------------- manifest
def _resource_budget(config: Mapping[str, Any]) -> Dict[str, int]:
    b = config["budget"]
    limits = dict(DEFAULT_VERIFIER_LIMITS)
    limits.update(config.get("lean", {}).get("limits", {}) or {})
    out = {
        "deadline_ns": b["deadline_ns"],
        "late_grace_ns": b["late_grace_ns"],
        "max_attempts_per_task": b["max_attempts_per_task"],
        "max_decisions_per_attempt": b["max_decisions_per_attempt"],
        "verifier_timeout_ns": limits["timeout_ns"],
        "verifier_memory_bytes": limits["memory_bytes"],
        "verifier_output_bytes": limits["output_bytes"],
    }
    for k in ("horizon_after_last_deadline_ns", "cancel_after_ns"):
        if b.get(k) is not None:
            out[k] = b[k]
    return out


def build_manifest(config: Mapping[str, Any], arm: str, *, repo_root: Path,
                   seed_set: str, repeat_index: int = 0) -> RunManifest:
    """Assemble and validate the RunManifest for one arm run.

    Reserved arms (A4, B0, B1, M0, M1) raise NotImplementedError (extension
    points for later work). ``repeat_index`` does not enter the manifest."""
    _check_config(config)
    if arm in RESERVED_ARMS:
        raise NotImplementedError(f"arm {arm} is an extension point reserved for a later stage")
    if arm not in IMPLEMENTED_ARMS:
        raise ManifestError(f"unknown arm {arm!r}")
    if seed_set not in config["seed_sets"]:
        raise ManifestError(f"unknown seed set {seed_set!r}")
    run_dir_name("x", repeat_index)  # validates repeat_index
    repo_root = Path(repo_root)
    fx_root = _relpath_under(repo_root, config["fixtures_root"], "fixtures_root")
    arr_path = _relpath_under(repo_root, config["arrivals_path"], "arrivals_path")

    raw_arrivals = _read_json(arr_path, "arrival manifest")
    parsed = _validate_arrivals(raw_arrivals)
    if list(parsed) != list(config["sequences"]["ids"]):
        raise ManifestError("arrival manifest sequences differ from config sequences.ids")
    catalog = load_catalog(config, repo_root)
    actions = load_actions(config, repo_root)
    menu = action_ids(actions)
    cdig = config_digest(config)
    descriptor = sim_env_descriptor(config, repo_root=repo_root)
    seeds = dict(config["seed_sets"][seed_set])
    seeds["arrivals"] = config["sequences"]["arrival_seed"]
    conc = dict(config["concurrency"])
    data = {
        "schema_version": SCHEMA_VERSION,
        "run_id": make_run_id(arm, seed_set, cdig),
        "stage": config["stage"],
        "arm": arm,
        "sequence_ids": list(config["sequences"]["ids"]),
        "seeds": seeds,
        "arrival_manifest_hash": arrival_manifest_hash(raw_arrivals),
        "family_split_hash": family_split_hash(catalog),
        "toolchain_digest": toolchain_digest(config, repo_root=repo_root),
        "library_snapshot_hash": library_snapshot_hash(actions),
        "verification_scope": {
            "evidence_label": config["verification"]["evidence_label"],
            "simulated": True,
            "recheck": "fresh_in_process_instance",
            "lean": "not_run",
        },
        "device_inventory": {
            "kind": "declared", "gpu": "none",
            "prover_slots": conc.get("prover_slots", 1),
            "verifier_slots": conc.get("verifier_slots", 1),
        },
        "resource_budget": _resource_budget(config),
        "rule_digests": rule_digests(config),
        "code_digest": code_digest(repo_root / "rsi"),
        "fixtures_digest": fixtures_digest(fx_root),
        "config_digest": cdig,
        "env_fingerprint": env_fingerprint(descriptor),
        "action_menu": list(menu),
        "model": {"kind": "none", "sampling": None, "note": "stage 1 has no language model"},
        "concurrency": conc,
        "factors": {"arm": arm},
    }
    missing = [k for k in MANIFEST_KEYS if k not in data]
    if missing:  # pragma: no cover - guarded by construction
        raise ManifestError(f"manifest misses contract keys {missing}")
    try:
        return RunManifest.from_dict(data)
    except SchemaError as exc:
        raise ManifestError(f"manifest invalid: {exc}") from None


def manifest_text(manifest: RunManifest) -> str:
    return canonical_json(manifest.to_dict()) + "\n"


def write_manifest(run_dir: Path, manifest: RunManifest) -> Path:
    """Write manifest.json (canonical JSON + LF). Refuses to overwrite a different one."""
    manifest.validate()
    path = Path(run_dir) / "manifest.json"
    text = manifest_text(manifest)
    if path.exists():
        if path.read_bytes() == text.encode("utf-8"):
            return path
        raise ManifestError("manifest.json exists with different content; manifests are frozen")
    if not Path(run_dir).is_dir():
        raise ManifestError("run directory does not exist")
    _write_text_lf(path, text)
    return path


def read_manifest(path: Path) -> RunManifest:
    data = _read_json(Path(path), "manifest")
    try:
        return RunManifest.from_dict(data)
    except SchemaError as exc:
        raise ManifestError(f"manifest invalid: {exc}") from None


def find_config(repo_root: Path, digest: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    """Find the config under configs/ (top level) whose config_digest equals digest."""
    cfg_dir = Path(repo_root) / "configs"
    if not cfg_dir.is_dir():
        return None, None
    for p in sorted(cfg_dir.glob("*.json")):
        try:
            cfg = load_config(p)
        except ManifestError:
            continue
        if config_digest(cfg) == digest:
            return p, cfg
    return None, None


def validate_manifest_file(path: Path, *, repo_root: Path,
                           config_path: Optional[Path] = None) -> List[str]:
    """Entry point ``validate-manifest``: schema check plus recomputation of every
    digest (code, fixtures, config, arrivals, split, library, toolchain, env,
    rules). Returns a list of problems; empty means valid.

    The config is ``config_path`` when given, otherwise the file under
    configs/ whose digest equals the manifest's config_digest. The seed set is
    the one whose seeds equal the manifest's seeds."""
    problems: List[str] = []
    try:
        man = read_manifest(Path(path))
    except ManifestError as exc:
        return [f"schema: {exc}"]
    raw = _read_json(Path(path), "manifest")
    missing = [k for k in MANIFEST_KEYS if k not in raw]
    if missing:
        problems.append(f"contract manifest keys missing: {missing}")
    if Path(path).read_bytes() != manifest_text(man).encode("utf-8"):
        problems.append("manifest.json is not canonical JSON + LF")
    if man.model.get("kind") != "none":
        problems.append("stage fixture_fake_clock requires model.kind none")
    if man.verification_scope.get("simulated") is not True:
        problems.append("verification_scope.simulated must be true in stage fixture_fake_clock")

    if config_path is not None:
        try:
            config = load_config(Path(config_path))
        except ManifestError as exc:
            return problems + [f"config: {exc}"]
        if config_digest(config) != man.config_digest:
            problems.append("config_digest: recorded value differs from the given config")
    else:
        _, config = find_config(Path(repo_root), man.config_digest)
        if config is None:
            return problems + ["config_digest: no config under configs/ has this digest"]

    seed_set = None
    for name, seeds in config["seed_sets"].items():
        expect = dict(seeds)
        expect["arrivals"] = config["sequences"]["arrival_seed"]
        if expect == man.seeds:
            seed_set = name
            break
    if seed_set is None:
        return problems + ["seeds: no seed set of the config matches the manifest seeds"]
    if man.arm in RESERVED_ARMS or man.arm not in IMPLEMENTED_ARMS:
        return problems + [f"arm: {man.arm} is not implemented in this build"]
    try:
        expected = build_manifest(config, man.arm, repo_root=Path(repo_root), seed_set=seed_set)
    except (ManifestError, SchemaError) as exc:
        return problems + [f"recompute: {exc}"]
    exp, got = expected.to_dict(), man.to_dict()
    for key in sorted(set(exp) | set(got)):
        if exp.get(key) != got.get(key):
            if isinstance(exp.get(key), dict) and isinstance(got.get(key), dict):
                sub = sorted(k for k in set(exp[key]) | set(got[key])
                             if exp[key].get(k) != got[key].get(k))
                problems.append(f"{key}: recorded value differs from recomputation in {sub}")
            else:
                problems.append(f"{key}: recorded value differs from recomputation")
    # the committed arrival manifest must equal its regeneration from the catalog
    try:
        catalog = load_catalog(config, Path(repo_root))
        regen = build_arrivals(config, catalog, config["sequences"]["arrival_seed"])
        if arrival_manifest_hash(regen) != man.arrival_manifest_hash:
            problems.append("arrival_manifest_hash: committed arrivals differ from regeneration")
    except ManifestError as exc:
        problems.append(f"arrivals: {exc}")
    return problems


def compare_pair(a: RunManifest, b: RunManifest) -> Tuple[str, ...]:
    """Non-factor differences between two manifests (must be empty for a contrast)."""
    return a.non_factor_diff(b)


# ---------------------------------------------------------------- stage physical_factorial
def physical_run_id(logic_arm: str, seed_set: str, effective_digest: str, cell: str) -> str:
    """'<logic arm>-<seed set>-<12 hex of the effective digest>-<cell>'. The
    effective digest covers the committed config, the model record, the
    backend kind and the device class, so two different executions never
    share a run id. No session index enters it."""
    try:
        check_id(cell, "cell")
    except SchemaError as exc:
        raise ManifestError(str(exc)) from None
    return make_run_id(logic_arm, seed_set, effective_digest) + "-" + cell


def physical_rule_digests(config: Mapping[str, Any], logic_rule_digests: Mapping[str, str], *,
                          preamble_sha256: str) -> Dict[str, str]:
    """The rule digests of the replayed logic run plus one per rule section
    of a physical config: prompt_template (with the hash of the rendered
    preamble), scoring_rule, layouts (the cells of both regimes and the
    layout table), schedule, pace, analysis, execution. The same in every
    cell of a session."""
    from .resource import LAYOUT_SWITCHES, LAYOUT_TABLE
    work = config["workload"]
    parts = {
        "prompt_template": {"prompt_template": work["prompt_template"],
                            "preamble_sha256": preamble_sha256},
        "scoring_rule": {"scoring_rule": work["scoring_rule"]},
        "layouts": {"cells": config["cells"], "switches": LAYOUT_SWITCHES,
                    "table": LAYOUT_TABLE},
        "schedule": config["schedule"], "pace": config["pace"],
        "analysis": config["analysis"], "execution": config["execution"],
    }
    out = dict(logic_rule_digests)
    for name, part in parts.items():
        if name in out:
            raise ManifestError(f"rule digest {name!r} is already a rule of the logic run")
        out[name] = sha256_hex(part)
    return out


def build_physical_manifest(config: Mapping[str, Any], logic: RunManifest, *, cell: str,
                            layout: Any, role: str, model_record: Mapping[str, Any],
                            stack_digest: str, inventory_digest: str, device_class: str,
                            simulated: bool, effective_digest: str, n_requests: int,
                            repo_root: Path, preamble_sha256: str,
                            workload_digests: Mapping[str, str]) -> RunManifest:
    """Assemble and validate the RunManifest of one cell of a session.

    ``config`` is a loaded physical config and ``logic`` the manifest of the
    replayed logic run; ``layout`` is the ``resource.LayoutSpec`` of the
    cell. The manifest has no new field: ``arm`` is the logic arm, the
    layout is a factor, ``config_digest`` is the effective digest, and the
    rule digests also carry ``workload_digests`` (text_digest, token_digest).
    The cells of one session differ in ``run_id`` and ``factors`` only. The
    verification scope says what the session relies on: the simulated checks
    of the replayed trace; no verdict is produced and Lean is not run."""
    if role not in ("primary", "twin"):
        raise ManifestError(f"unknown cell role {role!r}")
    seed_set = config["logic"]["seed_set"]
    work = config["workload"]
    rules = physical_rule_digests(config, logic.rule_digests, preamble_sha256=preamble_sha256)
    for name in ("text_digest", "token_digest"):
        rules[name] = workload_digests[name]
    data = {
        "schema_version": SCHEMA_VERSION,
        "run_id": physical_run_id(logic.arm, seed_set, effective_digest, cell),
        "stage": PHYSICAL_STAGE,
        "arm": logic.arm,
        "sequence_ids": list(work["sequences"]),
        "seeds": dict(logic.seeds, schedule=config["schedule"]["seed"]),
        "arrival_manifest_hash": logic.arrival_manifest_hash,
        "family_split_hash": logic.family_split_hash,
        "toolchain_digest": sha256_hex({"toolchain": "physical", "stack": stack_digest,
                                        "logic": logic.toolchain_digest}),
        "library_snapshot_hash": logic.library_snapshot_hash,
        "verification_scope": {"evidence_label": "sim_check", "simulated": True,
                               "source": "replayed_logic_trace", "new_verdicts": 0,
                               "lean": "not_run"},
        "device_inventory": {"kind": "simulated" if simulated else "recorded",
                             "class": device_class, "count": 1,
                             "inventory_digest": inventory_digest},
        "resource_budget": {"max_prefix_tokens": work["max_prefix_tokens"],
                            "max_task_tokens": work["max_task_tokens"],
                            "max_candidate_tokens": work["max_candidate_tokens"],
                            "max_candidates": work["max_candidates"],
                            "max_requests": n_requests},
        "rule_digests": rules,
        "code_digest": code_digest(Path(repo_root) / "rsi"),
        "fixtures_digest": logic.fixtures_digest,
        "config_digest": effective_digest,
        "env_fingerprint": sha256_hex({
            "kind": "physical", "model": sha256_hex(model_record), "stack": stack_digest,
            "prompt_template": work["prompt_template"], "scoring_rule": work["scoring_rule"],
            "logic_env": logic.env_fingerprint}),
        "action_menu": list(logic.action_menu),
        "model": dict(model_record),
        "concurrency": dict(logic.concurrency, scoring_slots=1),
        "factors": {"arm": logic.arm, "layout": layout.name,
                    "physical_arm": layout.physical_arm(), "role": role,
                    "switches": layout.switches(),
                    "logic_source": {"arm": logic.arm, "seed_set": seed_set,
                                     "config_digest": logic.config_digest,
                                     "run_id": logic.run_id}},
    }
    try:
        return RunManifest.from_dict(data)
    except SchemaError as exc:
        raise ManifestError(f"manifest invalid: {exc}") from None


# ---------------------------------------------------------------- stage fixed_library_online
LIVE_CONFIG_KEYS = ("schema_version", "stage", "fixtures_root", "arrivals_path", "timeline_from",
                    "sequences", "seed_sets", "schedule", "arms", "grammar", "model",
                    "verification", "calibration", "budget_rule", "routers", "prediction",
                    "metrics", "guards", "lean")
LIVE_RULE_SECTIONS = ("grammar", "model", "verification", "calibration", "budget_rule",
                      "routers", "prediction", "metrics", "guards")


def load_live_config(path: Path) -> Dict[str, Any]:
    """A stage-3 config (rules only): exactly LIVE_CONFIG_KEYS, no floats."""
    from .schema import LIVE_SCHEMA, LIVE_STAGES
    cfg = _read_json(Path(path), "config")
    if not isinstance(cfg, dict):
        raise ManifestError("config must be an object")
    _reject_floats(cfg)
    if cfg.get("stage") not in LIVE_STAGES or cfg.get("schema_version") != LIVE_SCHEMA:
        raise ManifestError(f"not a config of stage {LIVE_STAGES[0]}")
    if sorted(cfg) != sorted(LIVE_CONFIG_KEYS):
        raise ManifestError(f"config keys must be exactly {sorted(LIVE_CONFIG_KEYS)}")
    return cfg


def live_rule_digests(config: Mapping[str, Any]) -> Dict[str, str]:
    return {k: sha256_hex(config[k]) for k in LIVE_RULE_SECTIONS}


def build_live_manifest(config: Mapping[str, Any], spec: Any, *, budget: Any,
                        calibration_digest: str, table_digests: Mapping[str, str],
                        model_record: Mapping[str, Any], repo_root: Path,
                        run_id: Optional[str] = None, env_fingerprint: Optional[str] = None,
                        arrivals: Optional[Sequence[TaskArrival]] = None,
                        base_arrivals: Optional[Mapping[str, Any]] = None) -> Any:
    """The LiveManifest of one block: the contract keys, the digests that
    bind code, fixtures, config, tables and calibration, the frozen-scorer
    record (path-free) and the block's factors."""
    from .schema import LIVE_SCHEMA, LIVE_VERIFICATION_SCOPE, LiveManifest, stable_id
    root = Path(repo_root)
    seeds = config["seed_sets"][spec.seed_set]
    raw_arrivals = _read_json(root / config["arrivals_path"], "arrival manifest")
    scaled = sha256_hex({spec.seq_id: [a.to_dict() for a in (arrivals or [])]})
    model = {"kind": "frozen_scorer",
             "record_digest": str(model_record.get("record_digest")
                                  or model_record.get("model_record_digest")
                                  or sha256_hex(dict(model_record))),
             "template": config["model"]["prompt_template"],
             "scoring_rule": config["model"]["scoring_rule"], "layout": config["model"]["layout"],
             "sampling": None}
    resource = {"unit_ns": budget.unit_ns, "deadline_ns": budget.deadline_ns,
                "grace_ns": budget.grace_ns, "horizon_ns": budget.horizon_ns,
                "backstop_ns": budget.backstop_ns, "cpu_cap_ns": budget.cpu_cap_ns,
                "watermark_ns": budget.watermark_ns, "max_attempts": budget.max_attempts,
                "max_decisions": budget.max_decisions, "max_queue": budget.max_queue,
                "scale": budget.scale, "calibration_digest": calibration_digest,
                "rule": budget.rule, "slots": {"scorer": 1, "A": 1, "B": 1}}
    man = LiveManifest(
        schema_version=LIVE_SCHEMA,
        run_id=run_id or stable_id("live", spec.arm, spec.seed_set, spec.seq_id),
        stage=config["stage"], arm=spec.arm, sequence_ids=(spec.seq_id,),
        seeds={"router": int(seeds["router"]), "bootstrap": int(seeds["bootstrap"]),
               "schedule": int(config["schedule"]["seed"]),
               "predict": int(config["prediction"]["seed"])},
        arrival_manifest_hash=arrival_manifest_hash(raw_arrivals), scaled_arrivals_hash=scaled,
        family_split_hash=family_split_hash(load_catalog(config, root)),
        toolchain_digest=sha256_hex({"session_env": env_fingerprint}),
        library_snapshot_hash=library_snapshot_hash(load_actions(config, root)),
        verification_scope=dict(LIVE_VERIFICATION_SCOPE),
        device_inventory={"digest": sha256_hex(dict(model_record.get("device") or {}))},
        resource_budget=resource, rule_digests=live_rule_digests(config),
        code_digest=code_digest(root / "rsi"),
        fixtures_digest=fixtures_digest(root / config["fixtures_root"]),
        config_digest=config_digest(config), env_fingerprint=env_fingerprint or "0" * 64,
        action_menu=action_ids(load_actions(config, root)), model=model,
        tables={"verdict_table": table_digests["verdict_table"],
                "w_table": table_digests["w_table"]},
        factors={"arm": spec.arm, "seed_set": spec.seed_set, "seq_id": spec.seq_id,
                 "replicate": spec.replicate, "position": spec.position,
                 "deadline_units": spec.deadline_units, "variant": spec.variant,
                 "model_role": spec.model_role})
    man.validate()
    return man


def validate_live_manifest_file(path: Path, *, repo_root: Path) -> List[str]:
    """Schema check of a block manifest and recomputation of the code,
    fixtures and config digests (the config is the block's config.json)."""
    from .schema import LiveManifest
    problems: List[str] = []
    try:
        man = LiveManifest.from_dict(_read_json(Path(path), "manifest"))
        man.validate()
    except (ManifestError, SchemaError, TypeError, KeyError) as exc:
        return [f"manifest invalid: {exc}"]
    root = Path(repo_root)
    cfg_path = Path(path).parent / "config.json"
    if not cfg_path.is_file():
        return ["the block has no config.json"]
    cfg = _read_json(cfg_path, "config")
    for name, want in (("code_digest", code_digest(root / "rsi")),
                       ("fixtures_digest", fixtures_digest(root / cfg["fixtures_root"])),
                       ("config_digest", config_digest(cfg))):
        if getattr(man, name) != want:
            problems.append(f"{name} differs from the recomputed value")
    return problems
