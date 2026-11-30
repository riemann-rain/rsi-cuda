"""Planted faults for the layout executor, and a small synthetic workload.

Each fault class is ``rsi.executor.LayoutExecutor`` with one hand-over point
replaced by a wrong version. A fault must change at least one returned bit
pattern; a check that compares the logical output of two layouts must then
report a difference. None of the classes is used outside tests.

``FAULTS`` maps a fault name to its class. ``faulty_factory(fault, cell)``
builds the executor factory a session driver takes: the named cell gets the
faulty executor and every other cell the plain one.

When a fault shows:

* ``candidate_state_not_renewed``: a request with at least two candidates
  (any layout);
* ``previous_task_state_reused``: two requests in a row with different task
  ids or dependencies (any layout);
* ``positions_shifted``: any request (any layout);
* ``library_keyed_by_index``: a layout that retains states, and two blocks
  whose libraries differ at the same position in the block's order of first
  use (for example the second library of two sequences).
"""

import hashlib
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from rsi.backend import ChunkResult, DecisionInput, DependencyInput
from rsi.executor import LayoutExecutor


class CandidateStateNotRenewed(LayoutExecutor):
    """Every candidate after the first is scored on the state that the
    candidate before it left behind, as a cache updated in place would give."""

    def _score_candidates(self, task_state, last, candidate_views):
        parts = []
        state, tail = task_state, last
        for view in candidate_views:
            parts.append(self.engine.score(state, tail, view))
            state, tail = self.engine.extend(state, view, want_last=True)
        return parts


class LibraryKeyedByIndex(LayoutExecutor):
    """The library state is filed under the position of its library in the
    block's order of first use (first library, second library, ...) and the
    file survives the block reset, so a later block gets the library state of
    an earlier one."""

    def __init__(self, engine, layout, deps):
        super().__init__(engine, layout, deps)
        self._filed = {}            # position in the order of first use -> state
        self._order = []            # lib keys of the current block, by first use

    def reset(self):
        super().reset()
        self._order = []

    def _position(self, key):
        if key not in self._order:
            self._order.append(key)
        return self._order.index(key)

    def _claim(self, kind, key, *, on_path):
        slot = super()._claim(kind, key, on_path=on_path)
        if kind != "lib" or slot is not None:
            return slot
        state = self._filed.get(self._position(key))
        if state is None:
            return None
        super()._store("lib", key, state, prefetched=False)
        return self._slots["lib"]

    def _store(self, kind, key, state, *, prefetched):
        super()._store(kind, key, state, prefetched=prefetched)
        if kind == "lib":
            self._filed.setdefault(self._position(key), state)


class PreviousTaskStateReused(LayoutExecutor):
    """The task pass of a request runs, but its candidates are scored on the
    state of the task pass before it."""

    def __init__(self, engine, layout, deps):
        super().__init__(engine, layout, deps)
        self._previous = None

    def _task_pass(self, lib_state, task_view):
        current = super()._task_pass(lib_state, task_view)
        previous, self._previous = self._previous, current
        return current if previous is None else previous


class PositionsShifted(LayoutExecutor):
    """Every segment that does not start the id buffer is read one position
    early: it begins with the last id of the segment before it and loses its
    own last id."""

    def _view(self, dev_ids, start, stop):
        if 0 < start < stop:
            return self.engine.view(dev_ids, start - 1, stop - 1)
        return self.engine.view(dev_ids, start, stop)


FAULTS: Dict[str, type] = {
    "candidate_state_not_renewed": CandidateStateNotRenewed,
    "library_keyed_by_index": LibraryKeyedByIndex,
    "previous_task_state_reused": PreviousTaskStateReused,
    "positions_shifted": PositionsShifted,
}


