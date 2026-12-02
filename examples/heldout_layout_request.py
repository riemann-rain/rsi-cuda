"""Reconstruct the exact archived masked request without loading model weights."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

from examples.heldout_retraction.pair import TARGET
from examples.neural_retraction import request_inputs
from examples.retraction_latency import ARCHIVE, SHA256
from rsi import physical, theorem, workload

ROOT = Path(__file__).resolve().parents[1]


def reconstruct(tokenizer_path, arm_name="masked"):
    if arm_name not in ("masked", "available"):
        raise ValueError("unknown archived arm")
    from tokenizers import Tokenizer

    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise ValueError("wrong held-out evidence archive")
    with ZipFile(ARCHIVE) as z, TemporaryDirectory() as tmp:
        model = json.loads(z.read("model.json"))["model"]
        arm = json.loads(z.read("pair.json"))[arm_name]
        tokenizer_bytes = tokenizer_path.read_bytes()
        if hashlib.sha256(tokenizer_bytes).hexdigest() != model["tokenizer_sha256"]:
            raise ValueError("tokenizer differs from the recorded model")
        tokenizer = Tokenizer.from_str(tokenizer_bytes.decode("utf-8"))
        for name in ("fixtures/catalog.json", "fixtures/actions.json",
                     f"fixtures/tasks/heldout/{TARGET}/Challenge.lean"):
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(z.read(name))
        store = theorem.FixtureStore(Path(tmp) / "fixtures")
        menu = store.actions()
        score = arm["scores"][0]
        decision = next(d for d in arm["decisions"] if d["attempt_id"])
        if (score["decision_id"], score["menu"]) != (decision["decision_id"], decision["menu"]):
            raise ValueError("score does not describe the first action decision")
        macros = {m["macro_id"]: m for row in arm["library"] if row["record_type"] == "macro"
                  for m in (row["record"],) if m["visible_ns"] <= decision["decision_ns"]}
        view = store.view_of(TARGET, phase="eval", arrival_ns=arm["arrival"]["arrival_ns"],
                             deadline_ns=decision["deadline_ns"])
        options = [SimpleNamespace(steps=workload.option_steps(o, view, menu, macros))
                   for o in decision["menu"]]
        ctx = SimpleNamespace(state_kind=decision["state_kind"], macros=list(macros.values()))
        encoder = SimpleNamespace(encode=lambda t: tokenizer.encode(t, add_special_tokens=False).ids,
                                  prepend_ids=lambda: (), max_positions=lambda: None)
        limits = physical.load_physical_config(ROOT / "configs/physical.json")["workload"]
        req, deps, digest = request_inputs(encoder, limits, menu, store.spec(TARGET), ctx, options,
                                           decision["decision_id"])
    if (arm_name == "masked" or score["input_digest"] is not None) and digest != score["input_digest"]:
        raise ValueError("reconstructed token IDs differ from the archived request")
    return req, deps, dict(input_digest=digest, historical_input_digest=score["input_digest"], request_id=req.request_id, env_tokens=len(deps[req.env_key].ids),
                           library_tokens=len(deps[req.lib_key].ids), task_tokens=len(req.task_ids),
                           candidate_tokens=[len(ids) for ids in req.candidate_ids], menu=score["menu"],
                           reference_bits_digest=score["bits_digest"], reference_winner=score["chosen"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("--arm", choices=("masked", "available"), default="masked")
    args = parser.parse_args()
    _, _, report = reconstruct(args.tokenizer, args.arm)
    print(json.dumps(report, indent=2))
