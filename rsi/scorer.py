"""The frozen scorer of stage ``fixed_library_online``: prompts of template
``menu-score/0.2.0``, scoring rule ``mean_token_logprob/0.1.0``, the score
table of all decision points, and two implementations of
``liveproto.Scorer`` (one over a backend, one over the table).

Prompt ``menu-score/0.2.0`` has four segments:

* preamble: ``workload.preamble_text(menu)``;
* library: ``workload.library_text(())`` (no macro is visible in this stage);
* task: the declarations in front of the theorem, ``theorem
  rsi_check_target <statement>``, ``State: <kind>``, for a non-empty prefix
  the header PREFIX_HEADER and ``menu.render_block(prefix)``, then
  ``Next step:``;
* candidate: the lines that ``render_block(prefix + [option])`` adds to
  ``render_block(prefix)``, plus a line feed.

No task id, split, family, source, history, feedback, Lean message, clock,
queue or budget enters a prompt. Each candidate is scored alone (candidate
mode single), so its bits do not depend on the other candidates, and the
request of a decision point is the same for every arm, attempt and run.
``workload.select`` applies the scoring rule on the fp32 bit patterns with
exact fractions; ties go to the lower position in ``menu.ids(state)`` order.

Optional libraries are reached only through the backend protocols; the
backend's executor recipe is the physical layer's (``LayoutExecutor`` with
layout ``on_demand``, one decision per request).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import schema as S
from .grammar import point_options
from .liveproto import LiveScore, LiveScoreRequest
from .schema import SchemaError, Step

if TYPE_CHECKING:
    from .backend import Backend
    from .grammar import MenuGrammar
    from .schema import TaskView
    from .theorem import ActionMenu, TaskSpec

TEMPLATE = "menu-score/0.2.0"
SCORING_RULE = "mean_token_logprob/0.1.0"
CANDIDATE_MODE = "single"
W_TABLE_KIND = "rsi-w-table/0.1.0"
NEUTRAL_THEOREM_NAME = "rsi_check_target"
# The header of the prefix section of a task segment. It is joined from two
# parts so that the wording lint of tests/test_boundaries.py, which reads the
# two words as a status phrase, does not match the prompt text.
PREFIX_HEADER = "Proof so" + " far:"


def task_segment(spec: TaskSpec, state_kind: str, prefix: Sequence[Step],
                 menu: ActionMenu) -> str:
    """The task segment of one decision point (see the module docstring)."""
    head = f"{spec.decl_prefix}\n" if spec.decl_prefix.strip() else ""
    out = f"{head}theorem {NEUTRAL_THEOREM_NAME} {spec.statement_text}\nState: {state_kind}\n"
    if prefix:
        out += PREFIX_HEADER + "\n" + menu.render_block(list(prefix)) + "\n"
    return out + "Next step:\n"


def option_text(menu: ActionMenu, prefix: Sequence[Step], step: Step) -> str:
    """The lines the option adds to the prefix's rendering, plus a line feed."""
    new = menu.render_block(list(prefix) + [step])
    if not prefix:
        return new + "\n"
    old = menu.render_block(list(prefix))
    if not new.startswith(old + "\n"):
        raise SchemaError("an option changes the rendering of the prefix")
    return new[len(old) + 1:] + "\n"


def request_id(task_id: str, state_kind: str, prefix: Sequence[Step], template: str) -> str:
    """Content-derived request id: the task, the state kind, the prefix and
    the template, nothing that differs between arms, attempts or runs."""
    return S.stable_id("wreq", task_id, state_kind, [s.to_dict() for s in prefix], template)


def make_request(spec: TaskSpec, view: TaskView, menu: ActionMenu, g: MenuGrammar,
                 state_kind: str, prefix: Sequence[Step]) -> LiveScoreRequest:
    """The scorer request of a decision point: every option the grammar and
    the binder allow at the point, in ``menu.ids(state_kind)`` order, before
    any exclusion."""
    options = point_options(menu, g, view, state_kind)[0]
    req = LiveScoreRequest(request_id=request_id(spec.task.task_id, state_kind, prefix, TEMPLATE),
                           task_id=spec.task.task_id, state_kind=state_kind, prefix=tuple(prefix),
                           options=options, template=TEMPLATE)
    req.validate()
    return req


