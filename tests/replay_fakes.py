"""Synthetic stand-ins for the resource/replay unit tests (labelled synthetic).

They implement the small part of the events, manifest, theorem, verifier,
router and proposer APIs that the simulator calls, so the simulator's timing
semantics can be tested on tiny hand-written goal graphs. Nothing here is a
fixture, nothing is used by real runs, and every outcome is simulated.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from rsi import schema as S
from rsi.events import RUN_FILES, IndexSnapshot, ReplayDivergence
from rsi.proposer import GateDecision, GateJob, Trace
from rsi.replay import SimDeps
from rsi.resource import derive_seed
from rsi.router import Choice, DecisionContext
from rsi.theorem import ActionSpec, GraphRun, StepResult

MS = 1_000_000
ENV = S.sha256_text("synthetic-env")


# ---------------------------------------------------------------- events
class FakeRunDir:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, name: str) -> Path:
        return self.root / RUN_FILES[name]

    def ensure(self) -> "FakeRunDir":
        self.root.mkdir(parents=True, exist_ok=True)
        return self


def _roundtrip(obj: Any) -> Any:
    return json.loads(S.canonical_json(obj))


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not Path(path).exists():
        return []
    text = Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.split("\n")[:-1]]


def recover_tail(path: Path) -> int:
    data = Path(path).read_bytes()
    if not data or data.endswith(b"\n"):
        return 0
    cut = data.rfind(b"\n") + 1
    with open(path, "wb") as fh:
        fh.write(data[:cut])
    return len(data) - cut


def _append(path: Path, rec: Mapping[str, Any]) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(S.canonical_json(rec) + "\n")


class FakeEventLog:
    """Idempotent emitter; event_seq is a per-execution cursor per seq."""

    def __init__(self, run_dir: FakeRunDir, run_id: str, *, clock_domain: str = "fake",
                 host_meta: Any = None) -> None:
        self.path = run_dir.path("events")
        self.run_id = run_id
        self.clock_domain = clock_domain
        self.stored = {e["event_id"]: e for e in read_jsonl(self.path)}
        self.cursor: Dict[str, int] = {}

    def emit(self, kind: str, *, seq_id: str, task_id: Optional[str], recorded_ns: int,
             payload: Mapping[str, Any], idem_parts: Tuple[Any, ...]) -> Dict[str, Any]:
        key = kind + "|" + S.canonical_json(list(idem_parts))
        eid = S.stable_id("ev", self.run_id, seq_id, key)
        ev = _roundtrip({
            "schema_version": S.SCHEMA_VERSION, "event_id": eid, "run_id": self.run_id,
            "seq_id": seq_id, "event_seq": self.cursor.get(seq_id, 0), "type": kind,
            "recorded_ns": recorded_ns, "task_id": task_id, "idempotency_key": key,
            "clock_domain": self.clock_domain, "payload": dict(payload), "host_meta": {}})
        S.validate_event(ev)
        self.cursor[seq_id] = self.cursor.get(seq_id, 0) + 1
        old = self.stored.get(eid)
        if old is not None:
            if S.event_content(old) != S.event_content(ev):
                raise ReplayDivergence(f"event {eid} re-emitted with different content")
            return old
        _append(self.path, ev)
        self.stored[eid] = ev
        return ev


class FakeRecordStore:
    def __init__(self, path: Path, key_field: str) -> None:
        self.path = Path(path)
        self.key_field = key_field
        self.rows = {r[key_field]: r for r in read_jsonl(self.path)}

    def put(self, record: Mapping[str, Any]) -> bool:
        rec = _roundtrip(record)
        key = rec[self.key_field]
        old = self.rows.get(key)
        if old is not None:
            if old != rec:
                raise ReplayDivergence(f"record {key} re-written with different content")
            return False
        _append(self.path, rec)
        self.rows[key] = rec
        return True

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        return self.rows.get(key)


class FakeFeedbackLedger:
    def __init__(self, log: FakeEventLog, store: FakeRecordStore) -> None:
        self.log = log
        self.store = store
        self.consumed = {(e["payload"]["consumer"], e["payload"]["feedback_event_id"])
                         for e in log.stored.values() if e["type"] == "feedback_consumed"}

    def record(self, feedback: S.Feedback) -> bool:
        return self.store.put(feedback.to_dict())

    def consume(self, consumer: str, feedback: S.Feedback, *, seq_id: str,
                decision_ns: int) -> bool:
        S.assert_visible(feedback.effective_ns, decision_ns, "feedback")
        self.log.emit("feedback_consumed", seq_id=seq_id, task_id=feedback.task_id,
                      recorded_ns=decision_ns, payload={
                          "feedback_event_id": feedback.event_id, "consumer": consumer,
                          "decision_ns": decision_ns, "visible_ns": feedback.effective_ns,
                          "attempt_id": feedback.attempt_id, "reward": feedback.reward},
                      idem_parts=(consumer, feedback.event_id))
        key = (consumer, feedback.event_id)
        new = key not in self.consumed
        self.consumed.add(key)
        return new


def events_module() -> SimpleNamespace:
    return SimpleNamespace(RunDir=FakeRunDir, EventLog=FakeEventLog, RecordStore=FakeRecordStore,
                           FeedbackLedger=FakeFeedbackLedger, read_jsonl=read_jsonl,
                           recover_tail=recover_tail, IndexSnapshot=IndexSnapshot,
                           RUN_FILES=RUN_FILES)


# ---------------------------------------------------------------- manifest
def manifest_module(arrivals: Dict[str, List[S.TaskArrival]], action_ids: Sequence[str]) -> SimpleNamespace:
    def load_config(path: Path) -> Dict[str, Any]:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def build_manifest(config: Mapping[str, Any], arm: str, *, repo_root: Path, seed_set: str,
                       repeat_index: int = 0) -> S.RunManifest:
        digest = S.sha256_hex(config)
        h = S.sha256_text("synthetic")
        return S.RunManifest(
            schema_version=S.SCHEMA_VERSION, run_id=f"{arm}-{seed_set}-{digest[:12]}",
            stage="fixture_fake_clock", arm=arm, sequence_ids=tuple(config["sequences"]["ids"]),
            seeds=dict(config["seed_sets"][seed_set]), arrival_manifest_hash=h,
            family_split_hash=h, toolchain_digest=h, library_snapshot_hash=h,
            verification_scope={"evidence_label": "sim_check", "simulated": True},
            device_inventory={"kind": "declared", "gpu": "none"},
            resource_budget={k: v for k, v in config["budget"].items() if v is not None},
            rule_digests={"costs": h}, code_digest=h, fixtures_digest=h, config_digest=digest,
            env_fingerprint=ENV, action_menu=tuple(action_ids),
            model={"kind": "none", "sampling": None}, concurrency=dict(config["concurrency"]),
            factors={"arm": arm})

    def write_manifest(run_dir: Path, manifest: S.RunManifest) -> Path:
        p = Path(run_dir) / RUN_FILES["manifest"]
        text = S.canonical_json(manifest.to_dict()) + "\n"
        if p.exists() and p.read_text(encoding="utf-8") != text:
            raise ValueError("different manifest exists")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return p

    def read_manifest(path: Path) -> S.RunManifest:
        return S.RunManifest.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    return SimpleNamespace(load_config=load_config, build_manifest=build_manifest,
                           write_manifest=write_manifest, read_manifest=read_manifest,
                           load_arrivals=lambda path: arrivals, derive_seed=derive_seed)


# ---------------------------------------------------------------- theorem
class FakeGraph:
    def __init__(self, task_id: str, data: Mapping[str, Any]) -> None:
        self.task_id = task_id
        self.data = data

    @property
    def start(self) -> str:
        return self.data.get("start", "g0")

    def kind(self, state: str) -> str:
        return self.data["states"][state]

    def step(self, state: str, step: S.Step, *, seed: int, attempt_no: int,
             step_no: int) -> StepResult:
        for e in self.data["edges"]:
            if e["from"] != state or e["action_id"] != step.action_id:
                continue
            if any(step.binding.get(k) != v for k, v in e.get("match", {}).items()):
                continue
            mod = e.get("success_mod")
            if mod and derive_seed(seed, self.task_id, attempt_no, step_no) % mod[0] != mod[1]:
                continue
            return StepResult(True, e["to"], self.kind(e["to"]), e["cost_ns"], None)
        return StepResult(False, state, self.kind(state),
                          self.data.get("inapplicable_cost_ns", 1 * MS), "inapplicable_step")

    def run(self, steps: Sequence[S.Step], *, seed: int, attempt_no: int) -> GraphRun:
        state, results, cost = self.start, [], 0
        for i, st in enumerate(steps):
            r = self.step(state, st, seed=seed, attempt_no=attempt_no, step_no=i)
            results.append(r)
            cost += r.cost_ns
            if not r.applied:
                break
            state = r.state
        return GraphRun(self.kind(state) == "closed", state, tuple(results), cost)


class FakeMenu:
    def __init__(self, actions: Sequence[ActionSpec]) -> None:
        self.actions = {a.action_id: a for a in actions}

    @property
    def version(self) -> str:
        return "synthetic-actions"

    def ids(self, state_kind: str = "open") -> Tuple[str, ...]:
        def rank(a: ActionSpec) -> Tuple[int, str]:
            return a.prior_rank.get(state_kind, a.prior_rank.get("*", 99)), a.action_id
        return tuple(a.action_id for a in sorted(self.actions.values(), key=rank))

    def get(self, action_id: str) -> ActionSpec:
        return self.actions[action_id]

    def render(self, step: S.Step) -> str:
        return self.actions[step.action_id].lean_template

    def render_steps(self, steps: Sequence[S.Step]) -> str:
        return "\n".join(self.render(s) for s in steps)


def action(aid: str, rank: int, *, est_ms: int = 1, forbidden: bool = False,
           ranks: Optional[Dict[str, int]] = None) -> ActionSpec:
    prior = {"*": rank}
    prior.update(ranks or {})
    return ActionSpec(action_id=aid, kind="trap" if forbidden else "close", slots=(),
                      lean_template=f"tac_{aid}", prior_rank=prior, est_cost_ns=est_ms * MS,
                      est_cost_per_card2_ns=0, forbidden=forbidden, axioms=())


class _Access:
    def __init__(self, purpose: str) -> None:
        self.purpose = purpose


class FakeStore:
    """tasks: task_id -> {split, source_group, statement, features, graph, phase}"""

    def __init__(self, tasks: Mapping[str, Mapping[str, Any]], actions: Sequence[ActionSpec]) -> None:
        self.spec_by_id = dict(tasks)
        self.menu = FakeMenu(actions)

    def _task(self, tid: str) -> S.Task:
        t = self.spec_by_id[tid]
        split = t.get("split", "train")
        return S.Task(task_id=tid, split=split, source_group=t.get("source_group", f"src_{tid}"),
                      template_group=f"tpl_{tid}", family_id=f"fam_{tid}", operation_id="op_syn",
                      variant_group=f"vg_{tid}", statement_hash=S.sha256_text(tid),
                      context_hash=S.sha256_text("ctx"), theorem_fingerprint=self.fp(tid),
                      skeleton_hash=S.sha256_text("sk" + tid), references_hidden=True,
                      lean_check="verifier_and_direct",
                      same_source_of="vg_x" if split == "diag_same_source" else None)

    def fp(self, tid: str) -> str:
        return S.sha256_text("fp:" + tid)

    def tasks(self, split: Optional[str] = None) -> List[S.Task]:
        out = [self._task(t) for t in sorted(self.spec_by_id)]
        return [t for t in out if split is None or t.split == split]

    def view(self, arrival: S.TaskArrival) -> S.TaskView:
        t = self.spec_by_id[arrival.task_id]
        return S.TaskView(task_id=arrival.task_id, phase=arrival.phase,
                          statement_text=t.get("statement", f"theorem {arrival.task_id}"),
                          theorem_fingerprint=self.fp(arrival.task_id),
                          features=tuple(t.get("features", ())), arrival_ns=arrival.arrival_ns,
                          deadline_ns=arrival.deadline_ns)

    def actions(self) -> FakeMenu:
        return self.menu

    def grant_hidden(self, purpose: str) -> _Access:
        return _Access(purpose)

    def goal_graph(self, task_id: str, access: _Access) -> FakeGraph:
        assert access.purpose in ("sim_engine", "sim_verifier", "consistency_check")
        return FakeGraph(task_id, self.spec_by_id[task_id]["graph"])

    def hidden_proof(self, task_id: str, access: _Access) -> str:
        return "theorem t := by\n  hidden_reference_" + task_id


def _normalize(text: str) -> str:
    return " ".join(" ".join(line.split("--")[0] for line in text.splitlines()).split())


def theorem_module(store: FakeStore) -> SimpleNamespace:
    return SimpleNamespace(
        FixtureStore=lambda root: store,
        bucket_key=lambda feats, bf: "b:" + "".join("1" if f in feats else "0" for f in bf),
        normalize_statement=_normalize)


# ---------------------------------------------------------------- verifier
class FakeSimVerifier:
    label = "sim_check"
    recheck_label = "sim_recheck"
    version = "sim-check/0.1.0"

    def __init__(self, store: FakeStore, access: _Access, *, env_fingerprint: str,
                 menu: FakeMenu, verify_base_ns: int, verify_per_step_ns: int) -> None:
        self.store, self.access, self.env = store, access, env_fingerprint
        self.menu, self.base, self.per = menu, verify_base_ns, verify_per_step_ns
        self.calls = 0
        # (task_id, subject, accepted map) per verify call: lets tests check
        # that the simulator hands over the answer-reuse map.
        self.accepted_seen: List[Tuple[str, str, Dict[str, Tuple[str, str]]]] = []
        self.admissions = 0

    def service_ns(self, artifact: S.Artifact) -> int:
        return self.base + self.per * len(artifact.steps)

    def verify(self, artifact: S.Artifact, *, task_id: str, library: IndexSnapshot,
               macros: Mapping[str, Mapping[str, Any]], seed: int, attempt_no: int,
               checked_ns: int, origin_trace_ids: Tuple[str, ...] = (),
               subject: str = "task_proof",
               accepted: Optional[Mapping[str, Tuple[str, str]]] = None) -> S.Certificate:
        self.calls += 1
        self.accepted_seen.append((task_id, subject, dict(accepted or {})))
        steps = [S.Step.from_dict(s) for s in artifact.steps]
        reason = None
        if artifact.env_fingerprint != self.env:
            reason = "env_mismatch"
        elif artifact.theorem_fingerprint != self.store.fp(task_id):
            reason = "wrong_goal"
        elif any(self.menu.get(s.action_id).forbidden for s in steps):
            reason = "forbidden_axiom"
        elif not self.store.goal_graph(task_id, self.access).run(
                steps, seed=seed, attempt_no=attempt_no).closed:
            reason = "does_not_close"
        used = artifact.used_macro_id
        mcert = macros[used]["certificate_id"] if used else None
        ahash = artifact.artifact_hash()
        return S.Certificate(
            certificate_id=S.stable_id("cert", self.label, subject, ahash,
                                       artifact.theorem_fingerprint, self.env),
            subject=subject, task_id=task_id, artifact_hash=ahash,
            theorem_fingerprint=artifact.theorem_fingerprint, env_fingerprint=self.env,
            verifier_version=self.version, evidence_label=self.label,
            recheck_label=self.recheck_label if reason is None else None,
            dependency_ids=(mcert,) if mcert else (), diagnostic={"n_steps": len(steps)},
            kernel_verdict="accept" if reason is None else "reject", reason_code=reason,
            checked_ns=checked_ns, service_ns=self.service_ns(artifact), simulated=True,
            used_macro_id=used, macro_certificate_id=mcert,
            origin_trace_ids=tuple(origin_trace_ids) if used else ())

    def admission_certificate(self, candidate: S.Candidate,
                              gate_certificates: Sequence[S.Certificate], *,
                              gate_summary: Mapping[str, Any], checked_ns: int) -> S.Certificate:
        """Same shape as the real verifiers' aggregate of accepted gate checks."""
        self.admissions += 1
        certs = tuple(gate_certificates)
        if not certs or any(c.subject != "macro_gate" or c.kernel_verdict != "accept"
                            or c.evidence_label != self.label or c.env_fingerprint != self.env
                            for c in certs):
            raise ValueError("admission needs accepted macro_gate certificates of this verifier")
        ahash = S.sha256_hex([dict(s) for s in candidate.transform])
        return S.Certificate(
            certificate_id=S.stable_id("cert", self.label, "macro_gate", ahash, None, self.env),
            subject="macro_gate", task_id=None, artifact_hash=ahash, theorem_fingerprint=None,
            env_fingerprint=self.env, verifier_version=self.version, evidence_label=self.label,
            recheck_label=self.recheck_label,
            dependency_ids=tuple(candidate.parent_trace_ids) + tuple(c.certificate_id
                                                                     for c in certs),
            diagnostic={"kind": "aggregate_of_gate_checks", "candidate_id": candidate.candidate_id,
                        "gate_summary": dict(gate_summary), "n_gate_certificates": len(certs)},
            kernel_verdict="accept", reason_code=None, checked_ns=checked_ns, service_ns=0,
            simulated=True)


