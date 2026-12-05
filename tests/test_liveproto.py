"""Tests of the types shared by the live stage (rsi/liveproto.py), of the
stage fixed_library_online additions to rsi/schema.py (labels, reasons,
stages, LiveManifest, CheckRecord, LiveScoreRecord, the banner) and of the
names that the interface modules of the stage expose.

Every value here is hand-written and synthetic; no process is started and no
clock is read.
"""

import dataclasses
import importlib
import json
import unittest
from fractions import Fraction

from rsi import liveproto as LP
from rsi import schema as S

H1, H2, H3 = "1" * 64, "2" * 64, "3" * 64
LINES = ('{"severity":"information","pos":{"line":9,"column":0},"data":"synthetic"}',)
LINES_SHA = S.sha256_text("\n".join(LINES))


def artifact(steps=(("ring_close", {}),)):
    return S.Artifact(task_id="tr_ring_01", theorem_fingerprint=H1, env_fingerprint=H2,
                      steps=tuple({"action_id": a, "binding": b} for a, b in steps),
                      tactic_text="ring\n")


def outcome(**over):
    d = dict(job_id="job-1", role="A", task_id="tr_ring_01", check_file_sha256=H3,
             verdict="accept", reason=None, axioms=("propext",), failing_step=None,
             blame_kind="none", first_error=None, replay="ok", target_type_hash="12345",
             messages_digest=LINES_SHA, message_lines=LINES, submitted_ns=10, started_ns=20,
             finished_ns=30, service_ns=10, cpu_ns=None, peak_bytes=None, restarted=False,
             instance=0)
    d.update(over)
    return LP.CheckOutcome(**d)


def reject(**over):
    d = dict(verdict="reject", reason="does_not_close", failing_step=0, blame_kind="in_step",
             first_error=(10, 2))
    d.update(over)
    return outcome(**d)


def step(action_id):
    return S.Step(action_id=action_id, binding={})


def score_request(options=("induction_simp", "ring_close", "omega_close")):
    return LP.LiveScoreRequest(request_id="wreq-1", task_id="tr_ring_01", state_kind="open",
                               prefix=(), options=tuple(step(a) for a in options),
                               template="menu-score/0.2.0")


def score(**over):
    # means: -1/2, -1/4, -1/4 (request order), so ring_close (position 1)
    # ranks before omega_close (position 2) and the margin is 0.
    d = dict(request_id="wreq-1", ranking=("ring_close", "omega_close", "induction_simp"),
             means=("-1/2", "-1/4", "-1/4"), sums=("-1/1", "-1/2", "-3/4"),
             n_tokens=(2, 2, 3), bits_sha256=(H1, H2, H3), request_bits_sha256=H1,
             margin="0/1", started_ns=5, finished_ns=9, service_ns=4, device_span_ns=None,
             h2d_bytes=64, d2h_bytes=32, table_match=True)
    d.update(over)
    return LP.LiveScore(**d)


def budget(**over):
    d = dict(unit_ns=900_000_000, deadline_ns=3_600_000_000, grace_ns=9_000_000_000,
             horizon_ns=45_000_000_000, scale="45/1", backstop_ns=60_000_000_000,
             cpu_cap_ns=240_000_000_000, watermark_ns=20_000_000, max_attempts=6,
             max_decisions=4, max_queue=1000, rule="budget_rule/0.2.0")
    d.update(over)
    return LP.Budget(**d)


def check_record_dict(**over):
    d = dict(job_id="job-1", role="A", instance=0, task_id="tr_ring_01",
             subscribers=["att-1"], artifact_hash=H1, check_file_sha256=H3, submitted_ns=10,
             started_ns=20, finished_ns=30, processed_ns=31, service_ns=10, cpu_ns=None,
             peak_bytes=None, verdict="reject", reason="does_not_close", first_error=[10, 2],
             blame_kind="in_step", failing_step=0, messages_digest=H2, axioms=[],
             replay="ok", type_hash="12345", restarted=False, discarded=False,
             table_verdict="reject")
    d.update(over)
    return d


