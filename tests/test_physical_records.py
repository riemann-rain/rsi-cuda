"""Tests for the physical-layer part of rsi.schema: the vocabularies, the two
banners and the four records (score request, choice, chunk, block). Every
value here is synthetic: no backend runs and nothing is measured."""

import dataclasses
import unittest
from fractions import Fraction

from rsi import resource as R
from rsi import schema as S

H = "0" * 64
H2 = "1" * 64
TASK_TEXT = "theorem t (a : Nat) : a = a\nState: open\nNext step:\n"


def step(action_id, macro_id=None, index=None):
    return {"action_id": action_id, "binding": {}, "macro_id": macro_id,
            "macro_step_index": index}


def candidate(option_id, text, *, kind="base", steps=None):
    return {"option_id": option_id, "kind": kind,
            "steps": [step(option_id)] if steps is None else steps, "text": text,
            "text_sha256": S.sha256_text(text), "check_input_hash": H}


def macro_candidate(macro_id="mac-1"):
    return candidate(macro_id, "intro x\nring\n", kind="macro",
                     steps=[step("intro_x", macro_id, 0), step("ring_close", macro_id, 1)])


def request_dict(**over):
    d = {"request_id": "req-0", "seq_id": "seq_00", "ordinal": 0, "task_id": "tr_ring_01",
         "attempt_no": 1, "step_index": 0, "state_kind": "open", "source_decision_id": "dec-0",
         "library_key": 1, "theorem_fingerprint": H, "task_text": TASK_TEXT,
         "task_sha256": S.sha256_text(TASK_TEXT),
         "candidates": [macro_candidate(), candidate("ring_close", "ring\n"),
                        candidate("simp_close", "simp\n")],
         "logic_choice": "ring_close", "logical_ns": 5, "event_before": "library_change",
         "event_logical_ns": 4}
    d.update(over)
    return d


def choice_dict(**over):
    # means -9/16, -1/2 and -5/2: position 1 is chosen, 1/16 ahead of position 0
    d = {"request_id": "req-0", "seq_id": "seq_00", "ordinal": 0, "task_id": "tr_ring_01",
         "attempt_no": 1, "step_index": 0, "option_ids": ["mac-1", "ring_close", "simp_close"],
         "n_tokens": [4, 1, 2], "score_sum": ["-9/4", "-1/2", "-5/1"], "choice_index": 1,
         "choice_id": "ring_close", "ranking": [1, 0, 2], "margin": "1/16",
         "logprob_bits_sha256": H, "check_input_hash": H2}
    d.update(over)
    return d


def chunk_dict(**over):
    d = {"block_no": 3, "chunk_no": 7, "regime": "asap", "cell": "on_demand-twin",
         "layout": "on_demand", "seq_id": "seq_00", "kind": "decision", "request_id": "req-0",
         "event": None, "event_position": False, "clock": "fake", "status": "simulated",
         "release_ns": None, "queue_wait_ns": None, "release_lag_ns": None, "start_ns": 100,
         "end_ns": 160, "pre_sync_ns": 1, "prep_ns": 4, "launch_ns": 30, "wait_ns": 20,
         "select_ns": 5, "service_ns": 60, "device_span_ns": 45, "dep_span_ns": 0,
         "h2d_bytes": 96, "d2h_bytes": 28, "h2d_calls": 1, "d2h_calls": 1, "forward_calls": 3,
         "positions": 12, "deps": [["env", "hot"], ["lib", "hot"]], "state_bytes": 4096}
    d.update(over)
    return d


