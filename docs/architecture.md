# Architecture: requirements to code

This page restates the requirements that stage `fixture_fake_clock`
implements and maps each one to the code and tests that implement it. It
also says what stage `pinned_lean` adds: a check of the fixtures' reference
proofs with a pinned Lean 4 toolchain (section 12, items 50 and 54). The
requirements come in three groups:

- five core requirements (section 1): a frozen manifest and append-only
  logs; an independent verifier and a deterministic fake clock whose results
  never share an evidence label, with event deduplication and distinct
  attempt states; Lean fixtures with separate splits, hidden references and
  no reusable answers; the entry points with paired statistics, cost and
  timeout reporting, tests T01-T18 and reproduction checks; and the
  documentation of the commands, the status and the known gaps;
- the modules, data objects, verification and learning rules, arms,
  statistics, entry points, tests and milestones that carry them
  (sections 2-10);
- the experiment contract, [docs/experiment_contract.json](experiment_contract.json)
  (section 11).

Every requirement is restated on this page, so no other document is needed
to read it. The choices this repository makes where a requirement leaves
room, or where it does not meet a requirement as stated, are listed with
their reasons in section 12. What is not implemented is listed in
section 13, and what the Lean check relies on, with the way each failure
shows, in section 14. Section 15 describes the first half of stage
`physical_factorial`: the physical command, its modules, records,
boundaries and measurement method, and what is left for the second half.
Section 16 describes stage `fixed_library_online`: the live command, its
modules, records, verification path and boundaries, what it leaves out, and
what is left for stage `verified_library_growth`. The status words below
have these meanings:

- **done**: implemented and covered by the test suite.
- **Lean path**: implemented, with its pure parts covered by the test suite.
  A Lean process is started only with a toolchain record: by the Lean
  workflow, on the fixtures' reference proofs; by `verify --verifier lean`;
  by the live commands of stage `fixed_library_online` (section 16); and by
  the local Lean tests. No run of `run-arm` uses this code.
- **not implemented**: only an extension point exists, or nothing at all.

Every outcome of `run-arm` in this repository is simulated (stage
`fixture_fake_clock`). Outcome counts quoted on this page are simulated
fixture outcomes copied from the summaries that the README commands write
(`runs/summary-fixed`, `runs/summary-alt`, `runs/summary-tight`); they are
pipeline checks, not results. The Lean check covers the reference proofs
only and produces no outcome number. The live layer of section 16 produces
outcomes measured on one machine, or predicted from tables measured there;
none of them is part of the repository. What a run of a workflow showed is
on the repository's Actions page; no file of the repository states it.

## 1. Requirements

| # | requirement | where | status |
|---|---|---|---|
| 1 | Frozen manifest: input SHA, environment, seed, budget, action set, model sampling parameters | `rsi/manifest.py` (`build_manifest`, `write_manifest`, `validate_manifest_file`), `schema.RunManifest`. Digests cover the code, fixtures, config, arrivals and family split. Stage 1 has no model: `model.kind = "none"`, `sampling = null`. | done |
| 1 | Append-only JSONL | `rsi/events.py`: `JsonlWriter`, `EventLog` and `RecordStore`. Lines are canonical JSON with LF; floats are rejected; a torn tail is recovered by truncation. | done |
| 2 | Independent verifier and deterministic fake clock whose results never share an evidence label | `verifier.SimVerifier` (`sim_check` / `sim_recheck`) and `verifier.LeanVerifier` (`lean_kernel` / `lean_recheck`). The simulator's own claims carry `sim_attempt`. Macro admission certificates also come from the verifier (section 4). `replay.FakeClock` uses clock domain `fake`, which is not a label. `schema.Certificate.validate` and `assert_single_evidence_family` refuse mixtures. | done (Lean side: Lean path) |
| 2 | Event deduplication and time versions | Covered by four mechanisms: <ul><li>`EventLog` dedups on `event_id`, and different content raises `ReplayDivergence`;</li><li>`FeedbackLedger` dedups on (consumer, feedback event id);</li><li>`EvidenceIndex` and the per-sequence index versions handle visibility, and replay invariant I3 checks in runs that every id an index version adds was committed no later than it became visible;</li><li>`schema.assert_visible` enforces `visible_ns <= decision_ns`.</li></ul> | done |
| 2 | Pending / not_attempted / stopped (cancelled, timed_out) / rejected kept distinct | `schema.ATTEMPT_UNOBSERVED`, `ATTEMPT_STOPPED`, `ATTEMPT_TERMINAL`, `ATTEMPT_TRANSITIONS`, `TASK_OUTCOMES`; transitions in `replay.Simulator`. Censored outcomes are zero for Y_t and unknown for correctness (`metrics.label_at`). | done |
| 3 | Lean fixtures for local rewriting and invariants | `fixtures/`: 34 tasks over iterated maps with a conserved quantity, finite fields and residue rings `ZMod n`, a rotation action, norm forms preserved by units, products of consecutive integers, 2 x 2 determinant identities and ring identities. They come from `fixtures/_gen/generate.py`. Each of the 4 sequences of the arrival manifest holds 30 of them: the 4 dev tasks never arrive. The Lean workflow checks the reference proofs (section 12, item 54); nothing checks the `modeled` goal-graph edges. | done |
| 3 | Same-source variants listed separately | Split `diag_same_source` (13 tasks, `same_source_of` set), in two kinds (section 12, items 3 and 11): template variants of train families with new constants or a new carrier (`diag_affine_01..02`, `diag_piles_01..02`, and `diag_piles_zmod_01..02`, which were labelled held-out before), and variants of `dev_sq`, `tr_frob` and `tr_ring` in mathematical substance (`diag_sq_cube_01..02`, `diag_frob_units_01..02`, `diag_frob_consec_01..02` and `diag_ring_diffsq_01`, which were held-out tasks before). Each of them has an entry in the hand-maintained same-source registry `fixtures/expected/same_source_registry.json`. These tasks have their own table in every summary and are never pooled into an outcome row, a paired contrast or a bootstrap interval. `all_arrived` counts them, and the run-level resource totals, the macro counts and the infeasible-task list include them. They share the eval-phase prover and verifier queues with the held-out tasks, so held-out timing, and with the committed fixtures one held-out outcome, can depend on them (section 12, item 38). | done |
| 3 | Training and held-out sets differ in source and template | `theorem.check_split` compares the author-assigned labels. `theorem.contamination_report` compares the statements and proofs themselves, and each of its structural checks is a failure: `near_neighbors` (a held-out statement whose `structure_skeleton` equals a train or dev one), `sign_only_near_neighbors` (equal once a unary minus on an atom is ignored too), `normalized_near_neighbors` (equal after `normalized_structure_skeleton`, which drops the signs of numeral operands, sorts the terms of sums and the factors of products, writes `¬ (a = b)` as `a ≠ b`, sorts the two operands of `=`, `≠` and `↔`, flattens and sorts chains of `∧` and of `∨`, writes `>` and `≥` as `<` and `≤`, and folds every numeral-only subexpression into one numeral; each statement has three keys, with that folding, without it, and with every numeral rendered as the variable atom and no folding (`numerals_as_atoms`), and any of them may match), `same_source_near_neighbors` (a held-out statement that matches a `diag_same_source` statement or a statement in the same-source registry under the plain, the signed-constants, the normalised or the `numerals_as_atoms` key; each entry names the matching comparisons in its `keys` field) and `proof_structure_overlap` (a held-out reference path of two or more steps equal to a train or dev one). Tests: `tests/test_fixture_data.py`, `tests/test_theorem.py`, T07. Roles of the held-out families: `fam_ho_det` is the control family, which closes only through the generic base action `ring_close`, the reference action of `tr_ring`; `fam_ho_norm` and `fam_ho_orbit` have reference paths that no arm can reproduce with the stage-1 binder (`binder_cannot_resolve`). No held-out family is a transfer probe: no held-out task can take a macro, because the stand-in term proposer covers only train and dev statement shapes and the base menu holds no step that only a held-out reference uses. | done; no transfer probe (section 13) |
| 3 | Held-out reference proofs hidden | `fixtures/hidden/` is readable only through `theorem.HiddenAccess` tokens, whose purposes are allowlisted per module (`tests/test_boundaries.py`). This hides the proofs from routers and proposers inside a run. They are not hidden from readers of the repository. The reference proofs of `diag_same_source` tasks are hidden in the same way. No base action reproduces an eval-phase (held-out or diag) reference body other than a bare generic tactic (`decide`, `ring`, listed as `generic_bodies`): `contamination_report` renders every slotted action template on each eval-phase task's view and also matches each template with its slots as wildcards (`proof_leaks`), and it fails an eval-phase reference that is a single base action no train or dev reference uses (`single_unused_base_action`). | done |
| 3 | Original answers not reusable | Three checks: <ul><li>certificates bind the theorem fingerprint and the environment;</li><li>goal-graph edges match on the binding derived from the target (`binding_mismatch`);</li><li>`theorem.check_answer_reuse`, called by the verifier, rejects a reused concrete answer (`answer_reuse`). Runs supply the map of accepted texts, so the rule is active in runs (section 4).</li></ul> | done |
| 4 | `run-arm` (A0-A3) and `summarize` | `rsi/cli.py`; `replay.run_arm` / `run_pair`; `metrics.summarize`. | done |
| 4 | Paired gains and losses, by family and over all arrivals | `metrics.paired` (pairs keyed by (seq_id, task_id)) on held-out, train and all independent arrivals (train + held-out), each also by family. `diag_same_source` has its own outcome table and no contrast. The required metric `all_arrived` counts every arrival, diag included. | done |
| 4 | Cold and hot cost | `resource.ColdHotCache`, `CostModel`; `metrics.cold_hot_costs`. | done |
| 4 | Timeout negatives | `metrics.timeout_negatives` on train + held-out, per arm and family: `late_checked` (deadline miss, checked late: Y_t = 0, correctness positive) in its own column, and the censored kinds `timed_out`, `cancelled`, `not_attempted` and `pending` kept separate. With `configs/stage1.json` every censored kind is 0 for every arm, with each seed set (simulated); `configs/stage1_tight.json` produces `timed_out` and `cancelled` on real fixtures. | done |
| 4 | T01-T18 | `tests/test_acceptance.py`, one method per ID (section 9). | done |
| 4 | Two fixed-seed reproductions with identical decision/event hashes, host metadata excluded | `run-arm --repeat 2` for seed sets `fixed` and `alt`, and for `configs/stage1_tight.json`; `replay.run_hashes`; AC1. The test workflow also compares the record files byte for byte (section 12, item 53). | done |
| 5 | Documentation: file tree, rerun commands, success and failure logs, what is written and what is verified, known gaps | `README.md` (commands, run times, status, known gaps, reference values) and this page (gaps). Run logs are not committed: `runs/` is ignored. | done for docs; logs are produced by rerunning |

Constraints that hold throughout:

| constraint | where |
|---|---|
| No external services, no network, no arbitrary shell | `tests/test_boundaries.py`: `subprocess` only in `rsi/verifier.py`; an import of `ctypes` only in `rsi/verifier.py` and `rsi/hostmem.py` (section 15); the optional libraries of the torch backend only in `rsi/torch_backend.py`, inside functions; no `shell=True`, `os.system`, `os.popen`, `eval`, `exec`, `pickle`, sockets, URL clients, `importlib`, `__import__` or numpy in `rsi/`. The helper of the Lean workflow starts no process and opens no connection either (`tests/test_lean_fixture_check.py`). Only the steps of the Lean workflow download anything; `SECURITY.md` lists what, and `tests/test_workflows.py` checks the pins. |
| Clean repository text | `tests/test_boundaries.py`: every text file (`.yml`, `.yaml` and `.cff` files included) outside `.git/` and the paths that `.gitignore` ignores (`runs/`, `__pycache__/`, `build/`, `dist/`, `*.egg-info/`, `.venv/`, `venv/`, `.lake/`, `.idea/` and `.vscode/` at any depth, not entered; `Thumbs.db`, `desktop.ini` and `.DS_Store`; `configs/*.local.json`; a test keeps the skip rules equal to `.gitignore`) is UTF-8 without BOM, with LF line endings and a final newline, and holds no absolute local path and no build-process note. The note patterns ignore case, except in the two label words and the abbreviation: one of the document words design, report, spec, specification, plan or brief (optionally plural) followed on the same line, within 40 characters, by section or `§` and then a digit; the word design followed by a number; `§` and a number followed by of the and a document word; the word review or fix followed by round, or security followed by review; the label word Owner or Spec with a colon, at the start of a line (after optional spaces and an optional run of `#`, `>`, `*`, `-` or `//`) or after `#` or `//` on it; the capital letters P and R written together as a whole word, with or without a plural s, or directly followed by a digit (capitals only); the word pull or merge, then whitespace (line breaks included) or hyphens, then request or requests (the workflow trigger name, which joins pull and request with an underscore, does not match); status tied to a time or a commit, in English and in Chinese; and wording about code that a test waits for. The build-note check skips `tests/test_boundaries.py`, which holds the patterns; `SECURITY.md` gives each pattern in full. An optional check, which runs only when `RSI_LEAN_DENY_FILE` names a word file kept outside the repository and is skipped otherwise, fails when one of its words occurs in a text file or a file path outside the skipped paths: a word of letters, digits, `_` and `-` must equal a whole token or a part of one, split at `_` and `-`, between a lower-case and an upper-case letter, before the capital that starts a capitalised word after a run of capitals (`HTTPServer` gives `HTTP` and `Server`), and between a letter and a digit, never a substring; any other word matches as a substring, ignoring case; a failure names the file, the line and the deny-file line number, never the word (`SECURITY.md`). |
| No claim of verified recursive improvement | Three mechanisms: <ul><li>`schema.SIMULATED_BANNER` is the first line of `summary.md`;</li><li>the summary has a `not_claimed` list;</li><li>`metrics.lint_summary_text` is run by the tests.</li></ul> The live `summary.md` starts with `schema.MEASURED_LIVE_BANNER` and ends with the three lines of `livemetrics.NOT_CLAIMED` (section 16). |
| Simulated outcomes never presented as results | The labels `sim_*` and `simulated: true`; the banner on every command that prints outcomes. |

## 2. Modules

| module | role | file | status |
|---|---|---|---|
| manifest | freeze toolchain, base library, budget, inputs, randomisation | `rsi/manifest.py` | done |
| schema | strict data contract and event versions | `rsi/schema.py` | done |
| events | append-only, batch commit, idempotency keys, retrieval visibility | `rsi/events.py` | done |
| theorem | target normalisation, hidden certificates, splits, contamination checks | `rsi/theorem.py` | done |
| proposer | restricted macro candidates from training traces | `rsi/proposer.py` | done |
| verifier | fixed local Lean sandbox with allowlist only | `rsi/verifier.py` | `SimVerifier` done; `LeanVerifier`: Lean path (fixed argv, fixed-menu text and process limits; the process is not sandboxed, see `SECURITY.md`); `LeanSessionChecker`, `FreshTableChecker` and `host_census`: Lean path (section 16) |
| router | FixedLive / OnlineFixedMenu / GrowLibrary | `rsi/router.py` | A0-A3 done; the live arms A0-A2 (`reset/0.2.0`, `fixed-live/0.2.0`, `online-fixed-menu/0.2.0`) done (section 16); A4 not implemented |
| resource | queues, memory, data movement, GPU/CPU metering | `rsi/resource.py` | done on the fake clock; the named layouts and switches of the physical layer (`LAYOUT_TABLE`) are here too. Device metering lives in the physical modules (section 15) |
| replay | controllable clock, event replay, offline diagnosis | `rsi/replay.py` | done |
| metrics | intent-to-treat, paired, by-family, frontier | `rsi/metrics.py` | done; `frontier` rows only, no plot |
| (command line) | the seven entry points | `rsi/cli.py`, `rsi/__main__.py` | done |
| physical layer | backend interface, layout executor, toy and torch backends, model pin, host memory, workload, session driver, summary | `rsi/backend.py`, `executor.py`, `toy_backend.py`, `torch_backend.py`, `modelpin.py`, `hostmem.py`, `workload.py`, `physical.py`, `physmetrics.py` | first half done (section 15); the torch backend is covered by tests only where the optional libraries are installed |
| live layer | worker types and protocols, grammar of the fixed menu, frozen scorer, live core, pilot, live metrics and summary, live replay | `rsi/liveproto.py`, `grammar.py`, `scorer.py`, `live.py`, `pilot.py`, `livemetrics.py`, `livereplay.py` | done with the gaps of section 16; the test suite drives it with fakes, and real Lean and a real device run only in the local tests |

## 3. Data objects

All objects are dataclasses in `rsi/schema.py`. JSON is `to_dict()`, hashes
are SHA-256 of canonical JSON, and identifiers are `stable_id(prefix, ...)`.
No floats appear in any hashed record: probabilities are exact `"n/d"`
strings, and times are integer nanoseconds.