# ---------------------------------------------------------------- router
class FakeRouter:
    """A0: prior order. A1: prior order with the live-budget filter.
    A2/A3: success counts per action learned from consumed feedback (greedy,
    no exploration, so tests are exact). A3 picks a visible macro first."""

    def __init__(self, arm: str, menu: FakeMenu, config: Mapping[str, Any], seed: int) -> None:
        self.arm, self.menu = arm, menu
        self.counts: Dict[str, List[int]] = {}
        self.observed: List[str] = []
        # feedback event id -> applied decision ids the simulator passed
        self.applied_seen: Dict[str, Tuple[str, ...]] = {}
        # history_decisions ids offered at each choose() call
        self.history_seen: List[Tuple[str, ...]] = []

    @property
    def policy_version(self) -> str:
        return f"synthetic-{self.arm}/0"

    def reset_sequence(self, seq_id: str) -> None:
        self.counts = {}

    def state_digest(self) -> str:
        return S.sha256_hex(sorted(self.counts.items()))

    def observe(self, feedback: S.Feedback, decisions: Sequence[S.Decision], *,
                decision_ns: int, applied_decision_ids: Optional[Sequence[str]] = None) -> bool:
        """Same credit rule as the real A2/A3: with reward 1 only applied
        decisions count as successes, the others as failures."""
        self.observed.append(feedback.event_id)
        if applied_decision_ids is not None:
            self.applied_seen[feedback.event_id] = tuple(applied_decision_ids)
        if self.arm not in ("A2", "A3") or feedback.reward is None:
            return False
        applied = None if applied_decision_ids is None else set(applied_decision_ids)
        for d in decisions:
            ok = feedback.reward == 1 and (applied is None or d.decision_id in applied)
            c = self.counts.setdefault(d.chosen, [0, 0])
            c[0 if ok else 1] += 1
        return True

    def choose(self, ctx: DecisionContext) -> Choice:
        self.history_seen.append(tuple(d.decision_id for d in ctx.history_decisions))
        if self.arm == "A3" and ctx.macros:
            for m in ctx.macros:
                if (ctx.state_kind, m["macro_id"]) in ctx.tried_failed:
                    continue
                steps = tuple(S.Step(action_id=s["action_id"], binding={"k": "v"},
                                     macro_id=m["macro_id"], macro_step_index=i)
                              for i, s in enumerate(m["transform"]))
                return Choice(chosen=m["macro_id"], steps=steps, menu=(m["macro_id"],),
                              excluded={}, probabilities={m["macro_id"]: Fraction(1)},
                              reason_code="macro_exploit", bucket="b:", used_macro_id=m["macro_id"],
                              macro_certificate_id=m["certificate_id"],
                              visible_evidence_ids=(m["macro_id"],), planning_ns=0)
        excluded: Dict[str, str] = {}
        menu = []
        for a in self.menu.ids(ctx.state_kind):
            if (ctx.state_kind, a) in ctx.tried_failed:
                excluded[a] = "tried_failed"
            elif self.arm != "A0" and ctx.cost_model.estimate_action(
                    a, ctx.view.statement_text) > ctx.budget_remaining_ns:
                excluded[a] = "over_budget"
            else:
                menu.append(a)
        if not menu:
            return Choice(chosen=S.STOP_ACTION, steps=(), menu=(), excluded=excluded,
                          probabilities={}, reason_code="no_eligible", bucket="b:",
                          used_macro_id=None, macro_certificate_id=None, visible_evidence_ids=(),
                          planning_ns=0)
        if self.arm in ("A2", "A3"):
            def score(a: str) -> Fraction:
                s, f = self.counts.get(a, [0, 0])
                return Fraction(1 + s, 2 + s + f)
            best = max(menu, key=lambda a: (score(a), -menu.index(a)))
        else:
            best = menu[0]
        evidence = tuple(fb.event_id for fb in ctx.history) if self.arm == "A1" else ()
        return Choice(chosen=best, steps=(S.Step(action_id=best, binding={}),), menu=tuple(menu),
                      excluded=excluded, probabilities={best: Fraction(1)},
                      reason_code="prior_order", bucket="b:", used_macro_id=None,
                      macro_certificate_id=None, visible_evidence_ids=evidence, planning_ns=0)


