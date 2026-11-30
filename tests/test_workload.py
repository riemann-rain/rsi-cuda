"""Tests for rsi.workload: the requests of a simulated logic run, their
prompt segments and candidates, the token workload and the exact selection.

The logic runs are regenerated from the committed fixtures into a temporary
directory (arms A3 and A2, seed set ``fixed``). Every count quoted here is a
simulated trace value: a property of the fixtures and the simulator, not a
measurement and not a project result. The reference proofs of the eval-phase
tasks are opened in one test, with the purpose that the consistency checks
use, to show that no prompt carries one."""

import dataclasses
import json
import struct
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from rsi import replay as R
from rsi import schema as S
from rsi import theorem as T
from rsi import workload as W
from rsi.proposer import instantiate_macro

from tests.physical_fakes import CEILINGS, tiny_workload

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "configs" / "stage1.json"
SEQUENCES = ("seq_00", "seq_01", "seq_02", "seq_03")

_TMP = None
_RUNS = {}
_WORKLOADS = {}


def setUpModule():
    global _TMP
    _TMP = tempfile.TemporaryDirectory()


def tearDownModule():
    _TMP.cleanup()


def store():
    return T.FixtureStore(REPO / "fixtures")


def logic_run(arm):
    """One regenerated logic run per arm, cached for the module (simulated)."""
    if arm not in _RUNS:
        _RUNS[arm] = R.run_arm(CONFIG, arm, runs_root=Path(_TMP.name) / "runs", repo_root=REPO,
                               seed_set="fixed").run_dir
    return _RUNS[arm]


def workload(arm="A3"):
    if arm not in _WORKLOADS:
        _WORKLOADS[arm] = W.build_text_workload(logic_run(arm), store(), SEQUENCES)
    return _WORKLOADS[arm]


def rows(run_dir, name):
    return [json.loads(line) for line in (run_dir / name).read_text(encoding="utf-8").split("\n")
            if line]


def utf8(text):
    return list(text.encode("utf-8"))


def toy_tokens(w, **over):
    args = dict(encoder="toy-utf8", prepend_ids=(), ceilings=CEILINGS, max_positions=None)
    args.update(over)
    return W.tokenize_workload(w, utf8, **args)


def pattern(value):
    """The 32-bit pattern of a float that is exactly representable."""
    return struct.unpack("<I", struct.pack("<f", value))[0]


