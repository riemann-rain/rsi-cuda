"""Unit tests for rsi.events: append-only JSONL, idempotent events, feedback
dedup, evidence visibility and crash-before-ACK re-execution.

All tasks, ids and outcomes here are synthetic test data (simulated), written
only to temporary directories.
"""

import json
import tempfile
import unittest
from pathlib import Path

from rsi import schema as S
from rsi.events import (
    EventLog,
    EventLogError,
    EvidenceIndex,
    FeedbackLedger,
    IndexSnapshot,
    JsonlWriter,
    RecordStore,
    ReplayDivergence,
    RunDir,
    event_id_for,
    idempotency_key,
    open_store,
    read_jsonl,
    recover_tail,
)

RUN = "A2-fixed-000000000000"
H = "a" * 64
H2 = "b" * 64


def deadline_payload(ns=5):
    return {"deadline_ns": ns, "status_at_deadline": "pending_verification"}


def make_feedback(attempt_id, *, evidence_id="cert-same", effective_ns=10, reward=1,
                  writeback=True, seq_id="seq_00", task_id="syn_t1", status="proved",
                  stage="validation", label="sim_check"):
    eid = S.stable_id("fb", RUN, attempt_id, stage, evidence_id)
    return S.Feedback(
        event_id=eid, run_id=RUN, seq_id=seq_id, task_id=task_id, attempt_id=attempt_id,
        decision_ids=("dec-1",), evidence_id=evidence_id, stage=stage, status=status,
        evidence_label=label, generated_ns=effective_ns - 1, checked_ns=effective_ns - 1,
        effective_ns=effective_ns, service_ns=1, wait_ns=0, censor_cap_ns=effective_ns + 100,
        timely=(reward == 1) if reward is not None else None, reward=reward,
        writeback=writeback)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rd = RunDir(self.root / "run").ensure()
        self._open = []

    def tearDown(self):
        for o in self._open:
            try:
                o.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def log(self, **kw):
        lg = EventLog(self.rd, RUN, **kw)
        self._open.append(lg)
        return lg

    def store(self, name):
        st = open_store(self.rd, name)
        self._open.append(st)
        return st

    def bytes_of(self, name):
        p = self.rd.path(name)
        return p.read_bytes() if p.exists() else b""


class JsonlTests(TmpCase):
    def test_lines_are_canonical_lf_no_bom(self):
        p = self.root / "x.jsonl"
        with JsonlWriter(p) as w:
            w.append({"b": 1, "a": "é"})
            w.append_batch([{"c": [1, 2]}, {"d": None}])
        data = p.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", data)
        self.assertEqual(data.decode("utf-8").splitlines()[0], '{"a":"é","b":1}')
        self.assertEqual(len(read_jsonl(p)), 3)

    def test_float_rejected(self):
        p = self.root / "x.jsonl"
        with JsonlWriter(p) as w:
            with self.assertRaises(S.SchemaError):
                w.append({"x": 0.5})
        self.assertEqual(p.read_bytes(), b"")

    def test_torn_tail_recovered_on_open(self):
        p = self.root / "x.jsonl"
        with JsonlWriter(p) as w:
            w.append({"a": 1})
        with open(p, "ab") as fh:
            fh.write(b'{"a":2,"b"')          # crash mid-write
        self.assertEqual(read_jsonl(p), [{"a": 1}])  # reading ignores, never repairs
        with JsonlWriter(p) as w:
            self.assertEqual(w.recovered_bytes, len(b'{"a":2,"b"'))
            w.append({"a": 3})
        self.assertEqual(read_jsonl(p), [{"a": 1}, {"a": 3}])
        self.assertEqual(recover_tail(p), 0)

    def test_torn_only_line(self):
        p = self.root / "x.jsonl"
        p.write_bytes(b'{"a"')
        self.assertEqual(recover_tail(p), 4)
        self.assertEqual(p.read_bytes(), b"")

    def test_malformed_middle_line(self):
        p = self.root / "x.jsonl"
        p.write_bytes(b'{"a":1}\nnot json\n{"a":2}\n')
        with self.assertRaises(EventLogError):
            read_jsonl(p)

    def test_non_canonical_line(self):
        p = self.root / "x.jsonl"
        p.write_bytes(b'{"b":1, "a":2}\n')
        with self.assertRaises(EventLogError):
            read_jsonl(p)

    def test_rundir(self):
        self.assertEqual(self.rd.path("events").name, "events.jsonl")
        with self.assertRaises(EventLogError):
            self.rd.path("nope")
        base = self.root / "runs"
        base.mkdir()
        RunDir(base / "a" / "b", runs_root=base).ensure()
        self.assertTrue((base / "a" / "b").is_dir())
        with self.assertRaises(EventLogError):
            RunDir(self.root / "elsewhere", runs_root=base).ensure()
        with self.assertRaises(EventLogError):
            RunDir(self.root / "no" / "parent").ensure()


