# rsi-lean

[中文说明](README.zh-CN.md)

This repository is named after the stage that measures GPU execution
(`physical_factorial` in the stage table below); the package and the project
are named `rsi-lean`, and the stage table shows which stages are
implemented.

An offline experiment harness, written in Python. Its core uses the standard
library only; one optional backend of the physical layer, which the frozen
scorer of the live layer also uses, needs third-party libraries (see "The
physical layer"). Mechanically, it does the following:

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
  Lean 4 toolchain and a pinned Mathlib commit, and sends the same check
  files to the persistent checker of the live layer, whose verdicts must
  equal those of the fresh Lean processes. That check covers the reference
  proofs only: no outcome of an arm comes from it.
- A physical command replays one frozen scoring workload, derived from a
  simulated logic trace, under three execution layouts. It checks that the
  logical outputs are bit-identical across layouts and compares physical
  cost against a same-layout control. A toy backend gives simulated costs;
  an optional torch backend scores with a locally pinned model and gives
  measured physical costs on one machine.
- A live command runs the arms A0, A1 and A2 under real deadlines: a frozen
  local model ranks the options of the fixed menu at every decision, and
  two long-lived Lean processes check every submitted plan that passes the
  lexical layer and recheck every accepted one. Before any live block, a
  pilot checks with Lean every check file that the visible menu allows
  (plans that end in the trap are refused by the lexical layer and have
  none), scores every decision point twice, calibrates one time unit and
  predicts each arm's outcomes from these tables; the live outcomes are then
  compared with the prediction. Its numbers are measured on one machine, or
  predicted from tables measured there, and none of them is part of the
  repository.

The arms differ in one factor each:

| arm | what changes |
|---|---|
| A0 | state is reset between tasks |
| A1 | a fixed rule reads the same visible history and the live budget (the time left to the task's grace horizon) |
| A2 | online updates over a fixed action menu |
| A3 | A2's selector, plus macros admitted only after independent checking |

The live command runs new versions of A0, A1 and A2 (see "The live layer");
it does not run A3.

## Status: stages `fixture_fake_clock`, `pinned_lean`, `physical_factorial` and `fixed_library_online`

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
  The workflow then sends the same cases to the persistent checker of stage
  `fixed_library_online` in two passes and fails on any difference from the
  verdicts of the fresh processes. What a run of the workflow showed is on
  the repository's Actions page; the files of this repository state no
  result of a run. See "The Lean check" below.
- The arms of `run-arm` do not use Lean. Their runs use the stage-1 checker
  and the fake clock, so every outcome number stays simulated, and the Lean
  check says nothing about any of them.
- Stage `physical_factorial` has its first half: the physical command
  (`python -m rsi physical`) with a toy backend and a torch backend, the
  three layouts `recompute`, `on_demand` (B0) and `prefetch_deps` (B1), the
  identity rule, the same-layout control and the two regimes. The toy path
  is covered by the tests on every platform of the test workflow. No
  workflow runs the torch path: its tests run only where the optional
  libraries, a device and a model pin are present, and no device result is
  part of the repository. The second half, which crosses layouts with logic arms, is
  not implemented. See "The physical layer".
- Stage `fixed_library_online` is implemented as the command
  `python -m rsi live`: the pilot (the verdict table of every check file
  with gate G1, the score table with gate G2, the calibration and the
  prediction), live blocks of A0, A1 and A2 on a real clock with a frozen
  scorer and two persistent Lean checkers, an audit of every block against
  the verdict table, the replay of a block, and the summary of a complete
  schedule. The test suite covers all of it with fakes and simulated times;
  its local tests that start real Lean or a real device are skipped unless
  the records, a model pin and a device are supplied. The Lean workflow runs
  the persistent checker on the hosted runner (above). No workflow runs the
  scorer, the pilot or a live block, and no number of a live run is part of
  the repository. Not implemented: the device-memory guard, the sentinel
  checks, the drift flag from inside a checker, the census record, and parts
  of the summary (see "Known gaps"). See "The live layer".

Known gaps (the full lists are in [docs/architecture.md](docs/architecture.md),
sections 13, 14 and 16):

- The outcomes of `run-arm` are simulated. Every count, rate, contrast,
  interval and cost of A0-A3 under `run-arm` comes from the fake clock and
  the stage-1 checker (label `sim_check`). No arm of `run-arm` runs under
  Lean: the stage-1 config loader accepts only stage `fixture_fake_clock`,
  and `LeanVerifier` refuses macro steps, so no macro of A3 is checked by
  Lean either. The live command runs A0-A2 under Lean and does not run A3.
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
- The POSIX behaviour of the limits that `LeanVerifier` and the persistent
  checkers set is exercised with Lean only by the Lean workflow. On POSIX
  the limits are rlimits, set in the child process before Lean starts. The
  test suite checks their values and, on POSIX, that their names exist.
  Without a toolchain record it starts no Lean process; on Linux and on
  Windows, 4 tests start the persistent checker's own process code with a
  stand-in for Lean (the Python interpreter running a short script that
  answers in the checker's line protocol) under the checker's limits. So a
  Lean process runs under these limits only in the Lean workflow, on Linux.
  No workflow starts Lean on macOS, or on Windows, where the limits are
  those of a job object.
- The Lean workflow does not pin everything it downloads. The installer
  script is pinned by commit and SHA-256, the toolchain by name and Mathlib
  by commit; but the script downloads the elan release that is the latest
  when it runs, and neither the toolchain archive nor Mathlib's build cache
  is compared with a digest. The toolchain record in the workflow's report
  says what a run used.
- The files of this repository state no result of a workflow run. What the
  test workflow and the Lean workflow showed for a commit is on the
  repository's Actions page.
- The physical layer runs its first half only. The second half adds the
  crossing of layouts with the logic arms A2 and A3, deadlines and delivery
  evaluated from measured latency, a closed loop in which the model's
  choice drives a router, Lean in the loop, layouts that change shapes, and
  kernel-level busy time and energy. No measured value is committed. The
  first half cannot show a delivery or outcome effect of a layout, any
  change in ability, or a cost that holds beyond one machine, one model and
  one trace; with `--smoke` it never exercises the `library_change`
  prefetch.
- The live layer has no device-memory guard (the config key
  `guards.device_headroom_bytes` is read by no code), no sentinel check
  (`sentinels.json` is written with an empty list), no drift flag from
  inside a checker, and no census record (`census.json` holds only the
  block's status and flags: the counts that the guard reads are not
  written, and no CPU or GPU clocks are recorded at the start and end of a
  block).
- The live summary reports, per arm and split, the arrivals, the timely
  deliveries and (in `summary.json` only) the count of each outcome kind;
  per contrast, the confirmed, queue-caused, timing-decided and
  prediction-failure keys; the A/A floor; the fixed-history diagnosis; and
  the learner flag. It does not report the cluster-bootstrap intervals, the
  per-arm resource vectors, the distributions of c_t - a_t, the timely
  deliveries per hour, the delivery curves, the counts of score-table and
  verdict-table matches, live against predicted per key, the
  required-metrics table or the per-decision A2 counts, and
  `decisions.jsonl` does not log A2's (alpha, beta) per option. Two of its
  wording lines speak of a sequence interval and of a delivery curve, which
  it does not print, and its "Not claimed" list does not repeat the four
  disallowed claims of the experiment contract.
- Any difference between the arms on these fixtures is largely predictable
  from the tables: every check file that an arm can submit is checked in
  the pilot, the scorer's ranks are in the score table, and the prediction
  runs the same core on both tables. The summary says that live runs add
  timing, queues and resources and no new verdicts, that the scorer's
  choices are its frozen order, and that any A2 - A1 difference is use of
  failure history, and it classifies every live difference against the
  prediction.
- No held-out family has a macro route (see the item on transfer probes
  above), so these fixtures cannot carry stage `verified_library_growth`:
  its primary contrast A3 - A2 on held-out could register no macro use. A
  fixture extension with held-out macro routes comes first.
- The persistent checkers enforce the per-request limits of the session
  record (`request_timeout_ns`, `request_cpu_ns`). The budget rule also
  derives a wall backstop, max(`verification.backstop.floor_ns`, 10u), and
  a CPU cap of 4 backstops; every block manifest records both under
  `resource_budget`, but no code compares them with the session record. The
  committed example record holds the floor and 4 times it.
- On a platform without `/proc` and without the Windows calls (macOS), the
  host guard counts no Lean process and reads no free memory, so it lets
  every block start, and the per-request CPU cap of a persistent checker is
  not checked; the wall backstop and the reply cap still apply.
- `live` accepts any runs root, also one inside the repository; the
  physical command refuses a runs root inside the repository that is not
  under `runs/`. Use `runs/` (git-ignored) or a directory outside the
  repository.
- `live table` has no resume and no probe of the parallelism: an
  interrupted table starts again from the beginning, and `--parallel` is
  taken as given. `live calibrate` writes the calibration even when a
  calibration block is flagged, incomplete or crashed (unless the
  calibration blocks produced no scorer sample or no checker sample), and
  then exits 1.

## Requirements

Python 3.10 or newer. The core, every stage-1 command and the toy backend
of the physical command need nothing to be installed, and nothing is
downloaded by the package. Only three paths need more: the Lean check needs
elan, the pinned Lean toolchain, and Mathlib with its build cache, which the
Lean workflow downloads (see "The Lean check");
`physical run --backend torch` needs the optional libraries of the extra
`torch` and a local model directory (see "Installing the optional libraries");
and the live command needs both: `live table`, `live calibrate` and
`live run` start Lean and need a toolchain record and a session record,
and `live wtable`, `live calibrate` and `live run` start the scorer and
need the extra `torch`, a model pin and a device (see "The live layer").
`live predict`, `live audit` and `live summarize` need neither. Run every
command from the repository root.

The test workflow, `.github/workflows/tests.yml`, runs CPython 3.12 on
Linux, macOS and Windows, and CPython 3.10 on Linux. The Lean workflow runs
on Linux. No workflow runs the live command.

`-X utf8` makes file I/O use UTF-8 on every platform. `-B` keeps
`__pycache__` out of the checkout.

## Quick start

The time column gives the order of magnitude of the wall-clock time of one
run; it varies by machine and Python version.

| # | command | time (order of magnitude; varies by machine) | what it does |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | minutes | 898 tests; prints `OK (skipped=28)`. The skips are the live Lean test, which needs a toolchain record (see "The toolchain record"); one platform-specific process-limit test (the POSIX rlimit test on Windows, the Windows job-object test elsewhere); the optional deny-list check, which runs only when `RSI_LEAN_DENY_FILE` is set (see "Safety"); 18 tests of the torch backend, which need the optional libraries, and some of them `RSI_PHYSICAL_DEVICE_TESTS=1`, a device and a model pin (see "Tests of the torch backend"); and the 7 local tests of the live layer in `tests/test_live_local.py`: 6 need `RSI_LEAN_TOOLCHAIN_FILE` and `RSI_LEAN_SESSION_FILE`, and 1 needs `RSI_PHYSICAL_DEVICE_TESTS=1`, `RSI_PHYSICAL_MODEL_CONFIG`, the optional libraries and a device (see "The live layer"). Where the account cannot create symbolic links, one test of the model pin is skipped too, and the suite prints `OK (skipped=29)`. On macOS the 4 tests that start the persistent checker's process code with a stand-in for Lean are skipped too, and the suite prints `OK (skipped=32)`. With a usable toolchain record the live test starts two Lean processes, and the suite prints one skip fewer; with a session record as well, the 6 local Lean tests start up to two persistent checkers at a time and, for one plan, two fresh Lean processes, and the suite prints 7 skips fewer. |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | seconds | 8 runs: A0-A3, two repeats each. It compares the record hashes of repeat 0 and repeat 1 for every arm. |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | seconds | The same with the second seed set. |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | under a second | Rebuilds the run from its logs, checks invariants I1-I12 and recomputes the hashes. |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | under a second | Recomputes every digest in the manifest from the files on disk. |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | under a second | Writes `summary.json` and `summary.md`. |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | under a second | The same for the runs with seed set `alt`. |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | under a second | Checks one artifact with the stage-1 checker. Exit 0 (accept). |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | under a second | Exit 1: reject `forbidden_axiom`. |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | under a second | Without a toolchain record: exit 3, `toolchain_missing`, and no process is started. With `RSI_LEAN_TOOLCHAIN_FILE` naming a usable record, the command starts two Lean processes, each of which imports Mathlib, and exits 0 with the labels `lean_kernel` and `lean_recheck` and `"simulated": false` (see "The toolchain record"). |
| 11 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm A3 --repeat 2 --runs-root runs/crash-demo --crash-after validation_finished:3` | seconds | Crashes repeat 0 after the third `validation_finished` event, then resumes it and compares it with repeat 1. The resumed run's `host.json` has status `resumed`. |
| 12 | `python -X utf8 -B -m rsi run-arm --config configs/stage1_tight.json --arm all --seed-set fixed --repeat 2 --runs-root runs/tight` | seconds | The tight configuration (see the notes): 8 runs, with repeats compared as in row 2. |
| 13 | `python -X utf8 -B -m rsi summarize runs/tight/A0-fixed-de58d2278d4f-r0 runs/tight/A1-fixed-de58d2278d4f-r0 runs/tight/A2-fixed-de58d2278d4f-r0 runs/tight/A3-fixed-de58d2278d4f-r0 --out runs/summary-tight` | under a second | Writes the summary of the tight runs. |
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

## The seven entry points (`python -m rsi`)

| command | arguments | exit codes |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 valid; 1 problems listed |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 accept; 1 reject or infra_error, or an unreadable or invalid config; 2 unreadable artifact, an unknown `--seed-set` (sim verifier), or a `--snapshot` run directory without `library.jsonl` or without any library record of the `--seq` sequence; 3 `--verifier lean` without a usable toolchain record (see "The toolchain record") |
| `replay` | `<run_dir>` | 0 invariants hold and hashes match; 1 otherwise |
| `run-arm` | `--config FILE --arm A0\|A1\|A2\|A3\|all [--seed-set fixed\|alt] [--repeat N] [--runs-root DIR] [--crash-after TYPE:N] [--layout on_demand\|prefetch_deps]` | 0 runs written and repeats identical; 1 mismatch (the first differing record is printed), or an unreadable or invalid config; 3 reserved arm (A4, B0, B1, M0, M1) |
| `summarize` | `<run_dir>... --out DIR` | 0 summary written; 1 refused: two runs of one arm, a reserved arm, or manifests that differ outside the factor fields (arm, run id) |
| `physical` | `pin`, `run` or `compare`, with the options of "Commands" under "The physical layer" | `pin`: 0 written; 1 refused model directory. `run`: 0 complete with label `physical`; 1 a logical difference, an incomplete session or an invalid config; 3 nothing measured. `compare`: 0 confirmed; 1 a problem. 2 usage for all three |
| `live` | `table`, `wtable`, `calibrate`, `predict`, `run`, `audit` or `summarize`, with the options of "Commands" under "The live layer" | 0 done and its gate passed; 1 a gate failed, a block flagged or a check that disagrees, or missing pilot files; 2 usage; 3 Lean, the session record, the scorer, a guard or the environment unavailable, or a reserved arm, and the refused step starts nothing (each subcommand in detail under "The live layer") |

B0 and B1 are layout labels of the `physical` command, not values of
`run-arm --arm`. `replay`, `validate-manifest` and `summarize` answer a
directory of the physical command with a pointer to `physical compare` and
exit 2. `run-arm` answers a config of stage `fixed_library_online`, and
`validate-manifest` and `summarize` a manifest of that stage, with a pointer
to `python -m rsi live` and exit 2; `replay` replays a live block (see "The
live layer").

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
[docs/experiment_contract.json](docs/experiment_contract.json). Stages
`fixture_fake_clock` and `fixed_library_online` are implemented,
`pinned_lean` for the fixtures' reference proofs only, `physical_factorial`
in its first half, and the others are extension points.

| stage | state in this repository |
|---|---|
| `fixture_fake_clock` | Implemented. All outcomes are simulated. |
| `pinned_lean` | Implemented for the fixtures' reference proofs only. The Lean workflow compiles all 34 hidden reference files under the pinned toolchain and sends the 28 references that an arm can reproduce, and the `native_decide` trap, through `LeanVerifier`; `verify --verifier lean` checks one artifact when a toolchain record is supplied. No arm of `run-arm` runs under Lean: `configs/stage1.json` and `configs/stage1_tight.json` keep `lean.enabled: false`, the stage-1 config loader rejects this stage, and `LeanVerifier` refuses macro steps. So every outcome number of `run-arm` stays simulated. |
| `fixed_library_online` | Implemented as `python -m rsi live`: the pilot (verdict table with gate G1, score table with gate G2, calibration, prediction), live blocks of A0, A1 and A2 under real deadlines with a frozen scorer and two persistent Lean checkers, audit, replay and summary. Its numbers are measured on one machine or predicted from measured tables, and none is committed. Not implemented: the device-memory guard, the sentinel checks, the drift flag from inside a checker, the census record and parts of the summary. A3 and A4 exit 3. See "The live layer". |
| `verified_library_growth` | Not implemented with real verification. A3 exists only on the fake clock, and `live run --arms A3` exits 3. These fixtures cannot carry this stage: no held-out family has a macro route. |
| `physical_factorial` | First half implemented: `physical run` executes one frozen scoring workload under the layouts `recompute`, `on_demand` (label B0) and `prefetch_deps` (label B1), checks bit identity, and classifies each contrast against a same-layout control, on the toy backend (simulated) or the torch backend (measured on one machine). Not run: the crossing of layouts with logic arms, deadlines and delivery under a layout, a closed loop, and Lean in the loop. B0 and B1 are not values of `run-arm --arm` (exit 3). |
| `meta_rule_comparison` | Not implemented. M0/M1 are reserved. |

Arm A4 (macro use masked, or selection frozen) and the online
held-out-feedback layer are also extension points. Arm A4 and the
held-out-feedback layer raise `NotImplementedError`, and the command line
returns exit code 3 for them. The physical layer is not a config stage:
`configs/stage1.json` and every stage-1 command keep stage
`fixture_fake_clock`, and `configs/physical.json` is read only by the
physical command. `configs/stage3.json` is the config of stage
`fixed_library_online`; the live command and the persistent-checker step of
the Lean workflow read it. `run-arm` refuses it with a pointer to
`python -m rsi live` (exit 2), and `verify --config` and
`validate-manifest --config` reject it as an invalid config (exit 1).

## The Lean check (stage `pinned_lean`)

The Lean workflow, `.github/workflows/lean.yml`, checks the fixtures'
reference proofs with a Lean 4 toolchain, and sends the same check files to
the persistent checker of the live layer. It runs when it is dispatched by
hand, and on every push that changes `fixtures/`, `rsi/`,
`.github/scripts/`, `configs/stage3.json`,
`configs/lean_session.example.json` or the workflow file. Its one job,
`lean`, runs on `ubuntu-latest` with a time limit of 240 minutes:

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
   (`outside_base_menu`). The step also writes the toolchain record to the
   runner's temporary directory, outside the checkout and outside the
   report directory.
5. Direct compile. Every `fixtures/hidden/<task_id>/Solution.lean`, all 34,
   is compiled as it stands with `lake env lean`, two files at a time. A
   file passes only when Lean exits with status 0 and prints nothing, so a
   warning fails the step as an error does. This step is the only one that
   reaches the 6 references of the `not_sent` list. It also runs after a
   failure of step 4.
6. Persistent checker (`lean_fixture_check.py session`). The 29 cases of
   step 4, stamped with the session environment fingerprint, go to
   `LeanSessionChecker`, the persistent checker of stage
   `fixed_library_online` (see "The live layer"), in two passes: a new
   process in task order, then another new process in an order shuffled
   with the schedule seed of `configs/stage3.json`. The checkers admit only
   the 284 check files that the grammar of `configs/stage3.json` enumerates
   (the hash allowlist), and their limits come from
   `configs/lean_session.example.json`. For every case both passes must
   report the verdict, the reason, the check file's SHA-256, the axioms of
   an accept and the SHA-256 of Lean's message lines that the fresh
   processes of step 4 reported (for an accept, both fresh processes); the
   trap is refused before anything is sent, as in step 4. A difference, a
   checker that does not become ready or is restarted after a limit, and a
   change of the files on disk fail the step. It runs whenever step 4 has
   run, also after a failure of step 4 or step 5, and fails without the
   report or the record of step 4.
7. It uploads the report directory as the artifact `lean-report` and checks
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
- In step 6, a case on which a persistent pass differs is a line marked
  `DIFFERS`, followed by the fields that differ and by the persistent
  checker's messages, and the step exits 1 after the last case. For a
  checker that does not become ready, for every checker process that was
  replaced, and for every process of a pass that has an `infra_error` case,
  the helper prints the end of what the process wrote to stderr; when a
  checker does not become ready, the step exits 1 after the report is
  written. Exit 2 is a missing or unusable report, toolchain
  record or session record, or a record that is not the toolchain of step
  4; nothing is sent then. Exit 3 means that the Lean executable was not
  found.

What the check does not cover:

- The outcomes of any arm. The workflow runs no arm: every outcome number
  of `run-arm` stays simulated, and no live block runs there.
- The persistent checker on plans other than the 28 references and the
  trap. `live table` sends all 284 check files to it, wherever someone runs
  that command.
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
checkout. The `check` command is 56 Lean passes, each of which imports
Mathlib; add `--only` for a few cases.
The `session` command starts two persistent checkers, each of which imports
Mathlib once and then checks the cases one after another.

Linux and macOS:

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ../lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
(cd ../lean-project && lake update && lake exe cache get && lake build RsiLean)
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ../lean-project --lean "$(cd ../lean-project && elan which lean)" --report ../lean-report --timeout-s 300 --memory-bytes 17179869184 --write-toolchain ../lean-toolchain.json
python -X utf8 -B .github/scripts/lean_fixture_check.py session --report ../lean-report --toolchain-record ../lean-toolchain.json --session-record configs/lean_session.example.json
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
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ..\lean-project --lean $lean --report ..\lean-report --timeout-s 300 --memory-bytes 17179869184 --write-toolchain ..\lean-toolchain.json
python -X utf8 -B .github/scripts/lean_fixture_check.py session --report ..\lean-report --toolchain-record ..\lean-toolchain.json --session-record configs\lean_session.example.json
```

The Lean workflow runs these steps on Linux. No workflow runs them on macOS
or on Windows (see "Known gaps").

To compile one hidden file directly, as step 5 does for all 34, run
`lake env lean <checkout>/fixtures/hidden/tr_ring_01/Solution.lean` in the
project directory, with the path of the checkout in place of `<checkout>`.
The file compiles when the command prints nothing and exits with status 0.

The helper starts no process itself: `LeanVerifier` and
`LeanSessionChecker` start Lean, and the `lake` and `elan` commands above
are yours to run. Its three subcommands:

| subcommand | options | exit codes |
|---|---|---|
| `prepare` | `--out DIR --toolchain NAME --mathlib-rev REV` | 0 project written; 2 refused: `--out` lies inside the checkout or is not new or empty, or a value is not a toolchain name or a revision name |
| `check` | `--project DIR --lean FILE --report DIR [--lean-path LIST] [--only TASK[,TASK...]] [--write-toolchain FILE] [--max-heartbeats N] [--timeout-s N] [--memory-bytes N] [--output-bytes N]` | 0 every selected case came out as expected; 1 a case came out differently; 2 usage or configuration error, and nothing is sent; 3 the Lean executable is not available |
| `session` | `--report DIR --toolchain-record FILE --session-record FILE` | 0 both persistent passes agree with the fresh processes on every case; 1 a case differs, a checker does not become ready or is restarted after a limit, or the files on disk change during the passes; 2 usage or configuration error (a missing or unusable report, toolchain record or session record, a record that is not the toolchain of the report, files on disk that differ from the record, a report without the cases of this checkout), and nothing is sent; 3 the Lean executable is not available |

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
  section); `session` reads it.
- `--timeout-s N` (default 60), `--memory-bytes N` (default 4294967296) and
  `--output-bytes N` (default 1048576) are the limits of each Lean process,
  and `--max-heartbeats N` (default 200000) is Lean's `maxHeartbeats`. The
  workflow passes `--timeout-s 300 --memory-bytes 17179869184`: on POSIX the
  memory limit caps the address space, into which Lean maps the `.olean`
  files it imports.

`check` writes `lean_report.json` into the report directory: the verdict of
every case, the SHA-256 of the message lines of every Lean process, the
tasks that were not sent, the toolchain record without local paths, and the
wall time of every Lean pass. The check files of each case are kept under
`work/` in the same directory. What Lean itself wrote is printed for a case
that came out differently, to the terminal only.

`session` writes `session_report.json` into the same directory: both sides
of every case, the session limits, and the readiness and close facts of
each checker process, without paths. When a checker does not start, the
file is still written, with `complete` false, the pass and the reason under
`failed_start`, and the sides of the passes that ran. Each checker's working
directory, which holds only its script (the check files reach it on standard
input), is kept under `work/session-p1` and `work/session-p2`. Printed to
the terminal only: the persistent checker's messages for a case that
differs, one line of readiness facts for each checker that became ready,
and the end of a checker process's stderr in the cases named above.

### The toolchain record

`LeanVerifier` and the persistent checkers start Lean only with a toolchain
record: the path and the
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
on disk (in PowerShell: `$env:RSI_LEAN_TOOLCHAIN_FILE = '<file>'`). Four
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
- The live commands `live table`, `live calibrate` and `live run`. They read
  only the variable, never a config key, and also need
  `RSI_LEAN_SESSION_FILE`; without both, with a record or a session record
  that the loaders refuse, or with an executable that is absent or differs
  from the record, they exit 3 and start nothing (see "The live layer").
- The local Lean tests of the live layer (`tests/test_live_local.py`,
  `LeanSessionLocalTests`). They run only when both variables name
  existing files, and are skipped otherwise.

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
  and produces no outcome. The live command uses a frozen model as the
  scorer of the fixed menu, and its outcomes are measured, not simulated
  (see "The live layer").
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

## The physical layer (stage `physical_factorial`, first half)

The entry point `python -m rsi physical` runs one frozen scoring workload
under several execution layouts and compares their physical cost. The logic
is held fixed: no arm runs, no verdict is produced, and no number of this
layer says anything about reasoning ability.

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
```

| command | options | exit codes |
|---|---|---|
| `physical pin` | `--model-dir DIR` (required; a local directory outside the repository); `--out FILE` (default `configs/model.local.json`; inside the repository only `configs/<name>.local.json` or a path under `runs/`); `--dtype` (only `float16`); `--prepend-token-ids` (comma-separated integers, default none) | 0 pin written; 1 refused model directory (a file that is not allowed, a directory inside the repository, a missing required file); 2 usage |
| `physical run` | `--config FILE` (required); `--backend toy\|torch` (required); `--device cuda\|cpu` (torch backend, default `cuda`; ignored by the toy backend); `--model-config FILE` (torch only, default `configs/model.local.json`); `--session N` (default 0); `--runs-root DIR` (default `runs`); `--layouts NAME,NAME` (restrict the cells to these layouts; the twin stays with `on_demand`); `--smoke` (the first 8 requests of every sequence, one cycle of the first regime, no paced blocks) | 0 session complete with identity label `physical`, whatever the layouts cost; 1 `logical_difference`, `nondeterministic_device`, an invalid config, an incomplete session, or an error after measurement began; 2 usage (an existing non-empty session directory, an unknown layout name, a runs root inside the repository that is not under `runs/`); 3 nothing was measured (one of the reason codes below, or a reserved value) |
| `physical compare` | one or more session directories; `--config FILE` (needed when a session ran from a config outside `configs/`); `--out DIR` (writes `compare.json` and `compare.md`) | 0 every session re-derives and has label `physical`; 1 a mismatch, an incomplete session or another label; 2 usage |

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

## The live layer (stage `fixed_library_online`)

The entry point `python -m rsi live` runs the arms A0, A1 and A2 on a real
clock. A frozen local model ranks the options of the fixed menu at every
decision, and two long-lived Lean processes check the arms' plans under real
deadlines. Its numbers are measured on one machine, or predicted from tables
measured on that machine; they stay under the runs root and never enter the
repository.

### The question and what is not claimed

With a frozen model scoring the fixed menu and Lean checking, under real
deadlines, every submitted plan that passes the lexical layer, how many
arrivals does each of A0, A1 and A2 deliver on time with an independent
check, and does any pair of arms differ on these fixtures? The layer also
answers whether the persistent checker can serve as the verifier (gate G1),
and it measures how far live outcomes agree with a prediction computed from
the pilot's tables.

`live run` prints this banner first, and every live summary (`summary.md`)
starts with it:

`MEASURED on one machine: live arms with a frozen scorer and Lean checks under real deadlines; every check file was checked in the pilot, so live runs add timing, not new verdicts; not a result beyond these fixtures, this model and this machine.`

Every live summary (`summary.md`) ends with this "Not claimed" list, which
`summary.json` holds under `not_claimed`:

- `no verified recursive improvement, cross-family transfer or change of the scorer's ability is claimed`
- `no learner gain is claimed where a fixed rule over the same visible history gives the same choices`
- `nothing is claimed beyond these fixtures, this model, this machine and this budget`

Its wording lines say that every check file was checked in the pilot, so
live runs add real timing, queues and resources and no new verdicts; that
the scorer's choices are its frozen order, not task-conditioned skill; that
`Any A2 - A1 difference is read as use of failure history, never as a learner gain; the fixed-history diagnosis says whether a fixed rule over the same counts reproduces A2's greedy choices, and the learner flag repeats it only when at least 3 merged clusters are informative.`;
and that with at most 2 informative merged clusters no interval supports a
statement beyond these fixtures.

### The frozen scorer

- One local model, pinned as for the physical layer (`physical pin`, then
  `--model-config`), runs on the torch backend with the layout `on_demand`
  and the execution settings of `configs/physical.json`. It only scores; it
  generates nothing. No committed file names a model; a block records only
  the digest of the model record.
- At a decision point the scorer receives the same request in every arm:
  every option that the grammar and the binder allow there, in menu order,
  before any exclusion. The prompt `menu-score/0.2.0` holds the menu
  preamble, an empty library, the visible statement with its declarations,
  the state kind and, after the first step, the steps so chosen; it holds
  no task id, split, family, source, history, feedback, Lean message,
  clock, queue or budget. Each option is scored alone by its mean token
  log-probability (`mean_token_logprob/0.1.0`), with exact fractions over
  the 32-bit patterns; ties go to the lower menu position.
- The scorer only ranks. The arms use its rank as the first tie-break, and
  Lean still receives only fixed-menu renderings: the chosen steps are
  rendered by the action menu, never by the model, and a checker refuses
  every check file that is not on its hash allowlist.
- The score table (`live wtable`, gate G2) holds every decision point twice.
  Every live score is compared with it (`table_match`); a mismatch flags
  the block `nondeterministic_device`. `live calibrate` and `live run`
  refuse a score table made with another model (exit 3).

### Plans and the attempt engine

- The grammar `menu-grammar/0.1.0` of `configs/stage3.json` follows the
  menu's action kinds: in state `open` a close, an intro or the trap; after
  an intro a step; after a step a conclude, a close or the trap; at most 3
  steps. With the deterministic binder this gives 332 plans over the 34
  tasks; 48 of them end in the trap, which the lexical layer refuses, so
  284 distinct check files remain, and the score table has 62 decision
  points, 48 of them with more than one option. These counts follow from
  the committed fixtures, menu and grammar alone.
- An attempt takes one decision at a time, and a terminal choice submits
  the whole plan. An attempt holds the prover slot (scorer and router) from
  its first decision to its submission or stop; a task's next attempt joins
  the back of the queue, as in stage 1. At most 6 attempts per task and 4
  decisions per attempt.
- Within one task the engine remembers, for every arm alike, each (state
  kind, action) whose step a checker blamed (`tried_failed`), and it drops a
  non-terminal option after which no plan can be finished within the step
  limit (`dead_end`); these are not router features. With no option left an
  attempt stops (`safe_fallback_stop` when the budget filter removed an
  option, `no_eligible` otherwise).

### The arms A0, A1 and A2

The live arms are new policy versions; the stage-1 classes and the stage-1
reference hashes do not depend on them. All three see the same context at a
decision: the options left after the grammar, the binder and the engine's
memory; the scorer's ranks and exact means; the per-option estimates and the
expected queue wait; and the feedback rows of train-phase tasks that are
visible at the decision, with the decisions they name and the step that each
checker reject blamed.

| arm | policy | reads | chooses and updates |
|---|---|---|---|
| A0 | `reset/0.2.0` | the task's visible view, the scorer's rank and the engine's memory; no history and no budget filter | the top option by the scorer's rank, probability 1; updates nothing |
| A1 | `fixed-live/0.2.0` | the same rows as A2; its rule counts the visible plans accepted in time that used an option at the same (bucket, state kind) | the largest count, ties by the scorer's rank, `prior_rank` and action id, after the budget filter, probability 1; updates nothing |
| A2 | `online-fixed-menu/0.2.0` | the same rows | the largest posterior mean of a Beta-Bernoulli per (bucket, state kind, action) with prior (1, 1), ties as A1, after the budget filter; exploration `1/10` in the train phase, none in the eval phase, with a seeded draw that does not depend on timing; updates from each train-phase row once (reward 1: a success for every decision of the attempt; reward 0: a failure for the decision whose step the checker blamed), freezes at the first eval decision, and starts empty in every block |

- The reward rule `judged_reward/0.1.0`: 1 for a plan accepted by both
  checkers in time; 0 for a checker reject, a refusal before any check
  included; no reward for a late accept, `timed_out`, a stop in the middle
  of a plan (`inapplicable`), `cancelled`, `infra_error`, `pending` and
  `not_attempted`.
- The budget filter `estimate_plus_queue_vs_grace/0.2.0` excludes an option
  whose estimate plus the expected queue wait exceeds the time left to the
  grace horizon. With grace = 2.5 D it acts essentially after the deadline,
  so A1 - A0 is a history contrast plus post-deadline stopping, not a
  live-state contrast.
- `live run --arms` accepts A0, A1 and A2; A3, A4, B0, B1, M0 and M1 exit 3.

### The two persistent checkers and "independently checked"

- Checker A checks every submitted plan that passes the lexical layer; an
  attempt that stops before a terminal choice submits nothing. Checker B, a
  separate process, receives only the plans that A accepted and checks the
  identical bytes again. Both are `rsi.verifier.LeanSessionChecker`: one
  long-lived Lean process each, started fresh for every block, which
  imports the fixture modules (`Mathlib` and `RsiLean.Common`) once, then
  elaborates one check file per request in a fresh command state, replays
  the new constants through the kernel, and returns Lean's messages in the
  form that `lean --json` prints.
  The verdict comes from the judge of the fresh-process verifier
  (`LeanVerifier._judge`); an accept also needs the kernel replay `ok` and
  the same axioms before and after it (`infra_error` `replay_disagrees`
  otherwise). [SECURITY.md](SECURITY.md) describes the process, its
  protocol and its limits.
- Before anything is sent, a request passes the precheck of `LeanVerifier`
  with the session environment fingerprint and the answer-reuse rule, and
  its check file must be on the hash allowlist: the SHA-256 of one of the
  check files of the verdict table, for the same task (`not_allowlisted`
  otherwise). A plan that ends in the trap is refused before any check,
  with reason `forbidden_token` as the lexical layer gives it, and no
  process takes part.
- Rule `first_error_step/0.2.0` names the step a reject is charged to: an
  error inside a step's lines, or an `unsolved goals` at a `by` inside a
  step, goes to that step; an `unsolved goals` at the theorem's `by` goes
  to the last top-level step; any other error outside every step becomes
  `infra_error` `lean_error`.
- Every live verdict is compared at once with the verdict-table row of the
  same check file (verdict, reason and failing step). A difference is
  `infra_error` `table_disagrees` and flags the block, as does a B verdict
  that differs from A's (`recheck_disagrees`).
- An arrival counts as timely and independently checked (y = 1) exactly when
  A accepted, B accepted the identical bytes, B's response is stamped at or
  before the deadline, and the verdict table's fresh-process verdict of
  those bytes is accept (two fresh processes, labels `lean_kernel` and
  `lean_recheck`). Here "independently" means that B is a separate process
  of the same pinned checker that took no part in generation and received
  only final plans; it is not a different implementation. Certificates
  carry the labels `lean_session` and `lean_session_recheck` and
  `"simulated": false`.

### The pilot: gates G1 and G2

- `live table` builds the verdict table of all 284 check files: a persistent
  pass in a new process in sorted order; a second persistent pass in
  another new process, in an order shuffled with the schedule seed; the
  fresh side, `LeanVerifier.verify` itself on every file, with two fresh
  processes for an accept, up to `--parallel` at a time; and an overlap
  probe, in which two new checkers run the accepted files alone and then at
  the same time (the median service at the same time over the median
  service alone is the factor that the prediction applies while both
  checkers are busy). Gate G1 passes when, for every check file, both
  persistent passes and the fresh processes agree in verdict, reason,
  axioms, failing step and message digest, and every task's files report
  one target type hash. If G1 fails, the persistent checker cannot be the
  verifier, and the pipeline stops before calibration; no later command
  reads `g1.json`, so stopping is up to you.
- `live wtable` scores every decision point in two passes with one model.
  Gate G2 passes when both passes give identical bit digests at every
  point. A second model (`--role secondary`) enters only the prediction.

### The budget

- One parameter is free: the deadline D = 4u (`budget_rule.deadline_units`).
  The unit u is measured by `live calibrate`: the median scorer latency per
  decision plus the median checker-A service per check, over three
  calibration blocks of the 15 train and dev tasks (rule
  `unit_rule/0.1.0`); held-out and diag tasks never enter. A calibration
  block runs A0's rule on these tasks, each once in catalog order, spaced
  12 u0 apart, where u0 is the median latency of the score table plus the
  median persistent service of the train and dev check files.
  Leave-one-task-out values of u are reported, not used.
- Everything else follows from u and the committed rules. Every time of the
  stage-1 timeline (arrival offsets, late grace, phase gap, run horizon) is
  multiplied by D over the stage-1 deadline of 80 ms, so the grace is 2.5 D
  and the run horizon 12.5 D after the last deadline; a block spans between
  123.5 D and 134.75 D from its first arrival to the run horizon, depending
  on the sequence. The per-option estimates (`estimate_rule/0.1.0`) come
  from the calibration and from the persistent service times of the train
  and dev check files, and no verdict enters them. Fixed values: 6 attempts
  per task, 4 decisions per attempt, no cancel, an admission queue of 1000,
  one slot each for the scorer, A and B, and the watermark lag of 20 ms
  (`watermark/0.1.0`: a timed event is processed only after every completion
  stamped before it has been drained).
- The rule `budget_rule/0.2.0` fixes the budget before any registered block:
  `live predict` needs the calibration that `live calibrate` wrote (it
  derives the estimates itself), `live run` needs the calibration and
  `estimates.json`, and every block manifest carries the calibration's
  digest. Calibrating again under the same stage-3 root changes that
  digest, and `live summarize` refuses a schedule whose blocks mix
  calibrations.

### The prediction and how live outcomes are compared with it

- `live predict` runs the same live core on a virtual clock, with the
  verdict table and the score table as its workers: no Lean, no model and
  no device. For each of 200 draws (`prediction.draws`; `--draws N` sets
  another number) it draws a checker factor and a scorer factor, each
  uniform on [4/5, 3/2], samples each check's service from the persistent
  samples of its file in the verdict table (times the overlap factor while
  the other checker is busy) and each scorer latency from the calibration
  samples, and derives the router seed. The cells are the deadlines 2u, 3u,
  4u, 6u and 8u, and 4u with every diag arrival removed. The arms are A0,
  A1 and A2; the controls A0-static (A0 with the scorer's order averaged
  over the train and dev points), A0-prior (A0 with the menu's
  `prior_rank`) and A1 counting late accepts as successes; and the 12
  variants of A2 (late accept null, 0 or 1; reject credit to the blamed
  step or to every decision; eval exploration 0 or 1/10). A second model,
  when its score table exists, runs the three arms only. For the primary
  model that is 200 x 6 x 18 virtual blocks of each of the 4 sequences.
- It writes `prediction.json` and `prediction.md`, both under this banner:
  `PREDICTED (simulated from measured tables): the live core on a virtual clock with table workers; not a measurement and not a result beyond these fixtures, this model and this machine.`
  `prediction.json` holds P(Y=1) per (model, cell, arm, sequence, task) as
  an exact fraction; the task classes (floor: no accepted plan; ceiling:
  the plan of the scorer's first choices is accepted; contested: the
  others); and, per contrast, its robust positive, robust negative and
  timing-ambiguous keys. A key is robust when P(Y=1) is at least 19/20 or
  at most 1/20. A contrast without a robust positive is labelled
  `not testable here (gap)`.
- The schedule size (`robust_difference/0.1.0`): 24 blocks (3 arms x 2 seed
  sets x 4 sequences) when some arm pair has a robustly differing non-diag
  key at 4u for the primary model, 6 blocks (3 arms x 2 seed sets on
  `seq_00`) otherwise. The first `live run` writes `schedule.json` from the
  prediction; units of (seed set, sequence) come in an order shuffled with
  the schedule seed, and the arms rotate within a unit (`latin_square/0.1.0`).
- `live summarize` compares the live outcomes with the prediction, per arm
  pair and non-diag key (sequence, task), by rule `spread_rule/0.1.0`:
  - confirmed: the prediction calls the key robust for both arms with
    different Y, the live Y of both arms equal the prediction in both seed
    sets, and the two arms' decision paths differ;
  - queue-caused: the same, but the decision paths are equal, so queue
    waits alone made the difference;
  - timing-decided: a live difference on a key that the prediction calls
    timing-ambiguous;
  - prediction failure: a live difference on a key that the prediction
    calls robustly equal, or, on a key that it calls robustly different,
    live outcomes that do not match it;
  - unpredicted (in `summary.json`): a live difference on a key without a
    prediction.

  A pair has spread when it has at least one confirmed difference. The A/A
  floor (`aa_floor/0.2.0`) is the largest number of non-diag keys whose Y
  differs between the fixed and the alt block of A0 or of A1, which draw no
  random numbers. The fixed-history diagnosis (`fixed_history/0.1.0`)
  rebuilds every A2 decision's context from the logs and runs three fixed
  rules on it; the third orders the same visible counts by A2's posterior
  mean with A2's ties, which is A2's greedy rule. The learner flag is
  `underpowered` when the confirmed keys fall into fewer than 3 merged
  clusters (`clusters/0.1.0`), `fixed_rule_reproduces` when the third rule
  reproduces every greedy choice of A2, and `reportable` otherwise.

### The host guard

- Before `live table`, `live calibrate` and `live run` start Lean or the
  scorer, and again at the start of every block (with the scorer loaded
  and before the block's checkers start), a guard reads a census of the
  host: counts only, never a name, path or process id. It refuses (exit 3;
  the block starts nothing) when more processes named `lean` run than
  `guards.other_lean_processes` allows, or when the available memory is
  below 2 x `guards.checker_reserve_bytes` + `guards.host_headroom_bytes`.
  The values are in `configs/stage3.json`.
- After the guard, the environment check (the `.olean` digest over the
  library path and the SHA-256 of `Common.lean`, against the toolchain
  record) runs at the start of every block and again at its end. A failure
  at the start exits 3 and starts nothing; a failure at the end marks the
  block incomplete (`env_end_failed`), and it is run again under a new
  index. A clock that resolves more coarsely than 1 ms is refused as well.
- `guards.device_headroom_bytes` is read by no code: there is no
  device-memory guard. Where the platform gives no process list and no
  memory reading (macOS), the guard sees neither and lets every block
  start.

### Commands

```
python -X utf8 -B -m rsi live table [--config FILE] [--runs-root DIR] [--parallel N]
python -X utf8 -B -m rsi live wtable [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu] [--role primary|secondary]
python -X utf8 -B -m rsi live calibrate [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu]
python -X utf8 -B -m rsi live predict [--config FILE] [--runs-root DIR] [--draws N]
python -X utf8 -B -m rsi live run [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu] [--continue] [--max-blocks N] [--smoke] [--arms A0,A1,A2]
python -X utf8 -B -m rsi live audit BLOCK_DIR
python -X utf8 -B -m rsi live summarize STAGE3_ROOT --out DIR
```

| command | options | exit codes |
|---|---|---|
| `live table` | `--config FILE` (default `configs/stage3.json`, for every subcommand but `audit` and `summarize`); `--runs-root DIR` (default `runs`, likewise); `--parallel N` (fresh processes at a time, from 1 to `verification.table_parallelism_max`, default 3) | 0 table written and G1 passed; 1 G1 failed, a table problem, or a checker that did not start; 2 usage; 3 toolchain record, session record, Lean executable or guard unavailable, and nothing started |
| `live wtable` | `--model-config FILE` (default `configs/model.local.json`); `--device cuda\|cpu` (default `cuda`); `--role primary\|secondary` (default `primary`) | 0 score table written and G2 passed; 1 G2 failed; 2 usage; 3 model pin, optional libraries or device unavailable |
| `live calibrate` | `--model-config FILE`; `--device cuda\|cpu` | 0 calibration and estimates written; 1 a pilot table missing or invalid, or a calibration block flagged, incomplete or crashed (the files are written anyway, unless the calibration blocks produced no scorer sample or no checker sample: do not go on); 2 usage; 3 records, scorer, guard, environment or clock unavailable, or a score table made with another model |
| `live predict` | `--draws N` (default `prediction.draws`) | 0 prediction written; 1 tables or calibration missing or invalid; 2 usage |
| `live run` | `--model-config FILE`; `--device cuda\|cpu`; `--continue` (go on with a started schedule); `--max-blocks N` (at most N blocks in this call); `--smoke` (one A2 block on `seq_00` with seed set `smoke`, outside every analysis); `--arms LIST` (default `A0,A1,A2`: run only the blocks of these arms) | 0 every block that ran is complete and unflagged; 1 a block flagged, incomplete or crashed (it is still written), or pilot files missing; 2 usage (an unknown arm, `--max-blocks` below 1); 3 A3, A4, B0, B1, M0 or M1 requested, records, scorer, guard, environment or clock unavailable, a score table made with another model, no prediction, or a started schedule without `--continue` |
| `live audit` | `BLOCK_DIR`, a block under `<stage-3 root>/blocks/` | 0 every check and certificate agrees with the verdict table; 1 otherwise, or `checks.jsonl` or `certificates.jsonl` missing, or no verdict table; 2 usage, or not a live block |
| `live summarize` | `STAGE3_ROOT --out DIR` | 0 summary written; 1 refused: no schedule or session record, a block without a complete run, or blocks that mix configs, verdict tables, score tables, scorer records or calibrations; 2 usage |

- `python -m rsi replay BLOCK_DIR` replays a block of a schedule or of a
  smoke run: invariants I1-I16, among them the record hashes (I12:
  `hashes.json` must hold exactly the hashes of the nine record files, and
  a record file that is missing is hashed as an empty log), the
  re-derivation of every decision from its logged context (I13), the logged
  scores against the score table (I14), the certificates against the
  verdict table (I15) and the processing order (I16). It takes timings as
  logged and lists what it cannot re-derive. Exit 0 when every invariant
  was checked and holds; 1 when one fails or cannot be checked because its
  input is missing (`hashes.json`, the block's `config.json` or
  `block.json`, `processing.jsonl`, or a pilot table, which `replay` looks
  for in `pilot/` of the block's stage-3 root). `replay` reads only the
  stage from `manifest.json`: it compares neither the manifest's config
  digest with `config.json` nor its table digests with the pilot tables;
  and `processing.jsonl` is outside `hashes.json`, so I16 checks the order
  of the rows that are there, not that none is missing. Calibration blocks
  and crashed blocks have no manifest: `replay` refuses them (exit 2), and
  `live audit` finds no verdict table for calibration blocks (exit 1). A
  stage-3 root is not a block: `replay` and `summarize` answer it with exit
  2 and a pointer to `live summarize`.
- Environment variables: `RSI_LEAN_TOOLCHAIN_FILE` names the toolchain
  record and `RSI_LEAN_SESSION_FILE` the session record; `live table`,
  `live calibrate` and `live run` read both and nothing else for Lean. The
  model pin comes from `--model-config`.
- The session record is a local JSON object with six positive integers:
  `request_timeout_ns` (the wall backstop of one request),
  `request_cpu_ns` (its CPU cap), `response_bytes` (the largest reply
  line), `memory_bytes` (the per-process memory cap of the Windows job
  object), `address_space_bytes` (`RLIMIT_AS` on POSIX) and
  `start_timeout_ns` (how long a process may take to become ready). Keys
  that start with `_` are comments; another key, a float, a boolean or a
  missing key is refused. `configs/lean_session.example.json` holds example
  values and no path, and the Lean workflow uses it as it stands.
- Pass `--continue` to every `live run` after the first one, until every
  block of `schedule.json` has a complete run in `session.json`; a call that
  finds no block left runs nothing and exits 0. A crashed block is kept and
  run again whole under the next index.

### Where a run writes

Everything goes to `<runs root>/stage3/<12 hex of the config digest>/`.
Use `runs/` (git-ignored) or a directory outside the repository as the runs
root; `live` does not refuse another place (see "Known gaps").

- `pilot/`:
  - `verdict_table.json` (per check file: task, steps, `check_file_sha256`,
    the agreed verdict fields, the fields of each pass `p1`, `p2`,
    `fresh_p1` and `fresh_p2`, the persistent service samples),
    `messages.jsonl` (Lean's message lines of both persistent passes, for
    diagnosis only), `overlap.json` and `g1.json`;
  - `wtable_primary.json`, `wtable_secondary.json`, `g2_primary.json` and
    `g2_secondary.json` (per decision point and pass: options, token counts,
    exact sums and means, bit digests, ranking, margin, latency);
  - `calibration.json` (u, the two medians, the leave-one-task-out values,
    the samples) and `estimates.json`, with the calibration blocks under
    `blocks/A0-calibration-<sequence>-r<k>/`;
  - `prediction.json` and `prediction.md`;
  - the working directories of the checkers (`lean/`, `s1/` to `s4/`,
    `cal/`), which hold the checker script and the check files of the fresh
    processes.
- `schedule.json` (the block order, written by the first `live run`),
  `session.json` (every run of every block with its status, flags and
  directory; the first complete run of a block is its analysis run) and
  `lean/` (working directories).
- `blocks/<arm>-<seed set>-<sequence>-r<k>/`:
  - `manifest.json`: a `LiveManifest` with the contract keys, the digests
    of code, fixtures, config, both tables and the calibration, the
    verification scope, the digest of the model record, and the factors;
  - `config.json`, `block.json` (the block's spec, mode and budget);
  - `events.jsonl`, `decisions.jsonl` (each decision with its live context:
    the steps before it, the scorer's ranks and means, the estimates, the
    queue wait and the visible feedback ids), `attempts.jsonl`,
    `feedback.jsonl`, `certificates.jsonl`, `artifacts.jsonl` and
    `library.jsonl` (the base library only);
  - `checks.jsonl` (per check: role, an opaque instance index, the check
    file's SHA-256, the submitted, started, finished and processed times,
    service, CPU, peak memory, verdict, reason, first error, failing step,
    message digest (never Lean's text), axioms, replay, type hash, restart,
    discarded, the verdict-table verdict) and `scores.jsonl` (per scorer
    request: options, token counts, exact sums and means, bit digests,
    ranking, margin, times, device span, transfer bytes, `table_match`);
  - `processing.jsonl` (the processing order and the watermark lags),
    `hashes.json`, `host.json` (start and close facts of the scorer and the
    checkers, without paths; outside every hash), `sentinels.json` and
    `census.json`.
- `live summarize` writes `summary.json` and `summary.md` to `--out`; keep
  them under the runs root as well.

No file of the repository holds a measured or predicted number. The
toolchain record, the session record, the model pin, the tables, the
calibration, the prediction and every block stay under the runs root or
outside the tree.

### Reproducing the pipeline

Run the steps in this order from the repository root, on a quiet machine
(no other Lean process, and enough free memory for the guard). Write the
toolchain record with `lean_fixture_check.py check --write-toolchain` in a
Lake project prepared as in "Running the check by hand", with the limits
that the Lean workflow passes (`--timeout-s 300 --memory-bytes 17179869184`):
the fresh side of `live table` runs under the record's limits, up to three
processes at a time. Write a session record with the keys of
`configs/lean_session.example.json`, and a model pin with `physical pin`.
Put your own files in place of the angle-bracket names, and the printed
directory names in place of `<config12>` and `<block>`.

```
export RSI_LEAN_TOOLCHAIN_FILE=<toolchain record>
export RSI_LEAN_SESSION_FILE=<session record>
python -X utf8 -B -m rsi live table --parallel 3
python -X utf8 -B -m rsi live wtable --role primary --model-config <model pin>
python -X utf8 -B -m rsi live wtable --role secondary --model-config <second model pin>
python -X utf8 -B -m rsi live calibrate --model-config <model pin>
python -X utf8 -B -m rsi live predict
python -X utf8 -B -m rsi live run --smoke --model-config <model pin>
python -X utf8 -B -m rsi live run --max-blocks 3 --model-config <model pin>
python -X utf8 -B -m rsi live run --continue --max-blocks 3 --model-config <model pin>
python -X utf8 -B -m rsi live audit runs/stage3/<config12>/blocks/<block>
python -X utf8 -B -m rsi replay runs/stage3/<config12>/blocks/<block>
python -X utf8 -B -m rsi live summarize runs/stage3/<config12> --out runs/stage3/<config12>/summary
```

- Go on to the next step only after exit 0. When `live table` prints
  `G1 FAILED`, the persistent checker cannot be the verifier, and the
  pipeline stops there. The second `live wtable` is optional.
- Repeat the `--continue` call until no block is left, and run `live audit`
  on every block and `replay` on every block that has a manifest (a crashed
  block has none). The smoke block is outside every analysis.
- `live table` starts one fresh Lean process per check file and a second
  one per accepted file, and each of them imports Mathlib; how long the
  table takes depends on the machine. Every live block lasts the span of its
  sequence (123.5 D to 134.75 D) plus the start of its two checkers and two
  environment checks.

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

The live layer has no reference values: its numbers are measured on one
machine, or predicted from tables measured there, and they stay under the
runs root.

## Safety

- The only program the code can start is the pinned Lean executable, in two
  forms, both in `rsi/verifier.py` and both with `shell=False`:
  - a fresh process per check, in `LeanVerifier._run_lean`, with a fixed
    argv (`lean --json -DmaxHeartbeats=<n> Check.lean`); its environment
    contains only `LEAN_PATH` (plus `SYSTEMROOT` on Windows), and stdin is
    closed; it runs under a wall-clock timeout and an output cap, plus
    memory, CPU-time, process-count and file-size limits on POSIX
    (rlimits), or memory, CPU-time and process-count limits on Windows (a
    job object);
  - a long-lived persistent checker of stage `fixed_library_online`, in
    `LeanSessionChecker`, with a fixed argv
    (`lean --run RsiChecker.lean maxHeartbeats=<n> Mathlib RsiLean.Common`),
    where `RsiChecker.lean` is the script `SESSION_CHECKER_SOURCE` of
    `rsi/verifier.py`, written into a working directory of its own that
    holds only the script; its environment contains only `LEAN_PATH` (plus
    `SYSTEMROOT` on Windows); the first line on its stdin carries a
    per-process token, never part of argv, and every reply must carry it;
    only check files whose SHA-256 is on the hash allowlist reach it; every
    request has a wall backstop, a CPU cap and a reply cap from the session
    record, and a hit kills and restarts the process; it runs under
    address-space, process-count and file-size limits on POSIX (no CPU-time
    rlimit, which would add up over the life of the process), or in a job
    object with one active process and a memory cap on Windows;
  - before every launch, the executable's SHA-256 must match the toolchain
    record and every library-path entry of the record must be an absolute
    path of an existing directory; `_run_lean` also compares the `.olean`
    tree digest over `LEAN_PATH` and the SHA-256 of
    `fixtures/lean/RsiLean/Common.lean` with the record before every launch,
    and a live block does so at its start and at its end; otherwise Lean is
    not started and the result is `infra_error` (`toolchain_missing` for
    the executable and for the library path, `env_changed` for the two
    digests) or a refusal of the block.
- No run of `run-arm` starts a process: `run-arm`, `replay`, `summarize`,
  `validate-manifest`, `verify` with the stage-1 checker, `physical`,
  `live wtable`, `live predict`, `live audit` and `live summarize` never
  reach Lean. Lean is started in these places only:
  `verify --verifier lean` and the live Lean test, which need a toolchain
  record; `live table`, `live calibrate` and `live run` and the local Lean
  tests of the live layer, which need a toolchain record and a session
  record; and the helper of the Lean workflow, whose `check` builds the
  toolchain record from the Lake project and the executable it is given,
  and whose `session` needs a record that matches the one in the report of
  `check` (see "The Lean check").
- Only fixed-menu text reaches Lean: `LeanVerifier.precheck` requires the
  tactic text to equal the fixed action menu's rendering of the steps, with
  every slot value re-derived from the target statement, and refuses macro
  steps. The persistent checkers run the same precheck with the session
  environment fingerprint and admit only check files on their hash
  allowlist, so only the enumerated plans of the fixed menu reach them. A
  lexical filter is a second layer behind that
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
  that `physical run --backend torch`, `live wtable`, `live calibrate` and
  `live run` import the optional libraries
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
  and the toolchain by name; that the persistent-checker step comes right
  after the direct compile, reads the report and the toolchain record of
  the same run and the committed session example, and that no step of the
  Lean workflow can pass after a failing command; and that the test
  workflow has no Lean step.
- `tests/test_session_checker.py` checks, without Lean, that every `Popen`
  of `rsi/verifier.py` takes its argv from `lean_argv` or
  `lean_session_argv`, the exact form of the second argv, that the token
  goes to stdin and not into argv, and that a check file off the allowlist
  is refused before anything is sent.
- `tests/test_boundaries.py` checks the following on every test run:
  - `subprocess` appears only in `rsi/verifier.py`; an import of `ctypes`
    (either form) appears only in `rsi/verifier.py` (for the Windows job
    objects, their accounting and the host census) and in
    `rsi/hostmem.py`, which may call only
    `GetCurrentProcess` and `K32GetProcessMemoryInfo` to read the memory
    counters of its own process;
  - the optional libraries are imported only in `rsi/torch_backend.py`,
    inside function bodies, and every module of `rsi/` imports with them
    blocked; `rsi/` holds no checkpoint loader call, no text generation,
    no chat template, no hub download helper, no `device_map`, no remote
    code and no URL literal, device transfers happen only in the backend's
    transfer and placement functions, the physical modules use no
    `time.monotonic`, the live modules neither `time.monotonic` nor
    `time.time_ns`, and neither group names hidden fixture material,
    `LeanVerifier`, `lean_argv` or `subprocess` (the live core receives
    its checkers and its scorer from the command line);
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
  - `verifier.py`: stage-1 checker, pinned-Lean verifier, the persistent
    checkers and the host census.
  - `router.py`: arms A0-A3, and the live arms A0-A2 (policy versions
    0.2.0).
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
  - `liveproto.py`: the types that the live workers exchange (check
    requests and outcomes, scorer requests and scores, the budget) and
    their protocols.
  - `grammar.py`: the grammar of the fixed menu, the plans of a task, the
    engine's exclusions and the rule that charges a reject to a step.
  - `scorer.py`: the prompts of the frozen scorer, the score table, and a
    scorer over the torch backend or over the table.
  - `live.py`: the live core on a real or virtual clock, blocks and the
    schedule.
  - `pilot.py`: the check files, the verdict table and gate G1, the score
    table and gate G2, calibration, budget, estimates, the prediction, the
    schedule size and the audit.
  - `livemetrics.py`: outcomes, merged clusters, the spread rule, the A/A
    floor, the fixed-history diagnosis and the live summary.
  - `livereplay.py`: the replay of a live block (invariants I1-I16).
- `configs/`:
  - `stage1.json`: the frozen configuration shared by A0-A3;
  - `stage1_tight.json`: the same with a 10 ms late grace and a cancel
    91 ms after arrival;
  - `arrivals/stage1_sequences.json`: the frozen arrival manifest, 4
    sequences of 30 arrivals each (every task except the 4 dev tasks);
  - `lean_toolchain.example.json`: a template of the toolchain record, with
    placeholders;
  - `physical.json`: the committed config of the physical command
    (workload, cells, schedule, pace, execution, budget, analysis, and the
    cost constants of the toy backend);
  - `model.example.json`: a template of the local model pin, with
    placeholders;
  - `stage3.json`: the config of stage `fixed_library_online`, rules only
    (sequences, seed sets, schedule, arms, grammar, model, verification,
    calibration, budget rule, routers, prediction, metrics, guards);
  - `lean_session.example.json`: an example session record, without paths.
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
  - the live layer: `test_liveproto.py`, `test_grammar.py`,
    `test_session_checker.py`, `test_scorer.py`, `test_router_live.py`,
    `test_live_core.py`, `test_pilot.py`, `test_predict.py`,
    `test_livemetrics.py`, `test_livereplay.py`, `test_cli_live.py`,
    `test_acceptance_live.py`, `test_stage3_config.py` and
    `test_docs_live.py`, all without Lean or a model, and
    `test_live_local.py`, whose tests run only with real Lean or a real
    device;
  - `test_lean_fixture_check.py` (the helper of the Lean workflow, on a
    synthetic Lake project) and `test_workflows.py` (the two workflow
    files);
  - shared synthetic helpers: `replay_fakes.py`, `d_fakes.py`,
    `physical_fakes.py`, `executor_faults.py`, `torch_doubles.py`,
    `live_fakes.py`, `session_fakes.py` and `__init__.py`.
- `docs/architecture.md`: the map from requirements to code, with the
  design choices and their reasons, and every item that is not implemented.
- `docs/experiment_contract.json`: the experiment contract (stages, event
  kinds and ordering rules, manifest keys, required metrics, arms, the
  primary contrast, disallowed claims and initial acceptance checks).
- `.github/workflows/tests.yml`: the test workflow, on the triggers `push`,
  `pull_request` and `workflow_dispatch`. It runs the test suite and the
  five stage-1 entry points on the committed fixtures, compares the record
  files of the repeats byte for byte, runs two toy sessions of the physical
  command and compares them byte for byte, runs `physical compare`, and
  checks that the generators reproduce the committed files. It neither
  installs nor starts Lean, and it installs none of the optional
  libraries.
- `.github/workflows/lean.yml` and `.github/scripts/lean_fixture_check.py`:
  the Lean workflow and its helper, with the subcommands `prepare`, `check`
  and `session` (see "The Lean check").

## Questions

Please open a GitHub issue.

## License

MIT; see [LICENSE](LICENSE). The copyright holder is given collectively as
"The rsi-lean authors".
