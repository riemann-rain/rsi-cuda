# rsi-lean

[中文说明](README.zh-CN.md)

This repository is named after the stage that measures GPU execution
(`physical_factorial` in the stage table below); the package and the project
are named `rsi-lean`, and the stage table shows which stages are
implemented.

An offline experiment harness, written in Python. Its core uses the standard
library only; one optional backend of the physical layer uses third-party
libraries (see "The physical layer"). Mechanically, it does the following:

- It freezes a run manifest: input digests, environment fingerprint, seeds,
  budget, action menu and rule digests. Stage-1 runs use no language model,
  so there are no sampling parameters.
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
- A physical command replays one frozen scoring workload, derived from a
  simulated logic trace, under three execution layouts. It checks that the
  logical outputs are bit-identical across layouts and compares physical
  cost against a same-layout control. A toy backend gives simulated costs;
  an optional torch backend scores with a locally pinned model and gives
  measured physical costs on one machine. A separate report pairs the A2 and A3 traces to show
  how much the cost of prefetching changes when the selector can use macros.

The arms differ in one factor each:

| arm | what changes |
|---|---|
| A0 | state is reset between tasks |
| A1 | a fixed rule reads the same visible history and the live budget (the time left to the task's grace horizon) |
| A2 | online updates over a fixed action menu |
| A3 | A2's selector, plus macros admitted only after independent checking |

## Status: stages `fixture_fake_clock`, `pinned_lean` and `physical_factorial`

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
- Stage `physical_factorial` replays a frozen trace under `recompute`,
  `on_demand` (B0) and `prefetch_deps` (B1). It checks logical identity
  across layouts, compares costs with a same-layout control and pairs A2
  and A3 sessions to estimate the interaction of arm and layout. The test
  workflow exercises the toy backend. Device measurements require the
  optional torch backend, a local pinned model and a compatible device.
  See "The physical layer".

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
- The physical layer replays decisions from the simulated router. Deadlines
  and proof delivery under measured latency, feedback from model choices
  into the router, Lean verification in the loop, layouts that change
  shapes, and kernel-level busy time and energy remain open. With
  `--smoke` the committed A3 trace ends before its first `library_change`
  prefetch. No measured value is committed.


## Requirements

Python 3.10 or newer. The core, every stage-1 command and the toy backend
of the physical command need nothing to be installed, and nothing is
downloaded by the package. Only two paths need more: the Lean check needs
elan, the pinned Lean toolchain, and Mathlib with its build cache, which the
Lean workflow downloads (see "The Lean check");
`physical run --backend torch` needs the optional libraries of the extra
`torch` and a local model directory (see "Installing the optional libraries"). Run every command from
the repository root.

The test workflow, `.github/workflows/tests.yml`, runs CPython 3.12 on
Linux, macOS and Windows, and CPython 3.10 on Linux. The Lean workflow runs
on Linux.

`-X utf8` makes file I/O use UTF-8 on every platform. `-B` keeps
`__pycache__` out of the checkout.

## Quick start

The time column gives the order of magnitude of the wall-clock time of one
run; it varies by machine and Python version.

| # | command | time (order of magnitude; varies by machine) | what it does |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | minutes | Runs the full suite; a standard run prints `OK (skipped=21)`. The skips are the live Lean test, which needs a toolchain record (see "The toolchain record"); one platform-specific process-limit test (the POSIX rlimit test on Windows, the Windows job-object test elsewhere); the optional deny-list check, which runs only when `RSI_LEAN_DENY_FILE` is set (see "Safety"); and 18 tests of the torch backend, which need the optional libraries, and some of them `RSI_PHYSICAL_DEVICE_TESTS=1`, a device and a model pin (see "Tests of the torch backend"). Where the account cannot create symbolic links, one test of the model pin is skipped too, and the suite prints `OK (skipped=22)`. With a usable toolchain record the live test starts two Lean processes, and the suite prints one skip fewer. |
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
| 14 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy --session 0` | | One session of the physical command on the toy backend (simulated, fake clock; no model, no device). Exit 0 with identity label `physical`; writes `runs/physical/bde490a9fe06-s0`. |
| 15 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy --session 1` | | A second session; its `config.json`, `schedule.json`, workload and token files, `chunks.jsonl`, `blocks.jsonl`, `summary.json`, `summary.md` and each cell's `manifest.json`, `choices.jsonl` and `hashes.json` equal those of session 0 byte for byte (`session.json` and `host.json` differ). |
| 16 | `python -X utf8 -B -m rsi physical compare runs/physical/bde490a9fe06-s0 runs/physical/bde490a9fe06-s1` | | Re-derives both summaries and lists the sessions one by one. Exit 0. |
| 17 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend torch --session 2` | | Without a model pin: exit 3, `model_config_missing`, and no session directory is written. |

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
- `bde490a9fe06` is the first 12 hex digits of the effective config digest
  of a toy session: the committed `configs/physical.json`, the toy model
  record, the backend kind and the device class. It changes when one of
  them changes.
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

## The six entry points (`python -m rsi`)

| command | arguments | exit codes |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 valid; 1 problems listed |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 accept; 1 reject or infra_error, or an unreadable or invalid config; 2 unreadable artifact, an unknown `--seed-set` (sim verifier), or a `--snapshot` run directory without `library.jsonl` or without any library record of the `--seq` sequence; 3 `--verifier lean` without a usable toolchain record (see "The toolchain record") |
| `replay` | `<run_dir>` | 0 invariants hold and hashes match; 1 otherwise |
| `run-arm` | `--config FILE --arm A0\|A1\|A2\|A3\|all [--seed-set fixed\|alt] [--repeat N] [--runs-root DIR] [--crash-after TYPE:N] [--layout on_demand\|prefetch_deps]` | 0 runs written and repeats identical; 1 mismatch (the first differing record is printed), or an unreadable or invalid config; 3 reserved arm (A4, B0, B1, M0, M1) |
| `summarize` | `<run_dir>... --out DIR` | 0 summary written; 1 refused: two runs of one arm, a reserved arm, or manifests that differ outside the factor fields (arm, run id) |
| `physical` | `pin`, `run`, `compare` or `factorial`, with the options of "Commands" under "The physical layer" | `pin`: 0 written; 1 refused model directory. `run`: 0 complete with label `physical`; 1 a logical difference, an incomplete session or an invalid config; 3 nothing measured. `compare`: 0 confirmed; 1 a problem. `factorial`: 0 pair analysed; 1 invalid pair or failed validation. 2 usage for all four |

B0 and B1 are layout labels of the `physical` command, not values of
`run-arm --arm`. `replay`, `validate-manifest` and `summarize` answer a
directory of the physical command with a pointer to `physical compare` and
exit 2.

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
| `physical_factorial` | `physical run` checks bit identity across `recompute`, `on_demand` (B0) and `prefetch_deps` (B1) and compares costs against a same-layout control. `physical factorial` compares the B1–B0 timing differences between frozen A2 and A3 traces. The toy backend simulates costs and the torch backend measures them on one machine. Deadlines, proof delivery and closed-loop routing remain open. B0 and B1 are layout labels (`run-arm --arm B0` exits 3). |
| `meta_rule_comparison` | Not implemented. M0/M1 are reserved. |

Arm A4 (macro use masked, or selection frozen) and the online
held-out-feedback layer are also extension points. Arm A4 and the
held-out-feedback layer raise `NotImplementedError`, and the command line
returns exit code 3 for them. The physical layer is not a config stage:
`configs/stage1.json` and every stage-1 command keep stage
`fixture_fake_clock`, and `configs/physical.json` is read only by the
physical command.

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
- No language model is involved in a stage-1 run. Every difference between
  arms therefore follows from the fixture cost constants and the fixed
  routing rules, not from any model ability. The physical command scores
  with a frozen model on the torch backend only; it holds the logic fixed
  and produces no outcome.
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

## The physical layer (stage `physical_factorial`)

The entry point `python -m rsi physical` replays each frozen scoring workload
under several execution layouts. A paired report compares how prefetching
changes cost on traces produced by A2 and A3. All model choices are scored
offline.

### The question and what is not claimed

With the logical workload frozen (the same requests, the same candidates in
the same order, the same token ids), a session answers two questions on one
device:

- Are the logical outputs bit-identical under every layout (test T08 on a
  device)?
- Do the layouts differ in physical cost by more than the same-layout noise
  of that session? Cost means total work, time on the decision path,
  latency from a scheduled release, bytes moved between host and device,
  and peak memory, each reported on its own and never summed.

Either answer, including "identity fails" or "every contrast is inside the
same-layout floor", is an acceptable result of a session. Every physical
summary ends with a "Not claimed" list: the four disallowed claims of the
experiment contract (among them that latency improvements imply increased
reasoning ability), any change in the ability of the model or of a logic
arm, an end-to-end cost from arrival to a checked proof (no verifier runs),
an online co-located comparison (the layouts run one after another on one
machine), and any reference value for a device. A toy-backend summary also
lists any measured cost.

### The workload

- `physical run` regenerates the simulated logic trace of
  `configs/stage1.json`, arm A3, seed set `fixed` (the `logic` block of
  `configs/physical.json`), replays it, and checks its hashes.
- Each router decision with a non-empty menu is one request. Its candidates
  are the options of the logged menu, in logged order, rendered as text by
  the fixed action menu. Admission decisions and decisions with an empty
  menu are skipped and counted.
- A frozen model scores every candidate by its mean token log-probability
  under the prompt template `menu-score/0.1.0` (a preamble listing the base
  actions, the visible library, the task statement) and the rule
  `mean_token_logprob/0.1.0`. The model only scores: it generates no text,
  its choice does not steer the trace, and nothing from the model reaches
  Lean. The trap action stays a candidate whenever the logged menu holds it,
  because the candidate list is the logged menu.
- Text is tokenised once, segment by segment, before any measurement. Every
  layout receives the same token ids; ceilings refuse a workload that is too
  long (`workload_ceiling`, exit 3), never truncate it.

### Layouts and switches

Two switches decide what happens to dependency state (the key/value state
of the preamble, `env`, and of the visible library, `lib`):

| switch | values | meaning |
|---|---|---|
| `retain` | `none`, `sequence` | dependency states are dropped after each request, or kept until the block ends |
| `prefetch` | `off`, `events` | dependency passes run only on the decision path, or also off the path at the events `sequence_start` and `library_change` |

| layout | `retain` | `prefetch` | label |
|---|---|---|---|
| `recompute` | `none` | `off` | none (diagnostic) |
| `on_demand` | `sequence` | `off` | B0 |
| `prefetch_deps` | `sequence` | `events` | B1 |

- All three layouts run the same passes on the same shapes: a layout decides
  only when the dependency passes run and whether their result is kept.
  That is why bit identity is required, not hoped for.
- B0 and B1 are labels of layouts in the physical command. They are not
  values of `run-arm --arm`, which exits 3 for them. The layout names
  `on_demand` and `prefetch_deps` mean on a device what
  `run-arm --layout` means on the fake clock.
- Contrasts, each the second cell minus the first: `reuse` (`recompute`,
  `on_demand`), `prefetch` (`on_demand`, `prefetch_deps`, that is B1 minus
  B0), `combined` (`recompute`, `prefetch_deps`), and the control `twin`
  (`on_demand`, `on_demand-twin`). Values reserved for later layouts
  (`retain: "task"`, other prefetch triggers, `candidate_mode: "batch"`)
  refuse with exit 3.

### The identity rule

- Level 1, inputs: every cell names the same text digest, token digest,
  model record, stack digest and environment fingerprint.
- Level 2, pass invariance: every pass of a sequence in one cell gives the
  same logical records, per-token bit patterns included.
- Level 3, layout invariance: the logical records of all cells are
  byte-identical (`choices.jsonl` compares equal between cells).

The label is `physical` when all three levels hold, `nondeterministic_device`
when level 2 fails, and `logical_difference` when level 2 holds and level 3
fails. In the last two cases the differing requests are listed, the first
mismatching rows go to `mismatch.jsonl`, the contrasts carry no physical
label, and `physical run` exits 1. A mismatch fails the pair; no request is
ever left out of a statistic.

Bit identity across layouts is the equality check. It cannot show that the
cached computation is right, because every layout shares it. The adapter
self-test of the torch backend covers that at session start: retained state
is never written, a candidate scored alone or after others gives the same
bits, and the segmented computation agrees with one uncached pass within
`execution.selftest_tolerance` (`1/4`). That bound is a guard against gross
errors such as a wrong position offset, not an equality check: the two
computations take different kernels and need not agree in bits.

### What is measured

A chunk is one unit of device work (a decision, a prefetch or a sentinel).
It starts on an idle stream, makes one host-to-device transfer, and ends
with exactly one synchronisation. Host intervals come from
`time.perf_counter_ns`; a measured session is refused when the observed
clock step exceeds 1 microsecond. Per chunk, `pre_sync_ns`, `prep_ns`,
`launch_ns`, `wait_ns` and `select_ns` partition `service_ns` exactly.

Each cell reports the 20 required metrics of the contract with a status:

| metric | toy backend | torch, `--device cpu` | torch, `--device cuda` | definition |
|---|---|---|---|---|
| `gpu_ms` | simulated | not_measured | measured | sum of the device-timeline spans of the chunks; a span includes device idle and is not busy time |
| `bytes_h2d`, `bytes_d2h` | simulated | not_measured | measured | payload bytes of the tensors copied by this package's two transfer functions; transfers inside the libraries or the driver are not counted; the weights are counted once, under scope `setup` |
| `peak_hbm_bytes` | simulated | not_measured | measured | the largest allocator peak of a block and the reserved bytes of the pool, never merged; the device context, memory the libraries hold outside the allocator, and dedicated against shared memory are not measured |
| `peak_host_bytes` | not_measured | measured | measured | peak working set of the whole process, setup included; it belongs to a layout only in a single-layout session |
| `planning_ms` | simulated | measured | measured | host work of the decision step (`prep_ns + select_ns`); not comparable with the simulator's planning constants |
| `queued_ms` | simulated in paced blocks | measured in paced blocks | measured in paced blocks | start of processing minus scheduled release; `not_measured` in the as-soon-as-possible regime, where no queue exists |
| `verifier_cpu_ms` | not_measured | not_measured | not_measured | no verifier runs |
| `storage_read_bytes`, `storage_write_bytes` | measured | measured | measured | sizes of the files read and of the record files written |
| `all_arrived` | measured | measured | measured | the arrival count of the replayed logic run |
| the nine outcome metrics | not_measured | not_measured | not_measured | logic is held fixed and no verdict is produced |

The model library copies the past keys and values on every pass; that cost
is part of every layout. Each block starts with no layout state held, so
the allocated bytes at block start are the weights alone.

### Protocol and classification

- A session is one process and is never resumed. After setup and the
  self-test, an unmeasured soak runs every cell of the first regime until
  the device sentinel is stable or `soak_max_rounds` is reached; then the
  schedule is frozen and the expected duration of the measured blocks is
  printed once.
- A unit is (regime, cycle, sequence). Within a unit the cells run in a
  Latin square, so every cell takes every position; the cell
  `on_demand-twin` is configured exactly like `on_demand` and is the
  same-layout control.
- Before every block a device sentinel and a host sentinel are timed;
  `flags.drift` is set when the range of the device sentinel over its
  median exceeds `analysis.sentinel_range_flag`. A flag marks the session.
  No number is corrected and no block is removed, with or without a flag.
- For a contrast, D(u) is the difference of the two cells' block means in
  unit u; the floor F is the largest absolute difference between the twin
  and `on_demand` over the units. Rule `twin_envelope/0.1.0`:
  `not_classified` with fewer than `analysis.min_units` units, an
  incomplete session or an identity label other than `physical`;
  `outside_noise` when the median of D(u) is not zero, at least
  `analysis.sign_min` of the units share its sign and its size exceeds F;
  `within_noise` otherwise, printed as inside the same-layout floor F, the
  smallest difference this session could have shown. The words "no
  difference" are never printed. F is taken from `on_demand` blocks, so for
  `reuse` and `combined` it can understate the noise.
- The four contrasts marked primary in `analysis.primary` are printed by
  `run` and `compare`; every contrast is in `summary.json`. There are no
  p-values. Sessions are the replicate: run at least three, each in a fresh
  process with its own `--session` index; `compare` lists them one by one
  and never pools them.

### The two regimes

- `asap`: every item is issued when the previous one has completed. It
  answers the work question: block wall time with every scope inside, and
  its split into path and off-path time. There is no queue.
- `paced`: open-loop replay of the logged decision times, scaled so that
  the pilot load equals `pace.target_load`. A dependency event is released
  no later than the first request that needs it. Per request it records the
  queue wait and the latency from release. The release schedule comes from
  a simulated trace; the waits measured against it are measured. In idle
  windows a device may drop to a lower power state, which the summary
  states as a confound.

### The toy backend and the torch backend

| | toy backend | torch backend |
|---|---|---|
| libraries | standard library only | `torch`, `transformers`, `tokenizers`, `safetensors` (the extra `torch`) |
| model | none: a stateful engine on a fake clock | a local model directory, pinned by size and SHA-256 |
| numbers | every cost simulated, from the cost constants of the `toy` block of `configs/physical.json`; byte counts of files and arrival counts measured; two sessions give byte-identical records and summaries | measured on one machine in one session |
| first line of the output and of `summary.md` | `SIMULATED PHYSICAL:` banner | `MEASURED on one machine in one session:` banner |
| where it runs | every platform of the test workflow | only where the optional libraries and a pin are present |

The two banners, in full:

- `SIMULATED PHYSICAL: toy backend on a fake clock; no model and no device ran; every cost is simulated; only byte counts of files and arrival counts are measured; not a project result.`
- `MEASURED on one machine in one session: physical quantities of a frozen scoring workload; logic held fixed; no verdict produced; not reference values and not a project result.`

On the toy backend the twin is identical to `on_demand`, so the floor is
zero and the labels only say how the simulated costs move. Neither backend
gives reference values for a device.

### Commands

```
python -X utf8 -B -m rsi physical pin --model-dir DIR [--out configs/model.local.json] [--dtype float16] [--prepend-token-ids 1,2]
python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy|torch [--device cuda|cpu] [--model-config FILE] [--session N] [--runs-root runs] [--layouts NAME,NAME] [--smoke]
python -X utf8 -B -m rsi physical compare SESSION_DIR [SESSION_DIR ...] [--out DIR] [--config FILE]
python -X utf8 -B -m rsi physical factorial A2_SESSION A3_SESSION --out DIR
```

| command | options | exit codes |
|---|---|---|
| `physical pin` | `--model-dir DIR` (required; a local directory outside the repository); `--out FILE` (default `configs/model.local.json`; inside the repository only `configs/<name>.local.json` or a path under `runs/`); `--dtype` (only `float16`); `--prepend-token-ids` (comma-separated integers, default none) | 0 pin written; 1 refused model directory (a file that is not allowed, a directory inside the repository, a missing required file); 2 usage |
| `physical run` | `--config FILE` (required); `--backend toy\|torch` (required); `--device cuda\|cpu` (torch backend, default `cuda`; ignored by the toy backend); `--model-config FILE` (torch only, default `configs/model.local.json`); `--session N` (default 0); `--runs-root DIR` (default `runs`); `--layouts NAME,NAME` (restrict the cells to these layouts; the twin stays with `on_demand`); `--smoke` (the first 8 requests of every sequence, one cycle of the first regime, no paced blocks) | 0 session complete with identity label `physical`, whatever the layouts cost; 1 `logical_difference`, `nondeterministic_device`, an invalid config, an incomplete session, or an error after measurement began; 2 usage (an existing non-empty session directory, an unknown layout name, a runs root inside the repository that is not under `runs/`); 3 nothing was measured (one of the reason codes below, or a reserved value) |
| `physical compare` | one or more session directories; `--config FILE` (needed when a session ran from a config outside `configs/`); `--out DIR` (writes `compare.json` and `compare.md`) | 0 every session re-derives and has label `physical`; 1 a mismatch, an incomplete session or another label; 2 usage |
| `physical factorial` | two session directories, one per arm, in either order. `--out DIR` writes `factorial.json` and `factorial.md` | 0 paired report written; 1 validation or matching failed; 2 usage |

Reason codes of exit 3: `backend_missing`, `device_unavailable`,
`stack_unsupported`, `clock_too_coarse`, `environment_refused`,
`model_config_missing`, `model_placeholder`, `model_missing`,
`model_changed`, `model_unexpected_file`, `model_refused`,
`model_remote_code`, `device_memory`, `adapter_selftest`,
`workload_ceiling`. A refusal before
the backend has started (a missing pin, missing libraries, no device, model
files that fail their pin) leaves no session directory, so repeating the
command gives the same reason and exit 3. A refusal after the start (a
failed self-test, a workload over a ceiling) is raised before anything is
measured and writes a session directory
whose `session.json` has status `refused`; a new attempt then needs a new
`--session` index.

`--smoke` and `--layouts` mark the session `preregistered: false`. In the
committed trace every `library_change` comes after the eighth request of
its sequence, so a smoke session exercises only `sequence_start` prefetches.

The other entry points answer a physical directory with a pointer to
`physical compare` and exit 2: `replay` on a cell, `validate-manifest` on a
cell manifest, and `summarize` on cells (it needs `--out` to reach that
check). `run-arm --arm B0` and `--arm B1` exit 3.

### Does adding macros change the cost of prefetching?

A2 updates its selector over a fixed menu. A3 also admits checked macros.
Generate one toy session per arm from the repository root. If quick-start
row 14 already generated the A3 session, reuse it and skip the second command.

```
python -X utf8 -B -m rsi physical run --config configs/physical_a2.json --backend toy --session 0
python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy --session 0
python -X utf8 -B -m rsi physical factorial runs/physical/501fdecff7c9-s0 runs/physical/bde490a9fe06-s0 --out runs/physical-factorial
```

Use the same session index, backend, model, software environment and schedule
for the pair. Each arm supplies its own frozen sequence of scoring requests. Within each
arm, B0 loads dependencies on demand and B1 prefetches them. For each
regime, cycle and input sequence $u$, let $t_{a,b,u}$ be the mean of a
timing statistic over the scheduled blocks for arm $a$ and layout $b$.
The interaction, in nanoseconds, is

$$
I_u = (t_{A3,B1,u} - t_{A3,B0,u}) - (t_{A2,B1,u} - t_{A2,B0,u}).
$$

A negative value means prefetching saved more time (or added less time)
on A3's trace than on A2's. The report gives the paired differences and
their median. For each arm it also gives the largest absolute difference
between two runs of B0 as a measure of within-arm variability. If a
scheduled unit lacks a required timing or control, the report marks that
statistic's median unavailable. In the paced regime each arm uses its own
pilot calibration. Requests,
menus and trace lengths can differ between arms. Interpret the interaction
as a timing comparison for this workload pair. The router's decisions were
recorded before scoring, so proof delivery and reasoning ability remain
open questions. The example uses simulated costs.

The same paired calculation reports H2D and D2H tensor payload bytes and
peak allocated device memory in bytes. Transfer counts cover the backend's
explicit copies during each block. The memory statistic averages the
individual block peaks within a layout and unit. CPU sessions report these
three device resource contrasts as unavailable. A missing block reading or
twin leaves that unit's interaction and the overall median unavailable.

### Where a session writes

`<runs root>/physical/<12 hex of the effective config digest>-s<session index>/`:

- `config.json`: the frozen effective config (the committed config, the
  model record, the backend kind and the device class; no path);
- `session.json`: status (`complete`, `incomplete` or `refused`) and
  reason, digests, cells, seeds, overrides, soak, flags, file hashes;
- `schedule.json`: the frozen block order and the pace parameters;
- `host.json`: host, device and model facts, setup times, floors, the
  self-test and the synchronisation check; outside every hash, and the only
  file that holds device facts;
- `logic/`: the regenerated simulated logic run;
- `workload.json`, `workload.text.jsonl`, `tokens.json`,
  `workload.tokens.jsonl`: the text and token workload;
- `chunks.jsonl` and `blocks.jsonl`: one row per chunk and per block;
- per cell (`recompute`, `on_demand`, `on_demand-twin`, `prefetch_deps`):
  `manifest.json`, `choices.jsonl`, `hashes.json`, and `mismatch.jsonl`
  after a mismatch;
- `summary.json` and `summary.md`, with the banner as the first line.

A runs root is `runs/` (git-ignored) or a directory outside the
repository; the device inventory and every measured number stay there. No
file of the repository holds a measured value.

### Installing the optional libraries

The core needs nothing beyond Python. For `--backend torch`, install a
build of torch for your device first, then the extra:

```
python -m pip install -e ".[torch]"
```

The extra names torch 2, transformers 5, tokenizers 0 and safetensors 0,
the major versions the adapter supports; another major version is
refused (`stack_unsupported`). It carries no device build tag. Nothing is
downloaded at run time: the model directory is local, the offline
variables are set before the first import, and the backend refuses to
start when the hub library does not report offline mode. Write the pin
with `physical pin` (or copy `configs/model.example.json` to
`configs/model.local.json` and fill it in).

### Tests of the torch backend

The tests of `tests/test_torch_backend.py` fall into four classes:
`LoaderContract` runs without the optional libraries; `CpuTier` needs
them; `DeviceTier` also needs `RSI_PHYSICAL_DEVICE_TESTS=1` and a device;
`PinnedModelTier` also needs a model pin, `configs/model.local.json` or the
file named by `RSI_PHYSICAL_MODEL_CONFIG`. Its smoke test builds a reduced
config (two sequences, one soak round) and accepts any identity label.
No job of the test workflow installs the optional libraries, so these
tests run only where they are installed, and the device tests only where a
device and a model pin are present as well:

```
RSI_PHYSICAL_DEVICE_TESTS=1 RSI_PHYSICAL_MODEL_CONFIG=<pin file> HF_HUB_OFFLINE=1 python -X utf8 -B -m unittest discover -s tests -t .
```

### Running on a device

- Session on a device:
  `HF_HUB_OFFLINE=1 python -X utf8 -B -m rsi physical run --config configs/physical.json --backend torch --device cuda --model-config configs/model.local.json --session 0`.
  The command prints the expected duration of the measured blocks after
  the soak. Add `--smoke` for a short check.
- Use external power and close other applications that use the device. A
  device that also drives a display shares its memory and time with it.
  Power source, driver version and process priority are written as
  `not_recorded`.
- Run the interpreter from the repository root without `-I`, or install the
  package: with `-I` the working directory is not on the import path.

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

Toy sessions of the physical command (rows 14 and 15; simulated, fake
clock, values for checking a rerun and not results):

- session directory `runs/physical/bde490a9fe06-s<index>`; identity label
  `physical` with 438 requests and 2545 candidates, all four cells
  pass-invariant; 120 admission decisions and 30 empty-menu decisions
  skipped; per sequence 110, 133, 84 and 111 requests; 4 `sequence_start`
  and 4 `library_change` events per pass;
- primary contrasts: `prefetch` `asap` `block_wall_ns` `within_noise`;
  `prefetch` `asap` `event_path_ns` `outside_noise`; `prefetch` `paced`
  `event_latency_ns` `outside_noise`; `reuse` `asap` `block_wall_ns`
  `outside_noise`. These follow from the toy cost constants, with a floor
  of zero, and say nothing about a device;
- `summary.json` and `summary.md` of session 0 and session 1 are
  byte-identical.

The record hashes above do not depend on the physical modules; only the
code digest in a manifest does.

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
- The code never executes model-generated shell and never evaluates fixture
  or log content. It loads no library beyond the standard library, except
  that `physical run --backend torch` imports the optional libraries
  `torch`, `transformers`, `tokenizers`, `safetensors` and
  `huggingface_hub` by fixed name, inside functions of
  `rsi/torch_backend.py` only. The model is pinned by size and SHA-256,
  read from safetensors files only, with remote code disabled and the
  offline switches set; it only scores a fixed menu. The package's own code
  uses no network; the optional libraries contain network clients and are
  not audited here, so only a host or container without network access
  gives a hard guarantee. Only the Lean workflow downloads anything, and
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
  - `subprocess` appears only in `rsi/verifier.py`; an import of `ctypes`
    (either form) appears only in `rsi/verifier.py` (for the Windows job
    object) and in `rsi/hostmem.py`, which may call only
    `GetCurrentProcess` and `K32GetProcessMemoryInfo` to read the memory
    counters of its own process;
  - the optional libraries are imported only in `rsi/torch_backend.py`,
    inside function bodies, and every module of `rsi/` imports with them
    blocked; `rsi/` holds no checkpoint loader call, no text generation,
    no chat template, no hub download helper, no `device_map`, no remote
    code and no URL literal, device transfers happen only in the backend's
    transfer and placement functions, and the physical modules use no
    coarse clock and name neither Lean nor hidden fixture material;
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
  `LICENSE`, `pyproject.toml` (no dependencies; the optional extra `torch`),
  `.gitignore` (ignores `runs/`,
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
  - `backend.py`: the backend interface, reason codes and factory.
  - `executor.py`: the layout executor, one implementation for both
    backends.
  - `toy_backend.py`: the toy engine on a fake clock.
  - `torch_backend.py`: the torch engine, model loader and adapter (the
    only module that imports the optional libraries).
  - `modelpin.py`: the local model pin and its checks.
  - `hostmem.py`: memory counters of the own process.
  - `workload.py`: requests, prompts, tokens and exact selection.
  - `physical.py`: the physical config, schedule, driver and session.
  - `physmetrics.py`: identity, contrasts, required metrics, summary and
    compare.
- `configs/`:
  - `stage1.json`: the frozen configuration shared by A0-A3;
  - `stage1_tight.json`: the same with a 10 ms late grace and a cancel
    91 ms after arrival;
  - `arrivals/stage1_sequences.json`: the frozen arrival manifest, 4
    sequences of 30 arrivals each (every task except the 4 dev tasks);
  - `lean_toolchain.example.json`: a template of the toolchain record for
    stage `pinned_lean`, with placeholders;
  - `physical.json`: the committed config of the physical command
    (workload, cells, schedule, pace, execution, budget, analysis, and the
    cost constants of the toy backend);
  - `physical_a2.json`: the same physical experiment with logic arm A2;
  - `model.example.json`: a template of the local model pin, with
    placeholders.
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
  - the physical layer: `test_backend.py`, `test_executor.py`,
    `test_toy_backend.py`, `test_torch_backend.py`, `test_modelpin.py`,
    `test_hostmem.py`, `test_workload.py`, `test_layout.py`,
    `test_physical_config.py`, `test_physical_schedule.py`,
    `test_physical_records.py`, `test_physical_session.py`,
    `test_physmetrics.py`, `test_cli_physical.py` and
    `test_docs_physical.py`;
  - `test_lean_fixture_check.py` (the helper of the Lean workflow, on a
    synthetic Lake project) and `test_workflows.py` (the two workflow
    files);
  - shared synthetic helpers: `replay_fakes.py`, `d_fakes.py`,
    `physical_fakes.py`, `executor_faults.py`, `torch_doubles.py` and
    `__init__.py`.
- `docs/architecture.md`: the map from requirements to code, with the
  design choices and their reasons, and every item that is not implemented.
- `docs/experiment_contract.json`: the experiment contract (stages, event
  kinds and ordering rules, manifest keys, required metrics, arms, the
  primary contrast, disallowed claims and initial acceptance checks).
- `.github/workflows/tests.yml`: the test workflow, on the triggers `push`,
  `pull_request` and `workflow_dispatch`. It runs the test suite and the
  five stage-1 entry points on the committed fixtures, compares the record
  files of the repeats byte for byte, compares two A3 toy sessions, and
  pairs one with a full A2 toy session. It uploads the simulated factorial
  report and checks that the generators reproduce the committed files. It neither
  installs nor starts Lean, and it installs none of the optional
  libraries.
- `.github/workflows/lean.yml` and `.github/scripts/lean_fixture_check.py`:
  the Lean workflow and its helper (see "The Lean check").

## Questions

Please open a GitHub issue.

## License

MIT; see [LICENSE](LICENSE). The copyright holder is given collectively as
"The rsi-lean authors".