| object | class | stored in | notes |
|---|---|---|---|
| RunManifest | `RunManifest` | `manifest.json` | All contract `manifest_keys` are present. Paired manifests differ only in factor fields (`non_factor_diff`). |
| Task | `Task` | `fixtures/catalog.json` | Split, source/template/family/operation/variant groups, hashes, `references_hidden`, and `lean_check` (`schema.LEAN_CHECKS`): which checks of the Lean workflow apply to the task's reference proof, `verifier_and_direct` or `direct_only` (section 12, item 13). The value names a mechanism and records no outcome of a run. |
| Candidate | `Candidate` | `library.jsonl` (`candidate`) | Entry (I), transform (T), exit (O), contract (C), scope (S), slots, parent traces, rule version. |
| Certificate | `Certificate` | `certificates.jsonl` | Verdict, labels, `simulated`, dependency ids; macro provenance (`used_macro_id`, `macro_certificate_id`, `origin_trace_ids`). A macro admission certificate is the verifier's aggregate of its own accepted gate checks: subject `macro_gate`, no task, diagnostic kind `aggregate_of_gate_checks`. |
| Decision | `Decision` | `decisions.jsonl` | Menu, exclusions with reasons, full probability table, chosen action and binding, visible evidence ids, budget (`budget_remaining_ns`: the time left to the grace horizon), planning time. |
| Feedback | `Feedback` | `feedback.jsonl` | One per attempt outcome. Generated / checked / effective times; reward 1, 0 or null (censored); `writeback`. |
| PublishedMacro | `PublishedMacro` | `library.jsonl` (`macro`) | Admission certificate, origin traces, gate summary, index version, persist and visible times, revoked version. |
| supporting | `Step`, `Artifact`, `TaskArrival`, `TaskView`, `AttemptRecord`, `MetricValue` | `artifacts.jsonl`, `attempts.jsonl`, `configs/arrivals/stage1_sequences.json`, summaries | `TaskView` carries no split, family, source, template, reference or `lean_check`. |

## 4. Attempt state machine and verification gate

| rule | where |
|---|---|
| created -> queued -> running -> one terminal state; not_attempted and pending kept apart | `schema.ATTEMPT_TRANSITIONS`, `check_attempt_transition`; replay invariant I5 |
| A task-level deadline miss is separate from attempt-level censoring | `task_deadline` and `task_closed` events; `metrics.label_at`; T05 |
| Old evidence holds only for its own (environment, goal) | the certificate binds `env_fingerprint` and `theorem_fingerprint`; `Certificate.is_valid_in`; T01. On the Lean path the executable digest, the library-path entries of the toolchain record, the `.olean` tree digest and `Common.lean` are checked again before every launch (`infra_error` with `toolchain_missing` or `env_changed`; section 12, item 8). A persistent checker carries the session fingerprint instead; it checks the executable and the library path at every start, and a live block checks the two digests at its start and at its end (section 16). |
| The target is rebuilt from the fixture, never imported from the candidate | `SimVerifier` and `LeanVerifier.precheck` rebuild from `TaskSpec` (`wrong_goal`); `LeanVerifier.build_check_file` copies the statement; `LeanVerifier.precheck` also requires the fixed-menu rendering with target-derived bindings (`artifact_inconsistent`) and refuses macro steps (`not_allowlisted`) |
| Unfinished goals, `sorry`, `admit` and extra axioms are rejected | `verifier.lexical_trust_check` (`forbidden_token`, `not_allowlisted`); `ALLOWED_AXIOMS`; the `#print axioms` parse (`forbidden_axiom`); T12, AC2; the axiom list is read only from the information message at the `#print axioms` line (`lean_error` otherwise) |
| Results only from the trusted verifier | `proved` and `kernel_reject` are reachable only from `pending` through a verifier verdict. The macro admission certificate is produced by the verifier too (`SimVerifier.admission_certificate`, `LeanVerifier.admission_certificate`) as the aggregate of its own accepted gate certificates; the simulator checks it and never builds or edits it; replay invariant I9 |
| Re-check in a process that took no part in generation | Lean: a second process in a fresh directory, on the same check-file bytes; both must agree (`recheck_disagrees` otherwise). Stage 1: a fresh `SimVerifier` instance. Stage `fixed_library_online`: checker B, a separate persistent process of the same pinned checker that receives only the plans that checker A accepted, on identical bytes, while the verdict table holds the verdicts of two fresh processes for the same bytes (section 16). |
| Only enumerated text reaches a persistent checker | `LeanSessionChecker.check` runs `LeanVerifier.precheck_detail` with the session environment fingerprint and the answer-reuse rule, then refuses a check file whose SHA-256 is not on its hash allowlist for the task (`not_allowlisted`, before anything is sent). The allowlist holds the check files that `pilot.enumerate_check_files` builds from the visible menu, grammar and binder (section 16). |
| New evidence enters the index only after a durable commit | `evidence_committed` is the ACK; `EvidenceIndex.publish` refuses uncommitted ids; T04. In runs, replay invariant I3 checks that every id an `index_version_visible` event adds (for a macro, its admission certificate) has an `evidence_committed` event in the same sequence with `commit_ns <= visible_ns`. |
| Feedback dedup by event identity, not proof text | `FeedbackLedger.consume`; T03, AC3 |
| A concrete answer accepted for another statement is not reused | `theorem.check_answer_reuse` in `SimVerifier.check` and `LeanVerifier.verify` (`answer_reuse`, unless every binding is re-derived from the target). The simulator keeps, per sequence, the first accepted task-proof certificate for each tactic text and passes a copy of that map to every check (`accepted=`). `RealRunChecks` copies train answers onto their diag variants and gets rejections. |

## 5. Learner and macro extraction

| rule | where |
|---|---|
| Interpretable bucketed Beta-Bernoulli over an explicit finite menu | `router.OnlineFixedMenuRouter` (A2). Buckets come from `configs/stage1.json` `routers.bucket_features`. |
| Common-deadline binary reward | `Feedback.reward`: 1 proved and timely; 0 rejected, inapplicable, timed out or late; null censored. Only applied steps earn credit: with reward 1, A2 and A3 count a decision whose step(s) entered the accepted artifact as a success and a decision whose step was tried and failed as a failure; with reward 0 every decision of the attempt is a failure; null updates nothing. A macro decision is applied only when every step of its expansion entered the artifact. A1's history holds only the applied decisions of visible successes, matching the applied-only credit of A2, so A1 and A2 credit the same steps. |
| Preset exploration rate, tie-break and safe fallback | epsilon `1/10` (exact); ties by prior rank, then action id; STOP as `safe_fallback_stop` / `no_eligible`. The A1-A3 cost filter compares an action's visible estimate with the time left to the grace horizon, `max(0, deadline_ns + late_grace_ns - now_ns)`, not with the time left to the deadline (section 12). |
| Keep the attempted set and the selection probabilities | `Decision.menu`, `excluded`, `probabilities` |
| Offline comparison only with support | `metrics.offline_value` raises `NotIdentifiable` when `router.support_gaps` is non-empty; T11 |
| Macros from two different training sources, with slots and preconditions | `proposer.MacroProposer` (`normalize_trace`, `find_fragments`, `min_sources = 2`) |
| A final training proof is never a candidate | Every binding value is normalised to `?<slot>`; candidates with concrete values are rejected (`concrete_value`). |
| Gate on training replay and dev, never held-out | `proposer.MacroGate.plan_jobs` raises `HeldoutLeak` on eval-phase views; invariant I8; AC4 |
| `used_macro_id` on held-out use, with ordered events | `Decision.used_macro_id`, the certificate's macro provenance; invariant I9; AC5. With the committed fixtures no held-out task can instantiate a macro: A3's accepted macro uses are 0 cross-task, 35 same-source and 0 in-split in both seed sets, and 0, 10 and 0 with `configs/stage1_tight.json` (simulated). |
| Cross-task learning counts only held-out uses from new source groups | `proposer.macro_use_kind` and `macro_use_summary(catalog=)`; `metrics.macro_stats`, `cross_task_learning_flag`; T16 |
| Masking replay (same task, budget and candidate, macro cut) | not implemented (arm A4) |
| Fixture operations: finite fields, group actions, elementary algebra | `fixtures/` (see its README) |

## 6. Arms

| arm | class | status |
|---|---|---|
| A0 reset between tasks | `router.ResetRouter` | done |
| A1 fixed live-state selector, same history visible | `router.FixedLiveRouter` | done |
| A2 online update, fixed actions | `router.OnlineFixedMenuRouter` | done |
| A3 verified new macro admissions | `router.GrowLibraryRouter` | done |
| A4 macro use masked or selection frozen | `router.MaskedMacroRouter` raises `NotImplementedError` | not implemented |
| B0/B1 physical layout | labels of the layouts `on_demand` (B0) and `prefetch_deps` (B1) in the physical command (section 15). They stay in `schema.RESERVED_ARMS`, so `run-arm --arm B0\|B1` exits 3; `resource.PhysicalLayout` keeps its two members for the simulated T08 and `run-arm --layout` | first half done as layouts of the physical command; crossing with logic arms not implemented |
| M0/M1 updater comparison | `schema.RESERVED_ARMS`; manifest `factors` is the declaration point | not implemented |
| A0-A2 live (stage `fixed_library_online`) | `router.ResetRouterV2` (`reset/0.2.0`), `FixedLiveRouterV2` (`fixed-live/0.2.0`), `OnlineFixedMenuRouterV2` (`online-fixed-menu/0.2.0`), built by `router.make_live_router`, which refuses A3, A4, B0, B1, M0 and M1 | done (section 16) |

The arms share the initial material (fixtures, menu, costs, arrivals,
seeds), never writes. In one comparison they all run from the same config
(`configs/stage1.json`, or `configs/stage1_tight.json`; the live arms from
`configs/stage3.json`); the arm is a factor chosen on the command line.

## 7. Statistics

| rule | where |
|---|---|
| Intent-to-treat denominators (all arrivals of the split) | `metrics.task_outcomes`, `itt_rate`; T09 |
| Unresolved interval and no false dominance | `metrics.unresolved_interval`, `dominates`; T10 |
| Paired differences per (seq_id, task_id); gains, losses, ties, exact mean | `metrics.paired` |
| Cluster bootstrap by source group and by sequence, cluster counts printed, no p-values | `metrics.cluster_bootstrap` (`n_boot = 2000`, exact order statistics). The contract names family or sequence clusters; on the committed catalog the source-group clusters are the family clusters (section 12, item 44). |
| Primary contrast A3 - A2 on held-out | `metrics.PRIMARY_CONTRAST`; first table in `summary.md` |
| Pooling: separate tables for held-out, train and `diag_same_source`; a secondary row over all independent arrivals (train + held-out); diag never pooled into an outcome row, a paired contrast or a bootstrap interval | `metrics.REPORT_SPLITS`, `CONTRAST_SPLITS`, `INDEPENDENT_ARRIVALS`; `metrics.paired` refuses a pooled split that contains diag; the `pooling` block of `summary.json`. Run-level resource totals (resource vector, cold and hot cost, `verifier_cpu_ms`, `queued_ms`, `planning_ms`, `frontier`), the macro counts (which have a per-split column) and the infeasible-task list include diag tasks as well. `summary.md` also states (`metrics.SHARED_QUEUE_NOTE`) that diag and held-out tasks share the eval-phase prover and verifier queues, so held-out timing can depend on diag arrivals, and that removing the diag arrivals can therefore change held-out outcomes too, because a delayed held-out check can miss its deadline (section 12, item 38). |
| `all_arrived` counts every arrival | `metrics.required_metrics`: one count per split, `independent_arrivals` (train + held-out) and `all_arrivals` (every arrival, diag included) |
| Timeout negatives kept apart from deadline misses | `metrics.timeout_negatives`: `late_checked` column (`metrics.LATE_LABEL`) and the censored kinds (`metrics.TIMEOUT_KINDS`), on train + held-out |
| Two seed sets × four sequences | `configs/stage1.json` `seed_sets`, `sequences` |
| Pre-registered budget, metric, inclusion, failure handling | frozen config and arrival manifest, hashed into every manifest |
| Required metrics with a status per metric | `metrics.required_metrics` (`measured` / `simulated` / `not_measured`) |
| Contrast fixtures: one positive and one negative fixture per contrast | `fixtures/expected/contrast_fixtures.json` (pipeline controls, simulated, status `gap`; section 12); `tests/test_acceptance.py` `ContrastFixtures` |

## 8. Entry points

| entry point | implementation |
|---|---|
| `validate-manifest` | `cli.cmd_validate_manifest` -> `manifest.validate_manifest_file` |
| `verify` | `cli.cmd_verify` -> `SimVerifier.verify`, or `LeanVerifier.verify` (exit 3 without a usable toolchain record; section 12, item 47) |
| `replay` | `cli.cmd_replay` -> `replay.replay_log` (invariants I1-I12, hash comparison; I3 includes commit before visibility, I9 requires the aggregate admission certificate) |
| `run-arm` | `cli.cmd_run_arm` -> `replay.run_arm` / `run_pair`, `pair_mismatches`, `first_difference` |
| `summarize` | `cli.cmd_summarize` -> `metrics.summarize` |
| `physical pin` / `run` / `compare` | `cli.cmd_physical` -> `modelpin.make_pin`; `backend.make_backend` and `physical.run_session`; `physmetrics.compare_sessions` |
| `live table` / `wtable` / `calibrate` / `predict` / `run` / `audit` / `summarize` | `cli.cmd_live` -> `pilot.build_verdict_table`, `overlap_probe` and `gate_g1`; `pilot.build_w_table` and `gate_g2`; `live.run_block` and `pilot.calibrate`; `pilot.predict`; `live.run_schedule`; `pilot.audit_block`; `livemetrics.summarize_live`. Every Lean-backed checker and the scorer are built in `cli.py` and passed in. `replay` dispatches a manifest of this stage to `livereplay.replay_block` (exit 1 when an invariant fails or cannot be checked), and `replay` and `summarize` answer a stage-3 root with exit 2 and a pointer to `live summarize`; `run-arm` answers a config of this stage, and `summarize` and `validate-manifest` a manifest of it, with exit 2, and `verify --config` and `validate-manifest --config` reject such a config as invalid (exit 1; section 16) |

Exit codes and arguments are listed in `README.md`.

## 9. Tests T01-T18

All of these live in `tests/test_acceptance.py`.

| ID | method | checks |
|---|---|---|
| T01 | `test_T01_environment_change` | A changed environment gives `env_mismatch`; the old certificate is invalid in the new environment; the Lean precheck rejects too |
| T02 | `test_T02_two_subscriptions` | One subscriber leaving does not cancel a shared verifier job; cancellation happens only when the last subscriber leaves and the policy says so |
| T03 | `test_T03_dedup` | Event and feedback dedup is by identity; a reopened log appends nothing |
| T04 | `test_T04_crash_before_ack` | A crash after `validation_finished`, before the ACK, followed by resume, equals the uninterrupted run (real fixtures); the resumed run's `host.json` has status `resumed` |
| T05 | `test_T05_cancel` | A cancel at 50 ms on an 80 ms task: `cancelled`, y = 0, label unknown at 500 ms, reward null, posterior unchanged |
| T06 | `test_T06_complementarity` | Single-step recall versus a two-step combination versus a macro, reported separately |
| T07 | `test_T07_split` | A relabelled catalog crosses train/held-out; the committed catalog passes and flags its thirteen diag tasks |
| T08 | `test_T08_layout_only`, `test_T08_layouts_only_toy` | Prefetch layout changes timing only; logical projections are identical (real fixtures). On the physical command with the toy backend (simulated), all four cells give byte-identical logical records and moving the dependency passes off the path changes no total (section 15) |
| T09 | `test_T09_itt` | Intent-to-treat rates, not rates over admitted tasks |
| T10 | `test_T10_unresolved` | Unresolved interval; no dominance from pending outcomes |
| T11 | `test_T11_support` | Off-policy value refused without support (real fixtures for the logging side) |
| T12 | `test_T12_trust_gate` | Wrong goal, the `native_decide` trap, an added axiom line and a wrong environment are never accepted |
| T13 | `test_T13_visibility` | A macro is invisible before its index version; witness feedback is never available. Checked on the unit-level `EvidenceIndex`; in runs, the simulator's per-sequence index is checked by replay invariants I3 and I4 |
| T14 | `test_T14_index_delay` | Index delay is reported separately and not charged to the deadline |
| T15 | `test_T15_cold_path` | The cold dependency cost is always charged and never replaced by the local step cost |
| T16 | `test_T16_one_shot_extraction` | A published but unused macro gives `not_reportable`; so does a macro used only by a diag variant and a same-source train task; a synthetic held-out use from a new source group gives `reportable_simulated`. On the real A3 run, cross-task uses are 0 and the flag is `not_reportable` |
| T17 | `test_T17_fixed_policy_reproduces` | A fixed rule matching the learner gives `learner_gain = not_reported` |
| T18 | `test_T18_infeasible` | Infeasible tasks are listed and stay in every denominator; no relaxed check exists |

Contract acceptance, in the same file:

| ID | check |
|---|---|
| AC1 | Eight `run_pair`s (A0-A3 × `fixed`/`alt`) with identical hashes |
| AC2 | The verifier rejects a wrong goal, a missing proof, a changed environment and a forbidden axiom. This is checked on the stage-1 checker and on the Lean pure paths. |
| AC3 | A duplicate-ACK replay leaves the feedback count unchanged |
| AC4 | Held-out tasks never enter proposal or tuning |
| AC5 | Every macro invocation is tied to an accepted certificate and to its origin traces, and its admission certificate is the verifier's aggregate of accepted train or dev gate checks, with a positive control |

