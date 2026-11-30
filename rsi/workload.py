"""The scoring workload of stage ``physical_factorial``: requests, prompt
segments, token ids and the exact selection rule. Standard library only.

A request is one logged router decision of a simulated logic run that had a
non-empty menu. Its candidates are the eligible options of that decision in
logged menu order, each rendered by the fixed action menu with the functions
that bind a tactic text to the menu on the checking path
(``theorem.resolve_binding``, ``proposer.instantiate_macro``,
``ActionMenu.render_steps``). A frozen model scores the candidates and
generates nothing; its choice never steers the trace, so the inputs of every
request are fixed before anything is executed.

The prompt of a request is three segments, each ending with a line feed:

* the preamble (the same for every request): one line per base action;
* the library (changes only when the set of visible macros changes): one
  line per visible macro, numbered, without its id;
* the task: the visible statement under a neutral theorem name and the
  visible state kind.

Every segment and every candidate is tokenised alone, once; the id sequence
of an input is the concatenation of segment id lists. Ceilings refuse a
workload, they never truncate it.

Only visible material is read: ``fixtures/actions.json``, the challenge text
through ``FixtureStore.spec``, and the records of the logic run. No text
built here names a task id. The module requests no access to reference
proofs or goal graphs.

The score of a candidate is the mean of its per-token values, which arrive
as 32-bit patterns. Sum, mean, ranking and margin are computed with exact
rationals; ties go to the lower menu position.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import schema as S
from .backend import DecisionInput, DependencyInput
from .events import RUN_FILES, read_jsonl
from .proposer import instantiate_macro
from .schema import ChoiceRecord, RunManifest, SchemaError, ScoreRequest, Step, TaskView
from .theorem import ActionMenu, FixtureError, FixtureStore, TaskSpec, resolve_binding

PROMPT_TEMPLATE_VERSION = "menu-score/0.1.0"
SCORING_RULE = "mean_token_logprob/0.1.0"
NEUTRAL_THEOREM_NAME = "rsi_check_target"
# Sequence id of the warm-up requests: built from tasks that never arrive,
# so they are outside the measured workload.
WARMUP_SEQ_ID = "warmup"
WARMUP_SPLIT = "dev"
WARMUP_STATE_KIND = "open"
CEILING_KEYS: Tuple[str, ...] = ("max_prefix_tokens", "max_task_tokens",
                                 "max_candidate_tokens", "max_candidates")
_PREAMBLE_HEAD = ("Task: choose the next Lean 4 tactic step for the goal below from the "
                  "listed options.\nBase actions (id: template):\n")
_LIBRARY_HEAD = "Library macros:\n"
_MACRO_LINE = "- macro "
# Scale of the exact sums: every finite 32-bit value is an integer multiple
# of 2**-149.
_SCALE_BITS = 149


class WorkloadError(SchemaError):
    """The logic trace does not give a workload, or a ceiling is exceeded."""


class CeilingExceeded(WorkloadError):
    """A request or the prefix exceeds a ceiling of the config or the
    positions the model accepts. ``code`` is ``workload_ceiling``, one of
    ``backend.UNAVAILABLE_CODES``: the session is refused before anything is
    measured (exit 3)."""

    code = "workload_ceiling"


# ---------------------------------------------------------------- prompt segments
def preamble_text(menu: ActionMenu) -> str:
    """The first prompt segment: one line per base action, sorted by id, the
    template written as a JSON string literal so that it stays on one line."""
    lines = [_PREAMBLE_HEAD]
    for spec in menu.all():
        lines.append(f"- {spec.action_id}: "
                     f"{json.dumps(spec.lean_template, ensure_ascii=False)}\n")
    return "".join(lines)


def library_text(macros: Sequence[Mapping[str, Any]]) -> str:
    """The second prompt segment for a set of visible macro records.

    The macros are sorted by id and numbered from 1. A line gives the action
    ids of the transform and the slots; the macro id is not printed (it
    depends on the environment fingerprint)."""
    lines = [_LIBRARY_HEAD]
    for k, macro in enumerate(sorted(macros, key=lambda m: m["macro_id"]), start=1):
        actions = " ; ".join(step["action_id"] for step in macro["transform"])
        slots = ", ".join(macro["slots"])
        lines.append(f"{_MACRO_LINE}{k}: {actions} | slots: {slots}\n")
    if len(lines) == 1:
        lines.append("- none\n")
    return "".join(lines)


def task_text(spec: TaskSpec, state_kind: str) -> str:
    """The third prompt segment: the declarations in front of the theorem (if
    any), the statement under the neutral theorem name, the visible state
    kind. The name in the challenge file is a task id and is not used."""
    head = f"{spec.decl_prefix}\n" if spec.decl_prefix.strip() else ""
    return (f"{head}theorem {NEUTRAL_THEOREM_NAME} {spec.statement_text}\n"
            f"State: {state_kind}\nNext step:\n")


def option_steps(option_id: str, view: TaskView, menu: ActionMenu,
                 macros: Mapping[str, Mapping[str, Any]]) -> Tuple[Step, ...]:
    """The steps of one eligible option, re-derived from visible material.

    An id of ``macros`` (the visible macro records by id) expands to the
    instantiated steps of that macro; any other id is a base action and gives
    one step whose binding comes from the deterministic binder, keys sorted.
    WorkloadError when the option does not resolve on the view."""
    if option_id in macros:
        steps = instantiate_macro(macros[option_id], view, menu, resolve_binding)
        if steps is None:
            raise WorkloadError(f"macro option {option_id} does not instantiate on its task")
        return tuple(steps)
    if option_id not in menu:
        raise WorkloadError(f"option {option_id} is neither a base action nor a visible macro")
    binding = resolve_binding(menu.get(option_id), view)
    if binding is None:
        raise WorkloadError(f"base option {option_id} does not resolve on its task")
    step = Step(action_id=option_id, binding={k: binding[k] for k in sorted(binding)})
    step.validate()
    return (step,)


def candidate_text(steps: Sequence[Step], menu: ActionMenu) -> str:
    """The menu rendering of the steps plus a line feed."""
    try:
        return menu.render_steps(steps) + "\n"
    except FixtureError as exc:
        raise WorkloadError(f"an option does not render: {exc}") from None


def check_input_hash(task_id: str, theorem_fingerprint: str, steps: Sequence[Step],
                     text: str) -> str:
    """SHA-256 of what an artifact of this option would carry to a checker:
    task id, theorem fingerprint, steps, and ``text``, the tactic text of the
    steps (the candidate rendering without its final line feed). Nothing is
    sent to a checker here; equal values stand for equal check inputs."""
    return S.sha256_hex({"task_id": task_id, "theorem_fingerprint": theorem_fingerprint,
                         "steps": [step.to_dict() for step in steps], "tactic_text": text})


# ---------------------------------------------------------------- text workload
@dataclass(frozen=True)
class Item:
    """One item of a pass over a sequence, in logged order: a dependency
    event, or a request. ``event`` names the event of an event item; on a
    request item it names the event that directly precedes the request (the
    request is then an event position), else it is None. ``library_key`` is
    the library in force after the item."""

    kind: str                          # "event" | "request"
    seq_id: str
    event: Optional[str]               # schema.DEPENDENCY_EVENTS
    library_key: int
    request: Optional[ScoreRequest]
    logical_ns: int


@dataclass(frozen=True)
class TextWorkload:
    """The frozen text of a workload. ``libraries[k]`` is the library segment
    with key ``k``; key 0 is the empty library. ``requests`` are in the order
    of the sequences given to the builder and, within a sequence, in logged
    order."""

    preamble: str
    libraries: Tuple[str, ...]
    requests: Tuple[ScoreRequest, ...]
    warmup: Tuple[ScoreRequest, ...]
    counts: Dict[str, Any]
    logic: Dict[str, Any]

    def sequences(self) -> Tuple[str, ...]:
        """Sequence ids in workload order."""
        out: List[str] = []
        for request in self.requests:
            if not out or out[-1] != request.seq_id:
                out.append(request.seq_id)
        return tuple(out)

    def items(self, seq_id: str, *, limit: Optional[int] = None) -> Tuple[Item, ...]:
        """The events and requests of one sequence in logged order; with
        ``limit``, up to and including its first ``limit`` requests."""
        if seq_id not in self.counts["per_sequence"]:
            raise WorkloadError(f"sequence {seq_id!r} is not part of the workload")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)
                                  or limit < 1):
            raise WorkloadError("a request limit must be a positive integer")
        out: List[Item] = []
        taken = 0
        for request in self.requests:
            if request.seq_id != seq_id:
                continue
            if limit is not None and taken >= limit:
                break
            if request.event_before is not None:
                out.append(Item("event", seq_id, request.event_before, request.library_key,
                                None, request.event_logical_ns))
            out.append(Item("request", seq_id, request.event_before, request.library_key,
                            request, request.logical_ns))
            taken += 1
        return tuple(out)


def _read_json(path: Path) -> Any:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise WorkloadError(f"cannot read {Path(path).name}: "
                            f"{exc.strerror or type(exc).__name__}") from None
    if data.startswith(b"\xef\xbb\xbf"):
        raise WorkloadError(f"{Path(path).name} starts with a byte-order mark")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise WorkloadError(f"{Path(path).name} is not valid UTF-8 JSON") from None


def _seed_set_of(manifest: RunManifest) -> str:
    """The seed-set name of a logic run, read from its run id
    ('<arm>-<seed set>-<12 hex of the config digest>')."""
    head, tail = f"{manifest.arm}-", f"-{manifest.config_digest[:12]}"
    run_id = manifest.run_id
    if not (run_id.startswith(head) and run_id.endswith(tail)
            and len(run_id) > len(head) + len(tail)):
        raise WorkloadError("the run id of the logic run does not follow the run-id rule")
    return run_id[len(head):len(run_id) - len(tail)]


def _request_id(seq_id: str, task_id: str, attempt_no: int, step_index: int, state_kind: str,
                library_sha256: str, task_sha256: str, candidates: Sequence[Mapping[str, Any]]
                ) -> str:
    return S.stable_id("req", PROMPT_TEMPLATE_VERSION, seq_id, task_id, attempt_no, step_index,
                       state_kind, library_sha256, task_sha256,
                       [cand["text_sha256"] for cand in candidates])


def _candidate(option_id: str, kind: str, steps: Sequence[Step], menu: ActionMenu, *,
               task_id: str, theorem_fingerprint: str) -> Dict[str, Any]:
    text = candidate_text(steps, menu)
    return {"option_id": option_id, "kind": kind, "steps": [step.to_dict() for step in steps],
            "text": text, "text_sha256": S.sha256_text(text),
            "check_input_hash": check_input_hash(task_id, theorem_fingerprint, steps,
                                                 text[:-1])}


def _merged_binding(steps: Sequence[Step]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for step in steps:
        out.update(step.binding)
    return out


class _Libraries:
    """Distinct library segments in order of first use; key 0 is the empty one."""

    def __init__(self) -> None:
        self.texts: List[str] = [library_text(())]
        self._key: Dict[str, int] = {self.texts[0]: 0}

    def key(self, text: str) -> int:
        if text not in self._key:
            self._key[text] = len(self.texts)
            self.texts.append(text)
        return self._key[text]


def build_text_workload(logic_run_dir: Path, store: FixtureStore,
                        sequences: Sequence[str]) -> TextWorkload:
    """Build the text workload from the records of one simulated logic run.

    Requests are the decisions of ``sequences`` with a non-empty menu, in
    logged order. Admission decisions and STOP decisions with an empty menu
    are skipped and counted. The candidate list of a request is the logged
    menu, unchanged. WorkloadError when an eligible option does not
    re-render, when the re-derived binding of the logged choice differs from
    the logged binding, when a record hash of the run differs from its
    hashes file, or when a text names a task id."""
    run_dir = Path(logic_run_dir)
    try:
        manifest = RunManifest.from_dict(_read_json(run_dir / RUN_FILES["manifest"]))
    except WorkloadError:
        raise
    except SchemaError as exc:
        raise WorkloadError(f"the manifest of the logic run is invalid: {exc}") from None
    sequences = tuple(sequences)
    if not sequences or len(set(sequences)) != len(sequences):
        raise WorkloadError("the workload needs a non-empty list of distinct sequences")
    for seq_id in sequences:
        if seq_id not in manifest.sequence_ids:
            raise WorkloadError(f"sequence {seq_id!r} is not a sequence of the logic run")
    stored = _read_json(run_dir / RUN_FILES["hashes"])
    decision_rows = read_jsonl(run_dir / RUN_FILES["decisions"])
    library_rows = read_jsonl(run_dir / RUN_FILES["library"])
    hashes = {"decisions": S.records_hash(decision_rows), "library": S.records_hash(library_rows)}
    for name, value in hashes.items():
        if not isinstance(stored, Mapping) or stored.get(name) != value:
            raise WorkloadError(f"the {name} records of the logic run differ from its hashes file")
    hashes["events"] = S.check_hex64(stored.get("events"), "events hash of the logic run")
    attempt_no = {row["attempt_id"]: row["attempt_no"]
                  for row in read_jsonl(run_dir / RUN_FILES["attempts"])}
    macros: Dict[str, List[S.PublishedMacro]] = {}
    for row in library_rows:
        if row.get("record_type") == "macro":
            macros.setdefault(row.get("seq_id"), []).append(
                S.PublishedMacro.from_dict(row["record"]))

    menu = store.actions()
    task_ids = tuple(task.task_id for task in store.tasks())
    if NEUTRAL_THEOREM_NAME in task_ids:
        raise WorkloadError("the neutral theorem name is a task id")

    def clean(text: str, what: str) -> str:
        for task_id in task_ids:
            if task_id in text:
                raise WorkloadError(f"{what} names a task id")
        return text

    preamble = clean(preamble_text(menu), "the preamble")
    libraries = _Libraries()
    requests: List[ScoreRequest] = []
    per_sequence: Dict[str, int] = {seq_id: 0 for seq_id in sequences}
    counts = {"skipped_admission": 0, "skipped_empty_menu": 0, "candidates": 0}
    events = {name: 0 for name in S.DEPENDENCY_EVENTS}
    for seq_id in sequences:
        previous: Optional[Tuple[int, frozenset]] = None       # (library key, visible macro ids)
        for row in decision_rows:
            if row.get("seq_id") != seq_id:
                continue
            decision = S.Decision.from_dict(row)
            if decision.attempt_id is None:
                counts["skipped_admission"] += 1
                continue
            if not decision.menu:
                counts["skipped_empty_menu"] += 1
                continue
            if decision.chosen not in decision.menu:
                raise WorkloadError(f"decision {decision.decision_id} has a menu and no "
                                    "choice from it")
            if decision.attempt_id not in attempt_no:
                raise WorkloadError(f"decision {decision.decision_id} belongs to an attempt "
                                    "without a record")
            spec = store.spec(decision.task_id)
            view = store.view_of(decision.task_id)
            visible = {m.macro_id: m.to_dict() for m in macros.get(seq_id, ())
                       if m.usable_at(decision.decision_ns, manifest.env_fingerprint,
                                      decision.library_version)}
            library = clean(library_text(list(visible.values())), "a library segment")
            library_key = libraries.key(library)
            segment = clean(task_text(spec, decision.state_kind), "a task segment")
            candidates = []
            for option_id in decision.menu:
                steps = option_steps(option_id, view, menu, visible)
                kind = "macro" if option_id in visible else "base"
                cand = _candidate(option_id, kind, steps, menu, task_id=decision.task_id,
                                  theorem_fingerprint=view.theorem_fingerprint)
                clean(cand["text"], "a candidate")
                if option_id == decision.chosen and _merged_binding(steps) != decision.binding:
                    raise WorkloadError(f"decision {decision.decision_id}: the re-derived "
                                        "binding of the logged choice differs from the log")
                candidates.append(cand)
            event: Optional[str] = None
            event_ns: Optional[int] = None
            if previous is None:
                event, event_ns = "sequence_start", 0
            elif previous[0] != library_key:
                added = [visible[m]["visible_ns"] for m in visible if m not in previous[1]]
                event = "library_change"
                event_ns = max(added) if added else decision.decision_ns
            if event is not None:
                events[event] += 1
            previous = (library_key, frozenset(visible))
            no = attempt_no[decision.attempt_id]
            task_sha = S.sha256_text(segment)
            request = ScoreRequest(
                request_id=_request_id(seq_id, decision.task_id, no, decision.step_index,
                                       decision.state_kind, S.sha256_text(library), task_sha,
                                       candidates),
                seq_id=seq_id, ordinal=per_sequence[seq_id], task_id=decision.task_id,
                attempt_no=no, step_index=decision.step_index, state_kind=decision.state_kind,
                source_decision_id=decision.decision_id, library_key=library_key,
                theorem_fingerprint=view.theorem_fingerprint, task_text=segment,
                task_sha256=task_sha, candidates=tuple(candidates),
                logic_choice=decision.chosen, logical_ns=decision.decision_ns,
                event_before=event, event_logical_ns=event_ns)
            request.validate()
            requests.append(request)
            per_sequence[seq_id] += 1
            counts["candidates"] += len(candidates)
        if per_sequence[seq_id] == 0:
            raise WorkloadError(f"sequence {seq_id!r} has no request")
    ids = [request.request_id for request in requests]
    if len(set(ids)) != len(ids):
        raise WorkloadError("two requests of the workload have the same id")

    warmup: List[ScoreRequest] = []
    empty_sha = S.sha256_text(libraries.texts[0])
    for task in sorted(store.tasks(WARMUP_SPLIT), key=lambda t: t.task_id):
        view = store.view_of(task.task_id)
        options = [a for a in menu.ids(WARMUP_STATE_KIND)
                   if resolve_binding(menu.get(a), view) is not None]
        if not options:
            continue
        segment = clean(task_text(store.spec(task.task_id), WARMUP_STATE_KIND), "a task segment")
        candidates = [_candidate(a, "base", option_steps(a, view, menu, {}), menu,
                                 task_id=task.task_id,
                                 theorem_fingerprint=view.theorem_fingerprint) for a in options]
        for cand in candidates:
            clean(cand["text"], "a candidate")
        task_sha = S.sha256_text(segment)
        request = ScoreRequest(
            request_id=_request_id(WARMUP_SEQ_ID, task.task_id, 0, 0, WARMUP_STATE_KIND,
                                   empty_sha, task_sha, candidates),
            seq_id=WARMUP_SEQ_ID, ordinal=len(warmup), task_id=task.task_id, attempt_no=0,
            step_index=0, state_kind=WARMUP_STATE_KIND, source_decision_id=None, library_key=0,
            theorem_fingerprint=view.theorem_fingerprint, task_text=segment,
            task_sha256=task_sha, candidates=tuple(candidates), logic_choice=None, logical_ns=0,
            event_before=None, event_logical_ns=None)
        request.validate()
        warmup.append(request)
    if not warmup:
        raise WorkloadError("no warm-up request can be built from the fixtures")

    return TextWorkload(
        preamble=preamble, libraries=tuple(libraries.texts), requests=tuple(requests),
        warmup=tuple(warmup),
        counts={"requests": len(requests), "candidates": counts["candidates"],
                "per_sequence": per_sequence,
                "skipped_admission": counts["skipped_admission"],
                "skipped_empty_menu": counts["skipped_empty_menu"], "events": events},
        logic={"arm": manifest.arm, "seed_set": _seed_set_of(manifest),
               "config_digest": manifest.config_digest, "run_id": manifest.run_id,
               "record_hashes": {name: hashes[name]
                                 for name in ("decisions", "events", "library")}})


def workload_header(w: TextWorkload) -> Dict[str, Any]:
    """The header of a text workload (the content of ``workload.json``),
    ``text_digest`` included."""
    header: Dict[str, Any] = {
        "schema": S.PHYSICAL_SCHEMA, "prompt_template": PROMPT_TEMPLATE_VERSION,
        "scoring_rule": SCORING_RULE, "neutral_theorem_name": NEUTRAL_THEOREM_NAME,
        "logic": dict(w.logic),
        "preamble": {"text": w.preamble, "sha256": S.sha256_text(w.preamble)},
        "libraries": [{"key": k, "text": text, "sha256": S.sha256_text(text),
                       "n_macros": sum(1 for line in text.split("\n")
                                       if line.startswith(_MACRO_LINE))}
                      for k, text in enumerate(w.libraries)],
        "warmup": [request.to_dict() for request in w.warmup],
        "counts": json.loads(json.dumps(w.counts)),
    }
    header["text_digest"] = S.sha256_hex({
        "header": header,
        "requests": S.records_hash(request.to_dict() for request in w.requests)})
    return header


def text_digest(w: TextWorkload) -> str:
    """Digest of the whole text workload: its header and its request rows."""
    return workload_header(w)["text_digest"]


# ---------------------------------------------------------------- token workload
def ids_key(ids: Sequence[int]) -> str:
    """The key of a dependency: SHA-256 of the exact id sequence that leads to it."""
    return S.sha256_hex(list(ids))


@dataclass(frozen=True)
class TokenWorkload:
    """The frozen token ids of a workload. ``task_ids`` and ``candidate_ids``
    are keyed by request id and hold the warm-up requests as well."""

    encoder: str
    prepend_ids: Tuple[int, ...]
    preamble_ids: Tuple[int, ...]
    library_ids: Tuple[Tuple[int, ...], ...]
    task_ids: Dict[str, Tuple[int, ...]]                       # request_id ->
    candidate_ids: Dict[str, Tuple[Tuple[int, ...], ...]]      # request_id ->
    _keys: Dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def env_key(self) -> str:
        """Key of the state after the prepend and preamble ids."""
        if "env" not in self._keys:
            self._keys["env"] = ids_key(self.prepend_ids + self.preamble_ids)
        return self._keys["env"]

    def lib_key(self, library_key: int) -> str:
        """Key of the state after prepend, preamble and the ids of one library."""
        if isinstance(library_key, bool) or not isinstance(library_key, int) \
                or not 0 <= library_key < len(self.library_ids):
            raise WorkloadError("unknown library key")
        if "lib" not in self._keys:
            prefix = self.prepend_ids + self.preamble_ids
            self._keys["lib"] = tuple(ids_key(prefix + ids) for ids in self.library_ids)
        return self._keys["lib"][library_key]

    def dependencies(self) -> Dict[str, DependencyInput]:
        """Every dependency of the workload by key: ``env``, and one ``lib``
        per library, which extends ``env``."""
        env = self.env_key()
        out = {env: DependencyInput(key=env, kind="env", parent=None,
                                    ids=self.prepend_ids + self.preamble_ids)}
        for k, ids in enumerate(self.library_ids):
            key = self.lib_key(k)
            out[key] = DependencyInput(key=key, kind="lib", parent=env, ids=ids)
        return out

    def decision_input(self, request: ScoreRequest) -> DecisionInput:
        """The ids and dependency keys of one request."""
        if request.request_id not in self.task_ids:
            raise WorkloadError(f"request {request.request_id} has no token ids")
        return DecisionInput(request_id=request.request_id, env_key=self.env_key(),
                             lib_key=self.lib_key(request.library_key),
                             task_ids=self.task_ids[request.request_id],
                             candidate_ids=self.candidate_ids[request.request_id])


def tokenize_workload(w: TextWorkload, encode: Callable[[str], Sequence[int]], *,
                      encoder: str, prepend_ids: Sequence[int], ceilings: Mapping[str, int],
                      max_positions: Optional[int]) -> TokenWorkload:
    """Tokenise every segment and every candidate alone, once.

    ``encode`` maps one text to ids without special tokens; it is never
    given concatenated text. ``prepend_ids`` (may be empty) are placed once,
    in front of the preamble ids. CeilingExceeded, never truncation, when a
    ceiling of ``ceilings`` or ``max_positions`` (None: no limit) is
    exceeded; WorkloadError when a text gives no id."""
    if set(ceilings) != set(CEILING_KEYS):
        raise WorkloadError(f"ceilings must be exactly {list(CEILING_KEYS)}")
    for name in CEILING_KEYS:
        if isinstance(ceilings[name], bool) or not isinstance(ceilings[name], int) \
                or ceilings[name] < 1:
            raise WorkloadError(f"ceiling {name} must be a positive integer")
    cache: Dict[str, Tuple[int, ...]] = {}

    def ids_of(text: str, what: str) -> Tuple[int, ...]:
        if text not in cache:
            ids = tuple(encode(text))
            if not ids:
                raise WorkloadError(f"{what} gives no token id")
            if any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in ids):
                raise WorkloadError(f"{what}: token ids must be non-negative integers")
            cache[text] = ids
        return cache[text]

    prepend = tuple(prepend_ids)
    if any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in prepend):
        raise WorkloadError("prepend token ids must be non-negative integers")
    preamble_ids = ids_of(w.preamble, "the preamble")
    library_ids = tuple(ids_of(text, "a library segment") for text in w.libraries)
    prefix_max = len(prepend) + len(preamble_ids) + max(len(ids) for ids in library_ids)
    if prefix_max > ceilings["max_prefix_tokens"]:
        raise CeilingExceeded("the prefix (prepend, preamble, longest library) exceeds "
                            "max_prefix_tokens")
    task_ids: Dict[str, Tuple[int, ...]] = {}
    candidate_ids: Dict[str, Tuple[Tuple[int, ...], ...]] = {}
    for request in w.requests + w.warmup:
        if len(request.candidates) > ceilings["max_candidates"]:
            raise CeilingExceeded(f"request {request.request_id} exceeds max_candidates")
        task = ids_of(request.task_text, "a task segment")
        if len(task) > ceilings["max_task_tokens"]:
            raise CeilingExceeded(f"request {request.request_id} exceeds max_task_tokens")
        cands = tuple(ids_of(cand["text"], "a candidate") for cand in request.candidates)
        longest = max(len(ids) for ids in cands)
        if longest > ceilings["max_candidate_tokens"]:
            raise CeilingExceeded(f"request {request.request_id} exceeds max_candidate_tokens")
        positions = len(prepend) + len(preamble_ids) + len(library_ids[request.library_key]) \
            + len(task) + longest
        if max_positions is not None and positions > max_positions:
            raise CeilingExceeded(f"request {request.request_id} exceeds the positions the "
                                "model accepts")
        task_ids[request.request_id] = task
        candidate_ids[request.request_id] = cands
    return TokenWorkload(encoder=encoder, prepend_ids=prepend, preamble_ids=preamble_ids,
                         library_ids=library_ids, task_ids=task_ids,
                         candidate_ids=candidate_ids)


def token_row(t: TokenWorkload, request: ScoreRequest) -> Dict[str, Any]:
    """The token row of one request (a line of ``workload.tokens.jsonl``)."""
    cands = t.candidate_ids[request.request_id]
    return {"request_id": request.request_id, "task_ids": list(t.task_ids[request.request_id]),
            "candidate_ids": [list(ids) for ids in cands],
            "n_task_tokens": len(t.task_ids[request.request_id]),
            "n_candidate_tokens": [len(ids) for ids in cands]}


def token_digest(t: TokenWorkload) -> str:
    """Digest of every id list of the workload and of the encoder name."""
    return S.sha256_hex({
        "encoder": t.encoder, "prepend_token_ids": list(t.prepend_ids),
        "preamble_ids": list(t.preamble_ids),
        "library_ids": [list(ids) for ids in t.library_ids],
        "task_ids": {rid: list(ids) for rid, ids in t.task_ids.items()},
        "candidate_ids": {rid: [list(ids) for ids in cands]
                          for rid, cands in t.candidate_ids.items()}})


def token_header(w: TextWorkload, t: TokenWorkload,
                 ceilings: Mapping[str, int]) -> Dict[str, Any]:
    """The header of a token workload (the content of ``tokens.json``)."""
    rows = [t.candidate_ids[request.request_id] for request in w.requests]
    return {
        "schema": S.PHYSICAL_SCHEMA, "encoder": t.encoder,
        "prepend_token_ids": list(t.prepend_ids), "preamble_ids": list(t.preamble_ids),
        "library_ids": [list(ids) for ids in t.library_ids],
        "dependency_keys": {"env": t.env_key(),
                            "lib": [t.lib_key(k) for k in range(len(t.library_ids))]},
        "ceilings": {name: ceilings[name] for name in CEILING_KEYS},
        "counts": {
            "prefix_tokens_max": len(t.prepend_ids) + len(t.preamble_ids)
            + max(len(ids) for ids in t.library_ids),
            "task_tokens_max": max(len(t.task_ids[r.request_id]) for r in w.requests),
            "candidate_tokens_max": max(len(ids) for cands in rows for ids in cands),
            "candidate_tokens_total": sum(len(ids) for cands in rows for ids in cands)},
        "warmup": [token_row(t, request) for request in w.warmup],
        "token_digest": token_digest(t),
    }


# ---------------------------------------------------------------- selection
def _scaled(bits: int) -> int:
    """The value of a 32-bit float pattern as an integer multiple of 2**-149."""
    if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits < (1 << 32):
        raise WorkloadError("a per-token value must be a 32-bit pattern")
    exponent = (bits >> 23) & 0xFF
    mantissa = bits & 0x7FFFFF
    if exponent == 0xFF:
        raise WorkloadError("a per-token value is not a finite number")
    magnitude = mantissa if exponent == 0 else ((1 << 23) | mantissa) << (exponent - 1)
    return -magnitude if bits >> 31 else magnitude


def bits_to_fraction(bits: int) -> Fraction:
    """The exact rational value of a 32-bit float pattern. Infinities and
    patterns that are not a number are refused (WorkloadError)."""
    return Fraction(_scaled(bits), 1 << _SCALE_BITS)


@dataclass(frozen=True)
class Selection:
    """The exact outcome of one request: per candidate the token count, the
    sum and the mean of its per-token values; the chosen position (largest
    mean, ties to the lower position); the ranking, best first; the margin
    (best mean minus second, None for one candidate); and the digest of the
    bit patterns."""

    sums: Tuple[Fraction, ...]
    means: Tuple[Fraction, ...]
    choice_index: int
    ranking: Tuple[int, ...]
    margin: Optional[Fraction]
    bits_sha256: str
    n_tokens: Tuple[int, ...] = ()


def select(logprob_bits: Sequence[Sequence[int]]) -> Selection:
    """Apply the scoring rule to the per-token bit patterns of every
    candidate of one request, with exact arithmetic."""
    if not logprob_bits:
        raise WorkloadError("a request needs at least one candidate")
    sums: List[Fraction] = []
    means: List[Fraction] = []
    counts: List[int] = []
    plain: List[List[int]] = []
    for bits in logprob_bits:
        if not bits:
            raise WorkloadError("a candidate needs at least one token")
        total = 0
        for pattern in bits:               # _scaled, written out for the per-token loop
            if type(pattern) is not int or not 0 <= pattern < 4294967296:
                raise WorkloadError("a per-token value must be a 32-bit pattern")
            exponent = (pattern >> 23) & 0xFF
            if exponent == 0xFF:
                raise WorkloadError("a per-token value is not a finite number")
            magnitude = pattern & 0x7FFFFF
            if exponent:
                magnitude = (magnitude | 0x800000) << (exponent - 1)
            total += -magnitude if pattern >> 31 else magnitude
        sums.append(Fraction(total, 1 << _SCALE_BITS))
        means.append(Fraction(total, len(bits) << _SCALE_BITS))
        counts.append(len(bits))
        plain.append(list(bits))
    ranking = tuple(sorted(range(len(means)), key=lambda i: (-means[i], i)))
    margin = means[ranking[0]] - means[ranking[1]] if len(ranking) > 1 else None
    # every pattern is a checked integer, so this text is the canonical JSON
    # of the nested lists (schema.sha256_hex gives the same digest)
    digest = S.sha256_text(json.dumps(plain, separators=(",", ":")))
    return Selection(sums=tuple(sums), means=tuple(means), choice_index=ranking[0],
                     ranking=ranking, margin=margin, bits_sha256=digest,
                     n_tokens=tuple(counts))


def _frac(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def choice_record(request: ScoreRequest, selection: Selection) -> ChoiceRecord:
    """The logical record of one request. It names no arm, layout, cell or
    pass; its check input hash is the one of the chosen option."""
    if len(selection.sums) != len(request.candidates) \
            or len(selection.n_tokens) != len(request.candidates):
        raise WorkloadError(f"request {request.request_id}: one result per candidate is needed")
    chosen = request.candidates[selection.choice_index]
    return ChoiceRecord(
        request_id=request.request_id, seq_id=request.seq_id, ordinal=request.ordinal,
        task_id=request.task_id, attempt_no=request.attempt_no, step_index=request.step_index,
        option_ids=tuple(cand["option_id"] for cand in request.candidates),
        n_tokens=tuple(selection.n_tokens), score_sum=tuple(_frac(v) for v in selection.sums),
        choice_index=selection.choice_index, choice_id=chosen["option_id"],
        ranking=tuple(selection.ranking),
        margin=None if selection.margin is None else _frac(selection.margin),
        logprob_bits_sha256=selection.bits_sha256, check_input_hash=chosen["check_input_hash"])