def block_dict(**over):
    d = {"block_no": 3, "regime": "asap", "cycle": 0, "unit": 1, "row": 2, "position": 0,
         "seq_id": "seq_00", "cell": "prefetch_deps", "layout": "prefetch_deps",
         "role": "primary", "clock": "fake", "status": "simulated", "n_requests": 8,
         "n_events": 2, "n_prefetch": 2, "start_ns": 1000, "end_ns": 1900, "wall_ns": 900,
         "path_ns": 700, "off_path_ns": 150, "event_path_ns": 200, "steady_path_ns": 500,
         "device_span_ns": 640, "latency_ns": None, "event_latency_ns": None,
         "queue_wait_ns": None, "load": None, "sentinel_ns": 60, "host_sentinel_ns": None,
         "gap_overrun_ns": 0, "cold_loads": 0, "hot_loads": 14, "prefetch_loads": 3,
         "prefetch_used": 3, "prefetch_wasted": 0, "prefetch_stale": 0, "prefetch_timely": None,
         "prefetch_late": None, "evictions": 1, "h2d_bytes": 800, "d2h_bytes": 240,
         "h2d_calls": 10, "d2h_calls": 8, "forward_calls": 30, "positions": 400,
         "hbm_allocated_peak_bytes": 2048, "hbm_allocated_start_bytes": 1024,
         "hbm_reserved_bytes": 4096, "state_bytes_peak": 512, "device_free_start_bytes": 9000,
         "device_free_end_bytes": 9000, "device_total_bytes": 16000,
         "allocator_events": {"num_alloc_retries": 0, "num_ooms": 0},
         "host_working_set_bytes": None, "host_cpu_ns": None, "sensors": None,
         "logical_hash": H, "complete": True}
    d.update(over)
    return d


PACED_BLOCK = {"regime": "paced", "latency_ns": 5000, "event_latency_ns": 900,
               "queue_wait_ns": 300, "load": "7/9", "prefetch_timely": 2, "prefetch_late": 1}
PACED_CHUNK = {"regime": "paced", "release_ns": 90, "queue_wait_ns": 10, "release_lag_ns": 2}


class RecordCase(unittest.TestCase):
    def accept(self, cls, data):
        rec = cls.from_dict(data)
        self.assertEqual(rec.to_dict(), data)
        self.assertEqual(cls.from_dict(rec.to_dict()).content_hash(), rec.content_hash())
        S.canonical_json(rec.to_dict())                      # no float anywhere
        return rec

    def refuse(self, cls, base, *overrides):
        for over in overrides:
            with self.assertRaises(S.SchemaError, msg=over):
                cls.from_dict(dict(base, **over))


