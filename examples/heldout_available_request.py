"""Check the reconstructed macro-enabled request against the native first decision."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from examples.heldout_layout_request import ROOT, reconstruct
from examples.heldout_retraction import pair
from examples.neural_retraction import request_inputs
from examples.retraction_latency import ARCHIVE
from rsi import manifest, physical, router, schema, theorem


def check(tokenizer_path):
    from tokenizers import Tokenizer

    masked, _, control = reconstruct(tokenizer_path)
    req, deps, report = reconstruct(tokenizer_path, "available")
    with ZipFile(ARCHIVE) as z:
        arm = json.loads(z.read("pair.json"))["available"]
    recorded = next(d for d in arm["decisions"] if d["attempt_id"])
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    encoder = SimpleNamespace(encode=lambda text: tokenizer.encode(text, add_special_tokens=False).ids,
                              prepend_ids=lambda: (), max_positions=lambda: None)
    limits = physical.load_physical_config(ROOT / "configs/physical.json")["workload"]
    native = router.GrowLibraryRouter.choose

    class Captured(Exception):
        pass

    def capture(policy, ctx):
        if (ctx.seq_id, ctx.view.task_id) != (pair.SEQ, pair.TARGET):
            return native(policy, ctx)
        policy._check_ctx(ctx)
        policy.freeze()
        options, excluded, evidence = policy._options(ctx)
        decision_id = schema.stable_id("dec", ctx.run_id, ctx.seq_id, ctx.view.task_id, ctx.attempt_no, ctx.step_index)
        now_req, now_deps, digest = request_inputs(encoder, limits, policy.menu, store.spec(pair.TARGET),
                                                   ctx, options, decision_id)
        menu = [o.option_id for o in options]
        if (now_req, now_deps, digest, menu) != (req, deps, report["input_digest"], recorded["menu"]):
            raise ValueError("native inputs differ from archived construction")
        if (ctx.now_ns, ctx.budget_remaining_ns, ctx.library.index_version, excluded, sorted(set(evidence))) != (
                recorded["decision_ns"], recorded["budget_remaining_ns"], recorded["library_version"],
                recorded["excluded"], recorded["visible_evidence_ids"]):
            raise ValueError("native decision context differs")
        macro, = [m for m in ctx.macros if m["macro_id"] in menu]
        common = [(opt, ids) for opt, ids in zip(menu, req.candidate_ids) if opt != macro["macro_id"]]
        if (req.env_key, req.lib_key, req.task_ids, common) != (
                masked.env_key, masked.lib_key, masked.task_ids, list(zip(control["menu"], masked.candidate_ids))):
            raise ValueError("shared masked inputs differ")
        report.update(masked_control_digest=control["input_digest"], macro_index=menu.index(macro["macro_id"]),
                      macro_id=macro["macro_id"], certificate_id=macro["certificate_id"],
                      origin_trace_ids=macro["origin_trace_ids"], library_version=ctx.library.index_version)
        raise Captured

    with TemporaryDirectory() as tmp:
        root = Path(tmp) / "prefix"
        pair.prepare(root)
        pair.add_task(root / "fixtures", 1)
        config = root / "configs/independent_train.json"
        manifest.generate_arrivals(config, root, overwrite=True)
        store = theorem.FixtureStore(root / "fixtures")
        with patch.object(router.GrowLibraryRouter, "choose", capture):
            try:
                pair.run(root, config, masked=False)
            except Captured:
                return report
    raise ValueError("no first target request observed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tokenizer", type=Path)
    print(json.dumps(check(parser.parse_args().tokenizer), indent=2))