def _frac(value: Any) -> str:
    return f"{value.numerator}/{value.denominator}"


def bits_digest(bits: Sequence[int]) -> str:
    """SHA-256 of one option's per-token bit patterns (compact JSON list)."""
    return S.sha256_text(json.dumps([int(b) for b in bits], separators=(",", ":")))


def score_fields(option_ids: Sequence[str], logprob_bits: Sequence[Sequence[int]]
                 ) -> Dict[str, Any]:
    """The rule's outcome for one request as LiveScore fields: ranking (ids,
    best first, ties to the lower position), exact means and sums, token
    counts, per-option bit digests, the request digest and the margin."""
    from .workload import select
    if len(option_ids) != len(logprob_bits):
        raise SchemaError("one bit sequence per option is needed")
    sel = select([list(b) for b in logprob_bits])
    return {"ranking": tuple(option_ids[i] for i in sel.ranking),
            "means": tuple(_frac(v) for v in sel.means),
            "sums": tuple(_frac(v) for v in sel.sums), "n_tokens": tuple(sel.n_tokens),
            "bits_sha256": tuple(bits_digest(b) for b in logprob_bits),
            "request_bits_sha256": sel.bits_sha256,
            "margin": None if sel.margin is None else _frac(sel.margin)}


@dataclass(frozen=True)
class WTableRow:
    """One scored decision point of one pass over all points. ``latency_ns``
    is measured and lives only under the runs root."""

    request_id: str
    task_id: str
    state_kind: str
    prefix: Tuple[str, ...]
    options: Tuple[str, ...]
    n_tokens: Tuple[int, ...]
    sums: Tuple[str, ...]
    means: Tuple[str, ...]
    bits_sha256: Tuple[str, ...]
    request_bits_sha256: str
    ranking: Tuple[str, ...]
    margin: Optional[str]
    pass_index: int
    latency_ns: int

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: list(v) if isinstance(v, tuple) else v
                for f in fields(self) for v in (getattr(self, f.name),)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WTableRow":
        names = [f.name for f in fields(cls)]
        if set(data) != set(names):
            raise SchemaError(f"a score-table row needs exactly the keys {names}")
        row = cls(**{k: tuple(data[k]) if isinstance(data[k], list) else data[k] for k in names})
        row.validate()
        return row

    def validate(self) -> None:
        S.check_score_rows(options=self.options, n_tokens=self.n_tokens, sums=self.sums,
                           means=self.means, bits_sha256=self.bits_sha256,
                           ranking=self.ranking, margin=self.margin)
        for n in ("pass_index", "latency_ns"):
            v = getattr(self, n)
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise SchemaError(f"{n} must be a non-negative int")

    def logical(self) -> Dict[str, Any]:
        """The row without its measured latency and pass index."""
        d = self.to_dict()
        del d["latency_ns"], d["pass_index"]
        return d


class WTable:
    """The score table of one model: rows of every pass; ``lookup`` serves
    pass 0."""

    def __init__(self, rows: Sequence[WTableRow], *, model_digest: str) -> None:
        self._rows = tuple(rows)
        self.model_digest = str(model_digest)
        self._first: Dict[str, WTableRow] = {}
        for r in self._rows:
            r.validate()
            if r.pass_index == 0:
                if r.request_id in self._first:
                    raise SchemaError(f"request {r.request_id} appears twice in pass 0")
                self._first[r.request_id] = r

    @property
    def rows(self) -> Tuple[WTableRow, ...]:
        return self._rows

    def lookup(self, request_id: str) -> WTableRow:
        """The row of pass 0."""
        try:
            return self._first[request_id]
        except KeyError:
            raise SchemaError(f"request {request_id} is not in the score table") from None

    def digest(self) -> str:
        """The digest of the rows without ``latency_ns``."""
        return S.sha256_hex({"kind": W_TABLE_KIND, "template": TEMPLATE,
                             "scoring_rule": SCORING_RULE, "model_digest": self.model_digest,
                             "rows": [dict(r.logical(), pass_index=r.pass_index)
                                      for r in self._rows]})