def score_record_dict(**over):
    d = dict(request_id="wreq-1", task_id="tr_ring_01", attempt_id="att-1", step_index=0,
             state_kind="open", prefix=[], template="menu-score/0.2.0",
             options=["induction_simp", "ring_close", "omega_close"], n_tokens=[2, 2, 3],
             sums=["-1/1", "-1/2", "-3/4"], means=["-1/2", "-1/4", "-1/4"],
             bits_sha256=[H1, H2, H3], request_bits_sha256=H1,
             ranking=["ring_close", "omega_close", "induction_simp"], margin="0/1",
             submitted_ns=2, started_ns=5, finished_ns=9, queue_ns=3, service_ns=4,
             device_span_ns=None, h2d_bytes=64, d2h_bytes=32, table_match=True,
             discarded=False)
    d.update(over)
    return d


def manifest_dict(**over):
    d = dict(schema_version="rsi-lean-live/0.1.0", run_id="A2-fixed-seq_00-r0",
             stage="fixed_library_online", arm="A2", sequence_ids=["seq_00"],
             seeds={"router": 11, "bootstrap": 37, "schedule": 20261204, "predict": 20261205},
             arrival_manifest_hash=H1, scaled_arrivals_hash=H2, family_split_hash=H1,
             toolchain_digest=H1, library_snapshot_hash=H1,
             verification_scope=dict(S.LIVE_VERIFICATION_SCOPE),
             device_inventory={"digest": H1},
             resource_budget={"deadline_ns": 3_600_000_000, "grace_ns": 9_000_000_000,
                              "horizon_ns": 45_000_000_000, "max_queue": 1000,
                              "calibration_digest": H2, "rule": "budget_rule/0.2.0",
                              "scale": "45/1"},
             rule_digests={"budget_rule": H1}, code_digest=H1, fixtures_digest=H1,
             config_digest=H1, env_fingerprint=H2, action_menu=["ring_close"],
             model={"kind": "frozen_scorer", "record_digest": H3,
                    "template": "menu-score/0.2.0", "scoring_rule": "mean_token_logprob/0.1.0",
                    "layout": "on_demand", "sampling": None},
             tables={"verdict_table": H1, "w_table": H2},
             factors={"arm": "A2", "seed_set": "fixed", "seq_id": "seq_00", "replicate": 0,
                      "position": 1})
    d.update(over)
    return d


def field_names(cls):
    return tuple(f.name for f in dataclasses.fields(cls))