def router_module(registry: List[FakeRouter]) -> SimpleNamespace:
    def make_router(arm: str, menu: FakeMenu, config: Mapping[str, Any], seed: int) -> FakeRouter:
        r = FakeRouter(arm, menu, config, seed)
        registry.append(r)
        return r
    return SimpleNamespace(make_router=make_router, DecisionContext=DecisionContext, Choice=Choice)


# ---------------------------------------------------------------- proposer
class FakeProposer:
    """Proposes one macro for an identical action sequence seen in traces from
    two source groups (slot 'k' is a placeholder; synthetic actions ignore it)."""

    def __init__(self, menu: FakeMenu, config: Mapping[str, Any], env: str) -> None:
        self.env = env

    def propose(self, traces: Sequence[Trace], *, now_ns: int,
                known: Sequence[str] = ()) -> List[S.Candidate]:
        groups: Dict[Tuple[str, ...], List[Trace]] = {}
        for t in traces:
            groups.setdefault(tuple(s.action_id for s in t.steps), []).append(t)
        out = []
        for pattern, ts in sorted(groups.items()):
            sources = sorted({t.source_group for t in ts})
            cid = S.stable_id("cand", list(pattern))
            if len(pattern) < 2 or len(sources) < 2 or cid in known:
                continue
            out.append(S.Candidate(
                candidate_id=cid, kind="macro",
                parent_trace_ids=tuple(sorted(t.trace_id for t in ts)),
                source_groups=tuple(sources), entry={"required_features": [], "slots": ["k"]},
                transform=tuple({"action_id": a, "binding": {"k": "?k"}, "macro_id": None,
                                 "macro_step_index": None} for a in pattern),
                exit={"state_kind": "closed"},
                contract={"verifier_label": "sim_check", "must_close": True},
                scope={"env_fingerprint": self.env, "min_index_version": 1,
                       "revoked_version": None},
                slots=("k",), rule_version="synthetic", dependency_ids=(),
                est_cost_ns=1, created_ns=now_ns, status="proposed"))
        return out