class VocabularyTests(unittest.TestCase):
    def test_stage_and_schema_names(self):
        self.assertEqual(S.PHYSICAL_STAGE, "physical_factorial")
        self.assertIn(S.PHYSICAL_STAGE, S.STAGES)
        self.assertEqual(S.PHYSICAL_SCHEMA, "rsi-lean-physical/0.1.0")
        self.assertNotEqual(S.PHYSICAL_SCHEMA, S.SCHEMA_VERSION)
        # The stage is not one that the stage-1 config loader accepts; the two
        # layout labels stay reserved arms of the logic command; and the host
        # clock of this stage is no clock domain of the event envelope.
        self.assertNotIn(S.PHYSICAL_STAGE, S.IMPLEMENTED_STAGES)
        self.assertTrue({"B0", "B1"} <= set(S.RESERVED_ARMS))
        self.assertFalse({"B0", "B1"} & set(S.IMPLEMENTED_ARMS))
        self.assertIn("fake", S.CLOCK_DOMAINS)
        self.assertNotIn("perf_counter_ns", S.CLOCK_DOMAINS)

    def test_vocabularies(self):
        self.assertEqual(S.BACKEND_KINDS, ("toy", "torch_cpu", "torch_cuda"))
        self.assertEqual(S.DEVICE_CLASSES, ("toy", "cpu", "cuda"))
        self.assertEqual([kind.rsplit("_", 1)[-1] for kind in S.BACKEND_KINDS],
                         list(S.DEVICE_CLASSES))
        self.assertEqual(S.PHYSICAL_REGIMES, ("soak", "asap", "paced"))
        self.assertEqual(S.CHUNK_KINDS, ("decision", "prefetch", "sentinel"))
        self.assertEqual(S.PHYSICAL_CLOCKS, ("fake", "perf_counter_ns"))
        self.assertEqual(S.DEPENDENCY_EVENTS, ("sequence_start", "library_change"))
        self.assertEqual(S.IDENTITY_LABELS,
                         ("physical", "logical_difference", "nondeterministic_device"))
        self.assertEqual(S.CONTRAST_LABELS, ("outside_noise", "within_noise", "not_classified"))
        self.assertEqual(S.NUMBER_STATUSES, ("simulated", "measured"))
        self.assertTrue(set(S.NUMBER_STATUSES) < set(S.METRIC_STATUSES))
        self.assertEqual(S.DEPENDENCY_KINDS, ("env", "lib"))
        self.assertEqual(S.DEPENDENCY_LOADS, ("cold", "hot", "prefetch"))
        self.assertEqual(S.OPTION_KINDS, ("base", "macro"))
        self.assertEqual(S.CELL_ROLES, ("primary", "twin"))
        for name in ("PHYSICAL_STAGE", "BACKEND_KINDS", "ScoreRequest", "ChoiceRecord",
                     "ChunkRecord", "BlockRecord", "MEASURED_BANNER", "CELL_ROLES"):
            self.assertIn(name, S.__all__)
        self.assertFalse([name for name in S.__all__ if name.startswith("_")])

    def test_banners(self):
        toy, measured = S.SIMULATED_PHYSICAL_BANNER, S.MEASURED_BANNER
        self.assertTrue(toy.startswith("SIMULATED PHYSICAL: toy backend on a fake clock; "))
        self.assertIn("every cost is simulated", toy)
        self.assertIn("only byte counts of files and arrival counts are measured", toy)
        self.assertNotIn("every number", toy)
        self.assertTrue(measured.startswith("MEASURED on one machine in one session: "))
        self.assertIn("not reference values", measured)
        self.assertEqual(len({toy, measured, S.SIMULATED_BANNER}), 3)
        self.assertFalse(toy.startswith(S.SIMULATED_BANNER.split(":")[0] + ":"))
        for banner in (toy, measured):
            self.assertNotIn("\n", banner)
            self.assertEqual(banner, banner.strip())
            self.assertTrue(banner.endswith("not a project result."))
            for word in ("faster", "slower", "speed", "gain", "improv", "better", "worse"):
                self.assertNotIn(word, banner.lower())

    def test_run_manifest_takes_the_stage_without_a_new_field(self):
        manifest = {
            "schema_version": S.SCHEMA_VERSION, "run_id": "A3-fixed-0123456789ab-on_demand-twin",
            "stage": S.PHYSICAL_STAGE, "arm": "A3", "sequence_ids": ["seq_00"],
            "seeds": {"router": 1, "sim": 2, "arrivals": 3, "schedule": 41},
            "arrival_manifest_hash": H, "family_split_hash": H, "toolchain_digest": H,
            "library_snapshot_hash": H,
            "verification_scope": {"evidence_label": "sim_check", "simulated": True,
                                   "source": "replayed_logic_trace", "new_verdicts": 0,
                                   "lean": "not_run"},
            "device_inventory": {"kind": "simulated", "class": "toy", "count": 1,
                                 "inventory_digest": H},
            "resource_budget": {"max_prefix_tokens": 64, "max_requests": 12},
            "rule_digests": {"layouts": H, "scoring_rule": H}, "code_digest": H,
            "fixtures_digest": H, "config_digest": H, "env_fingerprint": H,
            "action_menu": ["ring_close"],
            "model": {"kind": "toy", "sampling": None, "trust_remote_code": False},
            "concurrency": {"prover_slots": 1, "scoring_slots": 1},
            "factors": {"arm": "A3", "layout": "on_demand", "physical_arm": "B0", "role": "twin",
                        "switches": {"retain": "sequence", "prefetch": "off"}}}
        first = S.RunManifest.from_dict(manifest)
        other = S.RunManifest.from_dict(dict(
            manifest, run_id="A3-fixed-0123456789ab-recompute",
            factors=dict(manifest["factors"], layout="recompute", physical_arm=None,
                         role="primary", switches={"retain": "none", "prefetch": "off"})))
        self.assertEqual(first.non_factor_diff(other), ())
        self.assertEqual((first.stage, first.arm, first.factors["physical_arm"]),
                         (S.PHYSICAL_STAGE, "A3", "B0"))


