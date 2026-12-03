"""Audit adjacent native eval requests and reconstruct the selected pair in memory."""
import argparse
import hashlib
import json
from pathlib import Path

from examples import competitive_cuda_request as historical
from examples.cohort_cuda_inputs import choice_rows
from rsi.schema import events_hash, records_hash, sha256_hex
from rsi.workload import ids_key


SCOPE = ("seq_id", "phase", "task_id", "theorem_fingerprint", "env_fingerprint", "library_version",
         "scoring_rule", "menu", "bound_candidates")


def live_key(request, deps, member, model, stack, device, mode):
    """Hash current scorer inputs and semantic bindings without consulting prior choices."""
    env, lib = deps[request.env_key], deps[request.lib_key]
    if ((env.key, env.kind, env.parent) != (request.env_key, "env", None) or
            (lib.key, lib.kind, lib.parent) != (request.lib_key, "lib", env.key) or
            ids_key(env.ids) != env.key or ids_key(tuple(env.ids) + tuple(lib.ids)) != lib.key):
        raise ValueError("inconsistent dependency inputs")
    if (len(member["menu"]) != len(request.candidate_ids) or
            member["menu"] != [c["option_id"] for c in member["bound_candidates"]]):
        raise ValueError("candidate bindings do not match the ordered menu")
    tokens = dict(env=env.ids, lib=lib.ids, task=request.task_ids, candidates=request.candidate_ids)
    return sha256_hex(dict(model=model, stack=stack, device=device, mode=mode, inputs=tokens,
                           scope={k: member[k] for k in SCOPE}))


