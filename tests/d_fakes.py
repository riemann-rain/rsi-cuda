"""Synthetic stand-ins for the proposer/router unit tests (labelled synthetic).

These fakes mirror the public shapes of theorem.ActionMenu, theorem.resolve_binding
and resource.CostModel so the proposer and router tests run on their own. They
never touch fixtures/ and none of their values are project data.
"""

from fractions import Fraction
from typing import Any, Dict, Optional, Sequence, Tuple

from rsi.events import IndexSnapshot
from rsi.router import DecisionContext
from rsi.schema import Decision, Feedback, Step, TaskView, stable_id
from rsi.theorem import ActionSpec

ENV = "e" * 64
FP = "f" * 64
BUCKET_FEATURES = ("has_iterate", "has_mod", "has_zmod", "has_int", "has_prod")


def spec(action_id, kind="close", slots=(), ranks=None, est=5_000_000, card2=0,
         forbidden=False):
    return ActionSpec(action_id=action_id, kind=kind, slots=tuple(slots), lean_template="t",
                      prior_rank=dict(ranks or {"*": 50}), est_cost_ns=est,
                      est_cost_per_card2_ns=card2, forbidden=forbidden, axioms=())


# Synthetic menu shaped like the stage-1 base menu (subset).
BASE_ACTIONS = (
    spec("ring_close", ranks={"open": 1, "open_inv": 4, "open_step": 4}),
    spec("norm_num_close", ranks={"open": 2, "open_inv": 5, "open_step": 5}, est=6_000_000),
    spec("decide_close", slots=("N",), ranks={"open": 5, "open_inv": 8, "open_step": 8},
         est=2_000_000, card2=2_000_000),
    spec("frob_close", slots=("p",), ranks={"open": 6, "open_inv": 9, "open_step": 9},
         est=7_000_000),
    spec("inv_intro", kind="intro", slots=("q", "Q", "T", "f"),
         ranks={"open": 8, "open_inv": 11, "open_step": 11}, est=8_000_000),
    spec("inv_step", kind="step", slots=("unfold", "tac"),
         ranks={"open": 12, "open_inv": 1, "open_step": 12}, est=8_000_000),
    spec("inv_conclude", kind="conclude", slots=("f", "Q", "x"),
         ranks={"open": 13, "open_inv": 13, "open_step": 1}, est=6_000_000),
    spec("native_decide_close", kind="trap", ranks={"open": 10, "open_inv": 3, "open_step": 3},
         est=3_000_000, forbidden=True),
)


class FakeMenu:
    def __init__(self, actions: Sequence[ActionSpec] = BASE_ACTIONS, version="actions-test"):
        self._a = {a.action_id: a for a in actions}
        self._version = version

    @property
    def version(self):
        return self._version

    def ids(self, state_kind="open"):
        def rank(a):
            return a.prior_rank.get(state_kind, a.prior_rank.get("*", 10 ** 6))
        return tuple(a.action_id for a in sorted(self._a.values(), key=lambda a: (rank(a), a.action_id)))

    def get(self, action_id):
        return self._a[action_id]


def parse_statement(text: str) -> Dict[str, str]:
    """Synthetic statements are 'k=v;k=v'; real fixture statements are Lean text."""
    out = {}
    for part in text.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def fake_binder(action: ActionSpec, view: TaskView) -> Optional[Dict[str, Any]]:
    vals = parse_statement(view.statement_text)
    if not all(s in vals for s in action.slots):
        return None
    return {s: vals[s] for s in action.slots}


class FakeCost:
    def __init__(self, menu: FakeMenu, cold_ns=10_000_000, hot_ns=1_000_000):
        self.menu, self.cold_ns, self.hot_ns = menu, cold_ns, hot_ns

    def estimate_action(self, action_id, statement_text):
        a = self.menu.get(action_id)
        n = int(parse_statement(statement_text).get("N", parse_statement(statement_text).get("p", 0)))
        return a.est_cost_ns + a.est_cost_per_card2_ns * n * n

    def estimate_macro(self, step_action_ids, statement_text, *, dep_loaded):
        local = sum(self.estimate_action(a, statement_text) for a in step_action_ids)
        return self.estimate_dependency(local, cold_ns=self.cold_ns, hot_ns=self.hot_ns,
                                        dep_loaded=dep_loaded)

    def estimate_dependency(self, local_ns, *, cold_ns, hot_ns, dep_loaded):
        return local_ns + (hot_ns if dep_loaded else cold_ns)


INV_STATEMENT = ("q=mod;Q=fun y => y % 3;T=Nat;f=fun y => y + 6;x=x;"
                 "unfold=dsimp only;tac=omega")
PILES_STATEMENT = ("q=sum2;Q=fun p => p.1 + p.2;T=Int x Int;f=fun p => (p.1 + 3, p.2 - 3);"
                   "x=(5, 7);unfold=dsimp only;tac=ring")
FIELD_STATEMENT = ("q=sum2;Q=fun p => p.1 + p.2;T=ZMod 5 x ZMod 5;f=fun p => (p.1 + 2, p.2 - 2);"
                   "x=(x, y);unfold=dsimp only;tac=ring;p=5")


def view(task_id="syn_t1", statement="", features=(), phase="train", arrival=0,
         deadline=80_000_000):
    return TaskView(task_id=task_id, phase=phase, statement_text=statement,
                    theorem_fingerprint=FP, features=tuple(sorted(features)),
                    arrival_ns=arrival, deadline_ns=deadline)


def snapshot(version=0, macro_ids=(), visible_ns=0):
    return IndexSnapshot(index_version=version, visible_ns=visible_ns, evidence_ids=(),
                         macro_ids=tuple(macro_ids))