class Constants(unittest.TestCase):
    def test_names_and_values(self):
        self.assertEqual(LP.LIVE_STAGE, "fixed_library_online")
        self.assertEqual(LP.LIVE_SCHEMA, "rsi-lean-live/0.1.0")
        self.assertEqual((LP.SESSION_LABEL, LP.SESSION_RECHECK_LABEL, LP.LIVE_ATTEMPT_LABEL),
                         ("lean_session", "lean_session_recheck", "live_attempt"))
        self.assertEqual((LP.TABLE_LABEL, LP.TABLE_RECHECK_LABEL), ("lean_kernel", "lean_recheck"))
        self.assertEqual(LP.CHECK_ROLES, ("A", "B", "sentinel", "table"))
        self.assertEqual(LP.BLAME_KINDS, ("in_step", "nested_by", "theorem_by", "outside", "none"))
        self.assertEqual(LP.EXTRA_REASONS, ("replay_disagrees", "table_disagrees",
                                            "not_allowlisted"))
        self.assertEqual(LP.LIVE_CLOCK_DOMAINS, ("monotonic", "virtual"))
        for name in LP.__all__:
            self.assertTrue(hasattr(LP, name), name)

    def test_schema_agrees_with_liveproto(self):
        self.assertEqual(S.LIVE_STAGES, (LP.LIVE_STAGE,))
        self.assertIn(LP.LIVE_STAGE, S.STAGES)
        self.assertEqual(S.IMPLEMENTED_STAGES, ("fixture_fake_clock",))   # not widened
        self.assertEqual(S.LIVE_SCHEMA, LP.LIVE_SCHEMA)
        self.assertNotEqual(S.LIVE_SCHEMA, S.SCHEMA_VERSION)
        self.assertEqual(S.LIVE_CHECK_ROLES + ("table",), LP.CHECK_ROLES)
        self.assertIs(S.BLAME_KINDS, LP.BLAME_KINDS)
        self.assertEqual(S.LIVE_ARMS, ("A0", "A1", "A2"))
        for label in (LP.SESSION_LABEL, LP.SESSION_RECHECK_LABEL, LP.LIVE_ATTEMPT_LABEL,
                      LP.TABLE_LABEL, LP.TABLE_RECHECK_LABEL):
            self.assertIn(label, S.EVIDENCE_LABELS)
            self.assertNotIn(label, S.SIMULATED_LABELS)
        self.assertEqual(S.CERTIFICATE_LABELS[LP.SESSION_LABEL], LP.SESSION_RECHECK_LABEL)
        self.assertEqual(S.CERTIFICATE_LABELS[LP.TABLE_LABEL], LP.TABLE_RECHECK_LABEL)
        self.assertEqual(S.VERIFIER_VERSION_PREFIX[LP.SESSION_LABEL], "lean-session/")
        self.assertNotIn(LP.LIVE_ATTEMPT_LABEL, S.CERTIFICATE_LABELS)
        self.assertTrue(set(LP.EXTRA_REASONS) <= set(S.REJECT_REASONS))
        self.assertEqual(S.assert_single_evidence_family(
            [LP.SESSION_LABEL, LP.SESSION_RECHECK_LABEL, LP.LIVE_ATTEMPT_LABEL]), "real")
        with self.assertRaises(S.SchemaError):
            S.assert_single_evidence_family([LP.LIVE_ATTEMPT_LABEL, "sim_check"])

    def test_stage1_values_keep_their_place(self):
        # The additions extend the stage-1 vocabularies; the earlier entries,
        # their order and the stage-1 pairs stay as they were.
        self.assertEqual(S.EVIDENCE_LABELS[:5], ("sim_attempt", "sim_check", "sim_recheck",
                                                 "lean_kernel", "lean_recheck"))
        self.assertEqual(S.EVIDENCE_LABELS[5:], ("lean_session", "lean_session_recheck",
                                                 "live_attempt"))
        self.assertEqual(S.SIMULATED_LABELS, frozenset({"sim_attempt", "sim_check",
                                                        "sim_recheck"}))
        self.assertEqual(S.CERTIFICATE_LABELS, {"sim_check": "sim_recheck",
                                                "lean_kernel": "lean_recheck",
                                                "lean_session": "lean_session_recheck"})
        self.assertEqual(S.VERIFIER_VERSION_PREFIX, {"sim_check": "sim-check/",
                                                     "lean_kernel": "lean-verifier/",
                                                     "lean_session": "lean-session/"})
        self.assertEqual(len(S.REJECT_REASONS), 21)
        self.assertEqual(S.REJECT_REASONS[:3], ("wrong_goal", "missing_proof", "env_mismatch"))
        self.assertEqual(S.REJECT_REASONS[17:], ("recheck_disagrees", "env_changed",
                                                 "replay_disagrees", "table_disagrees"))
        self.assertEqual(S.STAGES[2], "fixed_library_online")

    def test_measured_live_banner(self):
        self.assertEqual(S.MEASURED_LIVE_BANNER, (
            "MEASURED on one machine: live arms with a frozen scorer and Lean checks under "
            "real deadlines; every check file was checked in the pilot, so live runs add "
            "timing, not new verdicts; not a result beyond these fixtures, this model and "
            "this machine."))
        self.assertNotIn("\n", S.MEASURED_LIVE_BANNER)
        self.assertNotEqual(S.MEASURED_LIVE_BANNER, S.MEASURED_BANNER)

    def test_certificate_with_session_labels(self):
        def cert(**over):
            d = dict(certificate_id="cert-1", subject="task_proof", task_id="tr_ring_01",
                     artifact_hash=H1, theorem_fingerprint=H1, env_fingerprint=H2,
                     verifier_version="lean-session/0.1.0", evidence_label="lean_session",
                     recheck_label="lean_session_recheck", dependency_ids=[], diagnostic={},
                     kernel_verdict="accept", reason_code=None, checked_ns=5, service_ns=5,
                     simulated=False)
            d.update(over)
            return S.Certificate.from_dict(d)

        cert()
        cert(kernel_verdict="infra_error", reason_code="replay_disagrees", recheck_label=None)
        cert(kernel_verdict="infra_error", reason_code="table_disagrees", recheck_label=None)
        for bad in (dict(verifier_version="lean-verifier/0.1.0"),
                    dict(recheck_label="lean_recheck"), dict(simulated=True),
                    dict(evidence_label="lean_session_recheck"),
                    dict(evidence_label="live_attempt")):
            with self.assertRaises(S.SchemaError, msg=bad):
                cert(**bad)