class FakeGate:
    def __init__(self, config: Mapping[str, Any]) -> None:
        pass

    def plan_jobs(self, candidate: S.Candidate, train_views: Sequence[Tuple[S.TaskView, str]],
                  dev_views: Sequence[S.TaskView], proposer: FakeProposer) -> List[GateJob]:
        steps = tuple(S.Step(action_id=s["action_id"], binding={"k": "v"})
                      for s in candidate.transform)
        jobs = [GateJob(candidate.candidate_id, v.task_id, "train", steps) for v, _ in train_views]
        jobs += [GateJob(candidate.candidate_id, v.task_id, "dev", steps) for v in dev_views]
        return jobs

    def decide(self, candidate: S.Candidate,
               results: Sequence[Tuple[GateJob, S.Certificate]]) -> GateDecision:
        tp = sum(1 for j, c in results if j.split == "train" and c.kernel_verdict == "accept")
        dp = sum(1 for j, c in results if j.split == "dev" and c.kernel_verdict == "accept")
        summary = {"train_pass": tp, "train_fail": sum(1 for j, _ in results if j.split == "train") - tp,
                   "dev_pass": dp, "dev_fail": sum(1 for j, _ in results if j.split == "dev") - dp,
                   "dev_reject": 0}
        admitted = tp >= 2
        return GateDecision(candidate.candidate_id, admitted, "admit" if admitted else "too_few",
                            summary, tuple(c.certificate_id for _, c in results))