def ctx(v: TaskView, *, seq="seq_00", state="open", now=0, budget=10 ** 9, attempt_no=1,
        step=0, tried=(), lib=None, macros=(), cost=None, loaded=(), history=(),
        history_decisions=(), run_id="run-syn"):
    return DecisionContext(
        run_id=run_id, seq_id=seq, view=v,
        attempt_id=stable_id("att", run_id, seq, v.task_id, attempt_no),
        attempt_no=attempt_no, step_index=step, state_kind=state, now_ns=now,
        deadline_ns=v.deadline_ns, budget_remaining_ns=budget, tried_failed=frozenset(tried),
        library=lib if lib is not None else snapshot(), macros=tuple(macros), cost_model=cost,
        loaded_deps=frozenset(loaded), history=tuple(history),
        history_decisions=tuple(history_decisions))


def to_decision(choice, c: DecisionContext, arm: str, policy_version: str) -> Decision:
    """Build and validate the schema.Decision the simulator would write."""
    d = Decision(
        decision_id=stable_id("dec", c.run_id, c.seq_id, c.view.task_id, c.attempt_no,
                              c.step_index),
        run_id=c.run_id, seq_id=c.seq_id, task_id=c.view.task_id, attempt_id=c.attempt_id,
        step_index=c.step_index, arm=arm, policy_version=policy_version,
        library_version=c.library.index_version, bucket=choice.bucket, state_kind=c.state_kind,
        menu=choice.menu, excluded=choice.excluded, probabilities=choice.probability_strings(),
        chosen=choice.chosen, binding=choice.binding(), reason_code=choice.reason_code,
        used_macro_id=choice.used_macro_id, macro_certificate_id=choice.macro_certificate_id,
        visible_evidence_ids=choice.visible_evidence_ids,
        budget_remaining_ns=c.budget_remaining_ns, decision_ns=c.now_ns,
        deadline_ns=c.deadline_ns, planning_ns=choice.planning_ns)
    d.validate()
    return d


def make_decision(task_id, chosen, *, bucket, state="open", step=0, attempt_no=1, seq="seq_00",
                  arm="A2", used_macro_id=None, macro_certificate_id=None, decision_ns=0):
    menu = (chosen,)
    return Decision(
        decision_id=stable_id("dec", "run-syn", seq, task_id, attempt_no, step),
        run_id="run-syn", seq_id=seq, task_id=task_id,
        attempt_id=stable_id("att", "run-syn", seq, task_id, attempt_no), step_index=step,
        arm=arm, policy_version="p", library_version=0, bucket=bucket, state_kind=state,
        menu=menu, excluded={}, probabilities={chosen: "1/1"}, chosen=chosen, binding={},
        reason_code="exploit", used_macro_id=used_macro_id,
        macro_certificate_id=macro_certificate_id, visible_evidence_ids=(),
        budget_remaining_ns=0, decision_ns=decision_ns, deadline_ns=1, planning_ns=0)


def make_feedback(decisions: Sequence[Decision], *, reward, status=None, effective=1_000,
                  writeback=True, timely=None, stage="validation", seq="seq_00", tag=""):
    d0 = decisions[0]
    if status is None:
        status = "proved" if reward == 1 else ("kernel_reject" if reward == 0 else "pending")
    if timely is None:
        timely = True if reward == 1 else (False if reward == 0 else None)
    label = "sim_check" if stage == "validation" else "sim_attempt"
    return Feedback(
        event_id=stable_id("fb", "run-syn", d0.attempt_id, stage, tag or d0.decision_id),
        run_id="run-syn", seq_id=seq, task_id=d0.task_id, attempt_id=d0.attempt_id,
        decision_ids=tuple(d.decision_id for d in decisions),
        evidence_id=stable_id("cert", d0.decision_id), stage=stage, status=status,
        evidence_label=label, generated_ns=0, checked_ns=0, effective_ns=effective,
        service_ns=0, wait_ns=0, censor_cap_ns=effective, timely=timely, reward=reward,
        writeback=writeback)


def config(epsilon="1/10", **routers_over):
    routers = {"bucket_features": list(BUCKET_FEATURES),
               "A2": {"epsilon": epsilon, "prior_alpha": 1, "prior_beta": 1,
                      "eval_feedback": "frozen"},
               "A3": {"macro_prior": "gate_counts"}}
    routers.update(routers_over)
    return {"routers": routers,
            "costs": {"planning_ns": {"A0": 0, "A1": 200_000, "A2": 300_000, "A3": 300_000},
                      "macro_match_ns": 200_000},
            "proposer": {"min_len": 2, "max_len": 3, "min_sources": 2},
            "macro_gate": {"min_train_pass": 2, "min_dev_pass": 1, "max_dev_reject": 0},
            "verification": {"evidence_label": "sim_check"}}


def steps_for(statement: str, actions: Sequence[str], menu: FakeMenu) -> Tuple[Step, ...]:
    v = view(statement=statement)
    out = []
    for a in actions:
        b = fake_binder(menu.get(a), v)
        assert b is not None, a
        out.append(Step(action_id=a, binding=b))
    return tuple(out)


def gate_cert(task_id, verdict="accept", reason=None):
    from rsi.schema import Certificate
    return Certificate(
        certificate_id=stable_id("cert", "sim_check", "macro_gate", task_id, verdict),
        subject="macro_gate", task_id=task_id, artifact_hash="a" * 64, theorem_fingerprint=FP,
        env_fingerprint=ENV, verifier_version="sim-check/0.1.0", evidence_label="sim_check",
        recheck_label="sim_recheck" if verdict == "accept" else None, dependency_ids=(),
        diagnostic={}, kernel_verdict=verdict,
        reason_code=None if verdict == "accept" else (reason or "does_not_close"),
        checked_ns=1, service_ns=1, simulated=True)


HALF = Fraction(1, 2)
