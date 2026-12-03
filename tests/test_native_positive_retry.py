import unittest

from examples.native_positive_retry import leaders


class PositiveRetrySupportTest(unittest.TestCase):
    def test_unique_source_support_and_ties(self):
        self.assertEqual(leaders({}), [])
        self.assertEqual(leaders({"a": {"x": {}}, "b": {"y": {}}}), ["a", "b"])
        self.assertEqual(leaders({"a": {"x": {}, "z": {}}, "b": {"y": {}}}), ["a"])


class PositiveEvidenceTest(unittest.TestCase):
    def test_support_filters_and_deduplicates(self):
        from types import SimpleNamespace as NS
        from examples.native_positive_retry import support
        from rsi import schema

        step = schema.Step(action_id="close", binding={"n": 2})
        art = schema.Artifact(task_id="train", theorem_fingerprint="1"*64, env_fingerprint="2"*64,
                              steps=(step.to_dict(),), tactic_text="close 2", used_macro_id=None)
        cert = NS(certificate_id="cert", kernel_verdict="accept", subject="task_proof",
                  artifact_hash=art.artifact_hash(), env_fingerprint=art.env_fingerprint, task_id="train")
        trace = NS(certificate=cert, visible_ns=10, artifact=art, task_id="train")
        fb = NS(seq_id="s", evidence_id="cert", event_id="fb", effective_ns=10, task_id="train",
                timely=True, status="proved", writeback=True)
        ctx = NS(seq_id="s", now_ns=11, history=[fb])
        option = NS(option_id="close", steps=[step])
        meta = NS(split="train", source_group="source")
        sim = NS(router=NS(_base_options=lambda _: ([option], {})), env=art.env_fingerprint,
                 sq=NS(train_accepts=[trace, trace], tasks={"train": NS(meta=meta)}))
        self.assertEqual(list(support(sim, ctx, ["close"])["close"]), ["source"])
        for obj, key, value in ((sim, "env", "3"*64), (fb, "seq_id", "other"),
                                (fb, "effective_ns", 11), (trace, "visible_ns", 12),
                                (fb, "writeback", False), (fb, "timely", False),
                                (cert, "kernel_verdict", "reject"), (meta, "split", "eval"),
                                (option, "steps", [schema.Step(action_id="close", binding={"n": 3})]),
                                (trace, "artifact", schema.Artifact.from_dict(dict(art.to_dict(), used_macro_id="macro")))):
            with self.subTest(key=key):
                previous = getattr(obj, key)
                setattr(obj, key, value)
                self.assertEqual(support(sim, ctx, ["close"]), {})
                setattr(obj, key, previous)
        self.assertEqual(support(sim, ctx, []), {})

        fb.checked_ns, fb.attempt_id, fb.decision_ids = 9, "attempt", ["d"]
        decision = NS(decision_id="d", seq_id="s", task_id="train", attempt_id="attempt",
                      chosen="close", binding={"n": 2}, used_macro_id=None, decision_ns=7,
                      bucket="public", state_kind="initial")
        ctx.history_decisions, ctx.view, ctx.state_kind = [decision], object(), "initial"
        sim.router.bucket = lambda view: "public"
        option.steps = [schema.Step(action_id="close", binding={"n": 3})]

        def votes():
            return support(sim, ctx, ["close"], contextual=True, rebind=True)

        witness = votes()["close"]["source"]
        self.assertEqual((witness["binding"], witness["target_binding"]), ({"n": 2}, {"n": 3}))
        for obj, key, value in ((decision, "bucket", "other"), (decision, "state_kind", "later"),
                                (decision, "attempt_id", "other"), (decision, "decision_ns", 10),
                                (ctx, "history_decisions", []), (ctx, "history_decisions", [decision, decision])):
            with self.subTest(key=key):
                previous = getattr(obj, key)
                setattr(obj, key, value)
                self.assertEqual(votes(), {})
                setattr(obj, key, previous)


class SlotRebindingTest(unittest.TestCase):
    def test_target_values_and_slot_names(self):
        from examples.native_positive_retry import compatible
        src = dict(action_id="finite", binding={"N": 7}, macro_id=None)
        dst = dict(src, binding={"N": 6})
        self.assertFalse(compatible(src, dst, False))
        self.assertTrue(compatible(src, dst, True))
        for other in (dict(dst, binding={"P": 6}), dict(dst, action_id="close"),
                      dict(dst, macro_id="macro"), None):
            self.assertFalse(compatible(src, other, True))