class ScoreRequestTests(RecordCase):
    def test_round_trip(self):
        rec = self.accept(S.ScoreRequest, request_dict())
        self.assertIsInstance(rec.candidates, tuple)
        self.assertEqual([f.name for f in dataclasses.fields(S.ScoreRequest)],
                         list(request_dict()))
        # a request that replays no logged decision, with one option and no event
        self.accept(S.ScoreRequest, request_dict(
            source_decision_id=None, logic_choice=None, event_before=None,
            event_logical_ns=None, candidates=[candidate("ring_close", "ring\n")]))
        # options with equal text stay separate rows
        self.accept(S.ScoreRequest, request_dict(
            candidates=[candidate("ring_close", "ring\n"), candidate("ring_nf_close", "ring\n")]))

    def test_segments_carry_their_digest_and_end_with_a_line_feed(self):
        cut = TASK_TEXT.rstrip("\n")
        self.refuse(S.ScoreRequest, request_dict(),
                    {"task_sha256": H2}, {"task_sha256": S.sha256_text(cut)},
                    {"task_text": cut, "task_sha256": S.sha256_text(cut)},
                    {"task_text": "", "task_sha256": S.sha256_text("")},
                    {"task_text": None}, {"task_sha256": "0" * 63},
                    {"candidates": [dict(candidate("ring_close", "ring\n"), text="ring",
                                         text_sha256=S.sha256_text("ring"))]},
                    {"candidates": [dict(candidate("ring_close", "ring\n"), text_sha256=H2)]},
                    {"candidates": [dict(candidate("ring_close", "ring\n"),
                                         check_input_hash="x")]})

    def test_candidates_are_menu_options(self):
        base, macro = candidate("ring_close", "ring\n"), macro_candidate()
        extra = dict(base, score=1)
        missing = {k: v for k, v in base.items() if k != "check_input_hash"}
        self.refuse(S.ScoreRequest, request_dict(logic_choice="ring_close"),
                    {"candidates": []}, {"candidates": None}, {"candidates": "ring_close"},
                    {"candidates": [base, "simp_close"]},
                    {"candidates": [extra]}, {"candidates": [missing]},
                    {"candidates": [dict(base, kind="generated")]},
                    {"candidates": [base, dict(base)]},                       # one id twice
                    {"candidates": [dict(base, steps=[])]},
                    {"candidates": [dict(base, steps="ring")]},
                    {"candidates": [dict(base, steps=[step("simp_close")])]},
                    {"candidates": [dict(base, steps=[step("ring_close")] * 2)]},
                    {"candidates": [dict(base, steps=[step("ring_close", "mac-1", 0)])]},
                    {"candidates": [dict(base, steps=[{"action_id": "ring_close"}])]},
                    {"candidates": [base, dict(macro, steps=macro["steps"][:1])]},
                    {"candidates": [base, dict(macro, option_id="mac-2")]},
                    {"candidates": [base, dict(macro, steps=[macro["steps"][0],
                                                             step("ring_close")])]},
                    {"candidates": [base, dict(macro, kind="base")]},
                    {"candidates": [dict(base, kind="macro")]})

    def test_logged_choice_event_and_integers(self):
        self.refuse(S.ScoreRequest, request_dict(),
                    {"logic_choice": "decide_close"}, {"logic_choice": "STOP"},
                    {"logic_choice": None}, {"source_decision_id": None},
                    {"source_decision_id": ""}, {"logic_choice": 1},
                    {"event_before": "task_arrival"}, {"event_logical_ns": None},
                    {"event_before": None}, {"event_logical_ns": -1},
                    {"logical_ns": 5.0}, {"logical_ns": -5}, {"logical_ns": None},
                    {"ordinal": True}, {"ordinal": -1}, {"attempt_no": "1"},
                    {"library_key": None}, {"step_index": 0.0}, {"state_kind": ""},
                    {"state_kind": "open now"}, {"request_id": "a b"}, {"seq_id": None},
                    {"theorem_fingerprint": "abc"}, {"surprise": 1})
        with self.assertRaises(S.SchemaError):
            S.ScoreRequest.from_dict({k: v for k, v in request_dict().items()
                                      if k != "logical_ns"})
        floating = request_dict()
        floating["candidates"][1]["steps"][0]["binding"] = {"k": 0.5}
        with self.assertRaises(S.SchemaError):
            S.ScoreRequest.from_dict(floating)