def publish(candidate: S.Candidate, decision: GateDecision, *, index_version: int,
            persist_ns: int, visible_ns: int, env_fingerprint: str) -> S.PublishedMacro:
    return S.PublishedMacro(
        macro_id=S.stable_id("mac", candidate.candidate_id, env_fingerprint),
        candidate_id=candidate.candidate_id, certificate_id="cert-placeholder",
        evidence_ids=decision.certificate_ids, origin_trace_ids=candidate.parent_trace_ids,
        source_groups=candidate.source_groups, entry=candidate.entry,
        transform=candidate.transform, exit=candidate.exit, contract=candidate.contract,
        scope=candidate.scope, slots=candidate.slots, index_version=index_version,
        persist_ns=persist_ns, visible_ns=visible_ns, revoked_version=None,
        last_verified_ns=persist_ns, env_fingerprint=env_fingerprint,
        gate_summary=dict(decision.summary))


def _assert_train_only(traces: Sequence[Trace]) -> None:
    for t in traces:
        if t.split != "train":
            raise AssertionError("non-train trace reached the proposer")


def proposer_module() -> SimpleNamespace:
    return SimpleNamespace(MacroProposer=FakeProposer, MacroGate=FakeGate, publish=publish,
                           Trace=Trace, assert_train_only=_assert_train_only)