class EventLogTests(TmpCase):
    def test_key_and_id(self):
        k = idempotency_key("task_deadline", "seq_00", "t1")
        self.assertEqual(k, 'task_deadline|["seq_00","t1"]')
        self.assertEqual(event_id_for(RUN, "seq_00", k), S.stable_id("ev", RUN, "seq_00", k))

    def test_duplicate_emit_is_one_line(self):  # T03 first half
        lg = self.log()
        e1 = lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                     payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        e2 = lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                     payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        self.assertEqual(e1, e2)
        self.assertEqual(len(read_jsonl(self.rd.path("events"))), 1)

    def test_divergent_reemit_raises(self):
        lg = self.log()
        lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        with self.assertRaises(ReplayDivergence):
            lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=6,
                    payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        with self.assertRaises(ReplayDivergence):
            lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                    payload=deadline_payload(7), idem_parts=("seq_00", "t1"))
        self.assertEqual(len(read_jsonl(self.rd.path("events"))), 1)

    def test_event_seq_contiguous_per_seq(self):
        lg = self.log()
        for i, seq in enumerate(["seq_00", "seq_01", "seq_00", "seq_01", "seq_00"]):
            lg.emit("task_deadline", seq_id=seq, task_id=f"t{i}", recorded_ns=i,
                    payload=deadline_payload(i), idem_parts=(seq, f"t{i}"))
        got = [(e["seq_id"], e["event_seq"]) for e in read_jsonl(self.rd.path("events"))]
        self.assertEqual(got, [("seq_00", 0), ("seq_01", 0), ("seq_00", 1), ("seq_01", 1),
                               ("seq_00", 2)])
        lg.close()
        lg2 = self.log()
        e = lg2.emit("task_deadline", seq_id="seq_01", task_id="t9", recorded_ns=9,
                     payload=deadline_payload(9), idem_parts=("seq_01", "t9"))
        self.assertEqual(e["event_seq"], 2)

    def test_recorded_ns_non_decreasing_per_seq(self):
        lg = self.log()
        lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=50,
                payload=deadline_payload(50), idem_parts=("seq_00", "t1"))
        lg.emit("task_deadline", seq_id="seq_01", task_id="t1", recorded_ns=0,  # other seq: ok
                payload=deadline_payload(0), idem_parts=("seq_01", "t1"))
        with self.assertRaises(EventLogError):
            lg.emit("task_deadline", seq_id="seq_00", task_id="t2", recorded_ns=40,
                    payload=deadline_payload(40), idem_parts=("seq_00", "t2"))

    def test_invalid_event_writes_nothing_and_rolls_back(self):
        lg = self.log()
        with self.assertRaises(S.SchemaError):
            lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                    payload={"deadline_ns": 5}, idem_parts=("seq_00", "t1"))
        with self.assertRaises(S.SchemaError):
            lg.emit("task_deadline", seq_id="seq_00", task_id=None, recorded_ns=5,
                    payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        self.assertEqual(self.bytes_of("events"), b"")
        e = lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                    payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        self.assertEqual(e["event_seq"], 0)

    def test_taskless_index_event(self):
        lg = self.log()
        e = lg.emit("index_version_visible", seq_id="seq_00", task_id=None, recorded_ns=3,
                    payload={"index_version": 1, "visible_ns": 3, "added_ids": ["x"],
                             "removed_ids": []}, idem_parts=(1,))
        self.assertIsNone(e["task_id"])

    def test_hash_excludes_host_meta(self):
        a = RunDir(self.root / "a").ensure()
        b = RunDir(self.root / "b").ensure()
        la = EventLog(a, RUN, host_meta=lambda: {})
        lb = EventLog(b, RUN, host_meta=lambda: {"host": "h1"})
        self._open += [la, lb]
        for lg in (la, lb):
            lg.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=5,
                    payload=deadline_payload(), idem_parts=("seq_00", "t1"))
        self.assertNotEqual(a.path("events").read_bytes(), b.path("events").read_bytes())
        self.assertEqual(la.content_hash(), lb.content_hash())

    def test_emit_batch_atomic(self):
        lg = self.log()
        items = [
            dict(kind="task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=1,
                 payload=deadline_payload(1), idem_parts=("seq_00", "t1")),
            dict(kind="task_deadline", seq_id="seq_00", task_id="t2", recorded_ns=2,
                 payload={"deadline_ns": 2}, idem_parts=("seq_00", "t2")),  # invalid
        ]
        with self.assertRaises(S.SchemaError):
            lg.emit_batch(items)
        self.assertEqual(self.bytes_of("events"), b"")
        items[1]["payload"] = deadline_payload(2)
        out = lg.emit_batch(items + [items[0]])
        self.assertEqual([e["event_seq"] for e in out], [0, 1, 0])
        self.assertEqual(len(read_jsonl(self.rd.path("events"))), 2)

    def test_tampered_log_rejected_on_open(self):
        lg = self.log()
        for i in range(2):
            lg.emit("task_deadline", seq_id="seq_00", task_id=f"t{i}", recorded_ns=i,
                    payload=deadline_payload(i), idem_parts=("seq_00", f"t{i}"))
        lg.close()
        lines = read_jsonl(self.rd.path("events"))
        lines[1]["event_seq"] = 5
        with open(self.rd.path("events"), "w", encoding="utf-8", newline="\n") as fh:
            for ln in lines:
                fh.write(S.canonical_json(ln) + "\n")
        with self.assertRaises(EventLogError):
            EventLog(self.rd, RUN)
        with self.assertRaises(EventLogError):
            EventLog(self.rd, "other-run")

    def test_strict_replay_order(self):
        lg = self.log()
        for i in range(3):
            lg.emit("task_deadline", seq_id="seq_00", task_id=f"t{i}", recorded_ns=i,
                    payload=deadline_payload(i), idem_parts=("seq_00", f"t{i}"))
        lg.close()
        # in order: fine; a new event only after the stored prefix
        s1 = self.log(strict_replay=True)
        for i in range(3):
            s1.emit("task_deadline", seq_id="seq_00", task_id=f"t{i}", recorded_ns=i,
                    payload=deadline_payload(i), idem_parts=("seq_00", f"t{i}"))
        s1.emit("task_deadline", seq_id="seq_00", task_id="t3", recorded_ns=3,
                payload=deadline_payload(3), idem_parts=("seq_00", "t3"))
        s1.close()
        s2 = self.log(strict_replay=True)
        with self.assertRaises(ReplayDivergence):     # skipped t0
            s2.emit("task_deadline", seq_id="seq_00", task_id="t1", recorded_ns=1,
                    payload=deadline_payload(1), idem_parts=("seq_00", "t1"))
        with self.assertRaises(ReplayDivergence):     # new event before the prefix
            s2.emit("task_deadline", seq_id="seq_00", task_id="t9", recorded_ns=9,
                    payload=deadline_payload(9), idem_parts=("seq_00", "t9"))
        # lenient mode: out-of-order duplicates are plain no-ops
        s3 = self.log()
        s3.emit("task_deadline", seq_id="seq_00", task_id="t2", recorded_ns=2,
                payload=deadline_payload(2), idem_parts=("seq_00", "t2"))
        self.assertEqual(len(read_jsonl(self.rd.path("events"))), 4)