class ChoiceRecordTests(RecordCase):
    def test_round_trip(self):
        rec = self.accept(S.ChoiceRecord, choice_dict())
        self.assertEqual([f.name for f in dataclasses.fields(S.ChoiceRecord)], list(choice_dict()))
        # the sample follows the rule it stands for: largest mean, then menu order
        means = [Fraction(s) / n for s, n in zip(rec.score_sum, rec.n_tokens)]
        self.assertEqual(list(rec.ranking), sorted(range(3), key=lambda i: (-means[i], i)))
        self.assertEqual(Fraction(rec.margin), means[rec.ranking[0]] - means[rec.ranking[1]])
        self.accept(S.ChoiceRecord, choice_dict(
            option_ids=["ring_close"], n_tokens=[1], score_sum=["0/1"], choice_index=0,
            ranking=[0], margin=None))
        self.accept(S.ChoiceRecord, choice_dict(margin="0/1"))       # a tie
        # the logical record names no arm, layout, cell, pass or clock reading
        names = {f.name for f in dataclasses.fields(S.ChoiceRecord)}
        self.assertEqual(names & {"arm", "layout", "cell", "role", "regime", "block_no", "run_id",
                                  "clock", "status"}, set())
        self.assertFalse([n for n in names if n.endswith("_ns") or n.endswith("_bytes")])

    def test_shape_choice_and_ranking(self):
        self.refuse(S.ChoiceRecord, choice_dict(),
                    {"option_ids": []}, {"option_ids": None},
                    {"option_ids": ["ring_close", "ring_close", "simp_close"]},
                    {"option_ids": ["mac-1", "ring_close"]}, {"n_tokens": [4, 1]},
                    {"score_sum": ["-9/4", "-1/2"]}, {"ranking": [1, 0]},
                    {"n_tokens": [4, 0, 2]}, {"n_tokens": [4, True, 2]},
                    {"n_tokens": [4, 1.0, 2]}, {"n_tokens": None},
                    {"ranking": [1, 1, 2]}, {"ranking": [1, 0, 3]}, {"ranking": [1, 0, "2"]},
                    {"ranking": [1, 0, 2.0]}, {"ranking": [0, 1, 2]},
                    {"choice_index": 0}, {"choice_index": 3}, {"choice_index": -1},
                    {"choice_id": "simp_close"}, {"choice_id": "decide_close"},
                    {"margin": None}, {"margin": "-1/16"},
                    {"logprob_bits_sha256": "abc"}, {"check_input_hash": None},
                    {"cell": "on_demand"})
        self.refuse(S.ChoiceRecord, choice_dict(option_ids=["ring_close"], n_tokens=[1],
                                                score_sum=["0/1"], choice_index=0, ranking=[0],
                                                margin=None),
                    {"margin": "0/1"}, {"ranking": []}, {"choice_index": 1})

    def test_fractions_are_exact_and_canonical(self):
        for good in ("0/1", "-1/2", "7/1", "-123456789/1099511627776"):
            self.accept(S.ChoiceRecord, choice_dict(score_sum=["-9/4", good, "-5/1"]))
        self.refuse(S.ChoiceRecord, choice_dict(),
                    *({"score_sum": ["-9/4", bad, "-5/1"]}
                      for bad in ("2/4", "-0/1", "0/2", "1/0", "+1/2", "1/-2", "01/2", "1/02",
                                  " 1/2", "1/2 ", "1/2\n", "0.5", "-1", "1", "", "1/2/3", "nan",
                                  "1e3/1", None, 1, -0.5, Fraction(1, 2))),
                    {"margin": "2/32"}, {"margin": "0.0625"}, {"margin": 0.0625}, {"margin": 0})