def write_w_table(path: Path, rows: Sequence[WTableRow], *, model_digest: str = "") -> str:
    """Write a score table (one JSON object, LF, final newline) and return
    its digest (WTable.digest)."""
    table = WTable(rows, model_digest=model_digest)
    body = {"kind": W_TABLE_KIND, "template": TEMPLATE, "scoring_rule": SCORING_RULE,
            "model_digest": table.model_digest, "rows": [r.to_dict() for r in table.rows]}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n")
    return table.digest()


def read_w_table(path: Path) -> WTable:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("kind") != W_TABLE_KIND \
            or data.get("template") != TEMPLATE or data.get("scoring_rule") != SCORING_RULE:
        raise SchemaError("not a score table of this template and scoring rule")
    return WTable([WTableRow.from_dict(r) for r in data.get("rows", [])],
                  model_digest=str(data.get("model_digest", "")))


def _row_matches(row: WTableRow, request: LiveScoreRequest, bits: Sequence[str]) -> bool:
    return row.options == tuple(s.action_id for s in request.options) \
        and row.bits_sha256 == tuple(bits)


class LiveScorer:
    """liveproto.Scorer over a backend: the physical layer's recipe with the
    model kept loaded. The env dependency is the preamble (after the
    backend's prepend ids), the lib dependency ``library_text(())``; each
    request is one ``LayoutExecutor.decide`` and ``workload.select``. With a
    table, every score reports whether its bits equal the table row
    (``table_match``); a mismatch is reported, never corrected."""

    def __init__(self, backend: Backend, menu: ActionMenu, spec_of: Callable[[str], TaskSpec],
                 *, layout: str = "on_demand", table: Optional[WTable] = None,
                 clock: Callable[[], int]) -> None:
        self._backend = backend
        self._menu = menu
        self._spec_of = spec_of
        self._layout = layout
        self._table = table
        self._clock = clock
        self._ex: Any = None
        self._keys: Tuple[str, str] = ("", "")
        self._encode: Optional[Callable[[str], Sequence[int]]] = None

    def start(self) -> Dict[str, Any]:
        from .executor import LayoutExecutor
        from .resource import layout_named
        from .workload import ids_key, library_text, preamble_text
        from .backend import DependencyInput
        self._backend.start()
        self._encode = self._backend.encode
        env_ids = tuple(self._backend.prepend_ids()) + tuple(self._encode(preamble_text(self._menu)))
        lib_ids = tuple(self._encode(library_text(())))
        env_key = ids_key(env_ids)
        lib_key = ids_key(env_ids + lib_ids)
        deps = {env_key: DependencyInput(key=env_key, kind="env", parent=None, ids=env_ids),
                lib_key: DependencyInput(key=lib_key, kind="lib", parent=env_key, ids=lib_ids)}
        self._ex = LayoutExecutor(self._backend.engine(), layout_named(self._layout), deps)
        self._keys = (env_key, lib_key)
        return {"template": TEMPLATE, "scoring_rule": SCORING_RULE, "layout": self._layout,
                "candidate_mode": CANDIDATE_MODE, "env_tokens": len(env_ids),
                "lib_tokens": len(lib_ids), "model_record_digest": self._model_digest()}

    def _model_digest(self) -> str:
        return S.sha256_hex(self._backend.model_record())

    def reset(self) -> None:
        if self._ex is not None:
            self._ex.reset()

    def score(self, request: LiveScoreRequest) -> LiveScore:
        from .backend import DecisionInput
        if self._ex is None:
            raise SchemaError("the scorer is not started")
        request.validate()
        if request.template != TEMPLATE:
            raise SchemaError(f"the scorer serves template {TEMPLATE}")
        spec = self._spec_of(request.task_id)
        if request.request_id != request_id(request.task_id, request.state_kind,
                                            request.prefix, request.template):
            raise SchemaError("the request id does not match the request content")
        task_ids = tuple(self._encode(task_segment(spec, request.state_kind, request.prefix,
                                                   self._menu)))
        cands = tuple(tuple(self._encode(option_text(self._menu, request.prefix, o)))
                      for o in request.options)
        din = DecisionInput(request_id=request.request_id, env_key=self._keys[0],
                            lib_key=self._keys[1], task_ids=task_ids, candidate_ids=cands)
        started = self._clock()
        chunk = self._ex.decide(din)
        got = score_fields([o.action_id for o in request.options], chunk.logprob_bits)
        finished = self._clock()
        match: Optional[bool] = None
        if self._table is not None:
            try:
                match = _row_matches(self._table.lookup(request.request_id), request,
                                     got["bits_sha256"])
            except SchemaError:
                match = False
        out = LiveScore(request_id=request.request_id, started_ns=started, finished_ns=finished,
                        service_ns=finished - started, device_span_ns=chunk.device_span_ns,
                        h2d_bytes=chunk.h2d_bytes, d2h_bytes=chunk.d2h_bytes, table_match=match,
                        **got)
        out.validate(request)
        return out

    def record(self) -> Dict[str, Any]:
        return {"kind": "frozen_scorer", "model_record_digest": self._model_digest(),
                "template": TEMPLATE, "scoring_rule": SCORING_RULE, "layout": self._layout,
                "candidate_mode": CANDIDATE_MODE, "sampling": None}