class InterfaceFields(unittest.TestCase):
    def test_fields_in_order(self):
        self.assertEqual(field_names(LP.CheckRequest),
                         ("job_id", "role", "artifact", "submitted_ns", "concurrent_jobs"))
        self.assertEqual(field_names(LP.CheckOutcome), (
            "job_id", "role", "task_id", "check_file_sha256", "verdict", "reason", "axioms",
            "failing_step", "blame_kind", "first_error", "replay", "target_type_hash",
            "messages_digest", "message_lines", "submitted_ns", "started_ns", "finished_ns",
            "service_ns", "cpu_ns", "peak_bytes", "restarted", "instance"))
        self.assertEqual(field_names(LP.LiveScoreRequest), (
            "request_id", "task_id", "state_kind", "prefix", "options", "template"))
        self.assertEqual(field_names(LP.LiveScore), (
            "request_id", "ranking", "means", "sums", "n_tokens", "bits_sha256",
            "request_bits_sha256", "margin", "started_ns", "finished_ns", "service_ns",
            "device_span_ns", "h2d_bytes", "d2h_bytes", "table_match"))
        self.assertEqual(field_names(LP.Budget), (
            "unit_ns", "deadline_ns", "grace_ns", "horizon_ns", "scale", "backstop_ns",
            "cpu_cap_ns", "watermark_ns", "max_attempts", "max_decisions", "max_queue", "rule"))
        request = LP.CheckRequest(job_id="job-1", role="A", artifact=artifact(), submitted_ns=0)
        self.assertEqual(request.concurrent_jobs, 0)
        for value in (request, outcome(), score_request(), score(), budget()):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                value.job_id = "x"   # every type is frozen

    def test_protocols(self):
        class Checker:
            role = "A"

            def env_fingerprint(self):
                return H2

            def start(self):
                return {}

            def check(self, request):
                return outcome(job_id=request.job_id)

            def close(self):
                return {}

        class Scorer:
            def start(self):
                return {}

            def reset(self):
                return None

            def score(self, request):
                return score()

            def record(self):
                return {}

        class Clock:
            domain = "virtual"

            def now_ns(self):
                return 0

        class NoClose:
            role = "B"

            def env_fingerprint(self):
                return H2

            def start(self):
                return {}

            def check(self, request):
                return outcome()

        self.assertIsInstance(Checker(), LP.Checker)
        self.assertIsInstance(Scorer(), LP.Scorer)
        self.assertIsInstance(Clock(), LP.Clock)
        self.assertNotIsInstance(NoClose(), LP.Checker)
        self.assertNotIsInstance(Clock(), LP.Checker)
        request = LP.CheckRequest(job_id="job-7", role="A", artifact=artifact(), submitted_ns=3)
        request.validate()
        Checker().check(request).validate()


