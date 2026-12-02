from dataclasses import replace
from types import SimpleNamespace as NS
import unittest

from examples.native_rejection_retry import prior_rejection
from rsi import schema


class BoundRejectionTest(unittest.TestCase):
    def test_only_exact_strictly_earlier_eval_rejection(self):
        step = schema.Step(action_id="close", binding={"n": "1"})
        option = NS(macro=None, steps=(step,))
        view = NS(task_id="t", phase="eval", theorem_fingerprint="1"*64)
        ctx = NS(view=view, step_index=0, seq_id="s", now_ns=12)
        art = schema.Artifact(task_id="t", theorem_fingerprint=view.theorem_fingerprint,
                              env_fingerprint="2"*64, steps=(step.to_dict(),), tactic_text="close", used_macro_id=None)
        cert = NS(certificate_id="c", reason_code="forbidden_axiom", kernel_verdict="reject",
                  artifact_hash=art.artifact_hash(), env_fingerprint=art.env_fingerprint)
        fb = NS(attempt_id="a", task_id="t", seq_id="s", effective_ns=11, evidence_id="c", status="kernel_reject", writeback=False)
        sq = NS(attempts={"a": NS(artifact_hash=art.artifact_hash())}, feedback=[fb], finished_jobs={art.artifact_hash()+":"+art.theorem_fingerprint: (cert, None)})
        sim = NS(sq=sq, env=art.env_fingerprint, menu=NS(render_steps=lambda steps: "close"))
        self.assertIs(prior_rejection(sim, ctx, option), fb)
        for obj, attr, value in ((ctx, "now_ns", 11), (ctx, "now_ns", 10), (ctx, "step_index", 1),
                                 (view, "task_id", "other"), (view, "phase", "train"), (ctx, "seq_id", "other"),
                                 (view, "theorem_fingerprint", "3"*64), (sim, "env", "4"*64),
                                 (option, "macro", {}), (option, "steps", (replace(step, binding={}),)),
                                 (cert, "artifact_hash", "0"*64), (cert, "reason_code", "other"),
                                 (fb, "writeback", True)):
            with self.subTest(attr=attr, value=value):
                previous = getattr(obj, attr)
                setattr(obj, attr, value)
                self.assertIsNone(prior_rejection(sim, ctx, option))
                setattr(obj, attr, previous)
