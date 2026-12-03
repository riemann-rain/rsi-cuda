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
