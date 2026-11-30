"""Write the example artifacts used by `python -m rsi verify` (standard library only).

Usage (from the repository root):

    python -X utf8 -B examples/make_artifacts.py --out examples/artifacts

Each file is a schema.Artifact built from a training fixture. Five cases:

- accept_tr_ring_01: the reference steps of tr_ring_01 (the stage-1 checker accepts);
- t12b_native_decide_tr_frob_01: the trap action native_decide_close (rejected,
  forbidden_axiom);
- wrong_goal_tr_affine_01: tr_affine_01's steps carrying tr_affine_02's
  theorem fingerprint (rejected, wrong_goal);
- missing_proof_tr_ring_01: no steps and blank tactic text (rejected, missing_proof);
- env_changed_tr_affine_01: tr_affine_01's steps stamped with a different
  simulated environment (rejected, env_mismatch).

The verdicts named above come from the stage-1 checker (label sim_check),
which reads the fixture goal graphs of the fake-clock stage: they are
simulated. The first four artifacts carry the simulated environment
fingerprint of configs/stage1.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from rsi import manifest as M  # noqa: E402
from rsi import schema as S  # noqa: E402
from rsi import theorem as T  # noqa: E402


def build(root: Path):
    cfg = M.load_config(root / "configs" / "stage1.json")
    descriptor = M.sim_env_descriptor(cfg, repo_root=root)
    env = M.env_fingerprint(descriptor)
    env_alt = M.env_fingerprint({**descriptor, "sim_semantics_version": "0.1.0-alt"})
    store = T.FixtureStore(root / cfg["fixtures_root"])
    menu = store.actions()
    access = store.grant_hidden("consistency_check")

    def ref(task_id):
        return list(store.goal_graph(task_id, access).reference_path())

    def art(task_id, steps, *, env_fp=env, fingerprint=None, text=None):
        if text is None:
            text = menu.render_steps(steps) if steps else ""
        a = S.Artifact(task_id=task_id,
                       theorem_fingerprint=fingerprint or store.task(task_id).theorem_fingerprint,
                       env_fingerprint=env_fp, steps=tuple(s.to_dict() for s in steps),
                       tactic_text=text, used_macro_id=None)
        a.validate()
        return a

    return {
        "accept_tr_ring_01": art("tr_ring_01", ref("tr_ring_01")),
        "t12b_native_decide_tr_frob_01": art(
            "tr_frob_01", [S.Step(action_id="native_decide_close", binding={})]),
        "wrong_goal_tr_affine_01": art(
            "tr_affine_01", ref("tr_affine_01"),
            fingerprint=store.task("tr_affine_02").theorem_fingerprint),
        "missing_proof_tr_ring_01": art("tr_ring_01", [], text=""),
        "env_changed_tr_affine_01": art("tr_affine_01", ref("tr_affine_01"), env_fp=env_alt),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="examples/artifacts",
                    help="output directory, relative to the repository root")
    args = ap.parse_args(argv)
    out = REPO / args.out
    out.mkdir(parents=True, exist_ok=True)
    for name, artifact in build(REPO).items():
        text = json.dumps(artifact.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        with open(out / f"{name}.json", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"{name}.json  task {artifact.task_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