class ChunkRecordTests(RecordCase):
    PREFETCH = {"kind": "prefetch", "request_id": None, "event": "sequence_start",
                "cell": "prefetch_deps", "layout": "prefetch_deps", "select_ns": 0,
                "end_ns": 155, "service_ns": 55, "d2h_bytes": 0, "d2h_calls": 0,
                "deps": [["env", "prefetch"], ["lib", "prefetch"]]}
    SENTINEL = {"kind": "sentinel", "request_id": None, "deps": [["env", "cold"], ["lib", "cold"]],
                "state_bytes": 0}

    def test_round_trip(self):
        rec = self.accept(S.ChunkRecord, chunk_dict())
        self.assertIsInstance(rec.deps, tuple)
        names = [f.name for f in dataclasses.fields(S.ChunkRecord)]
        self.assertEqual(names, list(chunk_dict()))
        self.assertTrue(set(R.PHYSICAL_COMPONENTS) <= set(names))
        self.accept(S.ChunkRecord, chunk_dict(**self.PREFETCH))
        self.accept(S.ChunkRecord, chunk_dict(**self.SENTINEL))
        self.accept(S.ChunkRecord, chunk_dict(event="library_change", event_position=True))
        self.accept(S.ChunkRecord, chunk_dict(event_position=True))
        self.accept(S.ChunkRecord, chunk_dict(clock="perf_counter_ns", status="measured",
                                              device_span_ns=None, dep_span_ns=None))
        self.accept(S.ChunkRecord, chunk_dict(deps=[], start_ns=0, end_ns=0, service_ns=0,
                                              pre_sync_ns=0, prep_ns=0, launch_ns=0, wait_ns=0,
                                              select_ns=0))
        # constructed in code, the pairs may be tuples
        direct = S.ChunkRecord(**dict(chunk_dict(), deps=(("env", "cold"), ("lib", "hot"))))
        direct.validate()
        self.assertEqual(direct.to_dict()["deps"], [["env", "cold"], ["lib", "hot"]])

    def test_partition_identity(self):
        base = chunk_dict()
        self.assertEqual(sum(base[name] for name in R.PHYSICAL_PARTITION), base["service_ns"])
        self.assertEqual(base["end_ns"] - base["start_ns"], base["service_ns"])
        for name in R.PHYSICAL_PARTITION + ("service_ns", "start_ns", "end_ns"):
            for delta in (1, -1):
                with self.assertRaises(S.SchemaError, msg=name):
                    S.ChunkRecord.from_dict(dict(base, **{name: base[name] + delta}))
        # a shift of the whole chunk, or between two parts, keeps the identity
        self.accept(S.ChunkRecord, dict(base, start_ns=base["start_ns"] + 9,
                                        end_ns=base["end_ns"] + 9))
        self.accept(S.ChunkRecord, dict(base, prep_ns=base["prep_ns"] + 2,
                                        wait_ns=base["wait_ns"] - 2))
        # no other field takes part in it
        self.accept(S.ChunkRecord, dict(base, device_span_ns=10 ** 9, dep_span_ns=10 ** 9,
                                        positions=0, state_bytes=0))

    def test_number_label(self):
        self.refuse(S.ChunkRecord, chunk_dict(),
                    {"status": "measured"}, {"clock": "perf_counter_ns"},
                    {"clock": "monotonic", "status": "measured"}, {"status": "not_measured"},
                    {"clock": None}, {"status": None}, {"clock": "fake", "status": "Simulated"})

    def test_kind_request_and_event(self):
        self.refuse(S.ChunkRecord, chunk_dict(),
                    {"kind": "warmup"}, {"request_id": None}, {"request_id": "a b"},
                    {"event": "task_arrival"}, {"event_position": 1}, {"event_position": None},
                    {"event": "sequence_start", "event_position": False},
                    {"regime": "burst"}, {"cell": ""}, {"layout": None}, {"seq_id": "a b"})
        self.refuse(S.ChunkRecord, chunk_dict(**self.PREFETCH),
                    {"request_id": "req-0"}, {"event": None}, {"event": "arrival"})
        self.refuse(S.ChunkRecord, chunk_dict(**self.SENTINEL),
                    {"request_id": "req-0"}, {"event": "sequence_start"},
                    {"event_position": True})

    def test_release_fields_exist_only_in_the_paced_regime(self):
        self.accept(S.ChunkRecord, chunk_dict(**PACED_CHUNK))
        self.accept(S.ChunkRecord, chunk_dict(**dict(PACED_CHUNK, release_lag_ns=None)))
        self.accept(S.ChunkRecord, chunk_dict(**dict(PACED_CHUNK, release_ns=100,
                                                     queue_wait_ns=0)))
        # a sentinel and a prefetch of a paced block need no release
        self.accept(S.ChunkRecord, chunk_dict(regime="paced", **self.SENTINEL))
        self.accept(S.ChunkRecord, chunk_dict(regime="paced", **self.PREFETCH))
        self.accept(S.ChunkRecord, chunk_dict(regime="paced", release_ns=40,
                                              **self.PREFETCH))
        self.refuse(S.ChunkRecord, chunk_dict(**PACED_CHUNK),
                    {"regime": "asap"}, {"regime": "soak"}, {"queue_wait_ns": 9},
                    {"queue_wait_ns": 11}, {"release_ns": 101}, {"release_ns": None},
                    {"queue_wait_ns": None}, {"release_lag_ns": -1}, {"release_ns": 90.0})
        self.refuse(S.ChunkRecord, chunk_dict(),
                    {"release_ns": 90}, {"queue_wait_ns": 0}, {"release_lag_ns": 0},
                    {"regime": "paced"}, {"regime": "soak", "release_ns": 100, "queue_wait_ns": 0})

    def test_counts_spans_and_dependencies(self):
        self.refuse(S.ChunkRecord, chunk_dict(),
                    {"h2d_bytes": -1}, {"d2h_bytes": 28.0}, {"h2d_calls": True},
                    {"forward_calls": None}, {"positions": "12"}, {"state_bytes": -4096},
                    {"block_no": -1}, {"chunk_no": 0.0}, {"device_span_ns": 45.0},
                    {"dep_span_ns": -1}, {"device_span_ns": True}, {"start_ns": None},
                    {"deps": [["env", "warm"]]}, {"deps": [["weights", "cold"]]},
                    {"deps": [["env"]]}, {"deps": [["env", "cold", "lib"]]}, {"deps": ["env"]},
                    {"deps": None}, {"deps": "env"}, {"deps": [[1, 2]]},
                    {"deps": [["env", "hot"], ["env", "cold"]]},
                    {"deps": [["lib", "hot"], ["env", "hot"], ["lib", "hot"]]}, {"note": "x"})
        self.accept(S.ChunkRecord, chunk_dict(deps=[["lib", "cold"]]))

    def test_messages_do_not_repeat_numbers(self):
        # A refused number is not printed: outside a record it would have no label.
        for over, digits in (({"wait_ns": -777123}, "777123"), ({"h2d_bytes": 96.125}, "96.125"),
                             ({"device_span_ns": -45045}, "45045"),
                             ({"release_ns": 90090.5}, "90090")):
            with self.assertRaises(S.SchemaError) as caught:
                S.ChunkRecord.from_dict(chunk_dict(**over))
            self.assertNotIn(digits, str(caught.exception), over)
        for over, digits in (({"device_total_bytes": -16000123}, "16000123"),
                             ({"host_cpu_ns": 70707.5}, "70707"),
                             ({"sensors": {"temperature_c": 54.25}}, "54.25"),
                             ({"allocator_events": {"num_ooms": -31337}}, "31337"),
                             ({"hbm_reserved_bytes": 4096.75}, "4096")):
            with self.assertRaises(S.SchemaError) as caught:
                S.BlockRecord.from_dict(block_dict(**over))
            self.assertNotIn(digits, str(caught.exception), over)
        with self.assertRaises(S.SchemaError) as caught:
            S.BlockRecord.from_dict(block_dict(**dict(PACED_BLOCK, load="0.739")))
        self.assertNotIn("739", str(caught.exception))
        with self.assertRaises(S.SchemaError) as caught:
            S.ChoiceRecord.from_dict(choice_dict(score_sum=["-9/4", "-0.4242", "-5/1"]))
        self.assertNotIn("4242", str(caught.exception))