class TextWorkloadTests(unittest.TestCase):
    def test_text_workload_is_deterministic(self):
        first = workload()
        again = W.build_text_workload(logic_run("A3"), store(), SEQUENCES)
        self.assertEqual(W.text_digest(first), W.text_digest(again))
        self.assertEqual([r.to_dict() for r in first.requests],
                         [r.to_dict() for r in again.requests])
        self.assertEqual(W.workload_header(first), W.workload_header(again))
        # another choice of sequences is another workload
        part = W.build_text_workload(logic_run("A3"), store(), SEQUENCES[:2])
        self.assertNotEqual(W.text_digest(part), W.text_digest(first))
        self.assertEqual(part.sequences(), SEQUENCES[:2])

    def test_request_counts_for_the_fixed_seed_trace(self):
        # simulated trace values of the committed fixtures, arm A3, seed set fixed
        w = workload()
        self.assertEqual(w.counts["requests"], 438)
        self.assertEqual(w.counts["candidates"], 2545)
        self.assertEqual(w.counts["skipped_admission"], 120)
        self.assertEqual(w.counts["skipped_empty_menu"], 30)
        self.assertEqual(w.counts["per_sequence"],
                         {"seq_00": 110, "seq_01": 133, "seq_02": 84, "seq_03": 111})
        self.assertEqual(len(rows(logic_run("A3"), "decisions.jsonl")), 438 + 120 + 30)
        sizes = [len(r.candidates) for r in w.requests]
        self.assertEqual((min(sizes), max(sizes), sum(sizes)), (1, 12, 2545))
        self.assertEqual(sum(1 for r in w.requests
                             if any(c["kind"] == "macro" for c in r.candidates)), 37)
        self.assertEqual(w.sequences(), SEQUENCES)
        self.assertEqual((w.logic["arm"], w.logic["seed_set"]), ("A3", "fixed"))
        # arm A2 of the same fixtures (simulated trace values as well)
        a2 = workload("A2")
        self.assertEqual((a2.counts["requests"], a2.counts["candidates"]), (771, 4505))

    def test_candidates_are_fixed_menu_renderings_in_menu_order(self):
        w, st = workload(), store()
        menu = st.actions()
        decisions = {d["decision_id"]: d for d in rows(logic_run("A3"), "decisions.jsonl")}
        for request in w.requests:
            decision = decisions[request.source_decision_id]
            self.assertEqual([c["option_id"] for c in request.candidates], decision["menu"])
            self.assertEqual(request.logic_choice, decision["chosen"])
            view = st.view_of(request.task_id)
            for cand in request.candidates:
                steps = [S.Step.from_dict(s) for s in cand["steps"]]
                self.assertEqual(cand["text"], menu.render_steps(steps) + "\n")
                self.assertEqual(cand["text_sha256"], S.sha256_text(cand["text"]))
                self.assertEqual(cand["check_input_hash"], W.check_input_hash(
                    request.task_id, view.theorem_fingerprint, steps, cand["text"][:-1]))
                if cand["kind"] == "base":
                    binding = T.resolve_binding(menu.get(cand["option_id"]), view)
                    self.assertEqual(cand["steps"][0]["binding"], binding)
                    self.assertEqual(W.option_steps(cand["option_id"], view, menu, {}),
                                     tuple(steps))

    def test_macro_options_render_their_expansion(self):
        w, st = workload(), store()
        menu = st.actions()
        macros = {}
        for row in rows(logic_run("A3"), "library.jsonl"):
            if row["record_type"] == "macro":
                macros[(row["seq_id"], row["record"]["macro_id"])] = row["record"]
        seen = 0
        for request in w.requests:
            for cand in request.candidates:
                if cand["kind"] != "macro":
                    continue
                seen += 1
                record = macros[(request.seq_id, cand["option_id"])]
                steps = instantiate_macro(record, st.view_of(request.task_id), menu,
                                          T.resolve_binding)
                self.assertEqual([s.to_dict() for s in steps], cand["steps"])
                self.assertGreaterEqual(len(steps), 2)
                self.assertTrue(all(s.macro_id == cand["option_id"] for s in steps))
                self.assertEqual(cand["text"], menu.render_steps(steps) + "\n")
                self.assertEqual(len(cand["text"].rstrip("\n").split("\n")), len(steps))
        self.assertEqual(seen, 37)           # simulated trace value
        # an option that is neither a base action nor a visible macro is refused
        with self.assertRaises(W.WorkloadError):
            W.option_steps("no_such_option", st.view_of("tr_ring_01"), menu, {})

    def test_admission_and_empty_menu_decisions_are_not_requests(self):
        w = workload()
        decisions = rows(logic_run("A3"), "decisions.jsonl")
        admission = [d["decision_id"] for d in decisions if d["attempt_id"] is None]
        empty = [d["decision_id"] for d in decisions if d["attempt_id"] and not d["menu"]]
        self.assertEqual((len(admission), len(empty)), (120, 30))    # simulated trace values
        self.assertTrue(all(d["chosen"] == S.STOP_ACTION for d in decisions
                            if d["decision_id"] in empty))
        sources = {r.source_decision_id for r in w.requests}
        self.assertFalse(sources & set(admission))
        self.assertFalse(sources & set(empty))
        self.assertEqual(len(sources), len(decisions) - len(admission) - len(empty))
        # a menu of one option is still a request
        self.assertTrue(any(len(r.candidates) == 1 for r in w.requests))
        # the forbidden trap action stays a candidate where the logged menu has it
        trap = [a.action_id for a in store().actions().all() if a.forbidden]
        self.assertTrue(trap)
        self.assertTrue(any(c["option_id"] in trap for r in w.requests for c in r.candidates))

    def test_logged_choice_binding_equals_rederived_binding(self):
        w = workload()
        decisions = {d["decision_id"]: d for d in rows(logic_run("A3"), "decisions.jsonl")}
        for request in w.requests:
            decision = decisions[request.source_decision_id]
            chosen = next(c for c in request.candidates if c["option_id"] == decision["chosen"])
            merged = {}
            for step in chosen["steps"]:
                merged.update(step["binding"])
            self.assertEqual(merged, decision["binding"], request.request_id)

    def test_tampered_trace_is_refused(self):
        # a logged binding that the visible statement does not give, and a
        # record file that differs from the hashes file, refuse the workload
        run = logic_run("A3")
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / run.name
            copy.mkdir()
            for path in run.iterdir():
                (copy / path.name).write_bytes(path.read_bytes())
            lines = (copy / "decisions.jsonl").read_text(encoding="utf-8").split("\n")
            index = next(i for i, line in enumerate(lines)
                         if line and json.loads(line)["binding"])
            row = json.loads(lines[index])
            row["binding"] = dict(row["binding"], N=row["binding"].get("N", 0) + 1)
            lines[index] = S.canonical_json(row)
            with open(copy / "decisions.jsonl", "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(lines))
            with self.assertRaisesRegex(W.WorkloadError, "hashes file"):
                W.build_text_workload(copy, store(), SEQUENCES)
            hashes = json.loads((copy / "hashes.json").read_text(encoding="utf-8"))
            hashes["decisions"] = S.records_hash(
                json.loads(line) for line in lines if line)
            with open(copy / "hashes.json", "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(hashes) + "\n")
            with self.assertRaisesRegex(W.WorkloadError, "binding"):
                W.build_text_workload(copy, store(), SEQUENCES)

    def test_prompt_uses_the_neutral_name_and_no_label(self):
        w, st = workload(), store()
        labels = {"train", "dev", "heldout", "diag_same_source"}
        for task in st.tasks():
            labels.update((task.task_id, task.source_group, task.template_group, task.family_id,
                           task.operation_id, task.variant_group))
        texts = [w.preamble] + list(w.libraries)
        for request in w.requests + w.warmup:
            self.assertIn(f"theorem {W.NEUTRAL_THEOREM_NAME} ", request.task_text)
            self.assertTrue(request.task_text.endswith(
                f"\nState: {request.state_kind}\nNext step:\n"))
            spec = st.spec(request.task_id)
            self.assertEqual(request.task_text, W.task_text(spec, request.state_kind))
            self.assertNotIn(f"theorem {spec.theorem_name} ", request.task_text)
            texts.append(request.task_text)
            texts.extend(c["text"] for c in request.candidates)
        for text in set(texts):
            self.assertTrue(text.endswith("\n"))
            for label in labels:
                self.assertNotIn(label, text, label)
        # a declaration in front of the theorem is kept, on its own lines
        with_prefix = [r for r in w.requests if st.spec(r.task_id).decl_prefix.strip()]
        self.assertTrue(with_prefix)
        spec = st.spec(with_prefix[0].task_id)
        self.assertTrue(with_prefix[0].task_text.startswith(spec.decl_prefix + "\ntheorem "))

    def test_no_hidden_reference_body_in_any_text(self):
        # The reference bodies are read here with the purpose of the
        # consistency checks; the builder itself never opens them.
        w, st = workload(), store()
        bodies = T.heldout_reference_bodies(st, st.grant_hidden("consistency_check"))
        self.assertGreater(len(bodies), 0)
        norm = T.normalize_statement
        for text in [w.preamble] + list(w.libraries):
            for body in bodies.values():
                self.assertNotIn(body, norm(text))
        own_macro = 0
        for request in w.requests + w.warmup:
            for task_id, body in bodies.items():
                self.assertNotIn(body, norm(request.task_text))
                for cand in request.candidates:
                    if body not in norm(cand["text"]):
                        continue
                    # only the expansion of a published macro on the task's own
                    # visible statement can coincide with that task's reference
                    self.assertEqual((cand["kind"], request.task_id), ("macro", task_id))
                    own_macro += 1
        self.assertGreater(own_macro, 0)
        source = (REPO / "rsi" / "workload.py").read_text(encoding="utf-8")
        for word in ("grant_hidden", "goal_graph", "hidden_proof", "Solution.lean"):
            self.assertNotIn(word, source)

    def test_library_text_has_no_macro_id_or_fingerprint(self):
        w = workload()
        records = [row["record"] for row in rows(logic_run("A3"), "library.jsonl")
                   if row["record_type"] == "macro"]
        self.assertTrue(records)
        self.assertEqual(w.libraries[0], "Library macros:\n- none\n")
        self.assertEqual(W.library_text(()), w.libraries[0])
        self.assertGreater(len(w.libraries), 1)
        for text in w.libraries:
            self.assertTrue(text.startswith("Library macros:\n"))
            for record in records:
                for value in (record["macro_id"], record["env_fingerprint"],
                              record["certificate_id"], record["candidate_id"]):
                    self.assertNotIn(value, text)
        record = records[0]
        line = W.library_text([record]).split("\n")[1]
        self.assertEqual(line, "- macro 1: " + " ; ".join(s["action_id"]
                                                             for s in record["transform"])
                         + " | slots: " + ", ".join(record["slots"]))
        # macros are sorted by id and numbered from 1
        other = dict(record, macro_id="mac-0000", slots=["z"])
        both = W.library_text([record, other]).split("\n")
        self.assertTrue(both[1].startswith("- macro 1: ") and both[1].endswith("| slots: z"))
        self.assertTrue(both[2].startswith("- macro 2: "))
        self.assertEqual(W.workload_header(w)["libraries"][1]["n_macros"], 1)

    def test_dependency_events(self):
        w = workload()
        for seq_id in SEQUENCES:
            events = [(r.ordinal, r.event_before) for r in w.requests
                      if r.seq_id == seq_id and r.event_before]
            self.assertEqual([e for _, e in events], ["sequence_start", "library_change"])
            self.assertEqual(events[0][0], 0)
        self.assertEqual(w.counts["events"], {"sequence_start": 4, "library_change": 4})
        # simulated trace values: the position of the library change per sequence
        self.assertEqual([r.ordinal for r in w.requests if r.event_before == "library_change"],
                         [51, 71, 19, 20])
        self.assertEqual(sum(1 for r in w.requests if r.event_before), 8)
        macros = {row["seq_id"]: row["record"] for row in rows(logic_run("A3"), "library.jsonl")
                  if row["record_type"] == "macro"}
        previous = None
        for request in w.requests:
            if request.event_before == "sequence_start":
                self.assertEqual(request.event_logical_ns, 0)
            elif request.event_before == "library_change":
                # the logical time of the event is the time the macro became visible
                visible = macros[request.seq_id]["visible_ns"]
                self.assertEqual(request.event_logical_ns, visible)
                self.assertLessEqual(visible, request.logical_ns)
                self.assertGreater(visible, previous.logical_ns)
                self.assertNotEqual(request.library_key, previous.library_key)
            else:
                self.assertEqual(request.library_key, previous.library_key)
            previous = request
        self.assertEqual(workload("A2").counts["events"],
                         {"sequence_start": 4, "library_change": 0})
        self.assertEqual(len(workload("A2").libraries), 1)

    def test_items_follow_logged_order(self):
        w = workload()
        items = w.items("seq_02")
        self.assertEqual([i.kind for i in items[:2]], ["event", "request"])
        self.assertEqual(sum(1 for i in items if i.kind == "request"), 84)
        self.assertEqual([i.event for i in items if i.kind == "event"],
                         ["sequence_start", "library_change"])
        requests = [i for i in items if i.kind == "request"]
        self.assertEqual([i.request.ordinal for i in requests], list(range(84)))
        self.assertEqual([i.event for i in requests if i.event],
                         ["sequence_start", "library_change"])
        change = next(k for k, i in enumerate(items)
                      if i.kind == "event" and i.event == "library_change")
        self.assertEqual(items[change].library_key, items[change + 1].request.library_key)
        self.assertEqual(items[change].logical_ns, items[change + 1].request.event_logical_ns)
        short = w.items("seq_02", limit=8)
        self.assertEqual(short, items[:9])
        with self.assertRaises(W.WorkloadError):
            w.items("seq_99")
        with self.assertRaises(W.WorkloadError):
            w.items("seq_02", limit=0)

    def test_request_ids_are_stable_and_unique(self):
        w = workload()
        ids = [r.request_id for r in w.requests + w.warmup]
        self.assertEqual(len(set(ids)), len(ids))
        again = W.build_text_workload(logic_run("A3"), store(), SEQUENCES)
        self.assertEqual(ids, [r.request_id for r in again.requests + again.warmup])
        for request in w.requests[:20]:
            self.assertEqual(request.request_id, S.stable_id(
                "req", W.PROMPT_TEMPLATE_VERSION, request.seq_id, request.task_id,
                request.attempt_no, request.step_index, request.state_kind,
                S.sha256_text(w.libraries[request.library_key]), request.task_sha256,
                [c["text_sha256"] for c in request.candidates]))
            # no arm, layout, cell or pass enters a request id
            self.assertTrue(request.request_id.startswith("req-"))
        keys = [(r.seq_id, r.task_id, r.attempt_no, r.step_index) for r in w.requests]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual([r.ordinal for r in w.requests if r.seq_id == "seq_01"],
                         list(range(133)))

    def test_warmup_requests_come_from_dev_tasks_only(self):
        w, st = workload(), store()
        dev = sorted(t.task_id for t in st.tasks("dev"))
        self.assertEqual([r.task_id for r in w.warmup], dev)
        arrived = {r.task_id for r in w.requests}
        self.assertFalse(arrived & set(dev))
        menu = st.actions()
        for request in w.warmup:
            self.assertEqual((request.seq_id, request.library_key, request.state_kind),
                             (W.WARMUP_SEQ_ID, 0, "open"))
            self.assertIsNone(request.source_decision_id)
            self.assertIsNone(request.logic_choice)
            self.assertIsNone(request.event_before)
            view = st.view_of(request.task_id)
            want = [a for a in menu.ids("open") if T.resolve_binding(menu.get(a), view) is not None]
            self.assertEqual([c["option_id"] for c in request.candidates], want)
            self.assertTrue(all(c["kind"] == "base" for c in request.candidates))
        self.assertEqual(w.warmup, workload("A2").warmup)     # they do not depend on the trace


class TokenWorkloadTests(unittest.TestCase):
    def test_ceilings_refuse_instead_of_truncating(self):
        w = workload()
        full = toy_tokens(w)
        header = W.token_header(w, full, CEILINGS)
        counts = header["counts"]
        longest = max(len(c) for r in w.requests + w.warmup for c in
                      full.candidate_ids[r.request_id])
        limits = {"max_prefix_tokens": counts["prefix_tokens_max"],
                  "max_task_tokens": max(len(v) for v in full.task_ids.values()),
                  "max_candidate_tokens": longest,
                  "max_candidates": max(len(r.candidates) for r in w.requests + w.warmup)}
        self.assertEqual(W.token_digest(toy_tokens(w, ceilings=limits)), W.token_digest(full))
        for name in limits:
            tight = dict(limits, **{name: limits[name] - 1})
            with self.assertRaisesRegex(W.WorkloadError, name):
                toy_tokens(w, ceilings=tight)
        positions = max(len(full.preamble_ids) + len(full.library_ids[r.library_key])
                        + len(full.task_ids[r.request_id])
                        + max(len(c) for c in full.candidate_ids[r.request_id])
                        for r in w.requests + w.warmup)
        toy_tokens(w, max_positions=positions)
        with self.assertRaisesRegex(W.WorkloadError, "positions"):
            toy_tokens(w, max_positions=positions - 1)
        with self.assertRaises(W.WorkloadError):
            toy_tokens(w, ceilings=dict(CEILINGS, extra=1))
        with self.assertRaises(W.WorkloadError):
            W.tokenize_workload(w, lambda text: [], encoder="none", prepend_ids=(),
                                ceilings=CEILINGS, max_positions=None)
        with self.assertRaises(W.WorkloadError):
            W.tokenize_workload(w, lambda text: [1.5], encoder="none", prepend_ids=(),
                                ceilings=CEILINGS, max_positions=None)
        # nothing was shortened: every id list is the whole text
        request = w.requests[0]
        self.assertEqual(list(full.task_ids[request.request_id]), utf8(request.task_text))

    def test_segments_are_tokenised_alone(self):
        w = tiny_workload()
        calls = []

        def encode(text):
            calls.append(text)
            # an encoder whose ids depend on the whole text it is given: joined
            # text would give other ids than the segments one by one
            return [len(text)] + [ord(ch) for ch in text]

        t = W.tokenize_workload(w, encode, encoder="stub", prepend_ids=(7, 8),
                                ceilings=CEILINGS, max_positions=None)
        texts = {w.preamble} | set(w.libraries)
        for request in w.requests + w.warmup:
            texts.add(request.task_text)
            texts.update(c["text"] for c in request.candidates)
        self.assertEqual(sorted(calls), sorted(texts))          # each distinct text once
        self.assertEqual(t.prepend_ids, (7, 8))
        self.assertEqual(list(t.preamble_ids), encode(w.preamble))
        for key, text in enumerate(w.libraries):
            self.assertEqual(list(t.library_ids[key]), encode(text))
        request = w.requests[2]
        self.assertEqual(list(t.task_ids[request.request_id]), encode(request.task_text))
        self.assertEqual([list(c) for c in t.candidate_ids[request.request_id]],
                         [encode(c["text"]) for c in request.candidates])
        # the input of a request is the concatenation of the segment id lists
        deps = t.dependencies()
        d = t.decision_input(request)
        prompt = deps[d.env_key].ids + deps[d.lib_key].ids + d.task_ids
        self.assertEqual(list(prompt), [7, 8] + encode(w.preamble)
                         + encode(w.libraries[request.library_key]) + encode(request.task_text))
        self.assertNotEqual(list(prompt), [7, 8] + encode(
            w.preamble + w.libraries[request.library_key] + request.task_text))
        row = W.token_row(t, request)
        self.assertEqual(row["n_candidate_tokens"], [len(c) for c in row["candidate_ids"]])
        self.assertEqual(row["n_task_tokens"], len(row["task_ids"]))

    def test_dependency_keys_are_hashes_of_exact_id_sequences(self):
        w = workload()
        t = toy_tokens(w, prepend_ids=(1, 2))
        prefix = [1, 2] + utf8(w.preamble)
        self.assertEqual(t.env_key(), S.sha256_hex(prefix))
        deps = t.dependencies()
        self.assertEqual(len(deps), 1 + len(w.libraries))
        env = deps[t.env_key()]
        self.assertEqual((env.kind, env.parent, list(env.ids)), ("env", None, prefix))
        for key, text in enumerate(w.libraries):
            lib = deps[t.lib_key(key)]
            self.assertEqual(t.lib_key(key), S.sha256_hex(prefix + utf8(text)))
            self.assertEqual((lib.kind, lib.parent, list(lib.ids)),
                             ("lib", t.env_key(), utf8(text)))
        self.assertEqual(len(set(deps)), len(deps))
        with self.assertRaises(W.WorkloadError):
            t.lib_key(len(w.libraries))
        request = w.requests[60]
        d = t.decision_input(request)
        self.assertEqual((d.request_id, d.env_key, d.lib_key),
                         (request.request_id, t.env_key(), t.lib_key(request.library_key)))
        self.assertTrue(all(len(c) >= 1 for c in d.candidate_ids))
        # other prepend ids give other keys and another digest
        other = toy_tokens(w)
        self.assertNotEqual(other.env_key(), t.env_key())
        self.assertNotEqual(W.token_digest(other), W.token_digest(t))
        self.assertEqual(W.token_digest(toy_tokens(w)), W.token_digest(other))
        header = W.token_header(w, other, CEILINGS)
        self.assertEqual(header["dependency_keys"],
                         {"env": other.env_key(),
                          "lib": [other.lib_key(k) for k in range(len(w.libraries))]})
        # simulated trace values of the byte-level encoder
        self.assertEqual(header["counts"], {"prefix_tokens_max": 694, "task_tokens_max": 314,
                                            "candidate_tokens_max": 340,
                                            "candidate_tokens_total": 77931})
        self.assertEqual([r["request_id"] for r in header["warmup"]],
                         [r.request_id for r in w.warmup])


class SelectionTests(unittest.TestCase):
    def test_selection_is_exact_and_ties_go_to_the_lower_position(self):
        values = ((-0.5, -0.25), (-0.375,), (-1.0, -0.5, -0.25), (-0.375, -0.375))
        sel = W.select([[pattern(v) for v in row] for row in values])
        self.assertEqual(sel.sums, (Fraction(-3, 4), Fraction(-3, 8), Fraction(-7, 4),
                                    Fraction(-3, 4)))
        self.assertEqual(sel.means, (Fraction(-3, 8), Fraction(-3, 8), Fraction(-7, 12),
                                     Fraction(-3, 8)))
        self.assertEqual(sel.n_tokens, (2, 1, 3, 2))
        # three candidates tie on the mean: the lower menu position wins
        self.assertEqual(sel.choice_index, 0)
        self.assertEqual(sel.ranking, (0, 1, 3, 2))
        self.assertEqual(sel.margin, Fraction(0))
        self.assertEqual(sel.bits_sha256, S.sha256_hex([[pattern(v) for v in row]
                                                        for row in values]))
        one = W.select([[pattern(-2.0)]])
        self.assertEqual((one.choice_index, one.ranking, one.margin), (0, (0,), None))
        best = W.select([[pattern(-3.0)], [pattern(-1.0), pattern(-2.0)], [pattern(-1.25)]])
        self.assertEqual((best.choice_index, best.margin), (2, Fraction(1, 4)))
        # exact where a float sum is not: 2**24 + 1 is no 32-bit float
        big, small = pattern(-16777216.0), pattern(-1.0)
        self.assertEqual(W.select([[big, small]]).sums[0], Fraction(-16777217))
        # every finite pattern converts exactly; the two zeros are equal
        for value in (0.0, -0.0, 1.0, -1.5, 3.0e-45, 1.1754942e-38, 3.4028235e38, -7.25e-12):
            bits = pattern(value)
            exact = Fraction(struct.unpack("<f", struct.pack("<I", bits))[0])
            self.assertEqual(W.bits_to_fraction(bits), exact, value)
            self.assertEqual(W.select([[bits]]).sums[0], exact, value)
        self.assertEqual(W.bits_to_fraction(0x00000001), Fraction(1, 1 << 149))
        self.assertEqual(W.bits_to_fraction(0x80000000), 0)
        # patterns that are not a finite number are refused, never ranked
        for bits in (0x7FC00000, 0xFFC00001, 0x7F800000, 0xFF800000):
            with self.assertRaises(W.WorkloadError):
                W.bits_to_fraction(bits)
            with self.assertRaises(W.WorkloadError):
                W.select([[pattern(-1.0)], [bits]])
        for bad in (-1, 1 << 32, True, 1.0, "1", None):
            with self.assertRaises(W.WorkloadError):
                W.bits_to_fraction(bad)
            with self.assertRaises(W.WorkloadError):
                W.select([[bad]])
        for empty in ([], [[]], [[pattern(-1.0)], []]):
            with self.assertRaises(W.WorkloadError):
                W.select(empty)

    def test_choice_record_carries_the_chosen_check_input(self):
        request = tiny_workload().requests[2]           # three candidates
        bits = [[pattern(-0.5)] * len(c["text"]) for c in request.candidates]
        bits[1] = [pattern(-0.25)] * len(bits[1])
        sel = W.select(bits)
        record = W.choice_record(request, sel)
        record.validate()
        self.assertEqual((record.choice_index, record.choice_id), (1, "act_1"))
        self.assertEqual(record.check_input_hash, request.candidates[1]["check_input_hash"])
        self.assertEqual(record.margin, "1/4")
        self.assertEqual(record.score_sum[1], f"-{len(bits[1])}/4")
        self.assertEqual(record.n_tokens, tuple(len(b) for b in bits))
        self.assertEqual(record.logprob_bits_sha256, sel.bits_sha256)
        names = {f.name for f in dataclasses.fields(record)}
        self.assertFalse(names & {"arm", "layout", "cell", "block_no", "regime", "pass"})
        with self.assertRaises(W.WorkloadError):
            W.choice_record(request, W.select(bits[:2]))


if __name__ == "__main__":
    unittest.main()