def faulty_factory(fault: str, cell: str) -> Callable[[Any, Any, str, Mapping[str, Any]], Any]:
    """An executor factory ``(engine, layout, cell, deps)``: the cell named
    here gets the executor with the planted fault, every other cell the
    plain executor."""
    faulty = FAULTS[fault]

    def build(engine, layout, cell_name, deps):
        return (faulty if cell_name == cell else LayoutExecutor)(engine, layout, deps)

    return build


# ---------------------------------------------------------------- synthetic workload
def encode(text: str) -> Tuple[int, ...]:
    return tuple(text.encode("utf-8"))


def key_of(ids: Sequence[int]) -> str:
    return hashlib.sha256(",".join(str(i) for i in ids).encode("ascii")).hexdigest()


class Workload:
    """Two sequences over one preamble. Each starts with the empty library
    and changes to a library of its own after some requests. ``sequences``
    maps a sequence id to its items in order: ``("event", name, keys)`` or
    ``("request", DecisionInput, follows_event)``."""

    PREAMBLE = "Task: pick the next step.\nBase actions (id: template):\n- a: \"x\"\n- b: \"y\"\n"
    LIBRARIES = ("Library macros:\n- none\n",
                 "Library macros:\n- macro 1: a ; b | slots: h\n",
                 "Library macros:\n- macro 1: b ; a | slots: h, k\n- macro 2: a ; a | slots: \n")
    CANDIDATES = (("a\n", "b\n"), ("exact h\n", "a\n", "a\n", "\n"), ("b\n",),
                  ("rw [h]\n  exact k\n", "exact k\n", "y"))

    def __init__(self, requests_per_part: int = 3) -> None:
        preamble = encode(self.PREAMBLE)
        libraries = [encode(text) for text in self.LIBRARIES]
        self.env_key = key_of(preamble)
        self.lib_keys = [key_of(preamble + ids) for ids in libraries]
        self.deps: Dict[str, DependencyInput] = {
            self.env_key: DependencyInput(self.env_key, "env", None, preamble)}
        for key, ids in zip(self.lib_keys, libraries):
            self.deps[key] = DependencyInput(key, "lib", self.env_key, ids)
        self.sequences: Dict[str, List[Tuple[Any, ...]]] = {}
        number = 0
        for seq_id, second in (("seq_a", 1), ("seq_b", 2)):
            items: List[Tuple[Any, ...]] = []
            for part, library in enumerate((0, second)):
                keys = (self.lib_keys[library],) if part else (self.env_key, self.lib_keys[0])
                items.append(("event", "library_change" if part else "sequence_start", keys))
                for index in range(requests_per_part):
                    task = encode(f"theorem t (n : Nat) : n + {number} = {number} + n\n"
                                  f"State: open\nNext step:\n")
                    candidates = tuple(encode(text)
                                       for text in self.CANDIDATES[number % len(self.CANDIDATES)])
                    request = DecisionInput(f"req-{number:03d}", self.env_key,
                                            self.lib_keys[library], task, candidates)
                    items.append(("request", request, index == 0))
                    number += 1
            self.sequences[seq_id] = items

    def requests(self, seq_id: Optional[str] = None) -> List[DecisionInput]:
        names = [seq_id] if seq_id is not None else list(self.sequences)
        return [item[1] for name in names for item in self.sequences[name]
                if item[0] == "request"]


def run_block(executor: Any, items: Sequence[Tuple[Any, ...]]) -> List[ChunkResult]:
    """One block as a driver runs it: reset, then every item in order. An
    event is a prefetch chunk under a layout with ``prefetch == "events"`` and
    nothing under any other layout."""
    executor.reset()
    results = []
    for item in items:
        if item[0] == "event":
            if executor.layout.prefetch == "events":
                results.append(executor.prefetch(item[2]))
        else:
            results.append(executor.decide(item[1]))
    return results


def decision_bits(results: Sequence[ChunkResult]) -> Dict[str, Tuple[Tuple[int, ...], ...]]:
    return {r.request_id: r.logprob_bits for r in results if r.kind == "decision"}