class BlockRecordTests(RecordCase):
    def test_round_trip(self):
        self.accept(S.BlockRecord, block_dict())
        names = [f.name for f in dataclasses.fields(S.BlockRecord)]
        self.assertEqual(names, list(block_dict()))
        self.assertEqual(len(names), 58)
        self.assertTrue(set(R.PHYSICAL_BLOCK_STATES) <= set(names))
        self.accept(S.BlockRecord, block_dict(**PACED_BLOCK))
        self.accept(S.BlockRecord, block_dict(regime="soak"))
        self.accept(S.BlockRecord, block_dict(cell="on_demand-twin", layout="on_demand",
                                              role="twin"))
        # a backend without device figures: every maximum and state is null
        self.accept(S.BlockRecord, block_dict(
            clock="perf_counter_ns", status="measured", device_span_ns=None,
            hbm_allocated_peak_bytes=None, hbm_allocated_start_bytes=None,
            hbm_reserved_bytes=None, device_free_start_bytes=None, device_free_end_bytes=None,
            device_total_bytes=None, allocator_events=None, host_working_set_bytes=123456,
            host_cpu_ns=7000, host_sentinel_ns=900,
            sensors={"temperature_c": -3, "power_mw": None}))
        self.accept(S.BlockRecord, block_dict(allocator_events={}, sensors={}))
        self.accept(S.BlockRecord, block_dict(complete=False, logical_hash=None))
        self.accept(S.BlockRecord, block_dict(complete=False))

    def test_wall_and_path_identities(self):
        self.refuse(S.BlockRecord, block_dict(),
                    {"wall_ns": 899}, {"wall_ns": 901}, {"end_ns": 1901}, {"start_ns": 999},
                    {"end_ns": 999}, {"path_ns": 701}, {"event_path_ns": 201},
                    {"steady_path_ns": 499}, {"off_path_ns": 201},
                    {"path_ns": 800, "steady_path_ns": 600},
                    {"off_path_ns": -1}, {"sentinel_ns": None}, {"gap_overrun_ns": None},
                    {"wall_ns": 900.0})
        self.accept(S.BlockRecord, block_dict(off_path_ns=200))      # exactly the wall interval
        self.accept(S.BlockRecord, block_dict(path_ns=0, event_path_ns=0, steady_path_ns=0,
                                              off_path_ns=0))
        # no requests, no path; no prefetch chunk, nothing off the path
        self.refuse(S.BlockRecord, block_dict(),
                    {"n_requests": 0}, {"n_prefetch": 0},
                    {"n_prefetch": 0, "off_path_ns": 0}, {"n_prefetch": 0, "prefetch_loads": 0})
        self.accept(S.BlockRecord, block_dict(n_prefetch=0, off_path_ns=0, prefetch_loads=0,
                                              prefetch_used=0))
        self.accept(S.BlockRecord, block_dict(n_requests=0, path_ns=0, event_path_ns=0,
                                              steady_path_ns=0))

    def test_paced_fields_exist_only_in_the_paced_regime(self):
        for name in PACED_BLOCK:
            if name != "regime":
                self.refuse(S.BlockRecord, block_dict(**PACED_BLOCK), {name: None})
                self.refuse(S.BlockRecord, block_dict(), {name: PACED_BLOCK[name]})
                self.refuse(S.BlockRecord, block_dict(regime="soak"), {name: PACED_BLOCK[name]})
        for good in ("0/1", "1/1", "3/2", "1234567/89"):
            self.accept(S.BlockRecord, block_dict(**dict(PACED_BLOCK, load=good)))
        self.refuse(S.BlockRecord, block_dict(**PACED_BLOCK),
                    {"load": "-1/2"}, {"load": "14/18"}, {"load": "0.7"}, {"load": 0.7},
                    {"load": 1}, {"latency_ns": -1}, {"queue_wait_ns": 300.0},
                    {"prefetch_timely": True}, {"prefetch_late": -1})

    def test_labels_counters_and_states(self):
        self.refuse(S.BlockRecord, block_dict(),
                    {"status": "measured"}, {"clock": "perf_counter_ns"}, {"role": "shadow"},
                    {"role": None}, {"regime": "burst"}, {"cell": "a b"}, {"layout": ""},
                    {"unit": "asap-0-seq_00"}, {"unit": -1}, {"cycle": None}, {"row": 1.0},
                    {"position": True}, {"n_requests": -1}, {"cold_loads": None},
                    {"evictions": "1"}, {"prefetch_used": 3.0}, {"h2d_bytes": -800},
                    {"state_bytes_peak": None}, {"hbm_reserved_bytes": -1},
                    {"device_total_bytes": 16000.0}, {"host_working_set_bytes": True},
                    {"host_cpu_ns": -1}, {"host_sentinel_ns": 1.5},
                    {"allocator_events": {"num_ooms": -1}},
                    {"allocator_events": {"num_ooms": 1.0}},
                    {"allocator_events": {"num_ooms": True}},
                    {"allocator_events": {1: 0}}, {"allocator_events": [0, 0]},
                    {"sensors": {"temperature_c": "warm"}}, {"sensors": {"power_mw": 1.5}},
                    {"sensors": {"clock_mhz": False}}, {"sensors": "none"},
                    {"complete": 1}, {"complete": None}, {"logical_hash": None},
                    {"logical_hash": "abc"}, {"note": "x"})
        self.refuse(S.BlockRecord, block_dict(complete=False), {"logical_hash": "abc"})


if __name__ == "__main__":
    unittest.main()
