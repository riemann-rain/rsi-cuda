# rsi-lean

[中文说明](README.zh-CN.md)

An offline experiment harness, written in Python with the standard library
only. Mechanically, it does the following:

- It freezes a run manifest: input digests, environment fingerprint, seeds,
  budget, action menu and rule digests. There is no language model, so there
  are no sampling parameters.
- It writes append-only JSONL logs with stable event ids and deduplication.
- It runs four selection arms (A0-A3) over 34 small Lean 4 fixture tasks
  under a deterministic fake clock.
- An independent checker examines every proof artifact the simulator
  produces.
- It replays the logs offline against twelve invariants.
- It writes paired summaries across the arms.

The arms differ in one factor each:

| arm | what changes |
|---|---|
| A0 | state is reset between tasks |
| A1 | a fixed rule reads the same visible history and the live budget (the time left to the task's grace horizon) |
| A2 | online updates over a fixed action menu |
| A3 | A2's selector, plus macros admitted only after independent checking |

## Status: stage `fixture_fake_clock`

- Every outcome comes from the fake-clock simulator over fixture ground truth.
  It is labelled simulated wherever it appears:
  - evidence labels `sim_attempt`, `sim_check` and `sim_recheck`;
  - `"simulated": true` on certificates;
  - a `SIMULATED` banner as the first line of every summary.
- The pinned-Lean verifier (`rsi/verifier.py`, `LeanVerifier`) is written
  but unverified: stage `fixture_fake_clock` uses no Lean toolchain, so no
  Lean process runs. Its pure parts have unit tests: precheck (fixed-menu
  binding and lexical filter), check-file text, argv, message parsing,
  process-limit values and the on-disk environment check.

Known gaps (the full lists are in [docs/architecture.md](docs/architecture.md),
sections 13 and 14):

- No held-out family is a transfer probe in this stage. No held-out task can
  take a macro, so by construction the primary contrast A3 - A2 has no
  held-out macro use to register. On held-out it is 24 pairs with 0 gains
  and 0 losses (8 ties with both arms timely, 16 with neither) in every
  summary (simulated). The stand-in term proposer, the deterministic binder
  `theorem.resolve_binding`, covers only train and dev statement shapes, and
  the base menu holds no step that only a held-out reference uses. Each of
  the three held-out families has one of two roles (see
  [fixtures/README.md](fixtures/README.md)):
  - `fam_ho_det` is the control family. It closes only through a generic
    base action that train reference paths also use: `ring_close`, the
    reference action of `tr_ring`.
  - `fam_ho_norm` and `fam_ho_orbit` are invariant families with reference
    paths that no arm can reproduce (`binder_cannot_resolve`).
- `fam_ho_norm` and `fam_ho_det` were fixed from their structure alone,
  before any simulated run with them. Four former held-out families are
  variants of a train or dev family in mathematical substance, so they are
  listed with the same-source variants under new ids: `ho_cube_01..02` are
  `diag_sq_cube_01..02` (cubes in `ZMod 9` and `ZMod 7`: the residue table
  of `dev_sq` with the exponent changed; `diag_sq_cube_02` is also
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
  combined with the odd rows of `dev_sq_02`'s table. Both moves were decided
  from the statements alone, not from outcomes. The hand-maintained registry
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
  why both moved; and `diag_sq_cube_02` is also `tr_frob_02` factored,
  because x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x and `ZMod 7` is a field.
  The code does not act on the first three relations in this stage, so no
  reported number reflects them. Acting on them would change numbers:
  counting the `tr_affine` and `tr_piles` parents as one source leaves the
  parents of A3's multi-step macro short of `min_sources = 2`, so A3 admits
  no macro, and merging the source groups of `ho_norm` and `ho_det` leaves
  2 held-out source-group clusters and narrows the A1 - A0 held-out
  source-group interval; the primary contrast's intervals stay [0, 0]
  either way (simulated).
- The structural contamination checks compare statement shapes only, so
  they do not catch a statement rewritten in substance, such as a factored
  form or a change of variables; the labels and the same-source registry
  record the known cases.
- The contrast fixtures in `fixtures/expected/contrast_fixtures.json` record
  a gap. No declared cost setting gave every contrast both a positive and a
  negative train task, so the baseline cost constants were kept; with them,
  A2-A1 and A3-A2 have no positive.
- The Lean fixtures are unchecked: stage `fixture_fake_clock` uses no Lean
  toolchain, and no Lean result is part of this repository. Every Lean file
  under `fixtures/`, the lakefile included, is uncompiled and marked
  `lean_status: unchecked`; these files and the `LeanVerifier` path stay
  unchecked until the optional CI Lean job has passed. That job runs only
  when the workflow is dispatched by hand. It would send only the reference
  artifacts that an arm can reproduce, plus the `native_decide` trap, and
  list the other tasks under `not_sent`.
- The optional CI Lean job's installer hash `ELAN_INIT_SHA256` is empty, so
  the job fails closed at its install step. Its elan, Lean toolchain and
  Mathlib pins are unverified.
- No CI result is part of this repository. Until the workflow in
  `.github/workflows/tests.yml` has passed on Linux and macOS, its
  tight-configuration step and the POSIX code paths (the rlimit path of
  `LeanVerifier`, whose test is skipped on Windows) are unverified there.

## Requirements

Python 3.10 or newer. Nothing needs to be installed, and nothing is
downloaded by the package; the optional CI Lean job downloads the pinned
toolchain and Mathlib cache. Run every command from the repository root.

The local test runs used CPython 3.12. The CI matrix adds 3.10 and macOS,
Linux and Windows; "Status" above says what stays unverified until it has
passed.

`-X utf8` makes file I/O use UTF-8 on every platform. `-B` keeps
`__pycache__` out of the checkout.

## Quick start

The run times below are approximate wall times measured once on one machine
with CPython 3.12.

| # | command | time | what it does |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | 85 s | 430 tests; prints `OK (skipped=3)`. The skips are the live Lean test, which needs a pinned local toolchain; one platform-specific process-limit test (the POSIX rlimit test on Windows, the Windows job-object test elsewhere); and the optional deny-list check, which runs only when `RSI_LEAN_DENY_FILE` is set (see "Safety"). |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | 10 s | 8 runs: A0-A3, two repeats each, about 1 s per run. It compares the record hashes of repeat 0 and repeat 1 for every arm. |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | 10 s | The same with the second seed set. |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | 0.6 s | Rebuilds the run from its logs, checks invariants I1-I12 and recomputes the hashes. |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | 0.2 s | Recomputes every digest in the manifest from the files on disk. |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | 0.6 s | Writes `summary.json` and `summary.md`. |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | 0.6 s | The same for the runs with seed set `alt`. |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | 0.2 s | Checks one artifact with the stage-1 checker. Exit 0 (accept). |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | 0.2 s | Exit 1: reject `forbidden_axiom`. |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | 0.2 s | Exit 3: `toolchain_missing`. No process is started. |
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
- The other example artifacts in `examples/artifacts/` give the following
  rejections, each with exit 1:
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
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 accept; 1 reject or infra_error, or an unreadable or invalid config; 2 unreadable artifact, an unknown `--seed-set` (sim verifier), or a `--snapshot` run directory without `library.jsonl` or without any library record of the `--seq` sequence; 3 Lean toolchain missing or `lean.enabled` false |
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
[docs/experiment_contract.json](docs/experiment_contract.json). Only the first
stage is implemented.

| stage | state in this repository |
|---|---|
| `fixture_fake_clock` | Implemented. All outcomes are simulated. |
| `pinned_lean` | `LeanVerifier` is written and unit-tested on its pure parts, but unverified against Lean: stage `fixture_fake_clock` uses no Lean toolchain. `configs/stage1.json` keeps `lean.enabled: false`, and the config loader rejects this stage. `fixtures/lean/lakefile.lean` and `lean-toolchain` are placeholders; the lakefile declares `RsiLean.Common` as the library root and is unverified until `lake build RsiLean` has passed. |
| `fixed_library_online` | Not implemented with real verification. A2 exists only on the fake clock. |
| `verified_library_growth` | Not implemented with real verification. A3 exists only on the fake clock. |
| `physical_factorial` | Not implemented. B0/B1 are reserved, and only a layout toggle used by test T08 exists. |
| `meta_rule_comparison` | Not implemented. M0/M1 are reserved. |

Arm A4 (macro use masked, or selection frozen) and the online
held-out-feedback layer are also extension points. They raise
`NotImplementedError`, and the command line returns exit code 3 for them.

## What the simulator's numbers are

They are simulated fixture outcomes, not results.

- Durations come from modeled cost constants in the configuration and the
  goal graphs under `fixtures/sim/`, read by a fake clock.
- Verdicts come from the stage-1 checker, under the label `sim_check`. This
  checker rebuilds the target from the fixtures, ignores the simulator's own
  claims and re-checks with a fresh instance. It is still a simulator, and
  no Lean process takes part.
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
| A0 | `51111896dedb347e` / `118c3830b84050f3` | `d15242d221fd52c8` / `37aba3f793092937` | `443bf1d584a0abd7` / `a93449fa65b07bc5` |
| A1 | `87d1f6d8bc0165b0` / `473a34cd5675ead2` | `fa1b158451af4437` / `e227936b69e8555f` | `9060571fbb0b1ddc` / `81156df0211c5efc` |
| A2 | `1f77599254b6097b` / `86dfba4356b8e3a6` | `083ecb236c8b9009` / `6da0e67647858e2d` | `855b84d32ac40ef3` / `5b582235019dc738` |
| A3 | `f1ebfa006431d722` / `f4db600c9fa9941a` | `99db5d9027bdc848` / `f9b3bb179e791866` | `c86de53604684f0d` / `ff88450db5b75901` |

The resumed crash run of row 11 has the same record hashes as A3 with
`stage1.json` and seed set `fixed`.

Summary values (simulated):

- `all_arrived` per arm, the same in all three summaries: held-out 24,
  train 44, `diag_same_source` 52, independent arrivals (train + held-out)
  68, all arrivals 120.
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
    must match the local toolchain config; otherwise Lean is not started and
    the result is `infra_error` (`toolchain_missing` for the executable,
    `env_changed` otherwise).
- In this stage no process is started at all.
- Only fixed-menu text reaches Lean: `LeanVerifier.precheck` requires the
  tactic text to equal the fixed action menu's rendering of the steps, with
  every slot value re-derived from the target statement, and refuses macro
  steps in this stage. A lexical filter is a second layer behind that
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
  libraries, and never evaluates fixture or log content. It uses no network.
  The Lean process itself is not sandboxed, so run stage `pinned_lean` on a
  host or in a container without network access.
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
  - `arrivals/stage1_sequences.json`: the frozen arrival manifest;
  - `lean_toolchain.example.json`: a template for stage `pinned_lean`.
- `fixtures/`: see [fixtures/README.md](fixtures/README.md).
  - `catalog.json` and `actions.json`: the task catalog and the fixed base
    action menu;
  - `tasks/<split>/<task_id>/Challenge.lean`, `hidden/<task_id>/Solution.lean`
    and `sim/<task_id>.json`: 34 visible statements (train 11, dev 4,
    held-out 6, `diag_same_source` 13), their hidden reference proofs and
    their hidden goal graphs;
  - `lean/`: `RsiLean/Common.lean`, `lakefile.lean` and `lean-toolchain`;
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
  - shared synthetic helpers: `replay_fakes.py`, `d_fakes.py` and
    `__init__.py`.
- `docs/architecture.md`: the map from requirements to code, with the
  design choices and their reasons, and every item that is not implemented.
- `docs/experiment_contract.json`: the experiment contract (stages, event
  kinds and ordering rules, manifest keys, required metrics, arms, the
  primary contrast, disallowed claims and initial acceptance checks).
- `.github/workflows/tests.yml`: CI (see "Status" for its status). The
  optional Lean job uses `.github/scripts/lean_fixture_check.py`.

## Questions

Please open a GitHub issue.

## License

MIT; see [LICENSE](LICENSE). The copyright holder is given collectively as
"The rsi-lean authors".