# ---------------------------------------------------------------- scenario builder
COSTS = {
    "inapplicable_ns": 1 * MS, "planning_ns": {"A0": 0, "A1": 0, "A2": 0, "A3": 0},
    "macro_match_ns": 0, "env_cold_ns": 0, "macro_cold_ns": 0, "macro_hot_ns": 0,
    "verify_base_ns": 10 * MS, "verify_per_step_ns": 0, "jitter_pct": 0,
    "feedback_delay_ns": 1 * MS, "index_delay_ns": 20 * MS, "proposer_delay_ns": 5 * MS,
    "decide_card2_ns": 0,
}


def mini_config(*, budget: Optional[Dict[str, Any]] = None,
                costs: Optional[Dict[str, Any]] = None, seq_ids: Sequence[str] = ("seq_00",),
                cancel_when_unsubscribed: bool = False) -> Dict[str, Any]:
    b = {"deadline_ns": 100 * MS, "late_grace_ns": 0, "max_attempts_per_task": 3,
         "max_decisions_per_attempt": 3, "horizon_after_last_deadline_ns": 1000 * MS,
         "cancel_after_ns": None, "verifier_timeout_ns": 60_000 * MS}
    b.update(budget or {})
    c = json.loads(json.dumps(COSTS))
    c.update(costs or {})
    return {
        "schema_version": S.SCHEMA_VERSION, "stage": "fixture_fake_clock",
        "fixtures_root": "fixtures", "arrivals_path": "arrivals.json",
        "sequences": {"ids": list(seq_ids)},
        "seed_sets": {"fixed": {"router": 1, "sim": 2, "bootstrap": 3}},
        "budget": b, "concurrency": {"prover_slots": 1, "verifier_slots": 1},
        "admission": {"max_queue": 1000}, "costs": c,
        "verification": {"evidence_label": "sim_check",
                         "cancel_when_unsubscribed": cancel_when_unsubscribed},
        "routers": {"bucket_features": []},
    }