class RecordStoreTests(TmpCase):
    def test_put_idempotent_and_divergence(self):
        st = self.store("decisions")
        self.assertTrue(st.put({"decision_id": "dec-1", "chosen": "ring_close", "t": (1, 2)}))
        self.assertFalse(st.put({"decision_id": "dec-1", "chosen": "ring_close", "t": [1, 2]}))
        with self.assertRaises(ReplayDivergence):
            st.put({"decision_id": "dec-1", "chosen": "omega_close", "t": [1, 2]})
        with self.assertRaises(EventLogError):
            st.put({"chosen": "x"})
        self.assertEqual(len(read_jsonl(self.rd.path("decisions"))), 1)
        st.close()
        st2 = self.store("decisions")
        self.assertEqual(st2.get("dec-1")["t"], [1, 2])
        self.assertFalse(st2.put({"decision_id": "dec-1", "chosen": "ring_close", "t": [1, 2]}))

    def test_duplicate_key_on_load(self):
        self.rd.path("attempts").write_bytes(b'{"attempt_id":"a"}\n{"attempt_id":"a"}\n')
        with self.assertRaises(EventLogError):
            RecordStore(self.rd.path("attempts"), "attempt_id")

    def test_key_fn_and_int_keys(self):
        st = RecordStore(self.root / "k.jsonl", "unused", key_fn=lambda r: r["n"])
        self._open.append(st)
        self.assertTrue(st.put({"n": 1}))
        self.assertTrue(st.put({"n": "1"}))  # string "1" and int 1 are different keys
        self.assertEqual(len(st), 2)
        self.assertIsNotNone(st.get(1))
        empty = RecordStore(self.root / "k2.jsonl", "n")
        self._open.append(empty)
        self.assertNotEqual(st.content_hash(), empty.content_hash())


class FeedbackLedgerTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.lg = self.log()
        self.fs = self.store("feedback")
        self.led = FeedbackLedger(self.lg, self.fs)

    def test_t03_dedup_by_event_identity_not_proof_text(self):
        # Two attempts with identical artifact and evidence id: distinct ids.
        fb1 = make_feedback("att-1")
        fb2 = make_feedback("att-2")
        self.assertNotEqual(fb1.event_id, fb2.event_id)
        self.assertTrue(self.led.record(fb1))
        self.assertFalse(self.led.record(fb1))       # same identity: one row
        self.assertTrue(self.led.record(fb2))
        self.assertTrue(self.led.consume("router:A2", fb1, seq_id="seq_00", decision_ns=10))
        self.assertFalse(self.led.consume("router:A2", fb1, seq_id="seq_00", decision_ns=11))
        self.assertTrue(self.led.consume("router:A2", fb2, seq_id="seq_00", decision_ns=11))
        self.assertEqual(self.led.count(), 2)
        self.assertEqual(self.led.count("router:A2"), 2)
        self.assertEqual(self.led.count("router:A3"), 0)
        # another consumer is counted separately
        self.assertTrue(self.led.consume("router:A3", fb1, seq_id="seq_00", decision_ns=12))
        self.assertEqual(self.led.count(), 3)
        ev_before = self.bytes_of("events")
        fb_before = self.bytes_of("feedback")
        self.lg.close()
        self.fs.close()
        # reopen and re-consume: nothing appended, counts unchanged
        lg2 = self.log()
        fs2 = self.store("feedback")
        led2 = FeedbackLedger(lg2, fs2)
        self.assertTrue(led2.is_consumed("router:A2", fb1.event_id))
        led2.consume("router:A2", fb1, seq_id="seq_00", decision_ns=99)
        self.assertFalse(led2.consume("router:A2", fb1, seq_id="seq_00", decision_ns=99))
        self.assertEqual(self.bytes_of("events"), ev_before)
        self.assertEqual(self.bytes_of("feedback"), fb_before)
        self.assertEqual(led2.count(), 3)
        self.assertEqual(len(lg2.events(kind="feedback_consumed")), 3)

    def test_visibility_rule(self):
        fb = make_feedback("att-1", effective_ns=50)
        self.led.record(fb)
        self.assertEqual(self.led.available("router:A2", 49), [])
        with self.assertRaises(S.VisibilityViolation):
            self.led.consume("router:A2", fb, seq_id="seq_00", decision_ns=49)
        self.assertEqual(self.lg.events(kind="feedback_consumed"), [])
        self.assertEqual(self.led.count(), 0)
        self.assertEqual([f.event_id for f in self.led.available("router:A2", 50)], [fb.event_id])
        self.assertTrue(self.led.consume("router:A2", fb, seq_id="seq_00", decision_ns=50))
        ev = self.lg.events(kind="feedback_consumed")[0]
        self.assertEqual(ev["payload"]["visible_ns"], 50)
        self.assertEqual(ev["payload"]["decision_ns"], 50)
        self.assertEqual(ev["recorded_ns"], 50)
        self.assertEqual(self.led.available("router:A2", 1000), [])

    def test_witness_feedback_never_available(self):  # T13 part
        fb = make_feedback("att-w", writeback=False, effective_ns=5)
        self.led.record(fb)
        self.assertEqual(self.led.available("router:A3", 10**9), [])
        self.assertEqual(self.led.visible(10**9, seq_id="seq_00"), [])
        with self.assertRaises(EventLogError):
            self.led.consume("router:A3", fb, seq_id="seq_00", decision_ns=10)

    def test_consume_requires_record(self):
        with self.assertRaises(EventLogError):
            self.led.consume("router:A2", make_feedback("att-x"), seq_id="seq_00", decision_ns=99)

    def test_order_and_sequences(self):
        a = make_feedback("att-2", effective_ns=7)
        b = make_feedback("att-1", effective_ns=7)
        c = make_feedback("att-3", effective_ns=3)
        for f in (a, b, c):
            self.led.record(f)
        got = [f.event_id for f in self.led.available("router:A2", 10)]
        self.assertEqual(got, [c.event_id] + sorted([a.event_id, b.event_id]))
        other = make_feedback("att-9", seq_id="seq_01", effective_ns=1)
        self.led.record(other)
        with self.assertRaises(EventLogError):
            self.led.available("router:A2", 10)
        self.assertEqual([f.event_id for f in self.led.available("router:A2", 10, seq_id="seq_01")],
                         [other.event_id])
        with self.assertRaises(EventLogError):
            self.led.consume("router:A2", other, seq_id="seq_00", decision_ns=10)
        # visible() is reading, not consumption
        self.assertEqual(len(self.led.visible(10, seq_id="seq_00")), 3)
        self.assertEqual(self.led.count(), 0)

    def test_censored_feedback_reward_null(self):
        fb = make_feedback("att-c", status="cancelled", stage="attempt", reward=None,
                           evidence_id=None, label="sim_attempt")
        self.led.record(fb)
        self.assertTrue(self.led.consume("router:A2", fb, seq_id="seq_00", decision_ns=10))
        self.assertIsNone(self.lg.events(kind="feedback_consumed")[0]["payload"]["reward"])


class EvidenceIndexTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.lg = self.log()
        self.lib = self.store("library")
        self.idx = EvidenceIndex(self.lg, self.lib)

    def test_t13_commit_then_visible_later(self):
        self.assertTrue(self.idx.commit(seq_id="seq_00", task_id=None, evidence_id="cert-adm",
                                        evidence_kind="macro", artifact_hash=H,
                                        evidence_label="sim_check", commit_ns=100,
                                        subject_id="mac-1"))
        # persisted but unpublished: invisible
        self.assertEqual(self.idx.snapshot(105), IndexSnapshot(0, 0, (), ()))
        v = self.idx.publish(seq_id="seq_00", added_ids=("mac-1",), visible_ns=120)
        self.assertEqual(v, 1)
        s110 = self.idx.snapshot(110)
        self.assertEqual((s110.index_version, s110.macro_ids), (0, ()))
        s120 = self.idx.snapshot(120)
        self.assertEqual(s120.index_version, 1)
        self.assertEqual(s120.macro_ids, ("mac-1",))
        self.assertEqual(s120.evidence_ids, ("cert-adm",))
        self.assertFalse(self.idx.visible_at("mac-1", 119))
        self.assertTrue(self.idx.visible_at("mac-1", 120))
        self.assertEqual(self.idx.visible_ns_of("mac-1"), 120)
        self.assertEqual(self.idx.visible_ns_of("cert-adm"), 120)
        with self.assertRaises(S.VisibilityViolation):
            self.idx.assert_usable("mac-1", 110)
        self.idx.assert_usable("mac-1", 120)
        kinds = [e["type"] for e in self.lg.events()]
        self.assertEqual(kinds, ["evidence_committed", "index_version_visible"])
        ivv = self.lg.events(kind="index_version_visible")[0]
        self.assertEqual(ivv["recorded_ns"], 120)
        self.assertIsNone(ivv["task_id"])
        self.assertEqual(self.lib.get("idx:seq_00:1")["record_type"], "index_version")

    def test_t14_task_certificate_index_delay(self):
        self.idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                        evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                        commit_ns=90)
        self.idx.publish(seq_id="seq_00", added_ids=("cert-1",), visible_ns=110)
        self.assertFalse(self.idx.visible_at("cert-1", 105))
        self.assertTrue(self.idx.visible_at("cert-1", 110))
        self.assertEqual(self.idx.committed_ns("cert-1"), 90)

    def test_ack_before_publication(self):
        with self.assertRaises(EventLogError):
            self.idx.publish(seq_id="seq_00", added_ids=("cert-x",), visible_ns=5)
        self.idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                        evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                        commit_ns=90)
        with self.assertRaises(EventLogError):     # visible before persisted
            self.idx.publish(seq_id="seq_00", added_ids=("cert-1",), visible_ns=80)
        self.assertEqual(self.lg.events(kind="index_version_visible"), [])

    def test_shared_certificate_committed_once(self):
        kw = dict(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                  evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check")
        self.assertTrue(self.idx.commit(commit_ns=10, **kw))
        self.assertFalse(self.idx.commit(commit_ns=30, **kw))
        self.assertEqual(len(self.lg.events(kind="evidence_committed")), 1)

    def test_removal_and_versions(self):
        for i in (1, 2):
            self.idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id=f"cert-{i}",
                            evidence_kind="certificate", artifact_hash=H,
                            evidence_label="sim_check", commit_ns=i)
        self.idx.publish(seq_id="seq_00", added_ids=("cert-1",), visible_ns=10)
        self.idx.publish(seq_id="seq_00", added_ids=("cert-2",), removed_ids=("cert-1",),
                         visible_ns=20)
        self.assertEqual(self.idx.snapshot(15).evidence_ids, ("cert-1",))
        self.assertEqual(self.idx.snapshot(25).evidence_ids, ("cert-2",))
        self.assertEqual(self.idx.snapshot(25).index_version, 2)
        with self.assertRaises(EventLogError):
            self.idx.assert_usable("cert-1", 25)
        with self.assertRaises(EventLogError):     # versions visible in order
            self.idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-3",
                            evidence_kind="certificate", artifact_hash=H,
                            evidence_label="sim_check", commit_ns=3)
            self.idx.publish(seq_id="seq_00", added_ids=("cert-3",), visible_ns=15)

    def test_sequences_are_separate(self):
        self.idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                        evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                        commit_ns=1)
        self.idx.publish(seq_id="seq_00", added_ids=("cert-1",), visible_ns=2)
        self.idx.begin_sequence("seq_01")
        self.assertEqual(self.idx.snapshot(10**9).index_version, 0)   # reset at sequence start
        self.assertEqual(self.idx.snapshot(10, seq_id="seq_00").evidence_ids, ("cert-1",))
        # version numbering restarts per sequence
        self.idx.commit(seq_id="seq_01", task_id="syn_t1", evidence_id="cert-1",
                        evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                        commit_ns=1)
        self.assertEqual(self.idx.publish(seq_id="seq_01", added_ids=("cert-1",), visible_ns=2), 1)
        idx2 = EvidenceIndex(self.lg, self.lib)
        idx2.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                    evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                    commit_ns=1)
        idx2.commit(seq_id="seq_01", task_id="syn_t1", evidence_id="cert-1",
                    evidence_kind="certificate", artifact_hash=H, evidence_label="sim_check",
                    commit_ns=1)
        with self.assertRaises(EventLogError):
            idx2.snapshot(10)


