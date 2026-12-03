"""Freeze and audit the historical serial competition registered in #59."""
import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from examples.heldout_cuda_profile import CUDA_REF_SHA
from rsi.backend import DecisionInput, DependencyInput
from rsi.schema import sha256_hex
from rsi.workload import ids_key


RESULTS = Path(__file__).resolve().parent / "results"
SESSION = "ffd5ce489c80-s0"
CHOICES = "89dcce3c034be196bad71b317a3018ca4ff45833e071ffeda7370dbf628ae3dc"
INPUT = "d937fe0feb7ce1a59506e21e49ace589db82e6269a7a51f1f5314a5b1208d79a"
FILES = {"workload.tokens.jsonl": "a962792068231168bf1cfcf26e988f616ee0e8855fad4334e98afdde137c888b",
         "workload.text.jsonl": "7a63d8d266d6d42579258b3ff68b8ebfabd2310ab7d60dcdd2e83b2294ed31a6",
         "workload.json": "ad754fc85dff0514aa3aca3141f413af84af7320d00f22e58beda91255a41b9c",
         "tokens.json": "23c92f960a0154c88d67effa34e994896e6b007e9526a32b253be6e927230823",
         "host.json": "6c7918ef4382d380565042009abfa8a5069ffff2016d302a8a0ae6f2a17dc775",
         "session.json": "33857c1d818cfb52cd5afe0e429f481c1921126a332b696f8a5163f366b953d2"}