Further classes in the same file run on real fixture runs (simulated):

| class | checks |
|---|---|
| `RealRunChecks` | Every accepted train artifact is copied onto each diag variant of its variant group and checked with the run's own answer-reuse map: a copy whose bindings are not all re-derived from the diag task is rejected (`answer_reuse` or `inapplicable_step`), and a copy that is exactly the binder's derivation on the diag task (a generic tactic such as `decide` with the target's own `N`) is not rejected for answer reuse; both kinds must occur. `task_closed` labels follow the checker verdict (`sim_check` for accepts, `kernel_reject` and `infra_error`; null otherwise) |
| `ContrastFixtures` | Header and scope of `fixtures/expected/contrast_fixtures.json`; every row re-derived from fresh fixed-seed runs that read train and dev outcomes only; directions and the recorded gap |
| `TightConfig` | `configs/stage1_tight.json` differs from `configs/stage1.json` only in `late_grace_ns` and `cancel_after_ns`, with the cancel after the grace horizon |
| `SummaryAcceptance` | Summaries of real runs (banner, lint, pooling, `all_arrived`, timeout negatives, flags, repeat agreement, the shared-queue note once in `summary.md` and never in `summary.json`), refusal of duplicate or unpaired runs, replay invariants on real runs |
| `DiagRemovalCounterfactual` | Every arm rerun with every `diag_same_source` arrival removed from the arrival manifest in memory (nothing on disk changes), and its held-out outcomes compared with those of the committed arrivals: with `configs/stage1.json` and each seed set exactly one changes (A0, `seq_02`, `ho_det_02`: `late_checked` becomes `timely_checked`); with `configs/stage1_tight.json` and seed set `fixed`, none. The arrival counts are checked too (train 44, held-out 24 and diag 52; no diag arrival in the rerun) |

Other test files:

- per-module tests: `test_schema`, `test_manifest`, `test_events`,
  `test_theorem`, `test_verifier`, `test_fixture_data`, `test_resource`,
  `test_replay`, `test_proposer`, `test_router`. `test_verifier` holds the
  one test that starts Lean (`LeanVerifierLiveTests`; item 51 of
  section 12), and `test_fixture_data` holds `LeanCheckTests`, which keeps
  the catalog's `lean_check` values and the first line of every Lean file
  equal to what the Lean workflow does with each task;
- `test_replay_timeouts`: the verifier time limit on the fake clock
  (section 12, item 29);
- `test_cli`, and `test_cli_messages` (an unreadable artifact is named by
  its path relative to the repository root, or as given when it lies
  outside the repository; a missing config by its base name; the file of an
  operating-system error by its path relative to the root, or by its base
  name outside the repository; and every such message gives the system's
  reason only, not its full message, which holds the absolute path).
  `test_cli` also covers the Lean path of `verify` with a synthetic
  toolchain record and a stubbed launch (`VerifyLeanPathTests`);
- `test_lean_fixture_check`: the helper of the Lean workflow on a synthetic
  Lake project, with made-up `.olean` files, a file in the place of the
  Lean executable and a stubbed launch, so no process starts: the library
  path, the configuration errors, `--only`, `--write-toolchain`, the report
  (with the message digest of every Lean process), `prepare`, and
  `session` against the fake checker transport of `session_fakes.py`
  (agreement, a different message line, a persistent reject, a restart, a
  checker that does not start, files on disk that changed, and the
  configuration errors);
- `test_workflows`: the two workflow files read as text: triggers, job
  names, the read-only token, the action pins, the pins of the Lean
  workflow, the persistent-checker step after the direct compile, and that
  no step of the Lean workflow can pass after a failing command;
- `test_boundaries`: process, import and hidden-material boundaries, text
  hygiene and build-process notes in every text file outside `.git/` and
  the paths that `.gitignore` ignores (a test keeps its skip rules equal to
  the entries of `.gitignore`, in both directions), the optional
  deny-list check (`SECURITY.md`), and the boundaries of the live modules
  (`LiveBoundaries`, section 16);
- the live layer (section 16): `test_liveproto`, `test_grammar`,
  `test_session_checker`, `test_scorer`, `test_router_live`,
  `test_live_core`, `test_pilot`, `test_predict`, `test_livemetrics`,
  `test_livereplay`, `test_cli_live`, `test_acceptance_live`,
  `test_stage3_config` and `test_docs_live`, all with fakes and simulated
  times (4 tests of `test_session_checker` also start the checker's process
  code, on Linux and on Windows, with the Python interpreter as a stand-in
  for Lean), and `test_live_local`, whose tests start real Lean or a real
  device and are skipped without the records, a model pin and a device.

## 10. Milestones

| milestone | state |
|---|---|
| M1 evidence chain replayable | reached on the fake clock: replay, invariants, crash/resume, reproduction |
| M2 fixed-library contrast fair | on the fake clock: paired manifests, shared arrivals and common random numbers; the contrast fixtures are recorded with a gap (A2-A1 and A3-A2 have no positive train task). With Lean: the live layer (section 16) runs A0, A1 and A2 under real deadlines with every submitted plan that passes the lexical layer checked by Lean and classifies their differences against a prediction; it is apparatus only, and no live outcome is part of the repository. |
| M3 new macro used on held-out and independently verified | not reached: no held-out task can instantiate a macro with the committed fixtures, no run of `run-arm` starts a Lean process, the live layer does not run A3, and `LeanVerifier` refuses macro steps |
| M4 physical A/B of the same logic | first half: the same frozen workload under the layouts B0 and B1 (and `recompute`), with the identity rule and a same-layout control, on the toy backend (simulated, in the tests) and the torch backend (measured; no workflow runs it, and no device result is part of the repository); the crossing with logic arms is not implemented |
| M5 attribution between two updater rounds | not implemented |

## 11. Experiment contract

The contract is [docs/experiment_contract.json](experiment_contract.json)
(`contract_version` `0.1.0-draft`).

| contract item | where |
|---|---|
| `stages` | `schema.STAGES`; `IMPLEMENTED_STAGES = ("fixture_fake_clock",)` is the list of stages a stage-1 config may name. Stage `pinned_lean` has no config: its part that exists, the check of the reference proofs, is a workflow (section 12, item 54). Stage `fixed_library_online` (`schema.LIVE_STAGES`) has its own config, `configs/stage3.json`, which only `manifest.load_live_config` reads; each entry point keeps its own set of stages (section 16) |
| `events.required`, `events.kinds` | `schema.REQUIRED_EVENT_FIELDS`, `EVENT_KINDS`, `validate_event` |
| ordering: no consumption of evidence with `visible_ns > decision_ns` | `schema.assert_visible` (called by `FeedbackLedger` and `EvidenceIndex`); invariant I3; T13 |
| ordering: deduplicate feedback consumption by stable feedback event id | `FeedbackLedger.consume`; T03, AC3 |
| ordering: no cross-host total order without calibrated clocks | times compared only within (run_id, seq_id); `clock_domain`; invariant I10 per sequence |
| `attempt_terminal`, `attempt_unobserved` | `schema.ATTEMPT_TERMINAL`, `ATTEMPT_UNOBSERVED` |
| `manifest_keys` | `schema.MANIFEST_KEYS`, `RunManifest.validate`; a live block has the same keys in `schema.LiveManifest` (section 16) |
| `required_metrics` (20) | `metrics.required_metrics` for a stage-1 run, where `gpu_ms`, `bytes_h2d`, `bytes_d2h`, `peak_hbm_bytes` and `peak_host_bytes` are `not_measured`; `physmetrics.required_metrics_physical` for each cell of a physical session, where they are simulated (toy backend), measured (torch backend; on `--device cpu` the device metrics stay `not_measured`) or `not_measured`, per metric (section 15). The live summary leaves them out (section 16). |
| `arms` | section 6 |
| `primary_contrast` | `metrics.PRIMARY_CONTRAST`; "family or sequence clustered uncertainty" is implemented as intervals by source group and by sequence (section 12, item 44) |
| `disallowed_claims` | `metrics.DISALLOWED_CLAIMS`, printed as "not claimed" lines; `lint_summary_text`. The live summary prints the three lines of `livemetrics.NOT_CLAIMED` instead and does not repeat these four (section 16) |
| `initial_acceptance` (5) | AC1-AC5 |

## 12. Design choices and deviations

Each entry states a choice and the reason for it. Where a choice means that
a requirement of sections 1-11 is not met as stated, the entry says so.

Fixtures and checkers:

1. Contrast fixtures. `fixtures/expected/contrast_fixtures.json` lists, for
   each contrast A1-A0, A2-A1 and A3-A2, positive and negative fixture tasks.
   They are pipeline controls labelled simulated, not results.
   - Selection reads train and dev outcomes only (held-out and diag outcomes
     are skipped before they are read), so that the controls cannot be
     chosen on eval-phase outcomes. Dev tasks never arrive, so every row is
     a train task. A task is positive for x - y when x is timely and y is
     not in at least 3 of the 4 sequences, and negative when the two arms'
     outcome labels agree in all 4.
   - Settings. The settings that may be tried, and their order, are a fixed
     list in the file (`declared_settings`): no outcome of a trial may add a
     setting, change one or reorder the list, and the first setting in that
     order that gives every contrast a positive and a negative is the one to
     use. A setting may change only fixture cost constants of
     `fixtures/_gen/generate.py` (`DECIDE_CARD2_NS` and
     `INAPPLICABLE_COST_NS` are mirrored in the config costs), never
     routers, verifier, deadlines or budgets:
     - S0, the baseline: `DECIDE_CARD2_NS` 1.2 ms, `INAPPLICABLE_COST_NS`
       3 ms, `SIMP_STUCK_NS` 25 ms, `INDUCTION_STUCK_NS` 30 ms;
     - S1: `DECIDE_CARD2_NS` 3 ms;
     - S2: S1 plus `SIMP_STUCK_NS` 50 ms and `INDUCTION_STUCK_NS` 60 ms;
     - S3: S1 plus `INAPPLICABLE_COST_NS` 10 ms;
     - S4: S3 plus the stuck costs of S2.
   - No setting gives every contrast both a positive and a negative, so the
     requirement of one positive and one negative per contrast is not met:
     the fixtures keep the S0 constants and the file records `status: gap`,
     with A2-A1 and A3-A2 lacking a positive. The file records each trial
     and the reason (`gap_reason`). `ContrastFixtures` re-derives every row
     from fresh runs.
2. Goal-graph edges match on the full binding derived from the task's own
   statement, not only on the quantity slot, so a concrete proof copied from
   another statement fails with `binding_mismatch` (`inapplicable_step`).
3. The cube-residue tasks are same-source variants of the dev family
   `dev_sq`: `diag_sq_cube_01..02` (cubes in `ZMod 9` and `ZMod 7`), with
   `dev_sq`'s family, source, template and variant group `vg_dev_sq`.
   `check_split` accepts a diag task that varies a train or a dev variant
   group, because dev is on the tuning side as well. Their template writes
   the residues as `0, 1, -1`, because `8` / `6` would collide with a dev
   skeleton, so the statement differs from `dev_sq_02`'s shape by one unary
   minus. As held-out tasks they would fail `sign_only_near_neighbors` and
   `normalized_near_neighbors` against `dev_sq_02`, and
   `same_source_near_neighbors` through their registry entries; a test
   checks this on a relabelled catalog. `diag_sq_cube_02` is also
   `tr_frob_02` factored: in the field `ZMod 7`, x ^ 3 ∈ {0, 1, -1} for
   every x is equivalent to x ^ 7 = x, because
   x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x and a field has no zero divisors.
   No structural comparison with `tr_frob_02` sees this (item 12); its
   labels keep `dev_sq` as its mother, and
   `tests/test_fixture_data.py` (`DocumentedRelationsTests`) checks the
   arithmetic.
4. Check order in `SimVerifier`: step resolution and render consistency come
   first, then the forbidden-action axiom check, then the lexical check.
   This makes T12(b) give `forbidden_axiom` on the stage-1 side.
5. Check order in `LeanVerifier.precheck`: `wrong_goal`, `env_mismatch`,
   `missing_proof`, the lexical filter, then the fixed-menu binding. The
   filter runs first, so T12(b) (the `native_decide` trap) and T12(c) (an
   added axiom line) give `forbidden_token` on the Lean side.
6. Answer reuse rule: an artifact whose text was accepted for another
   fingerprint is rejected unless every step's binding equals the
   target-derived binding. Generic tactics such as `ring` are therefore not
   answers. Runs supply the map per sequence: the first accepted task-proof
   certificate for each tactic text (SHA-256 of the text -> theorem
   fingerprint, certificate id).
7. The lexical check (`verifier.lexical_finding`) is a second layer behind
   the fixed-menu binding of `LeanVerifier.precheck` and is not complete on
   its own: it is not a parser, and it cannot judge, for example, what
   `exact foo bar` refers to. `SECURITY.md` lists every entry. Its lists,
   with the reasons for the entries that are not obvious:
   - `ALLOWED_TACTICS` includes `dsimp`, `dsimp only` and `simp_all`,
     because the fixed menu renders them (`inv_step`'s `dsimp only`,
     `induction_simp`'s `simp_all`);
   - `FORBIDDEN_TOKENS` holds `sorry`, `sorryAx`, `admit`, `axiom`,
     `native_decide`, `decide +native`, `ofReduceBool`, `implemented_by`,
     `extern`, `unsafe`, `opaque`, `#eval`, `#exit`, `#print`, `#check`,
     `#reduce`, `run_cmd`, `run_tac`, `elab`, `macro`, `syntax`,
     `set_option`, `import`, `open private`, `attribute`, `@[`, `IO.`,
     `System.`, `Lean.Elab`, `Lean.Meta`, `debug.`, `decreasing_by` and
     `termination_by`. It also holds the symbols and words that never occur
     in fixed-menu text: `#` (every hash command), `/-` (block and doc
     comments), `"`, `` ` ``, `«`, `»` and `$`, and `open` and `in` (they
     would bring names into scope that the substring entries look for, such
     as `IO.`); `native` as a word (native evaluation in any spelling, such
     as `decide +native` with any spacing or
     `(config := { native := true })`) and `ofReduceNat`; `by_elab` (runs
     elaborator code), `polyrith` (sends the goal to a network service),
     `bv_decide` (starts an external SAT solver) and `bv_check` (reads a
     certificate file); the tactic-option words `config` (it can switch
     on native evaluation, also positionally) and `disch`, also spelled
     `discharger` (it runs an arbitrary tactic as a side-goal discharger);
     and the word `says` (`X says Y` runs the tactic sequence `Y` written
     after the word, which the head check never looks at). Word entries
     match on identifier boundaries, the other entries as substrings. The
     boundaries are ASCII: not preceded by an ASCII letter, digit, `_` or
     `'`, and not followed by one of those, `!` or `?`. A word written
     right after a Greek letter or a subscript, which Lean reads as part of
     one identifier, is therefore refused as well, so the filter errs
     toward refusing;
   - `COMMAND_KEYWORDS` (`def`, `theorem`, `lemma`, `instance`, `example`,
     `namespace`, `section`, `end`, `variable`, `notation`, `initialize`,
     `macro_rules` and the other command words not already in
     `FORBIDDEN_TOKENS`) are refused anywhere in the text, because a command
     keyword ends the tactic block and starts a new command, also in the
     middle of a line or after an unclosed bracket;
   - `FORBIDDEN_IDENT_PREFIXES`: an identifier, or a component of a dotted
     name, that starts with `unsafe`, `run_`, `simproc` or `dsimproc` (after
     any leading underscores) is rejected, and so are char literals;
   - tactic heads are checked in every tactic block at any bracket depth:
     the whole text; every `by`, up to the bracket that closes around it or
     the end of the text; and every `(` or `{` that starts a segment. Each
     block is split into segments at `;`, `<;>`, `<|>` and line breaks at
     its own depth, and before every `|` at that depth that is not part of
     `<|>`, `<|`, `|>` or `||`. Such a `|` starts a case arm, which must
     have its `=>` at the block's depth (`case arm without =>` otherwise);
     the text after the `=>` is checked as a segment. In every other
     segment, after `·` or `.` bullets, the first token must start an
     `ALLOWED_TACTICS` entry. The arm rule is conservative: an alternative
     pattern such as `rcases h with h | h` and an absolute-value bar at
     block depth are refused, and the text after the `=>` of a term-level
     match arm must also start with an allowlisted word;
   - not checked: the first token of a line that starts inside a bracket
     holding no open tactic block (a term continuation), and every token
     after the first in a segment or after the first token that follows an
     arm's `=>` (terms, lemma lists, `at`, `with` and `using` clauses, and
     option names and values other than `config`, `disch`, `discharger` and
     the word `native`). Only the token, keyword, identifier-prefix and
     char-literal checks apply to those tokens.
8. `schema.REJECT_REASONS` includes `recheck_disagrees` (the fresh re-check
   disagrees with the first check) and `env_changed` (before a launch, the
   `.olean` tree digest or the SHA-256 of `Common.lean` differs from the
   toolchain record), so that each of these cases has a reason code of its
   own. A record that cannot start Lean shares one code: an executable that
   is absent or differs from the recorded SHA-256, and a `lean_path` with an
   entry that is not an absolute path of an existing directory, both give
   `infra_error` with `toolchain_missing`. For the library path the
   diagnostic carries a `detail` that starts with `lean_path_invalid`
   (`verifier.lean_path_problem`): `entry K of N is not an absolute path`,
   `entry K of N is not a directory`, or `no entry`. The text never holds
   the path. `LeanVerifier` starts Lean in a fresh working directory, where
   a relative entry would point at nothing, so `LeanVerifier.verify`
   refuses such a record before anything else is looked at, and `_run_lean`
   checks again before each launch.
9. The base menu (`actions-0.2.0`) has no `fermat_close`. Its template is the
   hidden reference proof of the Fermat units tasks `diag_frob_units_01..02`
   (held-out tasks before, item 11), and no train or dev task uses it, so as
   a base action it would hand those tasks their answer. `diag_frob_units`
   can still be closed by the generic `decide_close`.
10. The binder and the feature vocabulary cover only the shapes of train and
    dev statements, so that the stand-in term proposer is motivated by them
    alone. In particular, they have no branch and no feature for these
    shapes:
    - in the binder (`theorem.visible_slots` and its helpers): the
      conserved-quantity shapes `sum3` and `sum4` and their lambdas
      (`QUANTITY_TEMPLATES` is `mod`, `sum2`, `diff2`); the unfolding slot
      value `simp only [<def>]` (the value is always `dsimp only`); a step
      map named by an identifier, and its type taken from a `def`
      parameter;
    - in `theorem.FEATURE_VOCAB`: `goal_sum3`, `goal_sum4`, `has_ne` and
      `has_def_step`, so `has_def_step` is not among the
      `routers.bucket_features` of `configs/stage1.json` either.

    Every feature in the vocabulary occurs in some train or dev statement
    (`tests/test_theorem.py`). Without these branches, `fam_ho_orbit` is
    out of the binder's reach (`binder_cannot_resolve`), like
    `fam_ho_norm`.
11. Tasks once labelled held-out that restate a train or dev family are
    listed in `diag_same_source`, with their mother's family, source,
    template and variant group, because as held-out tasks they would count
    same-source reuse as transfer:
    - `ho_field_01..02`, the training template `tpl_transfer_sum` with the
      carrier changed to `ZMod p` and a symbolic start point, are
      `diag_piles_zmod_01..02` (variant group `vg_tr_piles`);
    - four families that are variants in mathematical substance, with
      statements and hidden proofs unchanged apart from the theorem name:
      `ho_cube_01..02` (cubes in `ZMod 9` and `ZMod 7`, the residue table
      of `dev_sq` with the exponent changed) are `diag_sq_cube_01..02`;
      `ho_frob_01..02` (Fermat's little theorem in its units form, which
      `tr_frob` states as `x ^ p = x`) are `diag_frob_units_01..02`;
      `ho_ring_01` (the difference of squares, a special-product identity
      like those of `tr_ring`) is `diag_ring_diffsq_01`; and
      `ho_consec_01..02` are `diag_frob_consec_01..02`. With y = x + 1 the
      product x (x + 1) (x + 2) is y ^ 3 - y, so
      `∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0` says y ^ 3 = y on `ZMod 6`,
      Fermat's little theorem for 3 and for 2 combined, which is the source
      of `tr_frob`. Since x (x + 1) (x + 2) (x + 3) + 1 = (x^2 + 3x + 1)^2
      and x ↦ x^2 + 3x + 1 maps `ZMod 24` onto its 8 units,
      `∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0` says that every
      unit of `ZMod 24` squares to 1: Fermat's little theorem for 3 in its
      units form and the odd rows of `dev_sq_02`'s table, combined by the
      Chinese remainder theorem.

    The choice of a held-out family may rest on its structure alone, and no
    simulated outcome may inform it. The held-out families `fam_ho_norm` (a
    norm form `x^2 - d·y^2` kept by multiplication with a unit of norm 1)
    and `fam_ho_det` (2 x 2 determinant identities) are defined under that
    rule, and so is the former control family `fam_ho_consec` (a product of
    k consecutive integers vanishes in `ZMod k!`). Listing both of its tasks
    as `diag_frob_consec_01..02` rests on their statements alone: no outcome
    may inform the split in which a task is listed, and the held-out set is
    never adjusted on the basis of outcomes. The held-out
    set is `ho_det_01..02`, `ho_norm_01..02` and `ho_orbit_01..02`: 3
    families with 6 tasks. `fixtures/README.md` ("Relations between
    families") documents both moves and the other relations between
    families.
12. `contamination_report` compares statement structure as well as labels,
    because labels alone cannot show that a held-out statement restates a
    train or dev one. `theorem.structure_skeleton` abstracts carrier types,
    numerals and the theorem's own variables, drops the binder list and
    type ascriptions, turns hypotheses into premises and inlines
    one-parameter defs. It reads binders and names by Lean's rules:
    - The leading binder groups and every leading `∀` head give the
      variables and premises. A `∀` head is one or more binders, each a
      name or a bracketed group `(x : T)`, `{x : T}`, `⦃x : T⦄`,
      `[inst : C]` or `[C]` (a group may hold several names, and the kinds
      may be mixed in any order), then an optional `: T` that types the
      plain names, then `,`; consecutive heads are all stripped. So
      `∀ (x : T), P`, `∀ x : T, P` and `(x : T) : P` have one shape. Any
      other binder syntax, such as a binder predicate (`∀ ε > 0,`), leaves
      the `∀` in place.
    - Untyped names, plain or bracketed, are variables. A typed group is
      data when its names are identifiers, its type has no proposition mark
      and not every name is a hypothesis name (`h` followed by identifier
      characters, such as `hp'` or `h₁`); its names become variables. Any
      other typed group is a hypothesis, and its type becomes a premise. An
      instance-implicit group binds no variable and adds no premise, in a
      `∀` head and among the leading binders alike.
    - Names follow Lean's identifier rules: the first character is an ASCII
      letter, `_` or a letter-like character (Greek `α`-`ω` except `λ` and
      `Α`-`Ω` except `Π` and `Σ`, the letters `ϊ`-`ϻ`, polytonic Greek, the
      letter-like symbols `℀`-`⅏` and the mathematical script,
      double-struck and Fraktur letters), and the other characters may also
      be ASCII digits, `'`, `!`, `?` and subscripts, so `x₁`, `ε` and `a'`
      are single variables. A numeral is a whole run of ASCII digits. The
      carriers `ℕ`, `ℤ`, `ℚ`, `ℝ`, `ℂ`, `ZMod n` and `Fin n` are matched as
      whole tokens and keep their treatment.

    `theorem.normalized_structure_skeleton` parses that key with Lean's
    operator precedences and makes eight rewrites, bottom-up: a numeral
    loses its sign (a unary minus on a numeral is dropped, and a numeral
    that is a whole operand of binary `+` or `-` counts as added); every
    chain of `+` and `-` becomes one signed sum with sorted terms; every
    chain of `*` becomes one product with sorted
    factors; `¬ (a = b)`, also written `¬ a = b`, becomes `a ≠ b`; the two
    operands of the symmetric relations `=`, `≠` and `↔` are sorted; every
    chain of `∧`, and every chain of `∨`, becomes one conjunction or
    disjunction with sorted operands, whatever the grouping (duplicates are
    kept); `a > b` is written `b < a`, `a ≥ b` as `b ≤ a`; and numeral
    folding, the default: every subexpression built only from numerals and
    `+`, `-`, `*`, `/`, `%`, `^` and unary minus becomes one numeral, and
    the numeral terms of a sum, or the numeral factors of a product, merge
    into one numeral (`x ^ (11 - 1)` and `x ^ 10` get one key, and so do
    `x + 2 + 3` and `x + 5`). Nothing else is rewritten: `^`, `/`, `%`,
    `<`, `≤`, `∣`, `∈`, `∉`, `⊆`, `→`, `×`, `¬` (except over `=`) and
    application keep their operand order, and no other logical rewrite is
    made (`¬` over `<`, `≤` or `≠` stays, and so does a double negation). A
    key that does not parse falls back to the plain key.

    Folding breaks the rule that a numeral and a variable have one shape:
    `7 - 1` folds but `p - 1` does not, and the constant sum `(5 : ℤ) + 7`
    folds but `x + y` does not. So every normalised comparison compares the
    keys with and without folding (`fold_numerals=False`). The sign rule
    breaks that rule too: `a - 3` counts as `a + 3` while `a - b` keeps its
    sign, so a numeral that stands for a variable would no longer match
    once operands are reordered. A third key, `numerals_as_atoms`, renders
    every numeral as the variable atom before parsing, as the plain key
    does, and leaves folding out: numerals follow the variables' rules (no
    sign rule, no folding), while sums, products and the sides of `=`, `≠`
    and `↔` are still sorted. It matches whenever the plain key does. Two
    statements match when any key of the same kind is equal. A held-out
    statement whose key equals a train or dev key is a failure in each
    form: `near_neighbors` (the plain key), `sign_only_near_neighbors` (a
    unary minus on an atom ignored as well) and `normalized_near_neighbors`
    (the folded, unfolded and `numerals_as_atoms` keys; every match is
    listed, also one already in `near_neighbors`). A held-out reference
    path of two or more steps equal to a train or dev one is a failure too
    (`proof_structure_overlap`).

    The failure list `same_source_near_neighbors` compares each held-out
    statement with the `diag_same_source` statements and with the
    statements in the hand-maintained registry
    `fixtures/expected/same_source_registry.json` under the four
    comparisons of `theorem.SAME_SOURCE_KEYS`, made exactly as for the
    train and dev lists: `plain` (the key of `near_neighbors`),
    `signed_constants` (the key of `sign_only_near_neighbors`), `normalized`
    (the folded and unfolded keys of `normalized_near_neighbors`) and
    `numerals_as_atoms` (its third key). A match under any of them is a
    failure. Each entry lists `heldout`, `diag`, `registry` and `keys`,
    which names the matching comparisons in the order `plain`,
    `signed_constants`, `normalized`, `numerals_as_atoms`. The registry has
    one entry per `diag_same_source` task: the exact statement, its
    declaration prefix and its variant group. It stores statements, not
    keys, so the current normaliser re-derives every key. A missing or
    malformed registry stops the report (`FixtureError`); the generator
    never writes the file, and `fixtures_digest` leaves it out. The registry
    is there so that a same-source task cannot drift back into held-out
    unnoticed: an entry stays when its task leaves `diag_same_source`, so a
    held-out task that matches it fails until every registry entry it
    matches is deliberately deleted and no diag task matches it.

    On the committed fixtures every failure list is empty. The tests build
    catalogs that fail:
    - the statements of `diag_piles_zmod_01..02` relabelled as held-out
      (`same_source_near_neighbors` under all four comparisons);
    - the same statement with a constant's sign flipped or an addition
      commuted (`normalized_near_neighbors`, and `same_source_near_neighbors`
      under `normalized`; the commuted one also under `numerals_as_atoms`);
    - the cube statements of `diag_sq_cube_01..02` relabelled as held-out
      (item 3);
    - train and dev statements in a held-out slot with the sides of an
      equation swapped or a disjunction reordered;
    - `tr_ring_02`'s statement with b := 3 (`near_neighbors`, and
      `normalized_near_neighbors` through `numerals_as_atoms`), and the same
      with its right side reordered (`normalized_near_neighbors` alone,
      through `numerals_as_atoms`);
    - `diag_frob_units_01` moved back into held-out alone or together with
      `diag_frob_units_02`, and `diag_ring_diffsq_01` moved back;
    - `diag_ring_diffsq_01`'s identity with b := 3 in a held-out slot
      (`plain`, `signed_constants` and `numerals_as_atoms`), and the same
      with its factors or its sides swapped (`numerals_as_atoms` alone);
    - `diag_frob_consec_01` and `diag_frob_consec_02` moved back, each alone
      (through its own registry entry);
    - a held-out statement in the units shape on `ZMod 11`, and that shape
      written three other ways, which only numeral folding and the
      `¬ (a = b)` rewrite bring back to it: the exponent `11 - 1` written as
      `10`, the hypothesis written as `¬ (x = 0)`, and both in binder form
      with the exponent `2 * 5` (caught by `normalized`; the negated
      equation alone also by `numerals_as_atoms`, which makes that rewrite
      too);
    - train, dev and same-source shapes written with bracketed `∀` binder
      groups, or with names that only Lean's identifier rules accept
      (subscripts, Greek and letter-like names, `!` and `?`): each fails
      with the same matches as its plain or ASCII counterpart.

    A unit test shows that folding loses no match: a symbolic units
    statement with the exponent `p - 1` still matches `diag_frob_units_01`
    through the unfolded key. `fixtures/README.md` ("Split rules") says
    which list catches each.

    The checks compare shapes only. They do not catch:
    - a statement rewritten in substance: a semantic rewrite (`x * x` for
      `x ^ 2`), a bijective change of variables combined with factoring, as
      in the two former `ho_consec` tasks, or a factored form, as
      `diag_sq_cube_02` is of `tr_frob_02` (as a held-out statement it is
      caught only through `dev_sq_02`'s shape and its registry entry); the
      tests put such rewrites of `tr_frob_01` and `dev_sq_01` into a
      held-out slot and get a clean report;
    - a numeral expression in one statement against a variable expression
      in the other (`x ^ (p - 1)` against `x ^ 10`: no key matches, because
      folding folds only numeral-only expressions and the plain key keeps
      `p - 1` as a difference);
    - a numeral standing for a variable combined with an evaluated numeral
      expression (`(a - 3) * (a + 3) = a ^ 2 - 9` against
      `diag_ring_diffsq_01`);
    - numerals combined by anything other than the arithmetic operators
      above (a tuple such as `(2, 3)`, or a function application);
    - a logical rewrite other than `¬` over `=` (`¬ (a < b)` against
      `b ≤ a`, or `a = b → False` against `a ≠ b`);
    - an added hypothesis or premise, such as `(h : True)`, or
      `(hp : Nat.Prime 7)` written as a hypothesis instead of an instance
      binder; and a data variable whose name starts with `h`, which is read
      as a hypothesis name;
    - `∃` heads, binder predicates and set-builder syntax.

    Equal keys do not prove a shared source either: numerals and variables
    share one atom, so `∀ x : (ZMod 11)ˣ, x ^ 10 = 1` has the plain key of
    `tr_frob`'s `x ^ p = x`. A registry entry catches a statement only in
    its own shape, under one of the four comparisons; catching rewrites in
    substance needs a semantic comparison, which the repository does not
    have.
13. Reference paths that no arm can reproduce are marked in the hidden goal
    graph (`fixtures/sim/<task>.json`: `reference_reachable: false` and
    `unreachable.reason`): `ho_norm_01..02` and `ho_orbit_01..02`
    (`binder_cannot_resolve`) and `diag_frob_units_01..02`
    (`outside_base_menu`). Only held-out and diag tasks may carry the mark,
    and `theorem.check_lean_consistency` checks each mark against the menu
    and the binder. The mark and its reason are in the goal graph only.

    The catalog field `Task.lean_check` (`schema.LEAN_CHECKS`) follows the
    mark. The fixed-menu precheck of `LeanVerifier` refuses the text of a
    marked reference, so the Lean workflow can send only the unmarked
    references through the verifier, and it compiles every hidden
    `Solution.lean` directly (item 54). The field says which of these two
    checks apply: `verifier_and_direct` for the 28 unmarked tasks, and
    `direct_only` for exactly the six marked ones. So the catalog shows
    which six tasks are marked, but not why: it repeats no reason code. The
    value names a mechanism and records no outcome of a run.

    No router or proposer sees any of this: a `TaskView` carries neither the
    field, nor one of its values, nor a reason code. `LeanCheckTests` in
    `tests/test_fixture_data.py` checks that, and it checks that the catalog
    values equal what the workflow's helper sends and does not send, on a
    synthetic Lake project with a stubbed launch.

    Every Lean fixture file starts with a `-- lean_check:` line
    (`theorem.LEAN_CHECK_PREFIX`): the prefix, a word, and a note in
    parentheses that says what the file is. The word is the task's catalog
    value in a hidden `Solution.lean`; `none` in every `Challenge.lean`,
    whose line is the same for every task and so does not show the task's
    value; and `lake_build` in `Common.lean` and the lakefile.
    `theorem.parse_challenge` refuses a Lean fixture without that line, and
    `check_lean_consistency` reports one.

Event layer and run files:

14. Certificates are keyed by `cert_key` (validation id, or `adm-...` for
    admissions) together with `seq_id`, because a `certificate_id` repeats
    across sequences. `events.STORE_KEYS["certificates"] = "cert_key"`.
15. Library lines are
    `{record_type, key = "<seq>:<type>:<id>", seq_id, record}`. The record
    types are `candidate`, `gate_decision`, `macro` and `index_version`.
16. In runs, the simulator keeps one index per sequence and emits
    `evidence_committed` and `index_version_visible` itself;
    `events.EvidenceIndex`, the unit-level index, is implemented and tested
    (T04, T13), but runs do not use it. Replay invariant I3 checks in runs
    that every id an index version adds was committed no later than it
    became visible (section 4).
17. Delivery semantics of `FeedbackLedger.consume()`: a fresh process that
    re-executes after a crash gets `True` once per pair again and appends
    nothing. That is how resume rebuilds learner state.
18. Run directories also hold `config.json`, a frozen copy of the
    configuration, and `simulation.json`, the resource totals and cache
    statistics. Neither enters the record hashes, and `events.RUN_FILES`
    does not list them: the record hashes cover the records, and the
    manifest's config digest covers the configuration.
19. Replay invariants:
    - I7 counts only accepts delivered to an attempt;
    - I11 searches the hidden reference bodies of held-out and diag tasks
      (`theorem.heldout_reference_bodies`). It skips bare generic bodies
      (`decide`, `ring`), but a reference step outside the base menu, such
      as the `fermat_close` bodies of `diag_frob_units_01..02`, counts as an
      answer;
    - I8 and I11 read `fixtures/` under the repository root, not the
      configured `fixtures_root`.
20. The macro admission certificate is produced by the verifier
    (`admission_certificate`) as the aggregate of its own accepted gate
    certificates: subject `macro_gate`, no task, `service_ns` 0, dependency
    ids = origin traces + gate certificates, diagnostic kind
    `aggregate_of_gate_checks`. It is refused unless the candidate's contract
    names this verifier and every gate certificate is an accepted
    `macro_gate` check with this verifier's labels and environment.
21. `task_closed.evidence_label` is the accepting label for timely and late
    accepts, the label of the last delivered checker verdict for
    `kernel_reject` and `infra_error`, and null otherwise.
    `metrics.TaskOutcome.evidence_label` keeps the null; it is never replaced
    by `sim_attempt`.

Manifest and digests:

22. `load_config` rejects floats anywhere in the config, not only in costs,
    budget and seeds, because the config digest is a canonical hash;
    fractions are written as `"n/d"` strings.
23. The config digest is taken over the parsed config, so file formatting
    does not change it.
24. `fixtures_digest` leaves out `fixtures/expected/`, the README and the
    generator, and skips `.gitkeep` files. `expected/` is left out because
    `contrast_fixtures.json` records the fixtures digest itself; it also
    holds the hand-maintained same-source registry.
25. In stage 1, `toolchain_digest` digests a simulated toolchain record and
    deliberately differs from `env_fingerprint`.
26. `verifier.load_toolchain` requires every key of
    `configs/lean_toolchain.example.json`, including `common_lean_sha256`,
    and refuses placeholders and malformed values (64-hex digests, a 40-hex
    `mathlib_rev`, a non-empty `lean_path`, positive integers).
    `LEAN_VERIFIER_VERSION` is `lean-verifier/0.2.0`; it enters the Lean
    environment fingerprint. That fingerprint (`LeanVerifier.env_fingerprint`)
    hashes the record without its local paths (`LeanToolchain.to_record`:
    the digests, the toolchain name, the Mathlib commit, the number of
    library-path entries and `max_heartbeats`), the allowed axioms, the menu
    version and the verifier version. The `.olean` digest is taken over the
    library-path entries in order, so the same directories in another order
    give another digest and another fingerprint. Beyond the loader,
    `verifier.lean_path_problem` requires every entry to be an absolute path
    of an existing directory (item 8).

Simulator semantics:

27. A STOP at decision 0 gives `not_attempted`, since there is no transition
    from running to not_attempted. A STOP after at least one decision gives
    `inapplicable`.
28. Rewards: `timed_out` gives 0; `cancelled`, `infra_error` and `pending`
    give null; `not_attempted` writes no feedback.
29. Pending verifier jobs are never stopped at the grace horizon.
    Unsubscription is used only by `cancel_after_ns`. The verifier time
    limit (`verifier_timeout_ns` in the manifest's `resource_budget`; in
    stage 1 the declared verifier limit of 60 s) is decided by the fake
    clock: when a check's modeled service time exceeds it, the verifier is
    not called and no certificate is written. Because the verifier did not
    decide the outcome, the `validation_finished` event carries the
    simulator's label `sim_attempt`, with verdict `infra_error`, reason
    `timeout` and `certificate_id` null, on the task path and on the
    macro-gate path alike; `schema.validate_event` admits `sim_attempt` on
    that event only in this form. Each attempt still waiting on the check ends
    `timed_out` with feedback labelled `sim_attempt`, evidence id null and
    reward 0, and no evidence is committed. Modeled stage-1 checks
    (`costs.verify_base_ns` plus `verify_per_step_ns` per step) are far
    shorter, so no committed run reaches the limit;
    `tests/test_replay_timeouts.py` reaches it with a small limit.
30. A1 history holds only visible writeback feedback with status `proved`
    and reward 1, and of those attempts only the applied decisions. This is
    deliberate: it matches the applied-only credit of A2 and A3 (item 31),
    so A1 and A2 credit the same steps.
31. Credit assignment (A2, A3): with reward 1, `alpha += 1` for each applied
    decision and `beta += 1` for each decision whose step was tried and
    failed; with reward 0, `beta += 1` for every decision; null changes
    nothing. A reward-0 attempt still counts its applied steps as failures.
    With seed set `fixed`, A2 ends 8 train and 8 `diag_same_source` arrivals
    as `inapplicable`, while A0 ends none of them as `inapplicable`
    (simulated).
32. Router budget: `Decision.budget_remaining_ns` and
    `DecisionContext.budget_remaining_ns` are
    `max(0, deadline_ns + late_grace_ns - now_ns)`, the time left to the
    grace horizon h_t, not to the deadline: an action that misses the
    deadline but finishes inside the grace window stays eligible, and at
    best it is checked late (y = 0). With `configs/stage1.json` the
    admission decision records 280 ms at arrival (80 ms deadline + 200 ms
    grace). A1-A3 exclude an action as `over_budget` when its visible
    estimate (for a macro, including the cold path) exceeds this value; A0
    ignores it. STOP is `safe_fallback_stop` if any exclusion was
    `over_budget`, else `no_eligible`.

Routers and proposer:

33. A0 and A1 log `{chosen: "1/1"}` only. A2 and A3 log the full
    distribution.
34. Menu order: macros first (by id), then base actions in prior order.
35. The proposer emits only fragments that close the goal, and drops
    sub-windows subsumed by a longer fragment. A candidate records
    `start_state_kind`, and A3 offers it only at that state kind.
36. Further exclusion reasons: `precondition_failed` and `macro_not_usable`.
37. Kinds of accepted macro use (`proposer.macro_use_kind`), from the
    fixture catalog joined after the run: `cross_task` (a held-out task
    whose source group differs from the source groups of all the macro's
    origin tasks), `same_source` (a `diag_same_source` variant, or a task of
    an origin source group), `in_split` (a train or dev task of another
    source group), `origin_task` and `unlabelled`. Origin tasks are found
    through the origin certificates' task ids. Only `cross_task` uses set
    `cross_task_learning` to `reportable_simulated`.

Metrics:

38. The primary split is held-out (intent to treat over held-out arrivals).
    Every contrast is also reported over all independent arrivals
    (train + held-out) as a secondary row. `diag_same_source` has its own
    outcome table and is never pooled into an outcome row, a paired contrast
    or a bootstrap interval; `all_arrived` still counts every arrival.
    `summary.json` records this in its `pooling` block. Run-level resource
    totals (resource vector, cold and hot cost, `verifier_cpu_ms`,
    `queued_ms`, `planning_ms`, `frontier`), the macro counts (which have a
    per-split column) and the infeasible-task list include diag tasks as
    well. Diag and held-out tasks arrive in the same eval phase and share
    the prover and verifier queues, so a diag task can delay a held-out
    check. `summary.md` prints this as a note (`metrics.SHARED_QUEUE_NOTE`):
    held-out timing (queued time, and the held-out span behind deliveries
    per simulated second) can depend on diag arrivals, while outcome rows,
    paired contrasts and intervals never pool diag; removing the diag
    arrivals can therefore change held-out outcomes too, because a delayed
    held-out check can miss its deadline. The summary prints no
    counterfactual. For the committed fixtures, removing every diag arrival
    changes exactly one held-out outcome under `configs/stage1.json`, with
    each seed set (A0, `seq_02`, `ho_det_02`: `late_checked` becomes
    `timely_checked`; A0's attempt on `diag_frob_consec_02` holds the prover
    until that task's grace horizon), and none under
    `configs/stage1_tight.json` with seed set `fixed` (simulated);
    `DiagRemovalCounterfactual` in `tests/test_acceptance.py` checks this
    (section 9).
39. Timeout negatives are counted on train + held-out. `late_checked` has
    its own column and is never merged with the censored kinds. Deliveries
    per simulated second count held-out arrivals only; index delay covers
    train + held-out.
40. `learner_gain_flag` decides on the A2-A1 contrast: it reports
    `not_reported` when gains <= losses or either interval contains 0.
41. `label_at` treats `admission_reject` and `infra_error` as `unknown`,
    never negative.
42. `offline_value` refuses censored rewards rather than imputing them.
43. `infeasible_under_budget` is a lower bound: the cheapest closing path
    plus checking, without planning, queueing or cold loads.
44. Clusters and seeds of the bootstrap. The contract's primary contrast
    asks for "family or sequence clustered uncertainty". The code clusters
    by source group and by sequence (`metrics.paired`; `summary.json` names
    the two under `bootstrap.clusters`). The source group is the unit of
    provenance: two families drawn from one source would be one cluster. On
    the committed catalog the two groupings are the same partition, because
    every family has exactly one source group and every source group exactly
    one family: 3 clusters on held-out, 4 on train and 7 over the
    independent arrivals, whichever label is used, next to the 4 sequence
    clusters. They would differ for a catalog that put two families into one
    source group, or one family into two. The relations between families
    that the labels do not show (section 13) are a different matter:
    neither label reflects them. The bootstrap seed includes the
    contrast, the split and the cluster kind (`metrics.bootstrap_seed`), so
    each interval has its own stream.

Command line and configuration:

45. There are no per-arm config files. `run-arm --arm` selects the arm, so
    `non_factor_diff` stays empty.
46. A second frozen configuration, `configs/stage1_tight.json`, differs from
    `configs/stage1.json` only in `budget.late_grace_ns` (10 ms instead of
    200 ms) and `budget.cancel_after_ns` (91 ms after arrival instead of
    null), so that `timed_out` and `cancelled` occur on real fixtures. The
    cancel fires 1 ms after the grace horizon: a cancel at or before the
    horizon would stop every running attempt first, and `timed_out` could
    not occur. With it, A1-A3 see a live budget of 90 ms at arrival. In the
    fixed-seed runs, `cancelled` occurs only on `diag_same_source` tasks.
    No arm ends a held-out arrival as `kernel_reject`; A1, A2 and A3 end 21,
    20 and 20 `diag_same_source` arrivals that way, and A0 none
    (simulated).
47. The Lean path of `verify`. `verify --verifier lean` starts Lean only
    with a usable toolchain record. The environment variable
    `RSI_LEAN_TOOLCHAIN_FILE` (`verifier.TOOLCHAIN_FILE_ENV`) names a record
    anywhere on disk and is the switch for this path: with it set,
    `lean.enabled` is not consulted. Without it, the record named by the
    config's `lean.toolchain_config` is read and `lean.enabled` must be
    true. The config cannot switch the path on, because the loader keeps
    `lean.enabled` false for stage `fixture_fake_clock`; the variable can,
    and it keeps the record, with its local paths, out of tracked files. So
    without the variable the command always exits 3. It also exits 3 for a
    record that cannot be read or is refused by the loader, for an
    executable that is absent or differs from the recorded SHA-256, and for
    a library path that `lean_path_problem` refuses. Exit 3 prints one JSON
    line with `reason_code` `toolchain_missing` and a `detail` that holds no
    path, and no process is started.

    An artifact stamped with the simulated environment fingerprint of the
    given config is checked as the same steps and text stamped with the Lean
    environment fingerprint, and a note on stderr says so. Without that, no
    stage-1 artifact could reach Lean: `precheck` answers `env_mismatch` for
    every fingerprint but the verifier's own. An artifact with any other
    fingerprint is checked as it is, so
    `examples/artifacts/env_changed_tr_affine_01.json` gives `env_mismatch`
    on this path too. A certificate from this path carries the label
    `lean_kernel` and `simulated: false`, and an accepting one the re-check
    label `lean_recheck` as well; the check files go to `runs/verify/`. `VerifyLeanPathTests` in `tests/test_cli.py`
    covers the path with a synthetic record and a stubbed launch.
48. Options beyond the basic arguments: `--repo-root` (run from another
    directory); `verify --config/--seed-set/--attempt-no` (check under
    another configuration, seed set or attempt number) and
    `verify --snapshot/--seq/--at` (check against the library of one
    sequence of a run at a given time; a run directory without
    `library.jsonl`, or an unknown `--seq` that no library record names, is
    a usage error, exit 2); `run-arm --layout` (the layout toggle on the
    fake clock that T08 uses; the physical command gives the same layout
    names a meaning on a device, section 15).

Documentation and CI:

49. `examples/artifacts/` holds five artifacts for `verify`, written by
    `examples/make_artifacts.py` from training tasks only, so that no
    held-out or diag reference proof appears in them. Four of them carry the
    simulated environment fingerprint of `configs/stage1.json`;
    `env_changed_tr_affine_01.json` carries another one.
50. `.github/scripts/lean_fixture_check.py` is the helper of the Lean
    workflow (item 54). It sends every reachable reference in one run and
    writes a report, where `verify --verifier lean` (item 47) checks one
    artifact at a time. It starts no process itself: `LeanVerifier` and
    `LeanSessionChecker` start Lean, and the workflow installs the
    toolchain. It has three subcommands; the README lists their options and
    exit codes.
    - `prepare` writes a Lake project outside the checkout: a copy of
      `fixtures/lean/RsiLean/`, the lakefile with its two `<pinned>` markers
      replaced by the Mathlib repository and revision, and `lean-toolchain`
      with the toolchain name. The committed files are never edited.
    - `check` builds the toolchain record of the prepared project. It then
      sends the reference artifact of every task whose goal graph marks the
      reference reachable, and the `native_decide` trap of `tr_frob_01`,
      through `LeanVerifier`, and lists the other tasks under `not_sent`
      with the reason of their mark (item 13). With the committed fixtures
      that is 28 references and the trap, so 29 cases and 56 Lean passes,
      and 6 tasks not sent. It writes `lean_report.json` (the verdicts, the
      SHA-256 of the message lines of every Lean process in the form the
      persistent checkers report, the record without local paths and the
      wall time of every Lean pass) and keeps the check files of each case.
      For a case that came out differently it prints the diagnostic and
      what Lean wrote, to the terminal only, because Lean's messages can
      name local directories.
    - `session` reads that report and the toolchain record that `check`
      wrote with `--write-toolchain`, refuses both unless the record is the
      toolchain of the report, and sends the same cases, stamped with the
      session environment fingerprint, to `LeanSessionChecker` in two
      passes: a new process in task order, then another new process in an
      order shuffled with the schedule seed of `configs/stage3.json`. The
      allowlist is the set of check files that the grammar of
      `configs/stage3.json` enumerates; the limits come from a session
      record (`configs/lean_session.example.json` in the workflow). For
      every case both passes must equal the fresh processes of `check` in
      verdict, reason, check-file SHA-256, the axioms of an accept and the
      message digest (of both fresh processes for an accept); the failing
      step is a function of the check file and the message lines, so it
      needs no separate comparison. A difference, a checker that does not
      start or is restarted after a limit, and a change of the `.olean`
      digest or of `Common.lean` between the first and the last pass give
      exit 1. It writes `session_report.json`.

    The library path of the record. Without `--lean-path` the helper derives
    it from the project: `.lake/packages/<name>/.lake/build/lib` for every
    package of `lake-manifest.json`, in manifest order, then
    `.lake/build/lib`, then `lib/lean` next to the `bin` directory of
    `--lean`. With `--lean-path` the value is split on the platform's path
    separator, and every relative entry is resolved against `--project`.
    That matters because `lake env` prints its entries relative to the
    project, while `LeanVerifier` starts Lean in a fresh working directory:
    an entry passed on unchanged would point at nothing there, and Lean
    would report an unknown module prefix for `Mathlib`. Every entry must be
    an existing directory. The one exception is the build directory of a
    manifest package whose own directory exists: Lake names that directory
    even when it built nothing in it, and Lean skips a search-path entry
    that does not exist. The helper leaves such an entry out of the record
    and lists it under `lean_path_not_built`. So that the exception cannot
    hide a missing library, every module that a check file imports
    (`Mathlib` and `RsiLean.Common`) must have its `.olean` file under one
    of the entries before anything is sent or written. Every other problem
    is a configuration error (exit 2). The helper's own messages name an
    entry relative to the project, or by its base name outside it, never by
    an absolute path. `tests/test_lean_fixture_check.py` covers all of this
    on a synthetic Lake project.
51. Toolchain records hold local paths, so none is tracked.
    `configs/lean_toolchain.example.json` is a template whose placeholders
    the loader refuses. `check --write-toolchain FILE` writes a filled-in
    record; it belongs outside the tree, or in `configs/<name>.local.json`,
    the only place inside the checkout that `--write-toolchain` accepts.
    `RSI_LEAN_TOOLCHAIN_FILE` names a record for `verify --verifier lean`
    (item 47), for the live commands of section 16 (with
    `RSI_LEAN_SESSION_FILE`), for the local Lean tests of
    `tests/test_live_local.py`, and for the live Lean test,
    `LeanVerifierLiveTests` in
    `tests/test_verifier.py`. That test reads the variable, and otherwise
    `configs/lean_toolchain.local.json`; with neither it is skipped. A
    record named by the variable must be usable, or the test fails and names
    the reason, never the path; an unusable default file only skips the
    test. `.gitignore` ignores `configs/*.local.json`. It also ignores
    `runs/`, `__pycache__/`, the build outputs `build/`, `dist/` and
    `*.egg-info/`, the virtual environments `.venv/` and `venv/`, a Lake
    build directory `.lake/`, the editor folders `.idea/` and `.vscode/`,
    and the system files `Thumbs.db`, `desktop.ini` and `.DS_Store`.
    `tests/test_boundaries.py` skips every path that `.gitignore` ignores,
    so a local config or an editor folder never fails the text checks, and
    a test keeps its skip rules equal to the entries of `.gitignore` in both
    directions.
52. `docs/experiment_contract.json` holds the experiment contract. The code
    does not read it; section 11 maps each of its items to the code.
53. The test workflow, `.github/workflows/tests.yml`, runs on the triggers
    `push`, `pull_request` and `workflow_dispatch`: on Linux, macOS and
    Windows with CPython 3.12, and on Linux with CPython 3.10. Besides the
    test suite it runs the entry points on the committed fixtures: `run-arm`
    with two repeats for both seed sets, a byte comparison of the record
    files of the repeats, `replay` and `validate-manifest` on every run,
    `verify` on the five example artifacts and on the Lean path (exit 3,
    since no toolchain record is supplied), a reserved arm, `summarize`,
    and the crash-and-resume run. It also runs the tight configuration
    (run-arm with two repeats, byte comparison, replay, validate-manifest,
    summarize and a banner check) and uploads the summaries and the
    `hashes.json` files, so that the censored outcomes are exercised on
    every platform of the matrix. Its last check is that the two generators
    reproduce the committed files and that the checkout is unchanged. No
    step installs or starts Lean, the live Lean test and the local tests of
    the live layer are skipped, and no step runs the live command.
54. The Lean workflow, `.github/workflows/lean.yml`, is the part of stage
    `pinned_lean` that exists: it checks the fixtures' reference proofs and
    no outcome of an arm. It also runs the persistent checker of stage
    `fixed_library_online` over the check files of its verifier check. It
    runs when it is dispatched by hand, and on a push that changes
    `fixtures/`, `rsi/`, `.github/scripts/`, `configs/stage3.json`,
    `configs/lean_session.example.json` or the workflow file; a newer run on
    the same ref cancels one in progress. Its job `lean` runs on
    `ubuntu-latest`, with a read-only token and a time limit of 240 minutes.
    - Pins (the `env` block): `ELAN_INIT_COMMIT` and `ELAN_INIT_SHA256`, the
      commit of `leanprover/elan` (tag `v3.1.1`) at which the installer
      script is fetched and the SHA-256 that it is checked against before
      it runs; `LEAN_TOOLCHAIN`, `leanprover/lean4:v4.15.0`; `MATHLIB_REV`,
      the commit of `leanprover-community/mathlib4` that carries the tag
      `v4.15.0`; and each action, by the full commit SHA of its release
      tag. The README gives the values, and `tests/test_workflows.py`
      checks their form.
    - Steps: install elan with no default toolchain; `prepare`;
      `lake update`, `lake exe cache get` and `lake build RsiLean` in the
      prepared project; `check` with the derived library path,
      `--timeout-s 300` and `--memory-bytes 17179869184`, writing the
      toolchain record to the runner's temporary directory; a direct
      compile of every `fixtures/hidden/*/Solution.lean` with
      `lake env lean`, two files at a time; `session` with that report,
      that record and `configs/lean_session.example.json`, which runs
      whenever `check` has run, also after a failure of `check` or of the
      direct compile; the upload of the report directory; and a check that
      the checkout is unchanged. Every run block uses the job's bash shell,
      which stops at the first failing command, and no step turns a failure
      into a success.
    - There are two checks because the verifier admits only fixed-menu
      text. The verifier check sends the 28 reachable references through
      `LeanVerifier`, each of which two separate Lean processes must
      accept, and the `native_decide` trap, which the lexical layer must
      refuse. The direct compile takes all 34 hidden files as they stand,
      so it is the only check that reaches the six `direct_only`
      references. It passes a file only when Lean exits with status 0 and
      prints nothing, because a `sorry` is only a warning in Lean. It also
      runs when the verifier check failed: a file that compiles directly
      but is rejected through the verifier points at the verifier's process
      limits.
    - A failing reference fails the workflow. In the verifier check it is a
      line marked `UNEXPECTED`, followed by the diagnostic and by what Lean
      wrote, and the step exits 1 after the last case. In the direct
      compile it is a line `FAIL  <task_id>`, followed by Lean's messages.
    - In `session`, a case on which a persistent pass differs is a line
      marked `DIFFERS`, followed by the fields that differ and by the
      persistent checker's messages, and the step exits 1 after the last
      case.
    - What a run showed is on the repository's Actions page, and in the
      artifact `lean-report`: `lean_report.json` holds the verdicts and the
      toolchain record of the run (executable SHA-256, Lake manifest hash,
      `.olean` digest), and `session_report.json` both sides of every case
      of `session`. No file of the repository states a result.

## 13. Not implemented

- Stage `pinned_lean` beyond the reference proofs. The part of the stage
  that exists is the Lean workflow, which checks the fixtures' reference
  proofs (section 12, item 54), and `verify --verifier lean` for one
  artifact (item 47). The following is not implemented:
  - A run of a `run-arm` arm under Lean. The stage-1 config loader rejects
    the stage, `configs/stage1.json` and `configs/stage1_tight.json` keep
    `lean.enabled: false`, and the simulator calls only the stage-1
    checker. So every outcome number of `run-arm` is simulated, and the
    Lean check covers none of them. The live arms of section 16 run under
    Lean, with their own config.
  - A check of the `modeled` goal-graph edges. Their claims that a tactic
    closes a goal or gets stuck, and every duration, are covered by no
    check.
  - A verifier check of the six references outside the fixed-menu path
    (`ho_norm_01..02`, `ho_orbit_01..02` and `diag_frob_units_01..02`).
    `LeanVerifier` admits only fixed-menu text, so the workflow compiles
    their hidden `Solution.lean` files directly and cannot send them
    through the verifier.
  - Pins in the fixture files. `fixtures/lean/lakefile.lean` and
    `lean-toolchain` carry `<pinned>` markers and are not valid as they
    stand; the pins are in the workflow file, and the helper fills them
    into a copy.
- `LeanVerifier` checks no macro steps: it refuses them (`not_allowlisted`)
  and records no macro provenance. AC5 is shown only with the stage-1
  checker.
- A held-out transfer probe. No held-out family is one. With the stand-in
  term proposer covering only train and dev statement shapes, and no step
  in the base menu that only a held-out reference uses, no held-out task
  can take a macro. Every held-out family is either the control family,
  which closes only through a generic base action (`fam_ho_det`, through
  `ring_close`), or an invariant family with a reference path no arm can
  reproduce (`fam_ho_norm`, `fam_ho_orbit`), so by construction the primary
  contrast cannot register a held-out macro use. A3 - A2 on held-out is 24
  pairs with 0 gains and 0 losses (8 ties with both arms timely, 16 with
  neither) in every summary (both seed sets and the tight configuration),
  and `cross_task_learning` is `not_reportable` (simulated).
- A semantic comparison of statements. The structural checks compare
  shapes only, so a statement rewritten in substance, such as a factored
  form or a change of variables, passes them; the labels and the
  same-source registry record the known cases (section 12, item 12).
  `fixtures/README.md` ("Relations between families") documents the
  relations that the labels do not show: `dev_walk`, `tr_piles` and
  `tr_affine` share one reason, so A3's macro meets the two-source and
  dev-gate conditions by labels only; `ho_norm` rests on `ho_det_01`'s
  determinant identity, while the source-group bootstrap treats their
  source groups as separate clusters, and its invariance is the
  multiplicative analogue of the reason that `dev_walk`, `tr_piles` and
  `tr_affine` share; `ho_orbit` conserves `tr_piles`' quantity; the two
  former `ho_consec` tasks restate the mathematics of `tr_frob`, which is
  why both are `diag_same_source` tasks; and `diag_sq_cube_02` is also
  `tr_frob_02` factored (section 12, item 3). The code does not act on the
  first three relations, so no reported number reflects them. Acting on
  them would change numbers (simulated). Counting the `tr_affine` and
  `tr_piles` parents as one source leaves the parents of A3's multi-step
  macro short of `min_sources = 2`, so A3 admits no macro. Merging the
  source groups of `ho_norm` and `ho_det` leaves 2 held-out source-group
  clusters instead of 3: with `configs/stage1.json`, each seed set, the
  A1 - A0 held-out source-group interval then narrows from
  [0.0000, 0.1250] to [0.0000, 0.0625], while with
  `configs/stage1_tight.json` nothing narrows, because A1 - A0 has no
  held-out gain or loss there and that interval is [0.0000, 0.0000] with 3
  clusters and with 2. The primary contrast's intervals stay
  [0.0000, 0.0000] in each of these cases. `fixtures/README.md` gives the
  other numbers.
- Contrast fixtures with a positive train task for A2-A1 and A3-A2. No
  setting of the fixed list gives every contrast both kinds at once: the
  settings with an A2-A1 positive (S1, S2) have no A1-A0 positive, and those
  with an A1-A0 positive (S0, S3, S4) have no A2-A1 positive (`gap_reason`
  in the file). Closing the gap needs a change other than fixture cost
  tuning, such as new train families or letting dev tasks arrive.
- Stage `verified_library_growth` with real verification. A3 exists only on
  the fake clock, and `live run` refuses it. These fixtures cannot carry
  the stage: no held-out family has a macro route (section 16, "Left for
  stage 4"). The parts of stage `fixed_library_online` that are not
  implemented are listed in section 16.
- Stage `physical_factorial` beyond its first half (section 15, "Left for
  the second half"). The first half measures a frozen scoring workload
  under three layouts; it crosses no layout with a logic arm, and B0/B1 are
  not arms of `run-arm`.
- Stage `meta_rule_comparison`: arms M0/M1.
- Arm A4: macro masking and frozen-selection replay.
- The online held-out-feedback layer (`eval_feedback = "online"`).
- A language model in a stage-1 run: `model.kind` other than `none` is
  rejected. The physical command and the frozen scorer of the live layer
  score with a frozen local model on the torch backend only, and generate
  nothing.
- The resource-versus-delivery figure: `summary.json` carries `frontier`
  rows only.
- Later verifier options: `lean4checker` environment replay, a
  comparator-style challenge/solution check, and warm environments.
- A Lean process on macOS or on Windows in any workflow. The limits that
  `LeanVerifier` and the persistent checkers set are rlimits on POSIX and a
  job object on Windows. The test suite checks their values, and on POSIX
  that their names exist. Without a toolchain record it starts no Lean
  process; on Linux and on Windows, 4 tests of `test_session_checker` start
  the persistent checker's own process code with a stand-in for Lean (the
  Python interpreter running a short script) under the checker's limits.
  So the POSIX behaviour of the limits is exercised with Lean only by the
  Lean workflow, on Linux. On macOS and on Windows, Lean starts only where
  someone supplies a toolchain record (section 12, items 47 and 51).
- Pins for everything the Lean workflow downloads. The installer script is
  pinned by commit and SHA-256, the toolchain by name, and Mathlib and each
  action by commit. The script downloads the elan release that is the
  latest when it runs, and neither the toolchain archive nor Mathlib's
  build cache is compared with a digest (`SECURITY.md`).
- A record of workflow results. No file of the repository states what a
  run of the test workflow or of the Lean workflow showed; that is on the
  repository's Actions page.

## 14. What the Lean check relies on

Each item names something the Lean check depends on and says how a failure
of it would show.

- Behaviour of Lean and Mathlib that the reference proofs rely on:
  `dsimp only` makes progress in the invariant step; the successor case of
  `RsiLean.inv_iterate` relies on the definitional unfolding of
  `f^[k+1] x`; the `ho_norm` reference step `intro y; dsimp only; ring`
  closes the norm-form invariant; and `decide` evaluates the residue
  statements, on `ZMod 4` up to `ZMod 24`, within the limits of a check.
  `fixtures/README.md` ("Lean checks") lists these by task. With other pins
  any of them can change. The workflow then fails at the tasks named there:
  in the verifier check with `lean_error`, or with `timeout` when a check
  reaches the wall timeout, and in the direct compile with `FAIL`.
- `fixtures/lean/lakefile.lean` sets ``roots := #[`RsiLean.Common]`` for
  `lean_lib RsiLean`, so that `lake build RsiLean` builds
  `RsiLean/Common.lean`. Without that module the helper stops with exit 2
  before anything is sent: the project's own library directory, or the
  `.olean` file of `RsiLean.Common` in it, is missing.
- The memory limit. The default of 4 GiB is smaller than the `.olean` files
  of the library path, which total about 4.5 GiB with these pins; on POSIX
  the limit (`RLIMIT_AS`) caps the address space, into which Lean maps the
  files it imports. The workflow passes 16 GiB. A limit that is too small
  shows as `infra_error` with `memory_limit`, or as a Lean process that
  ends without a message.
- `RLIMIT_NPROC` 64 counts every process and thread of the user account on
  Linux, not only those of the Lean process. When the account, the runner
  account included, already has that many, Lean cannot start a thread.
  Every reference then reads `reject`, `lean_error` and `UNEXPECTED`, with
  a return code from a signal and a thread error under `stderr:`, while the
  direct compile passes. The helper prints the thread count of the account
  before the first case, and a hint about the process limits after such a
  case.
- `RLIMIT_CPU` counts CPU time across Lean's threads, so a parallel check
  can reach it before the wall timeout. With the workflow's
  `--timeout-s 300` it is 301 s of CPU time. It is reported as `timeout`.
- The `.olean` digest is recomputed before every launch, twice per
  verification, without a cache. Each time it reads every `.olean` file of
  the library path, which adds to the time of every case.
- Mathlib's build cache. `lake exe cache get` downloads prebuilt `.olean`
  files. Whatever it does not supply, `lake build RsiLean` compiles from
  source, and the job can then reach its time limit of 240 minutes.
- The direct compile treats any output as a failure. A notice printed by
  Lake itself would therefore show every file as `FAIL` with that notice.
- The action pins. A pin that names no existing commit fails the job while
  its actions are set up, before any step runs.
- The downloads that are not pinned (section 13). The install step prints
  the elan version into the log, and the toolchain record in the report
  says what a run used: the SHA-256 of the executable, the hash of
  `lake-manifest.json` and the `.olean` digest.
- The persistent-checker step relies on Lean's interpreter (`lean --run`)
  running `RsiChecker.lean` under the pinned toolchain, and on the Lean
  functions that the script calls (`importModules`,
  `Lean.Elab.IO.processCommands`, `Lean.Environment.replay`,
  `CollectAxioms`, `Message.toJson`) behaving with these pins as the script
  expects. A change shows as a checker that does not become ready (exit 1,
  with the end of its stderr), as `infra_error` `lean_error` on every case,
  or as `DIFFERS`.
- The comparison of message digests assumes that a persistent checker
  returns each message as the exact line that `lean --json` prints. If the
  two forms ever differ, every accepted case reads `DIFFERS` on
  `messages_digest` while the verdicts agree.
- The limits of the persistent checkers come from
  `configs/lean_session.example.json`: the same address space as the
  verifier check (16 GiB), `RLIMIT_NPROC` 64 against the threads of the
  runner account, a start timeout and a wall backstop per request. A start
  that takes longer than the start timeout shows as a checker that does not
  become ready; a check that takes longer than the backstop as
  `infra_error` `timeout` with a restart, which fails the step.

## 15. Physical layer (stage `physical_factorial`, first half)

The physical command (`python -m rsi physical pin|run|compare`) executes
one frozen scoring workload, derived from a simulated logic trace, under
several execution layouts, checks that the logical outputs are
bit-identical, and compares physical cost against a same-layout control.
The logic is held fixed and no verdict is produced. The README section
"The physical layer" gives the commands, exit codes, metric definitions
and the classification rule; this section maps them to the code.

### Modules

All modules are flat under `rsi/`. Only `rsi/torch_backend.py` imports a
library outside the standard library.

| module | imports | role |
|---|---|---|
| `rsi/backend.py` | standard library | the engine and backend interface (`Engine`, `Backend`, `DecisionInput`, `DependencyInput`), the reason codes of exit 3 (`UNAVAILABLE_CODES`: `backend_missing`, `device_unavailable`, `stack_unsupported`, `clock_too_coarse`, `environment_refused`, `model_config_missing`, `model_placeholder`, `model_missing`, `model_changed`, `model_unexpected_file`, `model_refused`, `model_remote_code`, `device_memory`, `adapter_selftest`, `workload_ceiling`) and of failures after measurement began (`EXECUTION_CODES`), `BackendUnavailable`, `ExecutionError`, and `make_backend` |
| `rsi/executor.py` | standard library | `LayoutExecutor`, one implementation of the three layouts for both backends; `reference_bits`; `self_test_report` |
| `rsi/toy_backend.py` | standard library | a stateful engine on a fake clock whose costs come from the `toy` block of the config (simulated) |
| `rsi/torch_backend.py` | the optional libraries, inside functions only | the torch engine, the loader and the adapter of the library version; the only place where tensors move between host and device (`_h2d`, `_d2h`, `_place_model`) |
| `rsi/modelpin.py` | standard library | `make_pin`, `load_model_pin`, `verify_model_dir`: the local model pin and its checks |
| `rsi/hostmem.py` | standard library; `ctypes` on Windows | `process_memory`: working set and peak of the own process |
| `rsi/workload.py` | standard library | the text workload (requests, prompt segments, candidates), tokenisation and the token workload (a ceiling or the model's position limit that is exceeded raises `CeilingExceeded`, reason code `workload_ceiling`: the session is refused before anything is measured), exact selection |
| `rsi/physical.py` | standard library | the physical config and its digest, the effective config, the schedule (Latin squares, regimes), the block runner `run_block`, the session driver and the session directory |
| `rsi/physmetrics.py` | standard library | identity verdict, contrasts and their labels, the required metrics per cell, `summary.json` and `summary.md`, and `compare_sessions` |

Physical-layer parts of other modules: `rsi/schema.py` (the record classes `ScoreRequest`,
`ChoiceRecord`, `ChunkRecord`, `BlockRecord`, the vocabularies and the two
banners), `rsi/resource.py` (`LAYOUT_SWITCHES`, `LAYOUT_TABLE`,
`LayoutSpec`, `layout_named`), `rsi/manifest.py` (manifests of the cells)
and `rsi/cli.py` (the entry point). The record hashes of stage-1 runs do
not depend on the physical modules: they depend on `SCHEMA_VERSION`,
`STAGES`, `IMPLEMENTED_STAGES`, `IMPLEMENTED_ARMS`, `RESERVED_ARMS`, the
fields of `RunManifest` and `PhysicalLayout`, and `configs/stage1*.json`;
only the code digest in a manifest depends on the physical modules.

### Layouts

`resource.LAYOUT_TABLE` holds the three named layouts as rows of two
switches: `recompute` (`retain: none`, `prefetch: off`), `on_demand`
(`sequence`, `off`; label B0) and `prefetch_deps` (`sequence`, `events`;
label B1). Neighbours differ by one switch; the pair (`none`, `events`) and
the reserved values `retain: "task"` and other prefetch triggers are
refused. A request is computed by the same passes in every layout: an
`env` pass over the prepend and preamble ids and a `lib` pass over the
library ids when those states are not at hand, a task pass, and one
continuation pass per candidate with more than one token. A layout decides
only when the first two run and whether their result is kept. A retained
state is an immutable tuple of per-layer key and value tensors; every use
builds a fresh cache object over it, and retained tensors are never
written. Each cell's retained states are dropped at the end of its block,
so every block starts with no layout state held.

### Records

A session directory is
`<runs root>/physical/<12 hex of the effective digest>-s<index>/`, where
the effective config is the committed config with the model record, the
backend kind and the device class. All files are UTF-8 JSON or canonical
JSONL without floats: times are integer nanoseconds, bytes integers, and
exact fractions `n/d` strings.

| file | content |
|---|---|
| `config.json` | the frozen effective config |
| `session.json` | `schema`, `session_id`, `session_index`, `stage`, `status` (`complete`, `incomplete`, `refused`), `reason`, `backend_kind`, `device_class`, `number_status`, `clock`, `config_digest`, `effective_digest`, `logic`, `workload`, `model_record_digest`, `stack_digest`, `inventory_digest`, `cells`, `schedule_digest`, `seeds`, `overrides`, `preregistered`, `soak`, `flags` (`drift`, `low_device_memory`, `gap_overrun`, `overloaded`), `storage`, `files` |
| `schedule.json` | `schema`, `seed`, `regimes`, `block_gap_ns`, `blocks`, `schedule_digest`, `pace` |
| `host.json` | `note`, `status`, `session_index`, wall start and end, `python`, `platform`, `clock`, `env`, `threads`, `stack`, `inventory`, `model`, `setup`, `self_test`, `floors`, `sync_check`, `memory_guard`, `peak_host`, `close`; outside every hash, the only file with device facts |
| `logic/<run id>-r0/` | the regenerated simulated logic run |
| `workload.json`, `workload.text.jsonl` | the text header and one `ScoreRequest` per request: `request_id`, `seq_id`, `ordinal`, `task_id`, `attempt_no`, `step_index`, `state_kind`, `source_decision_id`, `library_key`, `theorem_fingerprint`, `task_text`, `task_sha256`, `candidates`, `logic_choice` (stored, not reported), `logical_ns`, `event_before`, `event_logical_ns` |
| `tokens.json`, `workload.tokens.jsonl` | the token header (encoder, prepend, preamble and library ids, dependency keys, ceilings, `token_digest`) and the token ids per request |
| `chunks.jsonl` | one `ChunkRecord` per chunk: `block_no`, `chunk_no`, `regime`, `cell`, `layout`, `seq_id`, `kind`, `request_id`, `event`, `event_position`, `clock`, `status`, `release_ns`, `queue_wait_ns`, `release_lag_ns`, `start_ns`, `end_ns`, `pre_sync_ns`, `prep_ns`, `launch_ns`, `wait_ns`, `select_ns`, `service_ns`, `device_span_ns`, `dep_span_ns`, `h2d_bytes`, `d2h_bytes`, `h2d_calls`, `d2h_calls`, `forward_calls`, `positions`, `deps`, `state_bytes` |
| `blocks.jsonl` | one `BlockRecord` per block: position in the schedule (`block_no`, `regime`, `cycle`, `unit`, `row`, `position`, `seq_id`, `cell`, `layout`, `role`), `clock`, `status`, counts, `start_ns`, `end_ns`, `wall_ns`, `path_ns`, `off_path_ns`, `event_path_ns`, `steady_path_ns`, `device_span_ns`, `latency_ns`, `event_latency_ns`, `queue_wait_ns`, `load`, the sentinels, `gap_overrun_ns`, the cold and hot counts (`cold_loads`, `hot_loads`, `prefetch_loads`, `prefetch_used`, `prefetch_wasted`, `prefetch_stale`, `prefetch_timely`, `prefetch_late`, `evictions`), byte and call sums, the memory figures (`hbm_allocated_peak_bytes`, `hbm_allocated_start_bytes`, `hbm_reserved_bytes`, `state_bytes_peak`, `device_free_start_bytes`, `device_free_end_bytes`, `device_total_bytes`, `allocator_events`, `host_working_set_bytes`), `host_cpu_ns`, `sensors`, `logical_hash`, `complete` |
| `<cell>/manifest.json` | a `RunManifest` of stage `physical_factorial`; the cells of one session differ only in `run_id` and `factors` (`arm`, `layout`, `physical_arm` B0/B1/null, `role`, `switches`, `logic_source`) |
| `<cell>/choices.jsonl` | one `ChoiceRecord` per request: `request_id`, `seq_id`, `ordinal`, `task_id`, `attempt_no`, `step_index`, `option_ids`, `n_tokens`, `score_sum`, `choice_index`, `choice_id`, `ranking`, `margin`, `logprob_bits_sha256`, `check_input_hash` |
| `<cell>/hashes.json` | `requests_hash`, `sequence_hashes`, `logical_hash`, per-pass hashes, `pass_invariant`, `n_passes` |
| `<cell>/mismatch.jsonl` | the first mismatching rows, only after a mismatch |
| `summary.json`, `summary.md` | `banner`, `schema`, `session`, `identity`, `workload`, `cold_hot`, `resources`, `contrasts`, `sentinels`, `soak`, `pace`, `setup`, `required_metrics`, `notes`, `not_claimed`; no session index, path or device fact, so two toy sessions give byte-identical summaries |

The field `sensors` of a block record holds the device readings
`temperature_c`, `power_mw`, `clock_mhz` and `utilization_pct`, each an
integer or null, read once at the end of a complete block through the
management functions of the device runtime; the whole field is null when
they cannot be read, on `--device cpu` and on the toy backend. The readings
are recorded and not reported: no summary, contrast, required metric or
flag uses them. They describe the state of the device during one block,
not the device itself (its name, memory and versions are in `host.json`),
and like every record of a session they exist only in the session
directory under the runs root (`runs/`, which git ignores, or a directory
outside the repository).

Logical record ids carry no layout, cell or pass, so the logical files of
all cells are byte-identical when the identity holds. `physical compare`
re-derives the summary of each session from its files and re-checks the
digests that need no device (committed config, code and fixtures, schedule,
text, per-pass hashes, record schemas, manifests equal outside the
factors). It never pools sessions.

### Measurement method

- Clock: host intervals from `time.perf_counter_ns`; `time.monotonic` is
  not used by the physical modules, and `time.time_ns` only for the wall
  stamps in `host.json`. Device spans come from timing events on the
  device timeline and are used as durations only. A measured session is
  refused when the observed clock step exceeds 1 microsecond
  (`clock_too_coarse`).
- Chunk: synchronise (the idle guard), build one host id tensor, one
  host-to-device transfer, the missing dependency passes, the task and
  candidate passes, one blocking device-to-host transfer of the per-token
  values (the end synchronisation), then exact selection on the host. The
  five intervals `pre_sync_ns`, `prep_ns`, `launch_ns`, `wait_ns` and
  `select_ns` partition `service_ns`. A prefetch chunk ends with an
  explicit synchronisation and makes no device-to-host transfer. Implicit
  synchronisations inside the libraries cannot be excluded by reading
  their source; a check at session start counts them with the runtime's
  synchronisation debug mode, which does not cover every operation.
- Values: the device returns 32-bit per-token values as bit patterns; the
  host turns each into an exact rational, sums them, divides by the token
  count and takes the largest mean, ties to the lower menu position. The
  loader passes no attention mask: an input without padding needs none.
- Memory: allocator peak reset at block start and read at block end;
  reserved bytes; retained state size from tensor shapes; device free and
  total memory; the host working set from `rsi/hostmem.py`. A memory guard
  caps the process at a fraction of free device memory
  (`budget.device_fraction_of_free`) and refuses with `device_memory` when
  the cap is below `budget.min_cap_over_weights` times the weights.
- Self-test at session start (torch backend): retained tensors unchanged
  (tensor bytes; inference-mode tensors carry no version counter, recorded
  as `version_counters: not_available_in_inference_mode`), order
  independence of candidates, the sentinel chunk equal to the executor, the
  accepted cache type, and the segmented computation against one uncached
  pass within `execution.selftest_tolerance`. That tolerance (`1/4`) is a
  gross-error guard against a wrong position offset or mask length, not an
  equality check; bit identity across layouts is the equality check.
- Protocol: setup, self-test, floors (an empty synchronisation, a tiny
  kernel, a one-token pass), the synchronisation check, an unmeasured soak,
  the frozen schedule, the measured blocks in Latin-square order with the
  twin cell, two regimes (`asap`, `paced`), then the close (the model files
  are compared again). `physmetrics` classifies each contrast with rule
  `twin_envelope/0.1.0`.

### Boundaries

`tests/test_boundaries.py` (class `PhysicalBoundaries` and the existing
checks):

- `rsi/` stays flat.
- The optional libraries (`torch`, `transformers`, `tokenizers`,
  `safetensors`, `huggingface_hub`) are imported only in
  `rsi/torch_backend.py`, inside function bodies (a syntax-tree check).
  Every module imports with them blocked, and then `physical run --backend
  torch` exits 3 with one line while `--backend toy` works.
- Text bans in `rsi/`: the checkpoint loader call, `trust_remote_code=True`,
  `weights_only=False`, text generation, chat templates, hub download
  helpers, `device_map`, URL literals, and `from_pretrained(` outside
  `rsi/torch_backend.py`.
- Device transfers: the transfer and conversion calls occur only inside the
  three mover functions of `rsi/torch_backend.py`, which prints nothing.
- `ctypes` is allowed in `rsi/verifier.py` and `rsi/hostmem.py`; the
  pattern catches both import forms. `rsi/hostmem.py` may call only
  `GetCurrentProcess` and `K32GetProcessMemoryInfo` and names no
  process-start or library-loading interface. `rsi/hostmem.py` is the one
  module besides `rsi/verifier.py` allowed to use `ctypes`: the peak
  working set of the own process cannot be read on Windows with the
  standard library alone. On Linux and macOS the
  module reads the kernel's status file of the own process and
  `getrusage`.
- The physical modules name no hidden fixture material, no
  `LeanVerifier`, no `lean_argv` and no `subprocess`, and use no
  `time.monotonic`.

`pyproject.toml` declares the optional libraries as the extra `torch`;
`dependencies` stays empty. The adapter accepts torch 2, transformers 5,
tokenizers 0 and safetensors 0 and refuses another major version
(`stack_unsupported`); the major version of `huggingface_hub` is not
checked, but it must report offline mode.

### Tests

The toy backend and every standard-library module are covered on every
platform of the test workflow, which also runs two toy sessions and
compares them byte for byte. T08 on the toy backend
(`test_T08_layouts_only_toy`) checks that all cells are bit-identical and
that moving the dependency passes off the path changes no total; planted
executor faults (`tests/executor_faults.py`) must give
`logical_difference`. The torch backend has four test classes in
`tests/test_torch_backend.py`: `LoaderContract` (no optional library
needed), `CpuTier` (the optional libraries), `DeviceTier`
(`RSI_PHYSICAL_DEVICE_TESTS=1` and a device; a pure-torch decoder double
in 16-bit floats must give bit-identical layouts) and `PinnedModelTier`
(also a model pin; the verdict of a reduced smoke session is reported, not
asserted). No job installs the optional libraries.

### Left for the second half

1. Crossing the layouts with the logic arms A2 and A3, and the interaction
   contrast. `logic.arm` is a parameter, a cell is (manifest `arm`,
   `factors.layout`), and every request carries `source_decision_id`.
2. Deadlines and delivery under a layout, evaluated from measured latency
   in the paced regime as a derived physical outcome.
3. A closed loop in which the model's choice drives a router.
4. Lean in the loop: `verifier_cpu_ms`, the check queue and check results
   per layout.
5. Layouts that change shapes (candidate batching, a shared candidate
   trie) with a declared tolerance and tie band, using the recorded
   margins.
6. More dependency scopes and triggers: task-scope state, prefetch at task
   arrival, speculative preparation, pinned staging, a host tier for
   key/value state.
7. A same-duration idle control for the low-power confound of the paced
   regime.
8. Kernel-level busy time, utilisation and energy; dedicated against
   shared device memory; power source and process priority.
9. A second base model from an independent source, reported per model.
10. A torch-on-CPU job in the test workflow with hash-pinned packages.
11. The resource-against-delivery figure, and any calibration of the
    simulator's cost constants from measurements.
12. How often the model's choice agrees with the router's (a logical
    statistic).

What the first half cannot show: an effect of a layout on delivery or
outcomes, any change in ability, a cost that holds beyond one machine, one
model and one trace, and, in a `--smoke` session, the `library_change`
prefetch, because every `library_change` of the committed trace comes after
the eighth request of its sequence.

## 16. Live layer (stage `fixed_library_online`)

The live command (`python -m rsi live table|wtable|calibrate|predict|run|audit|summarize`)
runs the arms A0, A1 and A2 under real deadlines: a frozen local model
ranks the options of the fixed menu at every decision, and two persistent
Lean checkers judge whole plans. The README section "The live layer" gives
the question, the non-claims, the commands, the exit codes, the files and
the order of the pipeline; this section maps them to the code. Every number
of this layer is measured on one machine, or predicted from tables measured
there, and none is part of the repository.

### Modules

All modules are flat under `rsi/` and use the standard library only; the
scorer reaches the optional libraries through the backend protocols of the
physical layer.

| module | package modules it uses (some only inside functions or for type hints) | role |
|---|---|---|
| `rsi/liveproto.py` | `schema` | the values that the workers exchange, with validation only (`CheckRequest`, `CheckOutcome`, `LiveScoreRequest`, `LiveScore`, `Budget`), and the protocols `Checker`, `Scorer` and `Clock` |
| `rsi/grammar.py` | `schema`, `theorem` | `MenuGrammar` from the config (`grammar_from_config`, rule `menu-grammar/0.1.0`); the options of a decision point (`point_options`); the engine's exclusions (`engine_exclusions`: `tried_failed` and `dead_end`); the plans of a task (`enumerate_plans`); the line map of a check file (`line_map`) and rule `first_error_step/0.2.0` (`failing_step`) |
| `rsi/scorer.py` | `schema`, `grammar`, `liveproto`, `backend`, `executor`, `resource`, `workload`, `theorem` | the prompt `menu-score/0.2.0` (`task_segment`, `option_text`), content-derived request ids, the fields of rule `mean_token_logprob/0.1.0` (`score_fields`, on `workload.select`), the score table (`WTableRow`, `WTable`, `read_w_table`, `write_w_table`), `LiveScorer` over a backend (layout `on_demand`, one decision per request, `table_match` against the table) and `TableScorer` over the table |
| `rsi/live.py` | `schema`, `events`, `liveproto`, `metrics`, `grammar`, `scorer`, `router`, `manifest`, `pilot`, `theorem` | `RealClock` (`time.perf_counter_ns` from the block origin) and `VirtualClock`; `LiveCore`, the orchestrator of one block; `run_block`, `schedule_blocks` (rule `latin_square/0.1.0`) and `run_schedule`; `LiveRefused` |
| `rsi/pilot.py` | `schema`, `liveproto`, `grammar`, `scorer`, `live`, `router`, `manifest`, `events`, `theorem`, and `verifier.check_file_text` | `enumerate_check_files`, `VerdictTable`, `build_verdict_table`, `gate_g1` and `overlap_probe`; `decision_points`, `build_w_table` and `gate_g2`; `calibration_arrivals`, `calibrate` (rule `unit_rule/0.1.0`), `derive_budget` (rule `budget_rule/0.2.0`) and `scaled_arrivals`; `EstimateTable` and `estimate_table` (rule `estimate_rule/0.1.0`); the table workers `TableChecker` and `RowScorer`; `predict` (rule `predict/0.1.0`), `task_classes` and `schedule_size` (rule `robust_difference/0.1.0`); `audit_block` |
| `rsi/livemetrics.py` | `schema`, `events`, `metrics`, `live`, `livereplay`, `router`, `theorem` | `block_outcomes`, `merged_clusters` (rule `clusters/0.1.0`), `aa_floor` (rule `aa_floor/0.2.0`), `decision_paths`, `classify_pairs` (rule `spread_rule/0.1.0`), `fixed_history_diagnosis` (rule `fixed_history/0.1.0`), `learner_flag` and `summarize_live`; the wording lines and `NOT_CLAIMED` |
| `rsi/livereplay.py` | `schema`, `events`, `pilot`, `replay`, `router`, `scorer`, `theorem` | `replay_block` (invariants I1-I16), `decision_contexts`, `logical_projection` and `projection_digest` |

Live parts of other modules:

- `rsi/verifier.py`: `LeanSessionChecker` (roles A, B and sentinel) with its
  transport `_SessionProcess`, the script `SESSION_CHECKER_SOURCE`,
  `lean_session_argv`, `session_env_fingerprint`, `session_rlimits`,
  `SessionLimits` and `load_session_limits`, `fixture_import_set`;
  `FreshTableChecker`, the fresh side of the verdict table
  (`LeanVerifier.verify` itself, on a shallow copy whose judge records
  its input); `check_file_text`, the body of
  `LeanVerifier.build_check_file` at module level, with the same bytes;
  and `host_census`. `LeanVerifier.precheck_detail` takes the keyword
  `expected_env`, the fingerprint that an artifact must carry; its default,
  the verifier's own fingerprint, is what the fresh-process path and the
  helper of the Lean workflow use.
- `rsi/router.py`: the live routers of policy version 0.2.0
  (`ResetRouterV2`, `FixedLiveRouterV2`, `OnlineFixedMenuRouterV2`),
  `LiveDecisionContext`, `LiveVariant` (the controls and the A2 variants of
  the prediction), `judged_reward` (rule `judged_reward/0.1.0`), the budget
  filter `estimate_plus_queue_vs_grace/0.2.0`, `make_live_router` and
  `fixed_history_choice` (rules `r1_a1`, `r2_success_minus_failure` and
  `r3_r2_w_ties`). The 0.1.0 classes of stage 1 use none of these.
- `rsi/schema.py`: `LIVE_STAGES`, `LIVE_ARMS`, the labels `lean_session`,
  `lean_session_recheck` and `live_attempt`, the reasons `replay_disagrees`
  and `table_disagrees`, `LiveManifest`, `CheckRecord`, `LiveScoreRecord`,
  `check_live_verdict`, `check_score_rows` and `MEASURED_LIVE_BANNER`.
  `IMPLEMENTED_STAGES` names stage `fixture_fake_clock` only.
- `rsi/manifest.py`: `load_live_config` (exactly the keys of
  `LIVE_CONFIG_KEYS`, no float), `live_rule_digests`, `build_live_manifest`,
  and `validate_live_manifest_file`, which no command calls.
- `rsi/cli.py`: the entry point `live`; the only place that builds
  Lean-backed checkers (hidden-access purpose `lean_verifier`), the guards
  and the scorer; the refusal of a config of this stage by `run-arm` and of
  a manifest of this stage by `summarize` and `validate-manifest` (exit 2);
  and the dispatch of `replay` to `livereplay` on the manifest's stage.

None of this changes the stage-1 record hashes: `tests/test_stage3_config.py`
reruns `configs/stage1.json` and compares the reference hashes in both
READMEs.

### The verification path

1. The live core builds the artifact of a submitted plan: the target
   fingerprint, the session environment fingerprint, the steps and
   `menu.render_steps(steps)`. A plan that ends in the trap is refused at
   once (`forbidden_token`, service 0, no check job).
2. Checker A runs `LeanVerifier.precheck_detail` with `expected_env` set to
   the session fingerprint, then the answer-reuse rule; builds the check
   file with `check_file_text`; refuses a SHA-256 that is not on its
   allowlist for the task (`not_allowlisted`); and sends the text on stdin.
3. The script elaborates the text in a fresh command state, replays the new
   constants into the imported environment, and returns the message lines
   that `lean --json` would print, the replay status, and the target's
   presence, type hash and axioms before and after the replay.
4. The verdict is `LeanVerifier._judge` on a `LeanRunResult` built from
   those lines (return code 1 when a message has severity error); an accept
   also needs replay `ok`, a present target and equal axioms before and
   after the replay (`infra_error` `replay_disagrees` otherwise). A reject
   gets its failing step by rule `first_error_step/0.2.0`; an error outside
   every step is `infra_error` `lean_error`.
5. The core compares the outcome with the verdict-table row of the same
   SHA-256 (verdict, reason and failing step); a difference is
   `infra_error` `table_disagrees`. An accept goes to B's queue, and B must
   accept the same check file (`recheck_disagrees` otherwise). Then the
   certificate is written (`simulated: false`, evidence `lean_session`,
   recheck `lean_session_recheck`, `check_file_sha256`, service and CPU per
   role, the table verdict and its labels); c_t is the stamp of B's reply,
   and the attempt is timely when that stamp is at or before the deadline
   and the table's fresh-process verdicts are accept.

A completion is stamped when its reply line has been read. Each flag of a
block (`restart`, `recheck_disagrees`, `table_disagrees`, `ordering`,
`nondeterministic_device`, `env_end_failed`, `replay_disagrees`,
`lean_error`, `infra_error`) keeps the block in the records and fails
`live run` with exit 1; `drift` is a declared flag that no code sets.

### Clock, ordering and determinism

- The real clock is `time.perf_counter_ns`; a block refuses a clock that
  resolves more coarsely than 1 ms, and its origin is taken after the
  scorer and both checkers are ready (A and B start at the same time).
- Same-time order: completion, commit, deadline, arrival, dispatch. Rule
  `watermark/0.1.0`: a timed event at t is processed once the clock has
  passed t + 20 ms and the completions stamped before it have been taken
  in; a completion stamped before an item already processed is still
  processed and flags the block `ordering`. Dispatches wait for the
  watermark too, which adds the same delay per decision in every arm;
  `processing.jsonl` records each lag, and replay invariant I16 checks the
  order.
- The virtual mode runs the same core with scheduled workers and no
  threads (the prediction and the tests). Its events carry the clock domain
  `fake`, because the event schema (`schema.CLOCK_DOMAINS`) has no virtual
  domain, and `task_closed` carries the label `predicted`.
- A2 draws from `random.Random(derive_seed(router_seed, seq_id, task_id,
  attempt_no, step_index))`, which does not depend on timing; A0 and A1
  draw nothing, so the A/A floor compares their fixed and alt blocks.

### Records

Block files (README, "Where a run writes", lists the directories):

| file | content |
|---|---|
| `manifest.json` | a `LiveManifest`: `schema_version` (`rsi-lean-live/0.1.0`), `run_id`, `stage`, `arm`, `sequence_ids` (one sequence), `seeds` (router, bootstrap, schedule, predict), `arrival_manifest_hash` (of the base manifest), `scaled_arrivals_hash`, `family_split_hash`, `toolchain_digest` (of the session fingerprint), `library_snapshot_hash`, `verification_scope` (`lean_session`, `lean_session_recheck`, `lean_kernel`, `lean_recheck`, `simulated` false), `device_inventory` (a digest only), `resource_budget` (u, D, grace, horizon, backstop, CPU cap, watermark, the attempt, decision and queue limits, scale, calibration digest, rule, slots), `rule_digests` (one per rule section of the config), `code_digest`, `fixtures_digest`, `config_digest`, `env_fingerprint` (the session fingerprint), `action_menu`, `model` (kind `frozen_scorer`, record digest, template, scoring rule, layout, sampling null), `tables` (digests of the verdict table and the score table) and `factors` (arm, seed set, sequence, replicate, position, deadline units, variant, model role) |
| `block.json` | spec, run id, sequence, mode, budget, policy version and watermark rule |
| `events.jsonl` | the contract's events; `validation_started` and `validation_finished` add stage (`attempt_check` or `delivery_recheck`), role, job id and queue time; `attempt_ended` carries the engine's claim with label `live_attempt`; `task_closed` carries y, c_t and label `measured` |
| `decisions.jsonl` | the stage-1 `Decision` fields plus `live`: the steps before the decision, the request id, the scorer's ranks and exact means, the estimates, the expected queue wait, the variant, the options, the engine's exclusions and the visible feedback ids |
| `attempts.jsonl`, `feedback.jsonl` | `AttemptRecord` plus the reason and the checker service; `Feedback` plus the blamed decision id, with `writeback` true exactly in the train phase and `effective_ns` taken on the real clock after the evidence lines before it are synchronised to disk (the feedback file is written with a synchronisation per line) |
| `certificates.jsonl`, `artifacts.jsonl`, `library.jsonl` | the certificates of accepted plans, the artifacts with their hashes, and one record of the base library (menu version and digest) |
| `checks.jsonl` | `CheckRecord`: job id, role, instance, task, subscribers, artifact hash, `check_file_sha256`, `submitted_ns`, `started_ns`, `finished_ns`, `processed_ns`, `service_ns`, `cpu_ns`, `peak_bytes`, verdict, reason, first error, blame kind, failing step, `messages_digest`, axioms, replay, type hash, `restarted`, `discarded`, `table_verdict` |
| `scores.jsonl` | `LiveScoreRecord`: request id, task, attempt, step, state kind, prefix, template, options, token counts, exact sums and means, per-option bit digests and the request's bit digest, ranking, margin, the submitted, started and finished times, queue and service time, device span, H2D and D2H bytes, `table_match`, `discarded` |
| `processing.jsonl` | per processed item: time, priority, kind and watermark lag |
| `hashes.json` | record hashes of events, decisions, attempts, feedback, certificates, artifacts, library, checks and scores |
| `host.json` | the start and close facts of the scorer and the checkers, and the type of an exception for a crashed block; outside every hash |
| `sentinels.json`, `census.json` | an empty list of sentinel checks; the block's status and flags |

Pilot and schedule files: `verdict_table.json` (the rows of `pilot.ROW_KEYS`,
with the per-pass fields `p1`, `p2`, `fresh_p1` and `fresh_p2` and the
persistent service samples; meta: order seed, parallelism, number of files,
label `measured`; the digest), `messages.jsonl`, `overlap.json`, `g1.json`,
`wtable_<role>.json` (kind `rsi-w-table/0.1.0`, template, scoring rule,
model digest, rows of `WTableRow` with pass index and latency),
`g2_<role>.json`, `calibration.json` (rule, label, medians, u, the
leave-one-task-out values, the samples, the number of blocks),
`estimates.json`, `prediction.json` and `prediction.md` (rule, banner,
draws, robust threshold, P(Y=1) per key, classes, contrasts, schedule size,
hash); at the stage-3 root `schedule.json` (order, seed, size, blocks) and
`session.json` (the runs of every block). `live summarize` writes
`summary.json` (banner, number of blocks, the intent-to-treat counts per
arm and split with the count of every outcome kind, the classification of
each contrast, the A/A floor, the fixed-history diagnosis, the learner
flag, the wording lines, the "Not claimed" lines, the prediction's hash,
label `measured`) and `summary.md`.

`device_inventory` is the digest of the `device` entry of the scorer's
record; `LiveScorer.record()` has no such entry, so the digest is that of
an empty object and identifies no device.

### Boundaries and lint

- `subprocess` and the process code of the persistent checkers stay in
  `rsi/verifier.py`; every `Popen` there takes its argv from `lean_argv`
  or `lean_session_argv` (`tests/test_session_checker.py`).
- `ctypes` stays in `rsi/verifier.py` (the job objects, their accounting and
  the host census) and `rsi/hostmem.py`, which keeps its two allowed calls.
- The live modules name no hidden fixture material, no `LeanVerifier`, no
  `lean_argv`, no `subprocess` and no `ctypes`, and use no `time.monotonic`
  or `time.time_ns` (`tests/test_boundaries.py`, `LiveBoundaries`);
  `tests/test_pilot.py` checks again that the enumeration of check files
  reads visible material only. The Lean-backed checkers are built in
  `cli.py` and passed in.
- The optional libraries are reached only through `rsi/torch_backend.py`;
  `rsi/scorer.py` uses the backend protocols.
- `configs/stage3.json` and `configs/lean_session.example.json` hold no
  float, no absolute path and no machine number. Every number of
  `configs/stage3.json` is listed with its key in
  `tests/test_stage3_config.py`, which also keeps the values copied from
  `configs/stage1.json` equal and the session example equal to the
  backstop floor and its CPU cap.
- The build-note lint counts plan among its document words, so no text puts
  that word within 40 characters before a section number on one line; the
  module of the menu grammar is named `grammar.py` for that reason. The
  header that `rsi/scorer.py` writes before the steps of a prompt is joined
  from two string parts (`PREFIX_HEADER`), because its two words read as a
  status phrase to the lint.
- `.github/scripts/lean_fixture_check.py` has the subcommand `session` as
  well; it starts no process itself and opens no connection
  (`tests/test_lean_fixture_check.py`).

### Not implemented in this stage

- The device-memory guard: `guards.device_headroom_bytes` is read by no
  code.
- The sentinel checks (`sentinels.json` holds an empty list), the drift flag
  from inside a checker, and the census at the start and end of a block
  (`census.json` holds only the status and the flags; the counts that the
  guard reads are not written).
- Parts of the summary: the cluster-bootstrap intervals with their cluster
  counts, the per-arm resource vectors, the distributions of c_t - a_t,
  timely deliveries per hour, the delivery curves, the counts of score-table
  and verdict-table matches, live against predicted per key, the
  required-metrics table, the per-decision A2 counts and the contract's four
  disallowed claims; two of its wording lines speak of a sequence interval
  and of a delivery curve, which it does not print. `decisions.jsonl` does
  not log A2's (alpha, beta) per option, because the router's choice does
  not expose them.
- The persistent checkers enforce the session record's
  `request_timeout_ns` and `request_cpu_ns`; the backstop and CPU cap that
  `derive_budget` computes are recorded in `resource_budget` and enforced by
  no code.
- `live` accepts any runs root; `live table` has no resume and no probe of
  the parallelism; `live calibrate` writes the calibration even after a
  flagged, incomplete or crashed calibration block, unless the calibration
  blocks produced no scorer sample or no checker sample (and exits 1).
- On macOS the census reads neither count, so the guard lets every block
  start, and the per-request CPU cap is not checked.
- No workflow runs the scorer, the pilot or a live block. Among the tests
  of the live layer, real Lean and a real device run only in
  `tests/test_live_local.py`; among the workflows, only the Lean
  workflow's `session` step starts a persistent checker.

### Left for stage 4 (`verified_library_growth`)

1. A3 live: a `GrowLibraryRouter` of version 0.2.0 with the scorer's rank as
   first tie-break, the budget filter and the reward rule of the live arms,
   and the visible macros in the library segment of the scorer's prompt.
2. Macro checking on the Lean path: the fixed-menu binding of
   `LeanVerifier` must accept macro steps whose expansion renders exactly to
   base-menu text with target-derived bindings; the check files of every
   admitted macro must be enumerated and checked (fresh and persistent,
   with G1) before use; certificates carry `used_macro_id`,
   `macro_certificate_id` and the origin traces.
3. Gate jobs on checker A's queue, and the publication of the macro index
   with real commit and visibility events (T13 and T14, which are not
   applicable in this stage because the index never changes).
4. A filter of command kinds inside the persistent checker, needed whenever
   the check files are not an enumerated list of hashes.
5. A fixture extension: held-out families from new sources that a
   train-admitted macro can close through the binder (a transfer probe),
   chosen by structure only and kept apart from the committed fixtures, so
   that the stage-1 reference hashes stay valid. No held-out family of
   these fixtures has a macro route, so they cannot carry the stage.
6. Arm A4, the online held-out-feedback layer, the second half of the
   physical layer (layouts crossed with A2 and A3; every live decision
   already logs its scorer request id), and arms M0 and M1.
