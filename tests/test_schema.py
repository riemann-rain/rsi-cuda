"""Tests for the complete data-contract module (rsi.schema)."""

import unittest
from fractions import Fraction

from rsi import schema as S

H = "0" * 64
H2 = "1" * 64


def manifest_dict(**over):
    d = {
        "schema_version": S.SCHEMA_VERSION, "run_id": "run-a", "stage": "fixture_fake_clock",
        "arm": "A2", "sequence_ids": ["seq_00"], "seeds": {"router": 1, "sim": 2},
        "arrival_manifest_hash": H, "family_split_hash": H, "toolchain_digest": H,
        "library_snapshot_hash": H,
        "verification_scope": {"evidence_label": "sim_check", "simulated": True},
        "device_inventory": {"gpu": "none"}, "resource_budget": {"deadline_ns": 10},
        "rule_digests": {"A2": H}, "code_digest": H, "fixtures_digest": H, "config_digest": H,
        "env_fingerprint": H, "action_menu": ["ring_close"],
        "model": {"kind": "none", "sampling": None}, "concurrency": {"prover_slots": 1},
        "factors": {"arm": "A2"},
    }
    d.update(over)
    return d


def event_dict(**over):
    d = {
        "schema_version": S.SCHEMA_VERSION, "event_id": "ev-1", "run_id": "run-a",
        "seq_id": "seq_00", "event_seq": 0, "type": "task_deadline", "recorded_ns": 5,
        "task_id": "t1", "idempotency_key": "task_deadline|t1", "clock_domain": "fake",
        "payload": {"deadline_ns": 5, "status_at_deadline": "pending"}, "host_meta": {},
    }
    d.update(over)
    return d


class CanonicalTests(unittest.TestCase):
    def test_canonical_sorted_and_compact(self):
        self.assertEqual(S.canonical_json({"b": 1, "a": [1, "x"]}), '{"a":[1,"x"],"b":1}')

    def test_floats_rejected(self):
        with self.assertRaises(S.SchemaError):
            S.sha256_hex({"p": 0.5})

    def test_stable_id_deterministic(self):
        self.assertEqual(S.stable_id("att", "r", 1), S.stable_id("att", "r", 1))
        self.assertNotEqual(S.stable_id("att", "r", 1), S.stable_id("att", "r", 2))

    def test_fraction_round_trip(self):
        self.assertEqual(S.parse_fraction(S.fraction_str(Fraction(1, 10))), Fraction(1, 10))
        with self.assertRaises(S.SchemaError):
            S.parse_fraction("2/4")


class StateMachineTests(unittest.TestCase):
    def test_legal_path(self):
        for a, b in [("created", "queued"), ("queued", "running"), ("running", "pending"),
                     ("pending", "proved")]:
            S.check_attempt_transition(a, b)

    def test_running_cannot_jump_to_proved(self):
        with self.assertRaises(S.TransitionError):
            S.check_attempt_transition("running", "proved")

    def test_terminal_is_final(self):
        with self.assertRaises(S.TransitionError):
            S.check_attempt_transition("timed_out", "proved")


class RecordTests(unittest.TestCase):
    def test_manifest_round_trip_and_diff(self):
        m1 = S.RunManifest.from_dict(manifest_dict())
        m2 = S.RunManifest.from_dict(manifest_dict(run_id="run-b", arm="A3", factors={"arm": "A3"}))
        self.assertEqual(m1.non_factor_diff(m2), ())
        m3 = S.RunManifest.from_dict(manifest_dict(seeds={"router": 9, "sim": 2}))
        self.assertEqual(m1.non_factor_diff(m3), ("seeds",))

    def test_manifest_reserved_arm_rejected_in_stage1(self):
        with self.assertRaises(S.SchemaError):
            S.RunManifest.from_dict(manifest_dict(arm="A4"))

    def test_manifest_requires_sim_label_in_stage1(self):
        with self.assertRaises(S.SchemaError):
            S.RunManifest.from_dict(manifest_dict(
                verification_scope={"evidence_label": "lean_kernel", "simulated": False}))

    def test_certificate_label_rules(self):
        base = dict(certificate_id="cert-1", subject="task_proof", task_id="t1",
                    artifact_hash=H, theorem_fingerprint=H, env_fingerprint=H,
                    verifier_version="sim-check/0.1.0", evidence_label="sim_check",
                    recheck_label="sim_recheck", dependency_ids=[], diagnostic={},
                    kernel_verdict="accept", reason_code=None, checked_ns=3, service_ns=1,
                    simulated=True)
        c = S.Certificate.from_dict(base)
        self.assertTrue(c.is_valid_in(H))
        self.assertFalse(c.is_valid_in(H2))
        with self.assertRaises(S.SchemaError):
            S.Certificate.from_dict(dict(base, verifier_version="lean-verifier/0.1.0"))
        with self.assertRaises(S.SchemaError):
            S.Certificate.from_dict(dict(base, evidence_label="sim_attempt"))
        with self.assertRaises(S.SchemaError):
            S.Certificate.from_dict(dict(base, simulated=False))

    def test_feedback_positive_reward_needs_verifier_label(self):
        base = dict(event_id="fb-1", run_id="r", seq_id="s", task_id="t", attempt_id="a",
                    decision_ids=[], evidence_id=None, stage="validation", status="proved",
                    evidence_label="sim_check", generated_ns=1, checked_ns=2, effective_ns=3,
                    service_ns=1, wait_ns=0, censor_cap_ns=9, timely=True, reward=1,
                    writeback=True)
        S.Feedback.from_dict(base)
        with self.assertRaises(S.SchemaError):
            S.Feedback.from_dict(dict(base, evidence_label="sim_attempt"))
        with self.assertRaises(S.SchemaError):
            S.Feedback.from_dict(dict(base, status="cancelled", reward=0))

    def test_mixed_evidence_family_rejected(self):
        self.assertEqual(S.assert_single_evidence_family(["sim_check", "sim_recheck"]), "simulated")
        with self.assertRaises(S.SchemaError):
            S.assert_single_evidence_family(["sim_check", "lean_kernel"])


class EventTests(unittest.TestCase):
    def test_valid_event(self):
        S.validate_event(event_dict())

    def test_missing_required_field(self):
        d = event_dict()
        del d["seq_id"]
        with self.assertRaises(S.SchemaError):
            S.validate_event(d)

    def test_taskless_only_where_allowed(self):
        with self.assertRaises(S.SchemaError):
            S.validate_event(event_dict(task_id=None))
        S.validate_event(event_dict(
            type="index_version_visible", task_id=None, idempotency_key="iv|1",
            payload={"index_version": 1, "visible_ns": 5, "added_ids": [], "removed_ids": []}))

    def test_feedback_visibility_rule(self):
        with self.assertRaises(S.VisibilityViolation):
            S.validate_event(event_dict(
                type="feedback_consumed", idempotency_key="fc|x",
                payload={"feedback_event_id": "fb-1", "consumer": "router:A2",
                         "decision_ns": 4, "visible_ns": 5, "attempt_id": "a", "reward": 1}))

    def test_hash_excludes_host_meta(self):
        a = event_dict(host_meta={"python": "x"})
        b = event_dict(host_meta={"python": "y"})
        self.assertEqual(S.events_hash([a]), S.events_hash([b]))


if __name__ == "__main__":
    unittest.main()
