"""Check a single whole-macro expansion using a trusted full-plan admission report.

The report comes directly from check_candidate in the pinned fixture job.
A caller loading an archive must authenticate it before supplying its records.
The proposed target artifact is a separate input, never the source of authority.
"""
from dataclasses import replace

from rsi import proposer, schema, theorem


def verify_use(store, verifier, report, macro, artifact, *, task_id, now, version):
    env = verifier.env_fingerprint()
    aggregate = schema.Certificate.from_dict(report["complete"]["admission"])
    candidate = schema.Candidate.from_dict(report["candidate"])
    decision = proposer.GateDecision(**report["complete"]["gate_decision"])
    origins = tuple(schema.Certificate.from_dict(r["certificate"]) for r in report["origins"])
    gates = tuple(schema.Certificate.from_dict(r["certificate"]) for r in report["instances"])
    dependencies = tuple(c.certificate_id for c in origins + gates)
    # Publication metadata (including visibility/revocation) belongs to the trusted
    # library. Compare the published content against its certified candidate.
    if candidate.scope.get("env_fingerprint") != env or not decision.admitted:
        return {"reason": "macro_not_visible_or_uncertified", "certificate": None}
    expected = proposer.publish(candidate, decision, index_version=macro.index_version,
                                persist_ns=macro.persist_ns, visible_ns=macro.visible_ns,
                                env_fingerprint=env)
    if (replace(macro, revoked_version=None) != expected
            or not macro.usable_at(now, env, version)
            or macro.certificate_id != aggregate.certificate_id
            or proposer.admission_artifact_hash(candidate) != aggregate.artifact_hash
            or aggregate.subject != "macro_gate" or aggregate.task_id is not None
            or set(dependencies) != set(aggregate.dependency_ids)
            or set(macro.origin_trace_ids) != {c.certificate_id for c in origins}
            or any(c.subject != "task_proof" for c in origins)
            or any(c.subject != "macro_gate" for c in gates)
            or any(not c.is_valid_in(env) or c.recheck_label != verifier.recheck_label
                   or c.evidence_label != verifier.label or c.checked_ns > now
                   for c in (aggregate,) + origins + gates)):
        return {"reason": "macro_not_visible_or_uncertified", "certificate": None}

    view = store.view_of(task_id, phase="eval")
    menu = store.actions()
    steps = proposer.instantiate_macro(macro.to_dict(), view, menu, theorem.resolve_binding)
    if (not steps or artifact.task_id != task_id or artifact.theorem_fingerprint != view.theorem_fingerprint
            or artifact.env_fingerprint != env or artifact.used_macro_id != macro.macro_id
            or schema.canonical_json(artifact.steps) != schema.canonical_json([s.to_dict() for s in steps])
            or artifact.tactic_text != menu.render_steps(steps)):
        return {"reason": "target_expansion_mismatch", "certificate": None}

    plain = replace(artifact, steps=tuple(schema.Step(s.action_id, s.binding).to_dict() for s in steps),
                    used_macro_id=None)
    checked = verifier.verify(plain, task_id=task_id, checked_ns=now)
    digest = artifact.artifact_hash()
    cert = replace(checked, artifact_hash=digest,
                   certificate_id=schema.stable_id("cert", verifier.label, "task_proof", digest,
                                                   artifact.theorem_fingerprint, env),
                   diagnostic=dict(checked.diagnostic, expanded_artifact_hash=plain.artifact_hash()),
                   used_macro_id=macro.macro_id, macro_certificate_id=aggregate.certificate_id,
                   origin_trace_ids=macro.origin_trace_ids, dependency_ids=(aggregate.certificate_id,))
    cert.validate()
    return {"reason": cert.reason_code, "certificate": cert.to_dict()}


def check_downstream(store, verifier, report):
    candidate = schema.Candidate.from_dict(report["candidate"])
    decision = proposer.GateDecision(**report["complete"]["gate_decision"])
    env = verifier.env_fingerprint()
    macro = proposer.publish(candidate, decision, index_version=1, persist_ns=1, visible_ns=2,
                             env_fingerprint=env)
    view = store.view_of("diag_affine_01", phase="eval")
    menu = store.actions()
    steps = proposer.instantiate_macro(macro.to_dict(), view, menu, theorem.resolve_binding)
    artifact = schema.Artifact(view.task_id, view.theorem_fingerprint, env,
                               tuple(s.to_dict() for s in steps), menu.render_steps(steps), macro.macro_id)

    def check(artifact, now):
        return verify_use(store, verifier, report, macro, artifact, task_id=view.task_id,
                          now=now, version=1)

    wrong = dict(steps[0].binding, T="Int")
    changed = replace(artifact, steps=(replace(steps[0], binding=wrong).to_dict(),) + artifact.steps[1:])
    return {"published": macro.to_dict(), "artifact": artifact.to_dict(), "target": check(artifact, 3),
            "before_visibility": check(artifact, 1), "changed_binding": check(changed, 3)}