class CheckValues(unittest.TestCase):
    def test_check_request(self):
        LP.CheckRequest(job_id="job-1", role="table", artifact=artifact(), submitted_ns=0,
                        concurrent_jobs=1).validate()
        for over in (dict(role="C"), dict(job_id="bad id"), dict(submitted_ns=1.0),
                     dict(concurrent_jobs=-1), dict(concurrent_jobs=True),
                     dict(artifact={"task_id": "tr_ring_01"})):
            d = dict(job_id="job-1", role="A", artifact=artifact(), submitted_ns=0)
            d.update(over)
            with self.assertRaises(S.SchemaError, msg=over):
                LP.CheckRequest(**d).validate()

    def test_outcomes_of_the_contract(self):
        outcome().validate()                                   # accept, checker A
        outcome(role="B").validate()
        reject().validate()                                    # error inside step 0
        reject(blame_kind="nested_by", failing_step=1, first_error=(12, 30)).validate()
        reject(blame_kind="theorem_by", failing_step=2, first_error=(3, 50)).validate()
        reject(reason="forbidden_axiom", blame_kind="none", failing_step=None,
               first_error=None).validate()                    # no error message
        reject(verdict="infra_error", reason="lean_error", blame_kind="outside",
               failing_step=None, first_error=(1, 0)).validate()
        reject(verdict="infra_error", reason="replay_disagrees", blame_kind="none",
               failing_step=None, first_error=None, replay="rejected").validate()
        reject(reason="not_allowlisted", blame_kind="none", failing_step=None,
               first_error=None, replay="not_run", messages_digest=None,
               message_lines=()).validate()                    # refused before any send
        reject(reason="forbidden_token", check_file_sha256=None, blame_kind="in_step",
               failing_step=1, first_error=None, replay="not_run", messages_digest=None,
               message_lines=()).validate()                    # lexical refusal of a step
        # the fresh-process table checker runs no replay and reports the
        # digests of its processes, not of message_lines
        outcome(role="table", replay="not_run", messages_digest=H1, message_lines=(H1, H2),
                cpu_ns=5, peak_bytes=4096).validate()

    def test_outcomes_outside_the_contract(self):
        bad = (
            dict(role="C"), dict(job_id=""), dict(task_id=None), dict(verdict="maybe"),
            dict(reason="does_not_close"),                       # accept with a reason
            dict(verdict="reject"),                              # reject without a reason
            dict(verdict="reject", reason="no_such_reason"),
            dict(blame_kind="elsewhere"),
            dict(blame_kind="theorem_by"),                       # accept blames no step
            dict(verdict="reject", reason="does_not_close", blame_kind="in_step"),
            dict(verdict="reject", reason="does_not_close", failing_step=0),
            dict(verdict="reject", reason="does_not_close", blame_kind="in_step",
                 failing_step=-1),
            dict(verdict="reject", reason="does_not_close", blame_kind="in_step",
                 failing_step=True),
            dict(first_error=(3, 1)),                            # none has no first error
            dict(verdict="reject", reason="does_not_close", blame_kind="outside",
                 first_error=(0, 0)),
            dict(verdict="reject", reason="does_not_close", blame_kind="outside",
                 first_error=(1, -1)),
            dict(verdict="reject", reason="does_not_close", blame_kind="outside",
                 first_error=[1, 0]),
            dict(check_file_sha256=None),                        # an accept names its file
            dict(check_file_sha256="C" * 64),
            dict(replay="skipped"), dict(replay="rejected"), dict(replay="unknown"),
            dict(role="sentinel", replay="not_run"),
            dict(messages_digest=H1),                            # not the digest of the lines
            dict(message_lines=["x"]), dict(axioms=["propext"]), dict(target_type_hash=""),
            dict(submitted_ns=21), dict(finished_ns=19), dict(finished_ns=30.0),
            dict(service_ns=-1), dict(cpu_ns=1.5), dict(peak_bytes=-1),
            dict(restarted=0), dict(instance=True), dict(instance=-1),
        )
        for over in bad:
            with self.assertRaises(S.SchemaError, msg=over):
                outcome(**over).validate()

    def test_score_request_and_score(self):
        request = score_request()
        request.validate()
        score().validate()
        score().validate(request)
        score(margin=None, ranking=("x",), means=("-1/2",), sums=("-1/1",), n_tokens=(2,),
              bits_sha256=(H1,)).validate()
        tied = score(ranking=("omega_close", "ring_close", "induction_simp"))
        tied.validate()                          # without the request, no positions
        with self.assertRaises(S.SchemaError):
            tied.validate(request)               # ties go to the lower request position
        for over in (dict(margin="1/4"), dict(margin=None), dict(means=("-1/2", "-1/4", "-1/3")),
                     dict(sums=("-1/1", "-1/2", "-0.75")), dict(n_tokens=(2, 2, 0)),
                     dict(ranking=("ring_close", "ring_close", "induction_simp")),
                     dict(bits_sha256=(H1, H2)), dict(request_bits_sha256="x"),
                     dict(started_ns=10), dict(device_span_ns=-1), dict(h2d_bytes=1.0),
                     dict(table_match="yes"), dict(means=("-2/4", "-1/4", "-1/4"))):
            with self.assertRaises(S.SchemaError, msg=over):
                score(**over).validate(request)
        with self.assertRaises(S.SchemaError):
            score(request_id="wreq-2").validate(request)
        for options in ((), ("ring_close", "ring_close")):
            with self.assertRaises(S.SchemaError, msg=options):
                score_request(options).validate()
        with self.assertRaises(S.SchemaError):
            LP.LiveScoreRequest(request_id="wreq-1", task_id="tr_ring_01", state_kind="open",
                                prefix=({"action_id": "inv_intro", "binding": {}},),
                                options=(step("ring_close"),), template="t").validate()

    def test_budget(self):
        budget().validate()
        budget().validate(base_deadline_ns=80_000_000)
        with self.assertRaises(S.SchemaError):
            budget(scale="44/1").validate(base_deadline_ns=80_000_000)
        for over in (dict(deadline_ns=0), dict(unit_ns=1.0), dict(grace_ns=-1),
                     dict(max_queue=True), dict(scale="0/1"), dict(scale="4.5"),
                     dict(scale="90/2"), dict(rule="budget rule"), dict(rule="budget_rule")):
            with self.assertRaises(S.SchemaError, msg=over):
                budget(**over).validate()
        self.assertEqual(Fraction(budget().scale), Fraction(3_600_000_000, 80_000_000))