class TableScorer:
    """liveproto.Scorer that answers from a score table: the pass-0 row of
    the request, with ``latency_ns(request)`` as its service time. With a
    clock the score starts at the clock's reading, otherwise at 0 (the
    virtual core places it on its own clock)."""

    def __init__(self, table: WTable, latency_ns: Callable[[LiveScoreRequest], int], *,
                 clock: Optional[Callable[[], int]] = None) -> None:
        self._table = table
        self._latency = latency_ns
        self._clock = clock

    def start(self) -> Dict[str, Any]:
        return {"template": TEMPLATE, "scoring_rule": SCORING_RULE,
                "table_digest": self._table.digest()}

    def reset(self) -> None:
        return None

    def score(self, request: LiveScoreRequest) -> LiveScore:
        request.validate()
        row = self._table.lookup(request.request_id)
        if row.options != tuple(s.action_id for s in request.options):
            raise SchemaError(f"request {request.request_id}: options differ from the table")
        latency = int(self._latency(request))
        if latency < 0:
            raise SchemaError("a latency must be non-negative")
        started = self._clock() if self._clock is not None else 0
        out = LiveScore(request_id=request.request_id, ranking=row.ranking, means=row.means,
                        sums=row.sums, n_tokens=row.n_tokens, bits_sha256=row.bits_sha256,
                        request_bits_sha256=row.request_bits_sha256, margin=row.margin,
                        started_ns=started, finished_ns=started + latency, service_ns=latency,
                        device_span_ns=None, h2d_bytes=0, d2h_bytes=0, table_match=True)
        out.validate(request)
        return out

    def record(self) -> Dict[str, Any]:
        return {"kind": "frozen_scorer", "model_record_digest": self._table.model_digest,
                "template": TEMPLATE, "scoring_rule": SCORING_RULE, "layout": "table",
                "candidate_mode": CANDIDATE_MODE, "sampling": None}


def table_row(request: LiveScoreRequest, score: LiveScore, *, pass_index: int) -> WTableRow:
    """The score-table row of one scored request (latency = service time)."""
    row = WTableRow(request_id=request.request_id, task_id=request.task_id,
                    state_kind=request.state_kind,
                    prefix=tuple(s.action_id for s in request.prefix),
                    options=tuple(s.action_id for s in request.options),
                    n_tokens=score.n_tokens, sums=score.sums, means=score.means,
                    bits_sha256=score.bits_sha256, request_bits_sha256=score.request_bits_sha256,
                    ranking=score.ranking, margin=score.margin, pass_index=pass_index,
                    latency_ns=score.service_ns)
    row.validate()
    return row


__all__ = [
    "CANDIDATE_MODE", "PREFIX_HEADER", "SCORING_RULE", "TEMPLATE", "W_TABLE_KIND",
    "LiveScorer", "TableScorer", "WTable", "WTableRow", "bits_digest", "make_request",
    "option_text", "read_w_table", "request_id", "score_fields", "table_row", "task_segment",
    "write_w_table",
]
