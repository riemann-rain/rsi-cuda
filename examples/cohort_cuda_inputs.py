"""Reconstruct and audit the equal-length top-two cohort from the frozen serial ledger."""
import argparse
from collections import Counter
import json
from pathlib import Path
from zipfile import ZipFile

from examples import competitive_cuda_request as original
from rsi.schema import sha256_hex
from rsi.workload import ids_key


RESULTS = original.RESULTS
CATALOG = RESULTS.parents[1] / "fixtures" / "catalog.json"


def coverage(rows):
    serial = grouped = reduced = 0
    for row in rows:
        buckets = Counter(n for n in row["n_tokens"] if n > 1)
        before = sum(buckets.values())
        after = sum((count + 3) // 4 for count in buckets.values())
        serial += before
        grouped += after
        reduced += before > after
    return dict(requests=len(rows), requests_reduced=reduced, serial_candidate_forwards=serial,
                grouped_candidate_forwards=grouped)


def task_catalog():
    return {task["task_id"]: task for task in json.loads(CATALOG.read_bytes())}


def choice_rows():
    with ZipFile(RESULTS / "competitive_cuda_choices.zip") as archive:
        return original.read_choices(archive.read("choices.jsonl"))


def reconstruct(session, tokenizer_path):
    """Verify local sources and construct decision inputs in memory."""
    from tokenizers import Tokenizer

    evidence, _, _ = original.load()
    raw = {name: original.checked((session / name).read_bytes(), digest)
           for name, digest in original.FILES.items()}
    for layout in ("prefetch_deps", "on_demand", "on_demand-twin", "recompute"):
        original.checked((session / layout / "choices.jsonl").read_bytes(), original.CHOICES)
    tokenizer = Tokenizer.from_str(original.checked(tokenizer_path.read_bytes(),
                                                   evidence["model"]["tokenizer_sha256"]).decode())
    header, workload = json.loads(raw["tokens.json"]), json.loads(raw["workload.json"])
    texts = {r["request_id"]: r for r in map(json.loads, raw["workload.text.jsonl"].splitlines())}
    tokens = {r["request_id"]: r for r in map(json.loads, raw["workload.tokens.jsonl"].splitlines())}
    rows, catalog = choice_rows(), task_catalog()
    groups = {}
    for row in rows:
        if not original.same_forward(row["n_tokens"], row["ranking"]):
            continue
        rid = row["request_id"]
        text = texts[rid]
        task = catalog[row["task_id"]]
        if (any(text[k] != row[k] for k in ("seq_id", "ordinal", "task_id", "attempt_no", "step_index")) or
                text["theorem_fingerprint"] != task["theorem_fingerprint"]):
            raise ValueError("historical text, choice and catalog task differ")
        ids, env_key, lib_key = original.verified_tokens(text, tokens[rid], workload, header, tokenizer, row)
        digest = sha256_hex(ids)
        if digest == original.INPUT and (ids != evidence["inputs"] or
                                         row["option_ids"] != evidence["historical"]["option_ids"]):
            raise ValueError("prior measured input or ordered menu differs")
        key = (digest, tuple(row["option_ids"]))
        group = groups.setdefault(key, dict(input_digest=digest, menu=row["option_ids"], inputs=ids,
                                            env_key=env_key, lib_key=lib_key, occurrences=[]))
        if (ids, env_key, lib_key) != (group["inputs"], group["env_key"], group["lib_key"]):
            raise ValueError("matching cohort key has inconsistent dependency or input")
        group["occurrences"].append(dict(row, source_decision_id=text["source_decision_id"],
                                         source_group=task["source_group"], family_id=task["family_id"]))
    manifest = dict(session_id=evidence["session_id"], choices_sha256=original.CHOICES,
                    source_sha256=original.FILES, coverage=coverage(rows),
                    groups=[groups[key] for key in sorted(groups)])
    manifest["full_manifest_sha256"] = sha256_hex(manifest)
    inputs = {}
    for group in manifest["groups"]:
        ids = group.pop("inputs")
        env, lib = tuple(ids["env"]), tuple(ids["lib"])
        if ids_key(env) != group["env_key"] or ids_key(env + lib) != group["lib_key"]:
            raise ValueError("reconstructed dependency keys differ")
        group["segment_lengths"] = {k: len(ids[k]) for k in ("env", "lib", "task")}
        group["segment_lengths"]["candidates"] = list(map(len, ids["candidates"]))
        group["segment_sha256"] = {k: sha256_hex(ids[k]) for k in ("env", "lib", "task")}
        group["segment_sha256"]["candidates"] = list(map(sha256_hex, ids["candidates"]))
        representative = group["occurrences"][0]["request_id"]
        inputs[group["input_digest"]] = original.decision_input(representative, ids, group["env_key"], group["lib_key"])
    return verify(manifest, rows), inputs


def freeze(session, tokenizer_path, output):
    manifest, _ = reconstruct(session, tokenizer_path)
    with output.open("x", encoding="utf-8", newline="\n") as dest:
        json.dump(manifest, dest, indent=2)
        dest.write("\n")
    return manifest


def verify(manifest, rows):
    if (manifest["session_id"] != original.SESSION or manifest["choices_sha256"] != original.CHOICES or
            manifest["source_sha256"] != original.FILES or manifest["coverage"] != coverage(rows)):
        raise ValueError("cohort source or work-count coverage differs from historical ledger")
    eligible = {r["request_id"]: r for r in rows if original.same_forward(r["n_tokens"], r["ranking"])}
    digests, decisions, catalog = set(), set(), task_catalog()
    for group in manifest["groups"]:
        digest = group["input_digest"]
        if digest in digests or not group["occurrences"]:
            raise ValueError("duplicate or unused input")
        digests.add(digest)
        for occurrence in group["occurrences"]:
            rid = occurrence["request_id"]
            row = eligible.pop(rid, None)
            if row is None or any(occurrence[k] != val for k, val in row.items()):
                raise ValueError("duplicate, missing or different serial occurrence")
            task = catalog[row["task_id"]]
            if (group["menu"] != row["option_ids"] or group["segment_lengths"]["candidates"] != row["n_tokens"] or
                    (occurrence["source_group"], occurrence["family_id"]) != (task["source_group"], task["family_id"])):
                raise ValueError("cohort menu, token lengths or task source differs")
            decision = occurrence["source_decision_id"]
            if not decision or decision in decisions:
                raise ValueError("missing or duplicate source decision")
            decisions.add(decision)
    if eligible or original.INPUT not in digests:
        raise ValueError("historical eligible decisions do not match the frozen cohort")
    return manifest


def load(path):
    """Check a caller-supplied private manifest against the public historical ledger."""
    path = Path(path)
    if path.is_dir():
        path = path / "cohort_cuda_inputs.json"
    manifest = json.loads(path.read_bytes())
    return verify(manifest, choice_rows())


def load_hardware_inputs(session, tokenizer_path, directory=None):
    reconstructed, inputs = reconstruct(Path(session), Path(tokenizer_path))
    if directory is not None and reconstructed != load(directory):
        raise ValueError("local reconstruction differs from the supplied private manifest")
    return reconstructed, inputs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("session", "tokenizer", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    freeze(args.session, args.tokenizer, args.output)