class LiveRecords(unittest.TestCase):
    def test_check_record_round_trip(self):
        rec = S.CheckRecord.from_dict(check_record_dict())
        self.assertEqual(rec.first_error, (10, 2))
        line = S.canonical_json(rec.to_dict())
        self.assertEqual(S.CheckRecord.from_dict(json.loads(line)), rec)
        S.CheckRecord.from_dict(check_record_dict(
            role="B", verdict="accept", reason=None, first_error=None, blame_kind="none",
            failing_step=None, axioms=["propext", "Quot.sound"], table_verdict="accept"))
        S.CheckRecord.from_dict(check_record_dict(role="sentinel", subscribers=[],
                                                  discarded=True, table_verdict=None))
        for over in (dict(role="table"), dict(processed_ns=29), dict(started_ns=9),
                     dict(artifact_hash=None), dict(table_verdict="maybe"),
                     dict(service_ns=1.0), dict(subscribers=["bad id"]), dict(instance=-1),
                     dict(type_hash=""), dict(restarted=None), dict(discarded=1),
                     dict(verdict="accept"), dict(first_error=[0, 1]),
                     dict(messages_digest="z")):
            with self.assertRaises(S.SchemaError, msg=over):
                S.CheckRecord.from_dict(check_record_dict(**over))
        with self.assertRaises(S.SchemaError):
            S.CheckRecord.from_dict(dict(check_record_dict(), stderr="text"))

    def test_score_record_round_trip(self):
        rec = S.LiveScoreRecord.from_dict(score_record_dict())
        self.assertEqual(S.LiveScoreRecord.from_dict(json.loads(S.canonical_json(rec.to_dict()))),
                         rec)
        S.LiveScoreRecord.from_dict(score_record_dict(table_match=None, discarded=True,
                                                      prefix=["inv_intro"]))
        for over in (dict(queue_ns=2), dict(ranking=["omega_close", "ring_close",
                                                     "induction_simp"]),
                     dict(margin="1/4"), dict(table_match="yes"), dict(discarded=None),
                     dict(options=["induction_simp", "ring_close"]), dict(template=""),
                     dict(attempt_id=None), dict(prefix=["bad id"]), dict(started_ns=1),
                     dict(h2d_bytes=-1), dict(means=["-0.5", "-1/4", "-1/4"])):
            with self.assertRaises(S.SchemaError, msg=over):
                S.LiveScoreRecord.from_dict(score_record_dict(**over))

    def test_live_manifest(self):
        man = S.LiveManifest.from_dict(manifest_dict())
        self.assertEqual(S.LiveManifest.from_dict(json.loads(S.canonical_json(man.to_dict()))),
                         man)
        self.assertEqual(len(man.manifest_hash()), 64)
        for key in S.MANIFEST_KEYS:
            self.assertIn(key, field_names(S.LiveManifest))
        scope = dict(S.LIVE_VERIFICATION_SCOPE)
        bad = (
            dict(schema_version=S.SCHEMA_VERSION), dict(stage="fixture_fake_clock"),
            dict(arm="A3"), dict(arm="A4"), dict(sequence_ids=["seq_00", "seq_01"]),
            dict(sequence_ids=[]), dict(seeds={"router": 11, "bootstrap": 37}),
            dict(seeds={"router": 11, "bootstrap": 37, "schedule": 1, "predict": -1}),
            dict(scaled_arrivals_hash="x"), dict(verification_scope=dict(scope, simulated=True)),
            dict(verification_scope=dict(scope, simulated=0)),
            dict(verification_scope={"evidence_label": "lean_session", "simulated": False}),
            dict(device_inventory={"digest": H1, "name": "x"}),
            dict(resource_budget={"deadline_ns": 1, "grace_ns": 1, "horizon_ns": 1, "rule": "r"}),
            dict(resource_budget={"deadline_ns": 1.5, "grace_ns": 1, "horizon_ns": 1,
                                  "calibration_digest": H1, "rule": "r"}),
            dict(rule_digests={}), dict(action_menu=[]),
            dict(model={"kind": "frozen_scorer", "record_digest": H3, "template": "t",
                        "scoring_rule": "s", "layout": "on_demand", "sampling": "greedy"}),
            dict(model={"kind": "none", "sampling": None}),
            dict(tables={"verdict_table": H1}),
            dict(factors={"arm": "A1", "seed_set": "fixed", "seq_id": "seq_00", "replicate": 0,
                          "position": 1}),
            dict(factors={"arm": "A2", "seed_set": "fixed", "seq_id": "seq_01", "replicate": 0,
                          "position": 1}),
            dict(factors={"arm": "A2", "seed_set": "fixed", "seq_id": "seq_00",
                          "replicate": 0}),
        )
        for over in bad:
            with self.assertRaises(S.SchemaError, msg=over):
                S.LiveManifest.from_dict(manifest_dict(**over))

    def test_blocks_differ_only_in_factors(self):
        a = S.LiveManifest.from_dict(manifest_dict())
        b = S.LiveManifest.from_dict(manifest_dict(
            run_id="A0-alt-seq_01-r0", arm="A0", sequence_ids=["seq_01"],
            seeds={"router": 101, "bootstrap": 337, "schedule": 20261204, "predict": 20261205},
            factors={"arm": "A0", "seed_set": "alt", "seq_id": "seq_01", "replicate": 0,
                     "position": 4}))
        self.assertEqual(a.non_factor_diff(b), ())
        c = S.LiveManifest.from_dict(manifest_dict(code_digest=H2, tables={
            "verdict_table": H1, "w_table": H3}))
        self.assertEqual(a.non_factor_diff(c), ("code_digest", "tables"))