def checked(data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("source SHA-256 mismatch")
    return data


def same_forward(lengths, ranking, cap=4):
    if len(ranking) < 2:
        return False
    first, second = ranking[:2]
    length = lengths[first]
    if length <= 1 or lengths[second] != length:
        return False
    indices = [i for i, value in enumerate(lengths) if value == length]
    return indices.index(first) // cap == indices.index(second) // cap


def select_request(rows):
    if len({r["request_id"] for r in rows}) != len(rows):
        raise ValueError("duplicate request in historical ledger")
    eligible = [r for r in rows if same_forward(r["n_tokens"], r["ranking"])]
    if not eligible:
        raise ValueError("no competition in one physical forward")
    return min(eligible, key=lambda r: (Fraction(r["margin"]), r["seq_id"], r["ordinal"],
                                        r["request_id"])), len(eligible)


def read_choices(raw):
    rows = [json.loads(line) for line in checked(raw, CHOICES).splitlines()]
    for row in rows:
        lengths = row["n_tokens"]
        if not lengths or len(lengths) != len(row["score_sum"]) or len(lengths) != len(row["option_ids"]):
            raise ValueError("incomplete historical option scores")
        means = [Fraction(s) / n for s, n in zip(row["score_sum"], lengths)]
        ranking = sorted(range(len(means)), key=lambda i: (-means[i], i))
        margin = means[ranking[0]] - means[ranking[1]] if len(means) > 1 else None
        if (ranking != row["ranking"] or row["choice_index"] != ranking[0] or
                row["choice_id"] != row["option_ids"][ranking[0]] or
                row["margin"] != (str(margin) if margin is not None else None)):
            raise ValueError("historical ranking or margin disagrees with exact scores")
    return rows


def verified_tokens(text, tokens, workload, header, tokenizer, selected):
    key = text["library_key"]
    inputs = dict(env=header["prepend_token_ids"] + header["preamble_ids"], lib=header["library_ids"][key],
                  task=tokens["task_ids"], candidates=tokens["candidate_ids"])
    def encode(s):
        return tokenizer.encode(s, add_special_tokens=False).ids
    if (header["prepend_token_ids"] + encode(workload["preamble"]["text"]) != inputs["env"] or
            encode(workload["libraries"][key]["text"]) != inputs["lib"] or
            encode(text["task_text"]) != inputs["task"] or
            [encode(c["text"]) for c in text["candidates"]] != inputs["candidates"] or
            [c["option_id"] for c in text["candidates"]] != selected["option_ids"]):
        raise ValueError("selected archived input disagrees with text and menu")
    return inputs, header["dependency_keys"]["env"], header["dependency_keys"]["lib"][key]


def freeze(session, tokenizer_path, output):
    from tokenizers import Tokenizer

    files = {name: checked((session / name).read_bytes(), digest) for name, digest in FILES.items()}
    choices = checked((session / "prefetch_deps/choices.jsonl").read_bytes(), CHOICES)
    for label in ("on_demand", "on_demand-twin", "recompute"):
        checked((session / label / "choices.jsonl").read_bytes(), CHOICES)
    rows = read_choices(choices)
    selected, count = select_request(rows)

    def request_row(name):
        row, = (r for r in map(json.loads, files[name].splitlines()) if r["request_id"] == selected["request_id"])
        return row

    text, tokens = request_row("workload.text.jsonl"), request_row("workload.tokens.jsonl")
    workload, header = json.loads(files["workload.json"]), json.loads(files["tokens.json"])
    host = json.loads(files["host.json"])
    ref = json.loads(checked((RESULTS / "heldout_cuda.json").read_bytes(), CUDA_REF_SHA))
    tokenizer = Tokenizer.from_str(checked(tokenizer_path.read_bytes(), host["model"]["tokenizer_sha256"]).decode())
    inputs, env_key, lib_key = verified_tokens(text, tokens, workload, header, tokenizer, selected)
    report = dict(session_id=json.loads(files["session.json"])["session_id"], source_sha256=FILES,
                  choices_sha256=CHOICES, reference_cuda_sha256=CUDA_REF_SHA, model=host["model"],
                  reference_model=ref["model"], stack=host["stack"], historical=selected,
                  source_decision_id=text["source_decision_id"], record_count=len(rows), eligible_count=count,
                  inputs=inputs, input_digest=sha256_hex(inputs), env_key=env_key,
                  lib_key=lib_key, historical_token_bits=None)
    verify(report, rows, ref)
    output.mkdir(parents=True, exist_ok=True)
    zipped, frozen = output / "competitive_cuda_choices.zip", output / "competitive_cuda_request.json"
    if zipped.exists() or frozen.exists():
        raise FileExistsError("frozen outputs already exist")
    with ZipFile(zipped, "x") as archive:
        member = ZipInfo("choices.jsonl")
        member.create_system = 3
        archive.writestr(member, choices, compress_type=ZIP_DEFLATED, compresslevel=9)
    with frozen.open("x", encoding="utf-8", newline="\n") as dest:
        json.dump(report, dest, indent=2)
        dest.write("\n")


def verify(report, rows, ref):
    selected, count = select_request(rows)
    if (report["session_id"] != SESSION or report["source_sha256"] != FILES or
            report["source_decision_id"] != "dec-6969cd05a38ae932d5ff782c" or
            report["choices_sha256"] != CHOICES or report["reference_cuda_sha256"] != CUDA_REF_SHA or
            report["historical"] != selected or report["record_count"] != len(rows) or
            report["eligible_count"] != count or report["historical_token_bits"] is not None):
        raise ValueError("frozen record differs from the registered historical selection")
    old = report["model"]
    if (report["stack"] != ref["stack"] or report["reference_model"] != ref["model"] or
            old["files_digest"] != "4b0fcdcd4ee47f582600760803bfbdb4face78a5579e5e266cbe21c26a66a300" or
            dict(old, files_digest=ref["model"]["files_digest"]) != ref["model"]):
        raise ValueError("historical Qwen model or stack differs beyond the known file inventory")
    ids = report["inputs"]
    env, lib = tuple(ids["env"]), tuple(ids["lib"])
    if (report["input_digest"] != INPUT or sha256_hex(ids) != INPUT or
            list(map(len, ids["candidates"])) != selected["n_tokens"] or
            ids_key(env) != report["env_key"] or ids_key(env + lib) != report["lib_key"]):
        raise ValueError("selected tokens or dependency keys differ")
    req, deps = decision_input(selected["request_id"], ids, report["env_key"], report["lib_key"])
    return report, req, deps


def decision_input(request_id, ids, env_key, lib_key):
    env, lib = tuple(ids["env"]), tuple(ids["lib"])
    deps = {env_key: DependencyInput(env_key, "env", None, env),
            lib_key: DependencyInput(lib_key, "lib", env_key, lib)}
    req = DecisionInput(request_id, env_key, lib_key, tuple(ids["task"]), tuple(map(tuple, ids["candidates"])))
    return req, deps


def load(directory=RESULTS):
    with ZipFile(directory / "competitive_cuda_choices.zip") as archive:
        if archive.namelist() != ["choices.jsonl"]:
            raise ValueError("unexpected archive members")
        rows = read_choices(archive.read("choices.jsonl"))
    report = json.loads((directory / "competitive_cuda_request.json").read_bytes())
    ref = json.loads(checked((RESULTS / "heldout_cuda.json").read_bytes(), CUDA_REF_SHA))
    return verify(report, rows, ref)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("session", "tokenizer", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    freeze(args.session, args.tokenizer, args.output)