def linear_graph(path: Sequence[Tuple[str, int]], extra: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """g0 -a1-> g1 -a2-> ... -> gc (closed); costs in ns."""
    states = {"gc": "closed", "gs": "stuck"}
    edges = []
    for i, (aid, cost) in enumerate(path):
        src = f"g{i}"
        states[src] = "open" if i == 0 else f"open_{i}"
        dst = "gc" if i == len(path) - 1 else f"g{i + 1}"
        edges.append({"from": src, "action_id": aid, "to": dst, "cost_ns": cost})
    edges.extend(extra)
    return {"start": "g0", "states": states, "edges": edges, "inapplicable_cost_ns": 1 * MS}


class Scenario:
    """One synthetic run setup: tasks, actions, arrivals, config, deps."""

    def __init__(self, tasks: Dict[str, Dict[str, Any]], actions: Sequence[ActionSpec],
                 arrivals: Sequence[Tuple[str, str, int, int]], config: Dict[str, Any]) -> None:
        self.store = FakeStore(tasks, actions)
        by_seq: Dict[str, List[S.TaskArrival]] = {}
        for seq, tid, a, d in arrivals:
            phase = tasks[tid].get("phase", "train")
            by_seq.setdefault(seq, []).append(S.TaskArrival(seq, tid, phase, a, d))
        self.routers: List[FakeRouter] = []
        self.verifiers: List[FakeSimVerifier] = []
        self.config = config

        def make_verifier(*args: Any, **kwargs: Any) -> FakeSimVerifier:
            v = FakeSimVerifier(*args, **kwargs)
            self.verifiers.append(v)
            return v
        self.deps = SimDeps(manifest=manifest_module(by_seq, [a.action_id for a in actions]),
                            events=events_module(), theorem=theorem_module(self.store),
                            verifier=SimpleNamespace(SimVerifier=make_verifier),
                            router=router_module(self.routers), proposer=proposer_module())

    def write_config(self, root: Path) -> Path:
        p = Path(root) / "config.synthetic.json"
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self.config, indent=2) + "\n")
        return p


def load_run(run_dir: Path) -> Dict[str, List[Dict[str, Any]]]:
    return {name: read_jsonl(Path(run_dir) / RUN_FILES[name])
            for name in ("events", "decisions", "attempts", "feedback", "certificates",
                         "artifacts", "library")}


def events_of(run: Dict[str, List[Dict[str, Any]]], kind: str,
              task_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return [e for e in run["events"] if e["type"] == kind
            and (task_id is None or e["task_id"] == task_id)]