# The names each interface module of the stage exposes.
INTERFACE_NAMES = {
    "grammar": ("GRAMMAR_VERSION", "FAILING_STEP_RULE", "MenuGrammar", "grammar_from_config",
                "grammar_digest", "is_terminal", "state_after", "point_options",
                "engine_exclusions", "enumerate_plans", "remaining_decisions", "LineMap",
                "Blame", "line_map", "failing_step"),
    "scorer": ("TEMPLATE", "SCORING_RULE", "task_segment", "option_text", "request_id",
               "make_request", "WTableRow", "WTable", "read_w_table", "write_w_table",
               "LiveScorer", "TableScorer"),
    "live": ("RealClock", "VirtualClock", "BlockSpec", "BlockResult", "LiveCore", "run_block",
             "schedule_blocks", "run_schedule"),
    "livereplay": ("LIVE_INVARIANTS", "replay_block", "logical_projection"),
    "pilot": ("PlanFile", "GateResult", "VerdictTable", "enumerate_check_files",
              "build_verdict_table", "gate_g1", "overlap_probe", "decision_points",
              "build_w_table", "gate_g2", "calibration_arrivals", "calibrate", "derive_budget",
              "scaled_arrivals", "EstimateTable", "estimate_table", "predict", "schedule_size",
              "audit_block"),
    "livemetrics": ("block_outcomes", "merged_clusters", "aa_floor", "decision_paths",
                    "classify_pairs", "fixed_history_diagnosis", "learner_flag",
                    "summarize_live"),
}