# ---------------------------------------------------------------- crash before ACK
class SimCrash(RuntimeError):
    pass


def mini_run(rd, *, crash=None, strict=False, torn=False):
    """A tiny deterministic synthetic run over the events API (simulated).

    Two training attempts on one synthetic task share an identical artifact
    (shared certificate, two feedback rows); the learner (a Beta table) is
    rebuilt from consumed feedback; a macro is committed and published.
    ``crash = (kind, nth)`` raises after the nth durable write of that kind;
    ``torn`` additionally leaves half a line of the next event in the file."""
    lg = EventLog(rd, RUN, strict_replay=strict)
    fs = open_store(rd, "feedback")
    lib = open_store(rd, "library")
    led = FeedbackLedger(lg, fs)
    idx = EvidenceIndex(lg, lib, seq_id="seq_00")
    learner = {"alpha": 0, "beta": 0, "observed": []}
    counts = {}

    def emit(kind, recorded_ns, payload, parts, task_id="syn_t1"):
        ev = lg.emit(kind, seq_id="seq_00", task_id=task_id, recorded_ns=recorded_ns,
                     payload=payload, idem_parts=parts)
        counts[kind] = counts.get(kind, 0) + 1
        if crash and crash[0] == kind and counts[kind] == crash[1]:
            if torn:
                with open(rd.path("events"), "ab") as fh:
                    fh.write(b'{"schema_version":"rsi-lean/0.1.0","ev')
            raise SimCrash(kind)
        return ev

    def deliver(t):
        for fb in led.available("router:A2", t, seq_id="seq_00"):
            if led.consume("router:A2", fb, seq_id="seq_00", decision_ns=t):
                learner["observed"].append(fb.event_id)
                if fb.reward == 1:
                    learner["alpha"] += 1
                elif fb.reward == 0:
                    learner["beta"] += 1

    try:
        emit("task_arrived", 0, {"arrival_ns": 0, "deadline_ns": 80, "phase": "train",
                                 "split": "train", "family_id": "fam_syn",
                                 "source_group": "src_syn", "template_group": "tpl_syn",
                                 "operation_id": "op_syn", "variant_group": "vg_syn",
                                 "theorem_fingerprint": H}, ("seq_00", "syn_t1"))
        for n, (start, end) in enumerate([(1, 5), (6, 9)], start=1):
            att = f"att-{n}"
            emit("attempt_started", start, {"attempt_id": att, "attempt_no": n,
                                            "started_ns": start, "wait_ns": 0}, (att,))
            deliver(start)
            emit("attempt_ended", end, {"attempt_id": att, "status": "pending",
                                        "ended_ns": end, "decision_ids": [f"dec-{n}"],
                                        "sim_claim": "closed", "artifact_hash": H2,
                                        "service_ns": end - start, "planning_ns": 0,
                                        "cold_ns": 0}, (att,))
        emit("validation_finished", 20, {"validation_id": "val-1", "subject": "task_proof",
                                         "verdict": "accept", "reason_code": None,
                                         "evidence_label": "sim_check", "finished_ns": 20,
                                         "service_ns": 10, "certificate_id": "cert-1",
                                         "subscribers": ["att-1", "att-2"]}, ("val-1",))
        idx.commit(seq_id="seq_00", task_id="syn_t1", evidence_id="cert-1",
                   evidence_kind="certificate", artifact_hash=H2, evidence_label="sim_check",
                   commit_ns=20)
        counts["evidence_committed"] = counts.get("evidence_committed", 0) + 1
        for att in ("att-1", "att-2"):  # same artifact, two feedback ids, both count
            led.record(make_feedback(att, evidence_id="cert-1", effective_ns=21))
        idx.publish(seq_id="seq_00", added_ids=("cert-1",), visible_ns=40)
        deliver(41)
        lib.put({"record_type": "macro", "key": "mac-1",
                 "record": {"origin_trace_ids": ["cert-1"], "persist_ns": 50}})
        idx.commit(seq_id="seq_00", task_id=None, evidence_id="cert-adm", evidence_kind="macro",
                   artifact_hash=H, evidence_label="sim_check", commit_ns=50, subject_id="mac-1")
        idx.publish(seq_id="seq_00", added_ids=("mac-1",), visible_ns=70)
        snap = idx.snapshot(70)
        emit("task_closed", 80, {"closed_ns": 80, "outcome": "timely_checked", "y": 1,
                                 "c_ns": 20, "attempt_ids": ["att-1", "att-2"]},
             ("seq_00", "syn_t1"))
        return {"learner": learner, "snapshot": snap, "count": led.count("router:A2")}
    finally:
        for o in (lg, fs, lib):
            o.close()