def build(session, tokenizer_path):
    from tokenizers import Tokenizer

    def read(name):
        return historical.checked((session / name).read_bytes(), historical.FILES[name])

    header, workload, host = (json.loads(read(name)) for name in ("tokens.json", "workload.json", "host.json"))
    texts = {r["request_id"]: r for r in map(json.loads, read("workload.text.jsonl").splitlines())}
    tokens = {r["request_id"]: r for r in map(json.loads, read("workload.tokens.jsonl").splitlines())}
    native = session / "logic" / (workload["logic"]["run_id"] + "-r0")
    files = {name: (native / name).read_bytes() for name in ("manifest.json", "decisions.jsonl", "events.jsonl")}
    native_sha256 = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
    native_manifest = json.loads(files["manifest.json"])
    decision_rows = list(map(json.loads, files["decisions.jsonl"].splitlines()))
    events = list(map(json.loads, files["events.jsonl"].splitlines()))
    library = list(map(json.loads, (native / "library.jsonl").read_bytes().splitlines()))
    environments = {row["record"]["env_fingerprint"] for row in library if row["record_type"] == "macro"}
    hashes = workload["logic"]["record_hashes"]
    if (records_hash(decision_rows) != hashes["decisions"] or events_hash(events) != hashes["events"] or
            records_hash(library) != hashes["library"] or environments != {native_manifest["env_fingerprint"]} or
            any(native_manifest[k] != workload["logic"][k] for k in ("config_digest", "run_id", "arm"))):
        raise ValueError("native source disagrees with the frozen workload")
    decisions = {d["decision_id"]: d for d in decision_rows}
    arrivals = {(e["seq_id"], e["task_id"]): e["payload"] for e in events if e["type"] == "task_arrived"}
    env_fingerprint = native_manifest["env_fingerprint"]
    rows = sorted(choice_rows(), key=lambda r: (r["seq_id"], r["ordinal"]))
    if not len(rows) == len(texts) == len(tokens) == len({r["request_id"] for r in rows}):
        raise ValueError("incomplete request ledger")

    def materialize(row):
        text, token = texts[row["request_id"]], tokens[row["request_id"]]
        decision = decisions[text["source_decision_id"]]
        arrival = arrivals[row["seq_id"], row["task_id"]]
        if (any(row[k] != text[k] for k in ("ordinal", "seq_id", "task_id", "attempt_no", "step_index")) or
                any(decision[k] != row[k] for k in ("seq_id", "task_id", "step_index")) or
                text["logical_ns"] != decision["decision_ns"] or decision["deadline_ns"] != arrival["deadline_ns"] or
                text["theorem_fingerprint"] != arrival["theorem_fingerprint"] or
                row["option_ids"] != decision["menu"] or row["n_tokens"] != list(map(len, token["candidate_ids"]))):
            raise ValueError("native decision, arrival and score request differ")
        raw = dict(env=header["prepend_token_ids"] + header["preamble_ids"],
                   lib=header["library_ids"][text["library_key"]], task=token["task_ids"],
                   candidates=token["candidate_ids"])
        bounds = [dict(option_id=c["option_id"], kind=c["kind"], steps_sha256=sha256_hex(c["steps"]),
                       check_input_hash=c["check_input_hash"]) for c in text["candidates"]]
        member = {k: row[k] for k in ("request_id", "ordinal", "seq_id", "task_id", "attempt_no", "step_index")}
        member.update({k: decision[k] for k in ("decision_id", "decision_ns", "library_version", "budget_remaining_ns")})
        member.update({k: arrival[k] for k in ("phase", "arrival_ns", "deadline_ns", "horizon_ns",
                                               "theorem_fingerprint", "source_group", "family_id")})
        member.update(env_fingerprint=env_fingerprint, menu=decision["menu"], bound_candidates=bounds,
                      scoring_rule=workload["scoring_rule"])
        return raw, member

    counts = dict(requests=len(rows), adjacent_same_sequence=0, strictly_earlier_same_task=0,
                  eval_to_eval=0, both_multi_option=0, identical_scoped_input=0)
    selected = None
    previous = None
    for row in rows:
        raw, member = materialize(row)
        if previous and previous[1]["seq_id"] == member["seq_id"]:
            old_raw, old = previous
            if member["ordinal"] != old["ordinal"] + 1:
                raise ValueError("missing or duplicate ordinal in source sequence")
            counts["adjacent_same_sequence"] += 1
            if old["task_id"] == member["task_id"] and old["decision_ns"] < member["decision_ns"]:
                counts["strictly_earlier_same_task"] += 1
                if old["phase"] == member["phase"] == "eval":
                    counts["eval_to_eval"] += 1
                    if min(len(old["menu"]), len(member["menu"])) >= 2:
                        counts["both_multi_option"] += 1
                        if old_raw == raw and all(old[k] == member[k] for k in SCOPE):
                            counts["identical_scoped_input"] += 1
                            if selected is None:
                                selected = (old, member)
        previous = raw, member
    if selected is None:
        raise ValueError("no adjacent eval pair has identical scoped input")
    tokenizer = Tokenizer.from_str(historical.checked(tokenizer_path.read_bytes(),
                                                      host["model"]["tokenizer_sha256"]).decode())
    lookup = {r["request_id"]: r for r in rows}
    manifest = dict(session_id=historical.SESSION, source_sha256=historical.FILES, native_sha256=native_sha256,
                    choices_sha256=historical.CHOICES, counts=counts)
    pair = {}
    for label, member in zip(("source", "target"), selected):
        rid = member["request_id"]
        row = lookup[rid]
        raw, env_key, lib_key = historical.verified_tokens(texts[rid], tokens[rid], workload, header, tokenizer, row)
        meta = dict(input_digest=sha256_hex(raw), env_key=env_key, lib_key=lib_key,
                    input_lengths=dict(env=len(raw["env"]), lib=len(raw["lib"]), task=len(raw["task"]),
                                       candidates=row["n_tokens"]))
        if label == "target" and any(meta[k] != manifest[k] for k in meta):
            raise ValueError("reconstructed target differs from source")
        manifest.update(meta)
        manifest[label] = dict(member, historical_bits_sha256=row["logprob_bits_sha256"],
                               historical_choice=row["choice_id"])
        pair[label] = historical.decision_input(rid, raw, env_key, lib_key)
    return manifest, pair


def load(source_session, tokenizer_path):
    """Reconstruct the selected pair privately from the caller's local sources."""
    return build(Path(source_session), Path(tokenizer_path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("session", "tokenizer", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    manifest, _ = build(args.session, args.tokenizer)
    with args.output.open("x", encoding="utf-8", newline="\n") as dest:
        json.dump(manifest, dest, indent=2)
        dest.write("\n")