class InterfaceModules(unittest.TestCase):
    def test_modules_expose_their_names(self):
        for module, names in INTERFACE_NAMES.items():
            mod = importlib.import_module("rsi." + module)
            for name in names:
                self.assertTrue(hasattr(mod, name), (module, name))

    def test_rule_names(self):
        grammar = importlib.import_module("rsi.grammar")
        scorer = importlib.import_module("rsi.scorer")
        livereplay = importlib.import_module("rsi.livereplay")
        live = importlib.import_module("rsi.live")
        self.assertEqual(grammar.GRAMMAR_VERSION, "menu-grammar/0.1.0")
        self.assertEqual(grammar.FAILING_STEP_RULE, "first_error_step/0.2.0")
        self.assertEqual((scorer.TEMPLATE, scorer.SCORING_RULE),
                         ("menu-score/0.2.0", "mean_token_logprob/0.1.0"))
        self.assertEqual(livereplay.LIVE_INVARIANTS, tuple(f"I{k}" for k in range(1, 17)))
        self.assertEqual((live.RealClock.domain, live.VirtualClock.domain), LP.LIVE_CLOCK_DOMAINS)
        spec = live.BlockSpec(arm="A2", seed_set="fixed", seq_id="seq_00", replicate=0,
                              position=0)
        self.assertEqual((spec.deadline_units, spec.variant, spec.model_role),
                         ("4/1", "declared", "primary"))


if __name__ == "__main__":
    unittest.main()