def file_state(rd):
    return {n: (rd.path(n).read_bytes() if rd.path(n).exists() else b"")
            for n in ("events", "feedback", "library")}


class CrashBeforeAckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ref_dir = RunDir(self.root / "ref").ensure()
        self.ref = mini_run(self.ref_dir)
        self.ref_files = file_state(self.ref_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_reference_run_shape(self):
        self.assertEqual(self.ref["count"], 2)               # two feedback ids, identical artifact
        self.assertEqual(self.ref["learner"]["alpha"], 2)
        self.assertEqual(self.ref["snapshot"].macro_ids, ("mac-1",))
        evs = read_jsonl(self.ref_dir.path("events"))
        self.assertEqual([e["event_seq"] for e in evs], list(range(len(evs))))
        for e in evs:
            S.validate_event(e)

    def check_resume(self, crash, *, strict=False, torn=False):
        rd = RunDir(self.root / f"crash-{crash[0]}-{strict}-{torn}").ensure()
        with self.assertRaises(SimCrash):
            mini_run(rd, crash=crash, strict=strict, torn=torn)
        self.assertNotEqual(file_state(rd), self.ref_files)
        resumed = mini_run(rd, strict=strict)               # re-execute from t=0
        self.assertEqual(file_state(rd), self.ref_files)    # same bytes as a no-fault run
        self.assertEqual(resumed["learner"], self.ref["learner"])
        self.assertEqual(resumed["snapshot"], self.ref["snapshot"])
        self.assertEqual(resumed["count"], self.ref["count"])
        with EventLog(rd, RUN) as a, EventLog(self.ref_dir, RUN) as b:
            self.assertEqual(a.content_hash(), b.content_hash())

    def test_crash_after_validation_before_commit(self):
        self.check_resume(("validation_finished", 1))

    def test_crash_strict_replay(self):
        self.check_resume(("validation_finished", 1), strict=True)

    def test_crash_with_torn_tail(self):
        self.check_resume(("attempt_ended", 2), torn=True)
        self.check_resume(("validation_finished", 1), strict=True, torn=True)

    def test_dupe_ack_replay_on_finished_run(self):  # acceptance 'dupe ACK'
        again = mini_run(self.ref_dir)
        self.assertEqual(file_state(self.ref_dir), self.ref_files)
        self.assertEqual(again["count"], 2)
        self.assertEqual(again["learner"], self.ref["learner"])
        again_strict = mini_run(self.ref_dir, strict=True)
        self.assertEqual(file_state(self.ref_dir), self.ref_files)
        self.assertEqual(again_strict["learner"], self.ref["learner"])

    def test_nondeterministic_replay_detected(self):
        rd = RunDir(self.root / "div").ensure()
        with self.assertRaises(SimCrash):
            mini_run(rd, crash=("validation_finished", 1))
        lg = EventLog(rd, RUN)
        with self.assertRaises(ReplayDivergence):
            lg.emit("attempt_started", seq_id="seq_00", task_id="syn_t1", recorded_ns=2,
                    payload={"attempt_id": "att-1", "attempt_no": 1, "started_ns": 2,
                             "wait_ns": 1}, idem_parts=("att-1",))
        lg.close()


if __name__ == "__main__":
    unittest.main()
