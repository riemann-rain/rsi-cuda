"""Replay causal B1 eligibility and measured CPU service on the #22 deadline clock."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from examples.heldout_layout_request import reconstruct
from examples.heldout_prefetch_window import measure
from examples.heldout_retraction.pair import SEQ, TARGET, read_jsonl
from examples.retraction_latency import ARCHIVE, scenario
from rsi import schema, workload


def key_history(versions, macros, environment, env_ids, encode):
    indexed = set()
    history = []
    for version in versions:
        indexed.update(version["added_ids"])
        indexed.difference_update(version["removed_ids"])
        now, number = version["visible_ns"], version["index_version"]
        visible = [m for m in macros if m.macro_id in indexed and m.usable_at(now, environment, number)]
        ids = encode(workload.library_text([m.to_dict() for m in visible]))
        key = workload.ids_key(tuple(env_ids) + tuple(ids))
        changed = not history or history[-1]["lib_key"] != key
        history.append(dict(version=number, at_ns=now, env_key=workload.ids_key(env_ids),
                            lib_key=key, macro_ids=[m.macro_id for m in visible],
                            trigger=("sequence_start" if not history else "library_change") if changed else None))
    return history


def charge(window_ns, required_ns, ready_key, target_key):
    return "B1" if ready_key == target_key and window_ns >= required_ns else "B0"


def run(events, tokenizer, root):
    from tokenizers import Tokenizer

    window = measure(events)
    request, deps, info = reconstruct(tokenizer)
    encode = Tokenizer.from_file(str(tokenizer)).encode
    with ZipFile(ARCHIVE) as z:
        arm = json.loads(z.read("pair.json"))["masked"]
    seq = [e for e in read_jsonl(events) if e["seq_id"] == SEQ]
    arrival, = [e for e in seq if e["type"] == "task_arrived" and e["task_id"] == TARGET]
    versions = [e["payload"] for e in seq if e["type"] == "index_version_visible"
                and e["event_seq"] < arrival["event_seq"]]
    if versions != [r["record"] for r in arm["library"] if r["record_type"] == "index_version"]:
        raise ValueError("visible versions differ from the archived library")
    macros = [schema.PublishedMacro.from_dict(r["record"]) for r in arm["library"] if r["record_type"] == "macro"]
    environment = json.loads(events.with_name("manifest.json").read_text())["env_fingerprint"]
    history = key_history([dict(index_version=0, visible_ns=0, added_ids=[], removed_ids=[]), *versions],
                          macros, environment, deps[request.env_key].ids,
                          lambda s: encode(s, add_special_tokens=False).ids)
    latest = history[-1]
    decision = next(d for d in arm["decisions"] if d["attempt_id"])
    change = next(h for h in reversed(history) if h["trigger"])
    if (latest["env_key"], latest["lib_key"], latest["version"], change["at_ns"]) != (
            request.env_key, request.lib_key, decision["library_version"], window["publication_ns"]):
        raise ValueError("published window does not cover an uninterrupted target-key lifetime")
    cells = {c["label"]: c for c in json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())["cells"]}
    root.mkdir(parents=True, exist_ok=False)
    duration = window["measured_joint_prefetch_ns"]
    lead = window["arrival_ns"] - change["at_ns"]
    report = dict(input_digest=info["input_digest"], window=window, history=history, cases={})
    for name, available, key in (("dedicated", lead, latest["lib_key"]),
                                 ("shared", window["longest_shared_idle_ns"], latest["lib_key"]),
                                 ("exact_fit", duration, latest["lib_key"]),
                                 ("short_one_ns", duration-1, latest["lib_key"]),
                                 ("stale_key", lead, history[0]["lib_key"])):
        label = charge(available, duration, key, request.lib_key)
        cell = cells[label]
        if cell["chosen"] != decision["chosen"]:
            raise ValueError("layout chose a different action from the replay")
        outcome = scenario(root / name, arm, cell["on_path_ns"])
        report["cases"][name] = dict(available_ns=available, layout=label, schedule=outcome)
    (root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("events", "tokenizer", "root"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    run(args.events, args.tokenizer, args.root.resolve())
