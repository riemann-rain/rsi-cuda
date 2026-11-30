# rsi-lean

[中文说明](README.zh-CN.md)

This repository is named after the stage that measures GPU execution
(`physical_factorial` in the stage table below); the package and the project
are named `rsi-lean`, and the stage table shows which stages are
implemented.

An offline experiment harness, written in Python with the standard library
only. Mechanically, it does the following:

- It freezes a run manifest: input digests, environment fingerprint, seeds,
  budget, action menu and rule digests. There is no language model, so there
  are no sampling parameters.
- It writes append-only JSONL logs with stable event ids and deduplication.
- It runs four selection arms (A0-A3) over small Lean 4 fixture tasks under
  a deterministic fake clock. The catalog holds 34 tasks; 30 of them arrive
  in each of the 4 sequences, and the other 4, the dev tasks, never arrive:
  the macro gate uses them.
- An independent checker examines every proof artifact the simulator
  produces.
- It replays the logs offline against twelve invariants.
- It writes paired summaries across the arms.
- A separate workflow checks the fixtures' reference proofs with a pinned
  Lean 4 toolchain and a pinned Mathlib commit. That check covers the
  reference proofs only: no outcome of an arm comes from Lean.

The arms differ in one factor each:

| arm | what changes |
|---|---|
| A0 | state is reset between tasks |
| A1 | a fixed rule reads the same visible history and the live budget (the time left to the task's grace horizon) |
| A2 | online updates over a fixed action menu |
| A3 | A2's selector, plus macros admitted only after independent checking |

## Status: stages `fixture_fake_clock` and `pinned_lean`

- Stage `fixture_fake_clock` is implemented. Every outcome of an arm comes
  from the fake-clock simulator over fixture ground truth. It is labelled
  simulated wherever it appears:
  - evidence labels `sim_attempt`, `sim_check` and `sim_recheck`;
  - `"simulated": true` on certificates;
  - a `SIMULATED` banner as the first line of every summary.
- Stage `pinned_lean` is implemented for the fixtures' reference proofs
  only. The Lean workflow, `.github/workflows/lean.yml`, compiles all 34
  hidden reference files under a pinned Lean 4 toolchain and a pinned
  Mathlib commit. It also sends the 28 references that an arm can
  reproduce, and the `native_decide` trap, through the pinned-Lean verifier
  (`rsi/verifier.py`, `LeanVerifier`; labels `lean_kernel` and
  `lean_recheck`). A reference that fails either check fails the workflow.
  What a run of the workflow showed is on the repository's Actions page;
  the files of this repository state no result of a run. See "The Lean
  check" below.
- The arms do not use Lean. Their runs use the stage-1 checker and the fake
  clock, so every outcome number stays simulated, and the Lean check says
  nothing about any of them.

Known gaps (the full lists are in [docs/architecture.md](docs/architecture.md),
sections 13 and 14):

- The arms' outcomes are simulated. Every count, rate, contrast, interval
  and cost of A0-A3 comes from the fake clock and the stage-1 checker (label
  `sim_check`). No arm runs under Lean: the config loader accepts only stage
  `fixture_fake_clock`, and `LeanVerifier` refuses macro steps, so no macro
  of A3 is checked by Lean either.
- The Lean check covers the reference proofs only. It does not cover the
  arms' outcomes, any duration, or the `modeled` edges of the goal graphs
  under `fixtures/sim/`: their claims that a tactic closes a goal or gets
  stuck are covered by no check.
- Six references lie outside the fixed-menu path: `ho_norm_01..02` and
  `ho_orbit_01..02` (`binder_cannot_resolve`) and `diag_frob_units_01..02`
  (`outside_base_menu`). `LeanVerifier` admits only fixed-menu text, so the
  Lean workflow compiles their hidden files directly but cannot send them
  through the verifier, and no arm can reproduce them.
- No held-out family is a transfer probe. No held-out task can take a
  macro, so by construction the primary contrast A3 - A2 has no held-out
  macro use to register. On held-out it is 24 pairs with 0 gains and 0
  losses (8 ties with both arms timely, 16 with neither) in every summary
  (simulated). The stand-in term proposer, the deterministic binder
  `theorem.resolve_binding`, covers only train and dev statement shapes, and
  the base menu holds no step that only a held-out reference uses. Each of
  the three held-out families has one of two roles (see
  [fixtures/README.md](fixtures/README.md)):
  - `fam_ho_det` is the control family. It closes only through a generic
    base action that train reference paths also use: `ring_close`, the
    reference action of `tr_ring`.
  - `fam_ho_norm` and `fam_ho_orbit` are invariant families with reference
    paths that no arm can reproduce (`binder_cannot_resolve`).
- The contrast fixtures in `fixtures/expected/contrast_fixtures.json` record
  a gap. The cost settings that may be tried are a fixed list in that file,
  and no outcome may add to the list or reorder it. None of them gives every
  contrast both a positive and a negative train task, so the fixtures keep
  the baseline cost constants; with them, A2-A1 and A3-A2 have no positive.
- The choice of a held-out family may rest on its structure alone (its
  source and template, and for an invariant family its step map and
  conserved quantity); no simulated outcome may inform it. `fam_ho_norm` and
  `fam_ho_det` are defined under that rule. Four former held-out families
  are variants of a train or dev family in mathematical substance, so they
  are listed with the same-source variants under new ids: `ho_cube_01..02`
  are `diag_sq_cube_01..02` (cubes in `ZMod 9` and `ZMod 7`: the residue
  table of `dev_sq` with the exponent changed; `diag_sq_cube_02` is also
  `tr_frob_02` factored, see the next item), `ho_frob_01..02` are
  `diag_frob_units_01..02` (Fermat's little theorem in its units form;
  `tr_frob` states it as `x ^ p = x`), `ho_ring_01` is `diag_ring_diffsq_01`
  (a difference of squares, a special-product identity like those of
  `tr_ring`), and `ho_consec_01..02` are `diag_frob_consec_01..02`. With
  y = x + 1, the statement `∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0` says
  y ^ 3 = y, Fermat's little theorem for 3 and for 2 combined, which is the
  source of `tr_frob`; the statement
  `∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0` says that every unit
  of `ZMod 24` squares to 1, Fermat's little theorem for 3 in its units form
  combined with the odd rows of `dev_sq_02`'s table. Both moves rest on the
  statements alone: no outcome may inform the split in which a task is
  listed. The hand-maintained registry
  `fixtures/expected/same_source_registry.json` makes the contamination
  check fail when a held-out statement matches a registered same-source
  statement under any of its four comparisons (plain, signed constants,
  normalised, numerals as atoms), so moving one of these tasks back into
  held-out requires deleting its entry on purpose.
- Some families are related in their mathematics in ways that their labels
  do not show. [fixtures/README.md](fixtures/README.md) ("Relations between
  families") documents each relation with its reason: `dev_walk`,
  `tr_piles` and `tr_affine` share one reason, so A3's macro meets the
  two-source and dev-gate conditions by labels only; `ho_norm` rests on
  `ho_det_01`'s determinant identity, while the source-group bootstrap
  treats their source groups as separate clusters, and its invariance is
  the multiplicative analogue of the reason that `dev_walk`, `tr_piles` and
  `tr_affine` share; `ho_orbit` conserves `tr_piles`' quantity; the two
  former `ho_consec` tasks restate the mathematics of `tr_frob`, which is
  why both are listed as `diag_same_source` tasks; and `diag_sq_cube_02` is
  also `tr_frob_02` factored, because x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x
  and `ZMod 7` is a field. The code does not act on the first three
  relations, so no reported number reflects them. Acting on them would
  change numbers (simulated):
  - Counting the `tr_affine` and `tr_piles` parents as one source leaves the
    parents of A3's multi-step macro short of `min_sources = 2`, so A3
    admits no macro.
  - Merging the source groups of `ho_norm` and `ho_det` leaves 2 held-out
    source-group clusters instead of 3. With `configs/stage1.json`, each
    seed set, the A1 - A0 held-out source-group interval then narrows from
    [0.0000, 0.1250] to [0.0000, 0.0625]. With `configs/stage1_tight.json`
    nothing narrows: A1 - A0 has no held-out gain or loss there, and that
    interval is [0.0000, 0.0000] with 3 clusters and with 2.
  - The primary contrast's intervals stay [0.0000, 0.0000] in each of these
    cases.
- The structural contamination checks compare statement shapes only, so
  they do not catch a statement rewritten in substance, such as a factored
  form or a change of variables; the labels and the same-source registry
  record the known cases.
- The POSIX behaviour of the limits that `LeanVerifier` sets is exercised
  only by the Lean workflow. On POSIX the limits are rlimits, set in the
  child process before Lean starts. The test suite checks their values and,
  on POSIX, that their names exist; without a toolchain record it starts no
  process. So a Lean process runs under these limits only in the Lean
  workflow, on Linux. No workflow starts Lean on macOS, or on Windows, where
  the limits are those of a job object.
- The Lean workflow does not pin everything it downloads. The installer
  script is pinned by commit and SHA-256, the toolchain by name and Mathlib
  by commit; but the script downloads the elan release that is the latest
  when it runs, and neither the toolchain archive nor Mathlib's build cache
  is compared with a digest. The toolchain record in the workflow's report
  says what a run used.
- The files of this repository state no result of a workflow run. What the
  test workflow and the Lean workflow showed for a commit is on the
  repository's Actions page.

## Requirements

Python 3.10 or newer. Nothing needs to be installed, and nothing is
downloaded by the package. Only the Lean check needs more: elan, the pinned
Lean toolchain, and Mathlib with its build cache, which the Lean workflow
downloads (see "The Lean check"). Run every command from the repository
root.

The test workflow, `.github/workflows/tests.yml`, runs CPython 3.12 on
Linux, macOS and Windows, and CPython 3.10 on Linux. The Lean workflow runs
on Linux.

`-X utf8` makes file I/O use UTF-8 on every platform. `-B` keeps
`__pycache__` out of the checkout.

## Quick start

The times in the table are rough wall-clock guides for one run. They vary
with the machine and the Python version.

| # | command | time | what it does |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | 85 s | 484 tests; prints `OK (skipped=3)`. The skips are the live Lean test, which needs a toolchain record (see "The toolchain record"); one platform-specific process-limit test (the POSIX rlimit test on Windows, the Windows job-object test elsewhere); and the optional deny-list check, which runs only when `RSI_LEAN_DENY_FILE` is set (see "Safety"). With a usable toolchain record the live test starts two Lean processes, and the suite prints `OK (skipped=2)`. |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | 10 s | 8 runs: A0-A3, two repeats each, about 1 s per run. It compares the record hashes of repeat 0 and repeat 1 for every arm. |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | 10 s | The same with the second seed set. |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | 0.6 s | Rebuilds the run from its logs, checks invariants I1-I12 and recomputes the hashes. |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | 0.2 s | Recomputes every digest in the manifest from the files on disk. |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | 0.6 s | Writes `summary.json` and `summary.md`. |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | 0.6 s | The same for the runs with seed set `alt`. |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | 0.2 s | Checks one artifact with the stage-1 checker. Exit 0 (accept). |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | 0.2 s | Exit 1: reject `forbidden_axiom`. |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | 0.2 s | Without a toolchain record: exit 3, `toolchain_missing`, and no process is started. With `RSI_LEAN_TOOLCHAIN_FILE` naming a usable record, the command starts two Lean processes, each of which takes tens of seconds, and exits 0 with the labels `lean_kernel` and `lean_recheck` and `"simulated": false` (see "The toolchain record"). |
| 11 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm A3 --repeat 2 --runs-root runs/crash-demo --crash-after validation_finished:3` | 3 s | Crashes repeat 0 after the third `validation_finished` event, then resumes it and compares it with repeat 1. The resumed run's `host.json` has status `resumed`. |
| 12 | `python -X utf8 -B -m rsi run-arm --config configs/stage1_tight.json --arm all --seed-set fixed --repeat 2 --runs-root runs/tight` | 10 s | The tight configuration (see the notes): 8 runs, with repeats compared as in row 2. |
| 13 | `python -X utf8 -B -m rsi summarize runs/tight/A0-fixed-de58d2278d4f-r0 runs/tight/A1-fixed-de58d2278d4f-r0 runs/tight/A2-fixed-de58d2278d4f-r0 runs/tight/A3-fixed-de58d2278d4f-r0 --out runs/summary-tight` | 0.6 s | Writes the summary of the tight runs. |

Notes on these commands:

- The run directory name is `<arm>-<seed set>-<config digest>-r<repeat>`.
  `77365ff40b4f` is the digest of `configs/stage1.json` and `de58d2278d4f`
  the digest of `configs/stage1_tight.json`. A digest changes when the parsed
  content of its file changes. `run-arm` prints the exact names.
- `configs/stage1_tight.json` is `configs/stage1.json` with two budget
  changes: the late grace is 10 ms instead of 200 ms, and a cancel policy
  fires 91 ms after arrival, 1 ms after the grace horizon (80 ms deadline
  plus 10 ms grace). Attempts still running at the grace horizon end as
  `timed_out`, and attempts still waiting for a verdict at 91 ms end as
  `cancelled`, so both kinds occur on real fixtures. The live budget that
  A1-A3 see at arrival is 90 ms instead of 280 ms. In the fixed-seed runs,
  `cancelled` occurs only on `diag_same_source` tasks.
- Run outputs go to `runs/`, which git ignores. The commands above
  regenerate it, so leave it out of any copy of the folder that is not made
  by git (`git archive` leaves it out).
- With the stage-1 checker, the other example artifacts in
  `examples/artifacts/` give the following rejections, each with exit 1:
  - `wrong_goal_tr_affine_01.json`: `wrong_goal`;
  - `missing_proof_tr_ring_01.json`: `missing_proof`;
  - `env_changed_tr_affine_01.json`: `env_mismatch`.

  Use `--task tr_affine_01` or `--task tr_ring_01` as the file name says.
- To regenerate the example artifacts, run
  `python -X utf8 -B examples/make_artifacts.py`. To regenerate the fixtures,
  run `python -X utf8 -B fixtures/_gen/generate.py --out fixtures`. Both
  reproduce the committed files byte for byte.

## The five entry points (`python -m rsi`)

| command | arguments | exit codes |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 valid; 1 problems listed |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 accept; 1 reject or infra_error, or an unreadable or invalid config; 2 unreadable artifact, an unknown `--seed-set` (sim verifier), or a `--snapshot` run directory without `library.jsonl` or without any library record of the `--seq` sequence; 3 `--verifier lean` without a usable toolchain record (see "The toolchain record") |
| `replay` | `<run_dir>` | 0 invariants hold and hashes match; 1 otherwise |
| `run-arm` | `--config FILE --arm A0\|A1\|A2\|A3\|all [--seed-set fixed\|alt] [--repeat N] [--runs-root DIR] [--crash-after TYPE:N] [--layout on_demand\|prefetch_deps]` | 0 runs written and repeats identical; 1 mismatch (the first differing record is printed), or an unreadable or invalid config; 3 reserved arm (A4, B0, B1, M0, M1) |
| `summarize` | `<run_dir>... --out DIR` | 0 summary written; 1 refused: two runs of one arm, a reserved arm, or manifests that differ outside the factor fields (arm, run id) |

A global `--repo-root DIR` option is also accepted (default: the current
directory). Exit code 2 means a usage error. Paths in normal output are
relative to the repository root. Error messages never give the absolute
path of a file inside the repository. Errors in reading a config, a run
manifest, the arrival manifest, the catalog or the action menu name the file
by its base name, and so do the `--snapshot` and `summarize` errors about a
run directory; other messages give the path relative to the repository root
(a path outside the repository by its base name, or, for `--artifact`, as
given). For an operating-system error, a message gives only the system's
reason, not its full message, which holds the absolute path.

Each run directory contains:

- `manifest.json`;
- `events.jsonl`, `decisions.jsonl`, `attempts.jsonl`, `feedback.jsonl`,
  `certificates.jsonl`, `artifacts.jsonl` and `library.jsonl`;
- `hashes.json`: the record hashes of `events`, `decisions`, `attempts`,
  `feedback`, `certificates` and `library`, host metadata excluded;
- `config.json`: a frozen copy of the configuration;
- `simulation.json`: resource totals and cache statistics;
- `host.json`: interpreter name and version, OS name and machine
  architecture (no host name, user name or path), wall-clock start and end
  times, elapsed real time, repeat index, seed set, layout and status
  (`complete`, `crashed` or `resumed`). It is outside every hash.

## Stages

The stage names come from the experiment contract,
[docs/experiment_contract.json](docs/experiment_contract.json). The first
stage is implemented, the second for the fixtures' reference proofs only,
and the others are extension points.

| stage | state in this repository |
|---|---|
| `fixture_fake_clock` | Implemented. All outcomes are simulated. |
| `pinned_lean` | Implemented for the fixtures' reference proofs only. The Lean workflow compiles all 34 hidden reference files under the pinned toolchain and sends the 28 references that an arm can reproduce, and the `native_decide` trap, through `LeanVerifier`; `verify --verifier lean` checks one artifact when a toolchain record is supplied. No arm runs under Lean: every committed config keeps `lean.enabled: false`, the config loader rejects this stage, and `LeanVerifier` refuses macro steps. So every outcome number stays simulated. |
| `fixed_library_online` | Not implemented with real verification. A2 exists only on the fake clock. |
| `verified_library_growth` | Not implemented with real verification. A3 exists only on the fake clock. |
| `physical_factorial` | Not implemented. B0/B1 are reserved, and only a layout toggle used by test T08 exists. Nothing measures GPU execution: the GPU and device metrics are reported as `not_measured`. |
| `meta_rule_comparison` | Not implemented. M0/M1 are reserved. |

Arm A4 (macro use masked, or selection frozen) and the online
held-out-feedback layer are also extension points. They raise
`NotImplementedError`, and the command line returns exit code 3 for them.

## The Lean check (stage `pinned_lean`)

The Lean workflow, `.github/workflows/lean.yml`, checks the fixtures'
reference proofs with a Lean 4 toolchain. It runs when it is dispatched by
hand, and on every push that changes `fixtures/`, `rsi/`,
`.github/scripts/` or the workflow file. Its one job, `lean`, runs on
`ubuntu-latest` with a time limit of 240 minutes:

1. It installs elan from the installer script `elan-init.sh`, with no
   default toolchain. The script is fetched at a pinned commit and checked
   with `sha256sum -c` against a pinned hash before it runs.
2. It writes a Lake project outside the checkout
   (`.github/scripts/lean_fixture_check.py prepare`): a copy of
   `fixtures/lean/` with the `<pinned>` markers of the lakefile and of
   `lean-toolchain` filled in. The committed files are never edited.
3. In that project it runs `lake update`, `lake exe cache get` and
   `lake build RsiLean`. elan downloads the pinned toolchain, Lake fetches
   Mathlib at the pinned commit with its dependencies and with Mathlib's
   build cache, and the shared module `RsiLean.Common` is built.
4. Verifier check (`lean_fixture_check.py check`). The reference path of
   every task whose reference an arm can reproduce is rendered from the
   fixed action menu and sent through `LeanVerifier`: 28 references. Each
   must be accepted by two separate Lean processes, which makes 56 Lean
   passes. The `native_decide` trap of `tr_frob_01` is sent too and must be
   refused; the lexical layer refuses it before any process starts. That
   makes 29 cases. The other 6 references are listed under `not_sent` with
   their reason codes: `ho_norm_01..02` and `ho_orbit_01..02`
   (`binder_cannot_resolve`) and `diag_frob_units_01..02`
   (`outside_base_menu`).
5. Direct compile. Every `fixtures/hidden/<task_id>/Solution.lean`, all 34,
   is compiled as it stands with `lake env lean`, two files at a time. A
   file passes only when Lean exits with status 0 and prints nothing, so a
   warning fails the step as an error does. This step is the only one that
   reaches the 6 references of the `not_sent` list. It also runs after a
   failure of step 4.
6. It uploads the report directory as the artifact `lean-report` and checks
   that the checkout is unchanged.

The pins are in the `env` block of the workflow file:

| name | value | what it pins |
|---|---|---|
| `ELAN_INIT_COMMIT` | `71ddc66336d0dae1d86489eac2f90f6484c1cc20` | the commit of `leanprover/elan` (tag `v3.1.1`) at which `elan-init.sh` is fetched |
| `ELAN_INIT_SHA256` | `f5d473c923c093759ae3839073bec2a58e82cb8bc0e4083930e76090da75b310` | the SHA-256 of that script |
| `LEAN_TOOLCHAIN` | `leanprover/lean4:v4.15.0` | the Lean toolchain, by name |
| `MATHLIB_REV` | `9837ca9d65d9de6fad1ef4381750ca688774e608` | the commit of `leanprover-community/mathlib4` (tag `v4.15.0`) |

Each action of the workflow is pinned to the full commit SHA of its release
tag. "Known gaps" above says what is not pinned.

What a failure looks like in the workflow log:

- Step 1 stops at `sha256sum -c` when the installer script differs from the
  pinned hash.
- In step 4, a case that came out differently is a line marked
  `UNEXPECTED`, followed by the case's diagnostic and by what Lean wrote,
  and the step exits 1 after the last case. Exit 2 is a configuration
  problem, such as a library-path entry that is not a directory or an
  imported module without an `.olean` file; nothing is sent then. Exit 3
  means that the Lean executable was not found.
- In step 5, a file with an error or a warning is printed as
  `FAIL  <task_id>`, followed by Lean's messages, and the step fails after
  all files.

What the check does not cover:

- The arms' outcomes. No arm runs under Lean, so every outcome number in a
  run directory or a summary stays simulated.
- The `modeled` edges of the goal graphs (claims that a tactic closes a goal
  or gets stuck) and every duration.
- Macro steps. `LeanVerifier` refuses them, so no macro of A3 is checked by
  Lean.
- The verifier path for the 6 references of the `not_sent` list: they are
  compiled directly, but no certificate with the label `lean_kernel` can
  exist for them.

`fixtures/catalog.json` says for each task which of the two checks apply
(field `lean_check`): `verifier_and_direct` for the 28 tasks of step 4, and
`direct_only` for the 6 tasks that only step 5 reaches. The value names a
mechanism and records no outcome of a run. Every Lean file under `fixtures/`
starts with a `-- lean_check:` line: a hidden reference file carries its
task's catalog value, a challenge file the word `none`, and `Common.lean`
and the lakefile the word `lake_build`. See
[fixtures/README.md](fixtures/README.md), "Lean checks".

### Running the check by hand

You need elan on `PATH`, network access for `lake update` and
`lake exe cache get`, and several gigabytes of disk: the `.olean` files of
the library path total about 4.5 GiB with these pins. Run the commands from
the repository root. `--out` must name a new or empty directory outside the
checkout. The `check` command is 56 Lean passes, and one pass takes tens of
seconds, most of it spent importing Mathlib; add `--only` for a few cases.

Linux and macOS:

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ../lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
(cd ../lean-project && lake update && lake exe cache get && lake build RsiLean)
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ../lean-project --lean "$(cd ../lean-project && elan which lean)" --report ../lean-report --timeout-s 300 --memory-bytes 17179869184
```

Windows (PowerShell):

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ..\lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
Push-Location ..\lean-project
lake update
lake exe cache get
lake build RsiLean
$lean = elan which lean
Pop-Location
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ..\lean-project --lean $lean --report ..\lean-report --timeout-s 300 --memory-bytes 17179869184
```

The Lean workflow runs these steps on Linux. No workflow runs them on macOS
or on Windows (see "Known gaps").

To compile one hidden file directly, as step 5 does for all 34, run
`lake env lean <checkout>/fixtures/hidden/tr_ring_01/Solution.lean` in the
project directory, with the path of the checkout in place of `<checkout>`.
The file compiles when the command prints nothing and exits with status 0.

The helper starts no process itself: `LeanVerifier` starts Lean, and the
`lake` and `elan` commands above are yours to run. Its two subcommands:

| subcommand | options | exit codes |
|---|---|---|
| `prepare` | `--out DIR --toolchain NAME --mathlib-rev REV` | 0 project written; 2 refused: `--out` lies inside the checkout or is not new or empty, or a value is not a toolchain name or a revision name |
| `check` | `--project DIR --lean FILE --report DIR [--lean-path LIST] [--only TASK[,TASK...]] [--write-toolchain FILE] [--max-heartbeats N] [--timeout-s N] [--memory-bytes N] [--output-bytes N]` | 0 every selected case came out as expected; 1 a case came out differently; 2 usage or configuration error, and nothing is sent; 3 the Lean executable is not available |

The options of `check`:

- `--lean FILE`: the toolchain's own `lean` executable, which
  `elan which lean` prints inside the project, not the elan proxy of the
  same name. Without `--lean-path` the proxy is refused with exit 2, because
  the toolchain's library directory is looked up next to the executable.
- `--lean-path LIST`: optional. Without it, the library path is derived from
  the project: `.lake/packages/<name>/.lake/build/lib` for every package of
  `lake-manifest.json`, in manifest order, then `.lake/build/lib`, then
  `lib/lean` next to the `bin` directory of `--lean`. With it, the value is
  split on the platform's path separator, and every relative entry is
  resolved against `--project`, the directory that `lake env` prints its
  entries relative to. On Linux and macOS,
  `--lean-path "$(cd ../lean-project && lake env printenv LEAN_PATH)"`
  passes the same directories in Lake's order. Either way every entry must
  be an existing directory. The one exception is the build directory of a
  manifest package that has no build output: it is left out and listed in
  the report under `lean_path_not_built`. Every module that a check file
  imports must have its `.olean` file under one of the entries. The order
  of the entries is part of the record: the same directories in another
  order give another `.olean` digest and another environment fingerprint.
- `--only TASK[,TASK...]`: keeps the cases of the named tasks; the trap is a
  case of `tr_frob_01`. An unknown task id is a usage error.
- `--write-toolchain FILE`: also writes the toolchain record (see the next
  section).
- `--timeout-s N` (default 60), `--memory-bytes N` (default 4294967296) and
  `--output-bytes N` (default 1048576) are the limits of each Lean process,
  and `--max-heartbeats N` (default 200000) is Lean's `maxHeartbeats`. The
  workflow passes `--timeout-s 300 --memory-bytes 17179869184`: on POSIX the
  memory limit caps the address space, into which Lean maps the `.olean`
  files it imports.

`check` writes `lean_report.json` into the report directory: the verdict of
every case, the tasks that were not sent, the toolchain record without local
paths, and the wall time of every Lean pass. The check files of each case
are kept under `work/` in the same directory. What Lean itself wrote is
printed for a case that came out differently, to the terminal only.

### The toolchain record

`LeanVerifier` starts Lean only with a toolchain record: the path and the
SHA-256 of the executable, the toolchain name, the Mathlib commit, the hash
of `lake-manifest.json`, the library path and its `.olean` digest, the
SHA-256 of `fixtures/lean/RsiLean/Common.lean`, Lean's `maxHeartbeats` and
the limits. `configs/lean_toolchain.example.json` is a template whose
placeholders are refused; `check --write-toolchain FILE` writes a filled-in
record. A record holds local paths. Keep it outside the tree, or in
`configs/<name>.local.json`, which git ignores; inside the checkout
`--write-toolchain` accepts no other place.

The library path of a record must consist of absolute paths of existing
directories. `LeanVerifier` starts Lean in a fresh working directory, where
a relative entry would point at nothing, so it refuses a record with a
relative or missing entry before any process starts: `infra_error` with the
reason `toolchain_missing` and a detail such as
`lean_path_invalid: entry 2 of 3 is not an absolute path`. The helper
resolves relative `--lean-path` entries against `--project` before it
builds the record.

The environment variable `RSI_LEAN_TOOLCHAIN_FILE` names a record anywhere
on disk (in PowerShell: `$env:RSI_LEAN_TOOLCHAIN_FILE = '<file>'`). Two
things read it:

- `python -m rsi verify --verifier lean` (row 10 of the quick start). The
  variable is the switch for this path: with it set, the record is read from
  that file and `lean.enabled` is not consulted. Without it, the record
  named by the config's `lean.toolchain_config` is read and `lean.enabled`
  must be true, which the config loader refuses for stage
  `fixture_fake_clock`; so the command exits 3. Exit 3 prints one JSON line
  with `kernel_verdict` `infra_error`, `reason_code` `toolchain_missing`, a
  `detail` that holds no path, and a note that no process was started. An
  unusable record gives the same: an unreadable or refused file, an
  executable that is absent or differs from the recorded SHA-256, or a
  library path as described above.
  - An artifact that carries the simulated environment fingerprint of the
    configuration, as every example artifact except
    `env_changed_tr_affine_01.json` does, is checked as the same steps and
    text stamped with the Lean environment fingerprint; a note on stderr
    says so. An artifact with any other fingerprint is checked as it is.
  - On this path, `accept_tr_ring_01.json` is the only example artifact that
    reaches Lean. The others are rejected before any process starts, each
    with exit 1: `t12b_native_decide_tr_frob_01.json` with `forbidden_token`
    (the stage-1 checker says `forbidden_axiom`),
    `wrong_goal_tr_affine_01.json` with `wrong_goal`,
    `missing_proof_tr_ring_01.json` with `missing_proof`, and
    `env_changed_tr_affine_01.json` with `env_mismatch`.
  - The check files are written under `runs/verify/`.
- The live Lean test (`tests/test_verifier.py`, `LeanVerifierLiveTests`).
  It reads the variable, and otherwise `configs/lean_toolchain.local.json`;
  with neither it is skipped. It sends the `native_decide` trap, which must
  be refused before any process starts, and the reference proof of
  `tr_ring_01`, which two Lean processes must accept. A record named by the
  variable must be usable: otherwise the test fails, and the failure names
  the reason, never the file. An unusable
  `configs/lean_toolchain.local.json` skips the test and names the reason.

## What the simulator's numbers are

They are simulated fixture outcomes, not results.

- Durations come from modeled cost constants in the configuration and the
  goal graphs under `fixtures/sim/`, read by a fake clock.
- Verdicts come from the stage-1 checker, under the label `sim_check`. This
  checker rebuilds the target from the fixtures, ignores the simulator's own
  claims and re-checks with a fresh instance. It is still a simulator, and
  no Lean process takes part. The Lean check of the reference proofs does
  not change that: no number in a run directory or a summary comes from
  Lean.
- No language model is involved. Every difference between arms therefore
  follows from the fixture cost constants and the fixed routing rules, not
  from any model ability.
- Every summary starts with the `SIMULATED` banner. It ends with a
  "Not claimed" list, which contains the four disallowed claims of the
  experiment contract ([docs/experiment_contract.json](docs/experiment_contract.json))
  plus "any verified recursive improvement" and "any project result".

What `summarize` writes (`summary.md`, and the same data in `summary.json`),
from one run per arm:

- the primary contrast A3 - A2 on held-out: timely independently checked
  over all held-out arrivals, with cluster bootstrap intervals by source
  group and by sequence and no p-values;
- intent-to-treat outcome tables for held-out (primary), train and
  `diag_same_source`, and a secondary row over all independent arrivals
  (train + held-out). `diag_same_source` tasks are same-source variants:
  they are never pooled into an outcome row, a paired contrast or a
  bootstrap interval, and their outcomes appear only in their own table.
  A note in `summary.md` says that `diag_same_source` and held-out tasks
  arrive in the same eval phase and share the prover and verifier queues,
  so a `diag_same_source` task can delay a held-out check: held-out timing
  (queued time, and the held-out span behind deliveries per simulated
  second) can depend on `diag_same_source` arrivals, while outcome rows,
  paired contrasts and intervals never pool `diag_same_source`; removing
  the `diag_same_source` arrivals can therefore change held-out outcomes
  too, because a delayed held-out check can miss its deadline. (What that
  removal does with the committed fixtures is given under "Reference values
  for checking a rerun".) The required metric `all_arrived` gives the
  arrival count of each split, of the independent arrivals, and of all
  arrivals, diag included. Run-level resource totals (the resource vector,
  cold and hot cost, `verifier_cpu_ms`, `queued_ms`, `planning_ms` and the
  `frontier` rows of `summary.json`), the macro counts (which have a
  per-split column) and the list of tasks infeasible under the budget
  include diag tasks as well;
- paired contrasts A1-A0, A2-A1 and A3-A2 on held-out, train and all
  independent arrivals, also by family;
- cold and hot cost;
- timeout negatives on train + held-out. `late_checked` (deadline missed,
  checked late: Y_t = 0, correctness positive) has its own column. The
  censored kinds `timed_out`, `cancelled`, `not_attempted` and `pending` are
  zero for Y_t, unknown for correctness, kept in separate columns and never
  counted as negatives beyond the deadline;
- the resource vector (components are never summed), deliveries per
  simulated second on held-out, and index delay on train + held-out;
- macro counts, with accepted uses split into cross-task, same-source reuse
  and in-split reuse. Only a cross-task use (a held-out task from a source
  group that none of the macro's origin traces came from) can set the
  `cross_task_learning` flag;
- tasks infeasible under the budget, the flags and the "Not claimed" list.

## Reference values for checking a rerun

With the committed code, fixtures and configurations, a rerun reproduces the
values below. They are simulated fixture outcomes, copied from the files the
commands above write (`hashes.json` in each run directory, and
`runs/summary-fixed`, `runs/summary-alt` and `runs/summary-tight`). They are
values for checking a rerun, not results.

Record hashes (events / decisions, first 16 hex digits; repeat 0 and
repeat 1 are identical):

| arm | `stage1.json`, seed set `fixed` | `stage1.json`, seed set `alt` | `stage1_tight.json`, seed set `fixed` |
|---|---|---|---|
| A0 | `2bb533cfdb080748` / `118c3830b84050f3` | `b708a6e27e6a99ee` / `37aba3f793092937` | `53d1e12e24ec44f6` / `a93449fa65b07bc5` |
| A1 | `4412e12b392e6378` / `5b4e89013424d4f6` | `89ca63401e648e95` / `3818d35c4d520124` | `f6e24fc6d1c1c028` / `6388aafb7a7223d6` |
| A2 | `9ad0015bdc05eaa7` / `6e388c32ea9b3e74` | `9f36d0350a6da52c` / `1e3684e12ebd242a` | `106ddae4766c4637` / `331feebd5142ee03` |
| A3 | `c8760a315985f733` / `d7613027dd7c3a08` | `3ab0330ef4f99c84` / `fe3a453a80300de4` | `a3d9c309e9404a5b` / `186a261bf0a33323` |

The resumed crash run of row 11 has the same record hashes as A3 with
`stage1.json` and seed set `fixed`.

Summary values (simulated):

- `all_arrived` per arm, the same in all three summaries: held-out 24,
  train 44, `diag_same_source` 52, independent arrivals (train + held-out)
  68, all arrivals 120. Each of the 4 sequences holds 30 arrivals: 6
  held-out, 11 train and 13 `diag_same_source` tasks.
- Primary contrast A3 - A2 on held-out, the same in all three summaries:
  24 pairs, 0 gains, 0 losses, 8 ties with both timely, 16 ties with
  neither timely; both bootstrap intervals are [0.0000, 0.0000] (3
  source-group clusters, 4 sequence clusters).
- Held-out outcome table, `stage1.json`, both seed sets: A0 has 7
  `timely_checked`, 1 `late_checked` and 16 `inapplicable`; A1, A2 and A3
  have 8 `timely_checked` and 16 `inapplicable` each. The `late_checked`
  arrival is `ho_det_02` in `seq_02`: A0's attempt on `diag_frob_consec_02`
  holds the prover until that task's grace horizon, so `ho_det_02` is
  checked after its deadline. A1 - A0 on held-out is therefore 24 pairs
  with 1 gain and 0 losses. With `stage1_tight.json` every arm has 8
  `timely_checked` and 16 `inapplicable` held-out arrivals.
- Flags, all three summaries: `cross_task_learning` is `not_reportable` and
  `learner_gain` is `not_reported`. With `stage1.json`, both seed sets, A3's
  35 accepted macro uses are all same-source reuse (24 on
  `diag_same_source`, 11 on train); 0 are cross-task. With
  `stage1_tight.json`, A3's 10 accepted macro uses are all same-source
  reuse as well (6 on `diag_same_source`, 4 on train).
- Infeasible under the budget, all three summaries: `diag_frob_consec_02`,
  `diag_frob_units_02` and `diag_sq_cube_01`.
- Timeout negatives (train + held-out), `stage1.json`: `late_checked` for
  A0 / A1 / A2 / A3 is 14 / 10 / 8 / 9 with seed set `fixed` and
  14 / 10 / 10 / 11 with seed set `alt`; A0's count includes the held-out
  `ho_det_02` above. Every censored kind is 0 for every arm, with both seed
  sets.
- `stage1_tight.json`, seed set `fixed`, outcome tables: `timed_out` is 20
  for A0 (8 train, 12 `diag_same_source`), 0 for A1, and 7 for A2 and for
  A3 (3 train, 4 `diag_same_source` each); `cancelled` is 4 for A0, 4 for
  A1, 7 for A2 and 6 for A3, all on `diag_same_source`.

One more value for checking a rerun is in no summary (simulated): with
every `diag_same_source` arrival removed from the arrival manifest, exactly
one held-out outcome changes under `stage1.json`, with each seed set (A0,
`seq_02`, `ho_det_02`: `late_checked` becomes `timely_checked`), and none
changes under `stage1_tight.json` with seed set `fixed`.
`tests/test_acceptance.py` (`DiagRemovalCounterfactual`) reruns every arm
in memory without those arrivals and checks this.

## Safety

- The only process the code can start is the pinned Lean executable, in
  `LeanVerifier._run_lean`. The constraints on it:
  - it uses a fixed argv (`lean --json -DmaxHeartbeats=<n> Check.lean`) and
    `shell=False`;
  - its environment contains only `LEAN_PATH` (plus `SYSTEMROOT` on Windows),
    and stdin is closed;
  - it runs under a wall-clock timeout and an output cap, plus memory,
    CPU-time, process-count and file-size limits on POSIX (rlimits), or
    memory, CPU-time and process-count limits on Windows (a job object);
  - before every launch, the executable's SHA-256, the `.olean` tree digest
    over `LEAN_PATH` and the SHA-256 of `fixtures/lean/RsiLean/Common.lean`
    must match the toolchain record, and every library-path entry of the
    record must be an absolute path of an existing directory; otherwise
    Lean is not started and the result is `infra_error` (`toolchain_missing`
    for the executable and for the library path, `env_changed` for the two
    digests).
- No run of an arm starts a process: `run-arm`, `replay`, `summarize`,
  `validate-manifest` and `verify` with the stage-1 checker never reach
  `LeanVerifier`. Lean is started in three places only, and each needs a
  toolchain record: `verify --verifier lean`, the live Lean test and the
  helper of the Lean workflow (see "The Lean check").
- Only fixed-menu text reaches Lean: `LeanVerifier.precheck` requires the
  tactic text to equal the fixed action menu's rendering of the steps, with
  every slot value re-derived from the target statement, and refuses macro
  steps. A lexical filter is a second layer behind that
  binding; it is not a parser and is not complete on its own. It rejects
  forbidden tokens such as `sorry`, `admit`, `axiom` and `native_decide`;
  `native` as a word and `ofReduceNat`; tactics that run elaborator code or
  reach outside the process (`by_elab`, `polyrith`, `bv_decide`,
  `bv_check`); the tactic-option words `config`, `disch` and `discharger`;
  the word `says` (`X says Y` runs the tactic `Y` written after the word,
  where the head check does not look); Lean command keywords such as
  `def`, `theorem` and `end` anywhere in the text; every `#`, `/-`, string
  or name literal, escaped identifier and `$`; identifiers that start with
  `unsafe`, `run_`, `simproc` or `dsimproc`; char literals; and tactic
  heads outside an allowlist. It checks heads in
  every tactic block at any bracket depth, splitting each block at `;`,
  `<;>`, `<|>` and line breaks and before every `|` that starts a case arm;
  an arm needs its `=>`, and the text after `=>` is checked as a segment. It
  does not check the first token of a line that starts inside a bracket
  holding no open tactic block (a term continuation), nor any token after
  the first in a segment or after the first token that follows an arm's
  `=>` (terms, lemma lists, `at`, `with` and `using` clauses, and option
  names and values other than `config`, `disch`, `discharger` and the word
  `native`); only the token, keyword, identifier and char-literal checks
  apply there. So it cannot judge, for example, what `exact foo bar` refers
  to.
- The code never executes model-generated shell, never loads arbitrary
  libraries, and never evaluates fixture or log content. The package uses no
  network; only the Lean workflow downloads anything, and
  [SECURITY.md](SECURITY.md) lists what. The Lean process itself is not
  sandboxed: it has the network and file access of the account that starts
  it. Where that matters, run it on a host or in a container without network
  access. The Lean workflow runs it on a hosted runner, with a token that
  can only read the repository's contents.
- `tests/test_workflows.py` reads the two workflow files as text. It checks
  the triggers, the job names and the read-only token; that every action is
  pinned to a 40-hex commit, with its tag named, and to the same commit in
  both files; that the Lean workflow fetches the installer at a 40-hex
  commit and checks it against a 64-hex SHA-256 before it runs, and holds no
  other `curl` or `wget` command; that Mathlib is pinned by a 40-hex commit
  and the toolchain by name; and that the test workflow has no Lean step.
- `tests/test_boundaries.py` checks the following on every test run:
  - `subprocess` appears only in `rsi/verifier.py`, and so does an import of
    `ctypes` (for the Windows job object);
  - `rsi/` contains no `shell=True`, `os.system`, `os.popen`, `eval`,
    `exec`, `pickle`, sockets, URL clients, `importlib`, `__import__` or
    numpy;
  - routers and proposers never open hidden fixture material, and outside
    `rsi/theorem.py` and `rsi/verifier.py` every module requests hidden
    access only for its allowlisted purposes;
  - every text file is UTF-8 without BOM, with LF line endings and a final
    newline, and contains no absolute local path and no build-process note.
    These checks, and the optional deny-list check below, skip `.git/` and
    every path that `.gitignore` ignores: the directories `runs/`,
    `__pycache__/`, `build/`, `dist/`, `*.egg-info/`, `.venv/`, `venv/`,
    `.lake/`, `.idea/` and `.vscode/` at any depth (they are not entered),
    the files `Thumbs.db`, `desktop.ini` and `.DS_Store` at any depth, and
    local configs `configs/*.local.json`. A test keeps these skip rules and
    the entries of `.gitignore` equal in both directions. The note patterns
    ignore case, except in the two label words and the abbreviation: one of
    the document words design, report, spec, specification, plan or brief
    (optionally plural) followed on the same line, within 40 characters, by
    section or `§` and then a digit; the word design followed by a number;
    `§` and a number followed by of the and a document word; the word review
    or fix followed by round, or security followed by review; the label word
    Owner or Spec with a colon, at the start of a line (after optional
    spaces and an optional run of `#`, `>`, `*`, `-` or `//`) or after `#`
    or `//` on it; the capital letters P and R written together as a whole
    word, with or without a plural s, or directly followed by a digit
    (capitals only); the word pull or merge, then whitespace (line breaks
    included) or hyphens, then request or requests (the workflow trigger
    name, which joins pull and request with an underscore, does not match);
    status tied to a time or a commit: the words when, this, version and
    was in a row, the words so and far together, the words for and now
    together, the time of writing after at, the words as, of and this
    followed by writing, version or commit, the word run or ran after the
    words not and yet (been may come between), the word run between not and
    yet, run after has, have or had and not (yet may come between), and
    run, ran, built or compiled after has, have or had and never (been may
    come between), and five Chinese phrases of that kind;
    and wording about code that a test waits for: implemented or generated
    with the words not and yet, a collaborator that is not ready or
    missing, and test names that end in when_implemented or
    when_available. `tests/test_boundaries.py`, which holds the patterns,
    is left out of this check;
  - optionally, no text file and no file path outside the skipped paths
    contains a word of a deny list kept outside the repository.
    The check reads the file named by the environment variable
    `RSI_LEAN_DENY_FILE` (one word per line; a byte-order mark is ignored).
    Matching ignores case: a word made only of letters, digits, `_` and `-`
    must equal a whole token of the text or a part of one. A token is split
    at `_` and `-`; between a lower-case letter and the upper-case letter
    after it; before the last capital of a run of capitals that a
    lower-case letter follows (`HTTPServer` gives `HTTP` and `Server`); and
    between a letter and a digit. Such a word is never matched as a
    substring; any other word matches anywhere in the text. A failure
    reports only the file, the line and the deny-file line number, and an
    unreadable deny file fails without naming its path. The check is
    skipped when the variable is unset.

See [SECURITY.md](SECURITY.md) for the full list and for how to report a
problem.

## Layout

- Top level: `README.md`, `README.zh-CN.md`, `SECURITY.md`, `CITATION.cff`,
  `LICENSE`, `pyproject.toml`, `.gitignore` (ignores `runs/`,
  `__pycache__/`, the build outputs `build/`, `dist/` and `*.egg-info/`, the
  virtual environments `.venv/` and `venv/`, a Lake build directory
  `.lake/`, the editor folders `.idea/` and `.vscode/`, the system files
  `Thumbs.db`, `desktop.ini` and `.DS_Store`, and local configs
  `configs/*.local.json`) and `.gitattributes`.
- `rsi/`: the package.
  - `__init__.py` and `__main__.py` (`python -m rsi`).
  - `schema.py`: data contract.
  - `manifest.py`: frozen manifest and digests.
  - `events.py`: append-only logs, deduplication and visibility.
  - `theorem.py`: fixtures, splits and contamination checks.
  - `verifier.py`: stage-1 checker and pinned-Lean verifier.
  - `router.py`: arms A0-A3.
  - `proposer.py`: macro proposal and gate.
  - `resource.py`: costs, queues and resource meter.
  - `replay.py`: fake clock, simulator and replay.
  - `metrics.py`: intent-to-treat and paired statistics.
  - `cli.py`: the entry points.
- `configs/`:
  - `stage1.json`: the frozen configuration shared by A0-A3;
  - `stage1_tight.json`: the same with a 10 ms late grace and a cancel
    91 ms after arrival;
  - `arrivals/stage1_sequences.json`: the frozen arrival manifest, 4
    sequences of 30 arrivals each (every task except the 4 dev tasks);
  - `lean_toolchain.example.json`: a template of the toolchain record for
    stage `pinned_lean`, with placeholders.
- `fixtures/`: see [fixtures/README.md](fixtures/README.md).
  - `catalog.json` and `actions.json`: the task catalog and the fixed base
    action menu;
  - `tasks/<split>/<task_id>/Challenge.lean`, `hidden/<task_id>/Solution.lean`
    and `sim/<task_id>.json`: 34 visible statements (train 11, dev 4,
    held-out 6, `diag_same_source` 13), their hidden reference proofs and
    their hidden goal graphs;
  - `lean/`: `RsiLean/Common.lean`, and `lakefile.lean` and `lean-toolchain`
    with `<pinned>` markers in place of the pins;
  - `expected/contrast_fixtures.json`: pipeline controls (simulated, status
    `gap`); `expected/same_source_registry.json`: the hand-maintained
    same-source registry that the contamination check reads; and a
    `.gitkeep`;
  - `_gen/generate.py`: the generator of every file in `fixtures/` except
    `README.md` and `expected/`.
- `examples/`: `make_artifacts.py` and the five artifacts it writes to
  `artifacts/` for `verify`.
- `tests/`:
  - per-module tests: `test_schema.py`, `test_manifest.py`,
    `test_events.py`, `test_theorem.py`, `test_verifier.py`,
    `test_fixture_data.py`, `test_resource.py`, `test_replay.py`,
    `test_replay_timeouts.py`, `test_proposer.py`, `test_router.py`;
  - `test_acceptance.py`: T01-T18, the five contract acceptance checks, and
    checks on real fixture runs (answer reuse, outcome labels, contrast
    fixtures, the tight configuration, summaries, replay, and reruns without
    the `diag_same_source` arrivals);
  - `test_cli.py`, `test_cli_messages.py` and `test_boundaries.py`;
  - `test_lean_fixture_check.py` (the helper of the Lean workflow, on a
    synthetic Lake project) and `test_workflows.py` (the two workflow
    files);
  - shared synthetic helpers: `replay_fakes.py`, `d_fakes.py` and
    `__init__.py`.
- `docs/architecture.md`: the map from requirements to code, with the
  design choices and their reasons, and every item that is not implemented.
- `docs/experiment_contract.json`: the experiment contract (stages, event
  kinds and ordering rules, manifest keys, required metrics, arms, the
  primary contrast, disallowed claims and initial acceptance checks).
- `.github/workflows/tests.yml`: the test workflow, on the triggers `push`,
  `pull_request` and `workflow_dispatch`. It runs the test suite and the
  five entry points on the committed fixtures, compares the record files of
  the repeats byte for byte, and checks that the generators reproduce the
  committed files. It neither installs nor starts Lean.
- `.github/workflows/lean.yml` and `.github/scripts/lean_fixture_check.py`:
  the Lean workflow and its helper (see "The Lean check").

## Questions

Please open a GitHub issue.

## License

MIT; see [LICENSE](LICENSE). The copyright holder is given collectively as
"The rsi-lean authors".
