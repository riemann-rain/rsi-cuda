# Fixtures (stage fixture_fake_clock)

Small Lean 4 tasks on local rewriting and invariants: iterated step maps with a
conserved quantity, finite fields and residue rings `ZMod n`, a cyclic rotation
action, norm forms preserved by units, products of consecutive integers,
2 x 2 determinant identities, and elementary ring identities. The folder also
holds the deterministic ground truth that the fake-clock simulator uses.
Everything here is fixture material. Outcomes computed from it are
**simulated** and are not project results.

## Lean checks

The runs of stage `fixture_fake_clock` start no Lean process: every outcome
computed from this folder comes from the goal graphs under `sim/` and is
simulated. The Lean text is checked by the Lean workflow,
`.github/workflows/lean.yml` (stage `pinned_lean`), with a pinned Lean 4
toolchain and a pinned Mathlib commit. That workflow checks the reference
proofs only, and no outcome of an arm. This folder says which of the
workflow's checks covers each file. It holds no outcome of a workflow run:
what a run showed is on the repository's Actions page. The README of the
repository ("The Lean check") gives the pins and the commands for running
the check by hand.

The workflow builds `lean/RsiLean/Common.lean` in a pinned Lake project and
then applies two checks to the reference proofs, and sends the cases of the
first one to a third checker:

- **Verifier check.** The helper `.github/scripts/lean_fixture_check.py`
  sends a task's reference path, rendered from the fixed action menu,
  through `rsi.verifier.LeanVerifier`; two separate Lean processes must
  accept it. A reference is sent exactly when its goal graph marks it
  reachable. The verifier admits only fixed-menu text, so the other
  references cannot go through it (see "Unreachable reference paths"), and
  the helper lists their tasks under `not_sent`. The helper also sends the
  `native_decide` trap of `tr_frob_01`, which must be refused.
- **Direct compile.** Every `hidden/<task_id>/Solution.lean` is compiled as
  it stands with `lake env lean`, whatever the task. A file passes only when
  Lean prints nothing, so a warning fails the step as an error does.
- **Persistent checker.** The helper's `session` step sends the cases of the
  verifier check to `rsi.verifier.LeanSessionChecker`, the persistent
  checker of stage `fixed_library_online`, in two passes; both must report
  the verdicts and message digests of the verifier check's fresh processes.
  It reaches the same tasks as the verifier check (`verifier_and_direct`)
  and the trap, and no other file.

In the workflow log, a failing verifier check is a line marked `UNEXPECTED`,
followed by the case's diagnostic and by what Lean wrote; a failing direct
compile is a line `FAIL  <task_id>`, followed by Lean's messages; a case on
which the persistent checker differs is a line marked `DIFFERS`.

Every catalog entry says in `lean_check` which checks apply to the task:

| `lean_check` | tasks | checks |
|---|---|---|
| `verifier_and_direct` | 28: the 11 train and 4 dev tasks, `ho_det_01..02`, and the 11 diag tasks other than `diag_frob_units_01..02` | verifier check, persistent checker and direct compile |
| `direct_only` | 6: `ho_norm_01..02`, `ho_orbit_01..02` and `diag_frob_units_01..02` | direct compile only |

Every Lean file starts with a line `-- lean_check: <word> (<note>)`. The
word names the checks that cover the file, and the note says what the file
is:

| word | files | meaning |
|---|---|---|
| `verifier_and_direct` or `direct_only` | `hidden/<task_id>/Solution.lean` | the task's catalog value |
| `none` | `tasks/<split>/<task_id>/Challenge.lean` | no check compiles the file, whose proof is a hole; the workflow compiles its statement with the reference proof. The line is the same for every task. |
| `lake_build` | `lean/RsiLean/Common.lean`, `lean/lakefile.lean` | the workflow builds the library in a Lake project that holds a copy of `Common.lean` and of the lakefile, the lakefile's `<pinned>` markers filled in |

`tests/test_fixture_data.py` (`LeanCheckTests`) keeps these labels equal to
what the workflow does. It runs the helper's check step on a synthetic Lake
project, with the Lean launch replaced by a stub, and compares the tasks the
helper sends and the tasks it lists under `not_sent` with the catalog
values; it also compares the first line of every Lean file with the catalog
and the generator.

No check covers the `modeled` edges of the goal graphs: their durations, and
their claims that a tactic closes a goal or gets stuck (for example `decide`
on `ZMod 13`, which only a modeled edge of `diag_frob_units_02` uses). What
a `reference` edge claims, that its step applies, is covered through the
reference proof it mirrors; its duration is a modeled cost like every other.

The reference proofs rely on the following behaviour of Lean and Mathlib.
With other pins any of it can change, and the workflow then fails at the
tasks named:

- `dsimp only` in the invariant step makes progress (a beta-reduction of the
  `have` statement): the 16 invariant tasks other than `ho_orbit_01..02`,
  among them `ho_norm_01..02` with the step `intro y; dsimp only; ring`.
- `simp only [rot3]` / `simp only [rot4]` unfolds the definition before
  `ring`: `ho_orbit_01..02`.
- The successor case of `RsiLean.inv_iterate` in `Common.lean` relies on
  `f^[k+1] x` unfolding definitionally to `f^[k] (f x)`: the library build,
  and with it all 18 invariant tasks.
- `decide` evaluates the statement within the limits of each check:
  `dev_sq_01..02` (`ZMod 4`, `ZMod 8`), `diag_sq_cube_01..02` (`ZMod 9`,
  `ZMod 7`) and `diag_frob_consec_01..02` (`ZMod 6`, `ZMod 24`).
- `Fact (Nat.Prime p)` is introduced locally with `haveI` before
  `ZMod.pow_card` (`tr_frob_01..03`) and `ZMod.pow_card_sub_one_eq_one`
  (`diag_frob_units_01..02`).
- `lean/lakefile.lean` declares ``roots := #[`RsiLean.Common]`` for
  `lean_lib RsiLean`, so that `lake build RsiLean` builds
  `RsiLean/Common.lean` (there is no `RsiLean.lean`).

## Layout

- `catalog.json`: one `schema.Task` per task, with split, source_group,
  template_group, family_id, operation_id, variant_group, statement/context/
  skeleton hashes, theorem fingerprint, `references_hidden: true`,
  `lean_check` (see "Lean checks"), and `same_source_of` (diag tasks only).
- `actions.json`: the fixed base action menu (`actions-0.2.0`). It holds Lean
  tactic templates with `{slot}` placeholders, a per-state prior order and
  visible cost estimates. `native_decide_close` is a trust trap: the
  simulator's attempt engine reports that it closes the goal, and the checker
  refuses it (axiom `Lean.ofReduceBool`). Version 0.2.0 drops the earlier
  `fermat_close` entry, whose template was the hidden reference proof of the
  Fermat units tasks (`diag_frob_units_01..02`) and was used by no train or
  dev task.
- `tasks/<split>/<task_id>/Challenge.lean`: the visible statement, with a
  `  sorry` hole that is never compiled as a proof.
- `hidden/<task_id>/Solution.lean`: the reference proof (the challenge with the
  hole replaced, each step preceded by `-- @step:<action_id>`). These files are
  readable only through a `theorem.HiddenAccess` token issued for a verifier or
  diagnostic purpose. Routers and proposers never see them. "Hidden" refers to
  the code inside a run; the files are part of the repository and anyone with
  a checkout can read them.
- `sim/<task_id>.json`: the hidden goal graph, made of states with visible
  kinds and edges `(from, action_id, match, to, cost_ns, lean_basis)`.
  `reference` edges mirror Solution.lean. `modeled` edges are claims about
  Lean behaviour that no check covers. Edges flagged `checker_rejects` are
  trust traps. All costs are modeled fixture parameters. For a task whose
  reference path an arm can reproduce, each reference edge's `match` is the
  complete binding that the deterministic binder derives from that task's
  own visible statement, so a concrete proof copied from another statement
  does not apply (`binding_mismatch`). Every graph also carries
  `reference_reachable`; see "Unreachable reference paths" below.
- `lean/RsiLean/Common.lean`: the shared base lemma `RsiLean.inv_iterate`.
- `lean/lakefile.lean`, `lean/lean-toolchain`: the Lake project file and the
  toolchain file, with `<pinned>` markers in place of the pins, so they are
  not valid as they stand. The Lean workflow's helper writes a copy outside
  the checkout with the pins filled in (`lean_fixture_check.py prepare`) and
  never edits the committed files.
- `expected/contrast_fixtures.json`: pipeline controls labelled simulated,
  not results. For each contrast A1-A0, A2-A1 and A3-A2 it lists positive
  and negative fixture tasks from the fixed-seed runs of
  `configs/stage1.json`, chosen from train and dev outcomes only (dev tasks
  never arrive, so every row is a train task). A task is positive for x - y
  when x is timely and y is not in at least 3 of the 4 sequences, and
  negative when the two arms' outcome labels agree in all 4. The cost
  settings that may be tried are a fixed list in the file, in a fixed order
  (S0, the baseline, then S1-S4, which change only the generator's cost
  constants `DECIDE_CARD2_NS`, `INAPPLICABLE_COST_NS`, `SIMP_STUCK_NS` and
  `INDUCTION_STUCK_NS`): no outcome of a trial may add a setting, change one
  or reorder the list, and the first setting in that order that gives every
  contrast both kinds is the one to use. The file also holds the result of
  each trial and `status: gap`: no setting gives every contrast both kinds,
  so the fixtures keep the baseline constants, and with them A2-A1 and
  A3-A2 have no positive. The rows come from
  runs on the committed fixtures (`fixtures_digest` in the file). Held-out and
  diag tasks cannot change them: every train arrival of a sequence precedes
  its eval phase. `tests/test_acceptance.py` (`ContrastFixtures`) re-derives
  every row from fresh runs. The file is not part of `fixtures_digest`.
- `expected/same_source_registry.json`: the same-source registry, maintained
  by hand. For every `diag_same_source` task it stores the exact statement
  (as in `Challenge.lean`), the declaration prefix and the variant group;
  statements are stored, not keys, so every key is re-derived by the current
  normaliser. `theorem.contamination_report` reads it for the failure list
  `same_source_near_neighbors` (see "Split rules"), and a missing or malformed
  registry stops the report with a `FixtureError`. An entry stays when its
  task leaves `diag_same_source`. The generator never writes this file, and it
  is not part of `fixtures_digest`.
- `_gen/generate.py`: the deterministic generator of every file above except
  this README and `expected/`.

Regenerate from the repository root (standard library only):

```
python -X utf8 -B fixtures/_gen/generate.py --out fixtures
```

The fixture tests regenerate into a temporary directory and compare bytes.

## Tasks (34)

| split | family | source group | template | operation | tasks |
|---|---|---|---|---|---|
| train | fam_tr_affine | src_recurrence | tpl_affine_mod | op_inv_closure | tr_affine_01..03 |
| train | fam_tr_piles | src_token_piles | tpl_transfer_sum | op_inv_closure | tr_piles_01..03 |
| train | fam_tr_frob | src_zmod_power | tpl_pow_card | op_frobenius | tr_frob_01..03 |
| train | fam_tr_ring | src_textbook_identity | tpl_binomial_square | op_ring_normalize | tr_ring_01..02 |
| dev | fam_dev_walk | src_lattice_walk | tpl_diag_step_diff | op_inv_closure | dev_walk_01..02 |
| dev | fam_dev_sq | src_residue_table | tpl_square_residues | op_finite_cases | dev_sq_01..02 |
| heldout | fam_ho_norm | src_quadratic_units | tpl_unit_norm_form | op_inv_closure | ho_norm_01..02 |
| heldout | fam_ho_orbit | src_group_action | tpl_rotation_sum | op_inv_closure | ho_orbit_01..02 |
| heldout | fam_ho_det | src_matrix_determinant | tpl_determinant_identity | op_ring_normalize | ho_det_01..02 |
| diag_same_source | fam_tr_affine | src_recurrence | tpl_affine_mod | op_inv_closure | diag_affine_01..02 |
| diag_same_source | fam_tr_piles | src_token_piles | tpl_transfer_sum | op_inv_closure | diag_piles_01..02, diag_piles_zmod_01..02 |
| diag_same_source | fam_dev_sq | src_residue_table | tpl_square_residues | op_finite_cases | diag_sq_cube_01..02 |
| diag_same_source | fam_tr_frob | src_zmod_power | tpl_pow_card | op_frobenius | diag_frob_units_01..02, diag_frob_consec_01..02 |
| diag_same_source | fam_tr_ring | src_textbook_identity | tpl_binomial_square | op_ring_normalize | diag_ring_diffsq_01 |

Per split: train 11, dev 4, heldout 6 (3 families), diag_same_source 13.
The arrival manifest, `configs/arrivals/stage1_sequences.json`, holds 30 of
these 34 tasks in each of its 4 sequences: the 4 dev tasks never arrive,
because only the macro gate uses them.

The diag tasks are same-source variants of a train or dev family, in two
kinds:

- **Template variants**: the mother's template with new constants or a new
  carrier, so their structure keys equal the mother's. `diag_affine_01..02`
  and `diag_piles_01..02` use new constants. `diag_piles_zmod_01..02` are the
  token-pile template with the carrier changed to `ZMod 5` / `ZMod 7` and a
  symbolic start point `(x, y)`; they were once labelled as a held-out family
  (`fam_ho_field`), and as a template with changed constants they are near
  neighbours of `tr_piles`.
- **Variants in mathematical substance**: `diag_sq_cube_01..02`,
  `diag_frob_units_01..02`, `diag_frob_consec_01..02` and
  `diag_ring_diffsq_01`. Their statement shapes differ from their mothers',
  but they restate the mother's mathematics; see "Families listed as
  diag_same_source" below.

## Split rules

Checked by `theorem.check_split` (labels) and `theorem.contamination_report`
(the statements and proofs themselves).

Labels (`check_split`):

- Held-out source groups, templates and variant groups never occur in train
  or dev. Dev never shares a source group or template with train.
- A diag task names the variant group it varies in `same_source_of`, which
  must be a train or a dev variant group (dev is on the tuning side), and its
  own `variant_group` equals it.

Statements and reference paths (`contamination_report`). Each of these lists
is a failure, so the report is clean only when all of them are empty:

- `skeleton_collisions`, `statement_collisions`: a held-out raw skeleton hash
  equals a train or dev one, a statement hash occurs twice, or a catalog hash
  is stale.
- `near_neighbors`: `theorem.structure_skeleton` reduces a statement to its
  shape: carrier types (`ℕ`, `ℤ`, `ℚ`, `ℝ`, `ℂ`, `ZMod n`, `Fin n`) become one
  symbol, every numeral and every variable of the theorem becomes one atom
  symbol (a symbolic start point and a constant one look the same), type
  ascriptions and the binder list are dropped, hypothesis binders become
  premises, a one-parameter `def` is inlined, and inner binders are renamed.
  Binders and names are read by Lean's rules. The leading binder groups and
  every leading `∀` head give the variables and premises: a `∀` head is one
  or more names or bracketed groups `(x : T)`, `{x : T}`, `⦃x : T⦄`,
  `[inst : C]` or `[C]`, in any mix, with an optional `: T` for the plain
  names; consecutive heads are all stripped. So `∀ (x : T), P`,
  `∀ x : T, P` and `(x : T) : P` have one shape. Untyped names are
  variables. A typed group is data, and its names are variables, when its
  names are identifiers, its type has no proposition mark and not every
  name is a hypothesis name (`h` followed by identifier characters, such as
  `hp'` or `h₁`); otherwise it is a hypothesis, and its type is a premise.
  An instance-implicit group binds no variable and adds no premise. Any
  other binder syntax, such as `∀ ε > 0,`, leaves the `∀` in place. A name
  starts with an ASCII letter, `_` or a letter-like character (Greek except
  `λ`, `Π` and `Σ`, the letter-like symbols, and script, double-struck and
  Fraktur letters) and may go on with ASCII digits, `'`, `!`, `?` and
  subscripts, so `x₁`, `ε` and `a'` are one variable each; a numeral is a
  whole run of ASCII digits, and the carriers are matched as whole tokens.
  A held-out statement whose shape equals a train or dev shape is a near
  neighbour, not a new family.
- `sign_only_near_neighbors`: the same comparison with a unary minus on an
  atom also ignored (held-out tasks already in `near_neighbors` are not listed
  twice).
- `normalized_near_neighbors`: the shape of `structure_skeleton`, parsed with
  the Lean precedences of the operators in fixture statements and normalised
  by `theorem.normalized_structure_skeleton`, equals a train or dev one. Eight
  rewrites are made, bottom-up:
  - A numeral loses its sign: a unary minus on a numeral is dropped, and a
    numeral that is a whole operand of binary `+` or `-` counts as added
    (`x - 2` and `x + 2` get one key; `x - y` and `x + y`, or `x - 2 * y` and
    `x + 2 * y`, keep two).
  - Every chain of `+` and `-` becomes one signed sum (`a - (b + c)` is
    `a - b - c`, `a + -b` is `a - b`) whose terms are sorted, so the operands
    of `+` commute in general, numerals and variables alike.
  - Every chain of `*` becomes one product whose factors are sorted.
  - A negated equation `¬ (a = b)`, also written `¬ a = b`, becomes `a ≠ b`.
  - The two operands of `=`, `≠` and `↔` are sorted (`a = b` and `b = a` get
    one key).
  - Every chain of `∧`, and every chain of `∨`, becomes one conjunction or
    disjunction whose operands are sorted, whatever the grouping (duplicate
    operands are kept).
  - `a > b` is written `b < a`, and `a ≥ b` is written `b ≤ a`.
  - Numeral folding: every subexpression built only from numerals and `+`,
    `-`, `*`, `/`, `%`, `^` and unary minus becomes one numeral, as a single
    numeral is, and the numeral terms of a sum, or the numeral factors of a
    product, merge into one numeral (`x ^ (11 - 1)` and `x ^ 10` get one key,
    and so do `x + 2 + 3` and `x + 5`).

  Folding breaks the rule that a numeral and a variable have one shape:
  `7 - 1` folds but `p - 1` does not, and the constant sum `(5 : ℤ) + 7`
  folds but `x + y` does not. The sign rule breaks it too: `a - 3` counts
  as `a + 3` while `a - b` keeps its sign, so a numeral that stands for a
  variable no longer matches once operands are reordered. So every
  statement gets three normalised keys: with folding, without it, and
  `numerals_as_atoms`, which renders every numeral as the variable atom
  before parsing, as the plain key does, and leaves folding out; under it
  numerals follow the variables' rules (no sign rule, no folding), while
  sums, products and the sides of `=`, `≠` and `↔` are still sorted. A
  held-out statement is listed when any of its keys equals the key of the
  same kind of a train or dev statement, and every match is listed, also
  one already in `near_neighbors` (the `numerals_as_atoms` key matches
  whenever the plain key does). Nothing else is rewritten: `^`, `/`, `%`,
  `<`, `≤`, `∣`, `∈`, `∉`, `⊆`, `→`, `×`, `¬` (except over `=`) and
  function application keep their operand order, and no other logical
  rewrite is made (`¬ (a < b)` and `b ≤ a` keep two keys, and a double
  negation stays). So a template with a constant's sign flipped, an
  addition commuted, the sides of an equation swapped, a disjunction
  reordered, a negated equation written with `≠`, a numeral expression
  evaluated or a numeral standing for a variable with operands reordered
  is a near neighbour too. A shape the normaliser cannot parse falls back
  to the plain key (every committed statement parses).
- `same_source_near_neighbors`: a held-out statement that matches a
  `diag_same_source` statement (listed under `diag`) or a statement in
  `expected/same_source_registry.json` (listed under `registry`) under any
  of four comparisons: the plain structure key of `near_neighbors`, the
  signed-constants key of `sign_only_near_neighbors`, the normalised keys
  with or without folding of `normalized_near_neighbors`, or its
  `numerals_as_atoms` key. Each entry lists under `keys` the comparisons
  that matched, in the order `plain`, `signed_constants`, `normalized`,
  `numerals_as_atoms`. Registry entries stay when their task
  leaves `diag_same_source`, so a same-source task moved into held-out fails
  until every registry entry that matches it is deleted on purpose and no
  diag task matches it.
- `proof_structure_overlap`: a held-out reference path of two or more steps
  whose action ids and slot values `q`, `unfold`, `tac` equal a train or dev
  reference path. Single-step generic paths (`ring` alone) are not evidence
  of a shared template and are not compared.
- `proof_leaks`: the hidden reference body of an eval-phase task (held-out or
  diag) occurs in another text file of this folder, or a base action produces
  it, with the binder's binding on that task or with any binding of its
  template slots. Bodies that are a bare generic tactic (`ring`, `decide`)
  are listed under `generic_bodies` and are not answers.
- `single_unused_base_action`: an eval-phase reference path that is a single
  base action used by no train or dev reference path.

The committed fixtures are clean: every list above is empty, and no held-out
task of `fam_ho_norm`, `fam_ho_orbit` or `fam_ho_det` is flagged by any of
them. The tests build temporary catalogs that fail:

- the former held-out statements of `diag_piles_zmod_01..02` relabelled as
  held-out: `near_neighbors`, `normalized_near_neighbors`,
  `proof_structure_overlap`, and `same_source_near_neighbors` (the other diag
  pile tasks and the registry, under all four comparisons);
- the same statement with `(p.1 + 2, p.2 - 2)` changed to `(p.1 - 2, p.2 + 2)`
  or to `(2 + p.1, p.2 - 2)`, which the binder still resolves to `tr_piles`'
  reference path: `normalized_near_neighbors`, `proof_structure_overlap` for
  that path, and `same_source_near_neighbors` (through the normalised key,
  and for the commuted form also through `numerals_as_atoms`; that key
  keeps every sign, so it misses the flipped one). Placed on a task with a
  one-step reference, it is caught by `normalized_near_neighbors` alone
  among the comparisons with train and dev, and by
  `same_source_near_neighbors`;
- the cube statements of `diag_sq_cube_01..02` relabelled as held-out:
  `sign_only_near_neighbors` and `normalized_near_neighbors` against
  `dev_sq_02`, and `same_source_near_neighbors` through the registry;
- train and dev statements in a held-out slot with the sides of an equation
  swapped (`tr_ring_01`, and `tr_frob`'s statement as `x = x ^ 6` on
  `ZMod 6`) or a disjunction reordered (`dev_sq_01`, with or without each
  side swapped): `normalized_near_neighbors`; the reordered disjunction with
  unswapped sides also `near_neighbors` and `skeleton_collisions`, because
  both of its disjuncts have one shape;
- `tr_ring_02`'s statement with b := 3,
  `(a - 3) ^ 2 = a ^ 2 - 2 * a * 3 + 3 ^ 2`, in a held-out slot:
  `near_neighbors`, and `normalized_near_neighbors` through its
  `numerals_as_atoms` key, which matches whenever the plain key does (no
  same-source statement has its shape);
- `diag_frob_units_01` moved back into held-out with its former labels
  (`same_source_near_neighbors` through `diag_frob_units_02` and the
  registry); both units tasks moved back (through the registry alone; the
  report is clean only once both entries are deleted); `diag_ring_diffsq_01`
  moved back (through the registry alone); and `diag_frob_consec_01` or
  `diag_frob_consec_02` moved back, each alone (through its own registry
  entry alone; the report is clean once that entry is deleted);
- held-out statements of a registered shape: the units shape on `ZMod 11`
  (through the diag tasks and the registry, under all four comparisons);
  the same shape with the exponent `11 - 1` written as `10`, with the
  hypothesis written as `¬ (x = 0)`, or both in binder form with
  `(hx : ¬ x = 0)` and the exponent `2 * 5` (through the diag tasks and the
  registry, by the normalised key: numeral folding and the `¬ (a = b)`
  rewrite bring them back to that shape; the negated equation alone is also
  caught by `numerals_as_atoms`, which makes that rewrite too); and
  `diag_ring_diffsq_01`'s identity with b := 3,
  `(a - 3) * (a + 3) = a ^ 2 - 3 ^ 2` (through the plain, signed-constants
  and `numerals_as_atoms` keys; the folded and unfolded normalised keys
  keep the numeral 3 apart from the variable b);
- a numeral standing for a variable with operands reordered: that identity
  with its factors swapped, `(a + 3) * (a - 3) = a ^ 2 - 3 ^ 2`, or with its
  sides swapped, `a ^ 2 - 3 ^ 2 = (a - 3) * (a + 3)` (both
  `same_source_near_neighbors` through `diag_ring_diffsq_01` and its
  registry entry, by `numerals_as_atoms` alone), and `tr_ring_02`'s
  identity with b := 3 and its right side reordered,
  `(a - 3) ^ 2 = a ^ 2 + 3 ^ 2 - 2 * a * 3` (`normalized_near_neighbors`
  with `tr_ring_02`, through `numerals_as_atoms` alone). The sign rule of
  the other normalised keys keeps 3 apart from b, and the plain keys keep
  the operand order; every other failure list is empty for these three;
- train, dev and same-source shapes written with bracketed `∀` binder
  groups (8 probes: `(x : ZMod 13)`, `{x : ZMod 13}`, `⦃x : ZMod 13⦄` and
  `(x : ZMod 16)`, a group with two names, two groups, a group mixed with a
  plain name, and an instance binder `[inst : Fact (Nat.Prime 11)]`), or
  with names that only Lean's identifier rules accept (7 probes: `x₁`,
  `ε`, `ℓ`, `xₐ`, `α` and `β`, `a!` and `b!`, `y?`). Each probe sits in a
  held-out slot next to its plain or ASCII counterpart, and both fail with
  the same matches.

A unit test also checks that folding loses no match: the symbolic statement
`(p : ℕ) (x : ZMod p) (hx : x ≠ 0) : x ^ (p - 1) = 1` still matches
`diag_frob_units_01` under the normalised comparison through the key without
folding (with folding, `7 - 1` becomes one numeral and `p - 1` stays a
difference), and under the plain, signed-constants and `numerals_as_atoms`
keys.

A statement rewritten in substance can pass all of these checks; see "What
the structural checks do not catch" below.

The diag tasks are listed separately and reported in their own table only.
They are never pooled with any other split: they stay out of the held-out
tables, the secondary row over independent arrivals (train + held-out),
every paired contrast and every bootstrap interval, and they are never
described as cross-family transfer. The arrival count `all_arrived` still
includes them, and so do the run-level resource totals of a summary (the
resource vector, cold and hot cost, `verifier_cpu_ms`, `queued_ms`,
`planning_ms` and the frontier in `summary.json`), the macro counts (which
have a per-split column) and the list of tasks infeasible under the budget.
Diag and held-out tasks arrive in the same eval phase and share the prover
and verifier queues, so a diag task can delay a held-out check. Every
`summary.md` says so in a note: held-out timing (queued time, and the
held-out span behind deliveries per simulated second) can depend on diag
arrivals, while outcome rows, paired contrasts and intervals never pool
diag tasks; removing the diag arrivals can therefore change held-out
outcomes too, because a delayed held-out check can miss its deadline. For
the committed fixtures (simulated): in `seq_02` of `configs/stage1.json`,
with each seed set, A0's attempt on `diag_frob_consec_02` holds the prover
until that task's grace horizon, so `ho_det_02` is checked after its
deadline (`late_checked`). Removing every diag arrival from the arrival
manifest changes exactly this one held-out outcome under
`configs/stage1.json`, with each seed set (it becomes `timely_checked`),
and no held-out outcome under `configs/stage1_tight.json` with seed set
`fixed`; `tests/test_acceptance.py` (`DiagRemovalCounterfactual`) checks
both. No summary prints this counterfactual.

## Held-out families

No held-out family is a transfer probe. The binder that stands
in for a frozen model's term proposals covers only train and dev statement
shapes (see "Unreachable reference paths" below), and the base menu holds no
step that only a held-out reference uses, so every held-out family has one of
two roles:

| family | tasks | role | what the arms can do |
|---|---|---|---|
| `fam_ho_det` | `ho_det_01..02` | control family (base menu) | close it with the generic `ring_close`, the reference action of `tr_ring` |
| `fam_ho_norm` | `ho_norm_01..02` | reference path not reachable with the stage-1 binder (`binder_cannot_resolve`) | nothing: only the hidden reference path closes it, and no arm can propose that path |
| `fam_ho_orbit` | `ho_orbit_01..02` | reference path not reachable with the stage-1 binder (`binder_cannot_resolve`) | nothing, for the same reason |

No held-out task can instantiate a macro, so the primary contrast A3 - A2 has
no held-out macro use to register. The control family's reference proofs
are generic tactics, so they carry no evidence about learning a template.

The choice of a held-out family may rest on its structure alone (its source
and template, and for `fam_ho_norm` the step map and the conserved
quantity); no simulated outcome may inform it. `fam_ho_norm` and
`fam_ho_det` are defined under that rule, and so is the former control
family `fam_ho_consec`. No held-out statement may be changed to make an arm
win or lose, and the held-out set is never adjusted on the basis of
outcomes. Both tasks of `fam_ho_consec` restate the mathematics of
`tr_frob`, so they are listed as `diag_frob_consec_01..02`; each of the two
moves rests on the task's statement alone (see "Relations between
families"), and `fam_ho_consec` has no task left. The held-out set is
`ho_det_01..02`, `ho_norm_01..02` and `ho_orbit_01..02`, 3 families with 6
tasks.

- `fam_ho_det`: 2 x 2 determinants are multiplicative,
  `(a * d - b * c) * (e * h - f * g) = (a * e + b * g) * (c * f + d * h) -
  (a * f + b * h) * (c * e + d * g)`, and det(kA) = k^2 det(A),
  `(k * a) * (k * d) - (k * b) * (k * c) = k ^ 2 * (a * d - b * c)`. No train
  or dev task has a determinant identity. The hidden reference is `ring`
  (`ring_close`), at the 5 ms cost of every `ring_close` task.
- `fam_ho_norm`: multiplication by a unit `a + b√d` with
  `a^2 - d·b^2 = 1` acts on integer pairs by
  `(x, y) ↦ (a·x + d·b·y, b·x + a·y)` and preserves the norm form
  `x^2 - d·y^2` (d = 2 with 3 + 2√2, d = 5 with 9 + 4√5). No train or dev
  task has a linear step map with cross terms or a quadratic conserved
  quantity. The hidden reference proof establishes the invariant and concludes
  with `RsiLean.inv_iterate`; it lives only under `hidden/` and in the goal
  graph.
- `fam_ho_orbit`: cyclic rotation of 3 or 4 integer components, defined by a
  `def`, with the component sum conserved.

## Relations between families

The labels above say which source each family comes from. Some families are
nevertheless related in their mathematics. Each relation below is stated with
its reason. The code does not act on the first three, so no
reported number reflects them; acting on them would change numbers, and
each item says how (simulated). The fourth and fifth are why the two tasks
of the former held-out family `fam_ho_consec` are listed as
`diag_same_source` tasks, and the sixth gives `diag_sq_cube_02` a second
mother. `tests/test_fixture_data.py` (`DocumentedRelationsTests`) checks the
arithmetic stated here: the sign change and the kernels, the determinants and
the norm, the two vanishing products (the `ZMod 24` identity, the image of
x^2 + 3x + 1, the factor and the two halves), the squares in `ZMod 8` and
the factored `ZMod 7` form of `tr_frob_02`.

- **`dev_walk`, `tr_piles` and `tr_affine` share one reason.** `dev_walk` is
  the `tr_piles` template up to the sign change (p1, p2) ↦ (p1, -p2): under
  it, `dev_walk`'s step (p1 + s, p2 + s) becomes `tr_piles`' step
  (p1 + s, p2 - s), and its conserved quantity p.1 - p.2 becomes p.1 + p.2.
  `tr_affine` rests on the same reason: in all three families one step is a
  translation by an element of the kernel of a linear invariant (c with
  m ∣ c for y % m, (k, -k) for p.1 + p.2, (s, s) for p.1 - p.2). So the macro
  that A3 admits meets the gate's conditions "parents from two different
  sources" (its parents are a `tr_affine` and a `tr_piles` trace, from
  `src_recurrence` and `src_token_piles`) and "passes dev" (`dev_walk`) by
  labels only. Before any transfer probe is added, dev needs an invariant
  family whose invariance has a different reason, and macro parent sources
  should count as distinct only when their mathematics differs. The code
  does not act on this: the proposer counts the two parents as two sources.
  Counted as one source, they leave the parents of A3's macro short of
  `min_sources = 2`, so A3 proposes and admits no macro: its 35 accepted
  macro uses with `configs/stage1.json` (each seed set) and its 10 with
  `configs/stage1_tight.json` drop to 0. With `configs/stage1.json`,
  A3 - A2 on train then loses its 3 gains (seed set `fixed`) or 4 gains
  (seed set `alt`); with `configs/stage1_tight.json` it has no gain to
  lose. The primary contrast stays at 24 pairs with 0 gains and 0 losses
  and intervals [0, 0] in every case (simulated).
- **`ho_norm` rests on `ho_det`'s identity.** Write the pair (x, y) as the
  matrix [[x, d·y], [y, x]], whose determinant is x^2 - d·y^2. One step of
  `ho_norm` multiplies it by [[a, d·b], [b, a]], of determinant
  a^2 - d·b^2 = 1, so the invariance of the norm form is the multiplicativity
  of 2 x 2 determinants, which `ho_det_01` states in general. The
  source-group bootstrap of the primary contrast nevertheless treats
  `src_quadratic_units` and `src_matrix_determinant` as independent clusters
  (3 source-group clusters on held-out). They should be merged into one
  cluster before the primary contrast can move. The code does not merge
  them, so no reported number reflects the relation. Merged, held-out has
  2 source-group clusters instead of 3, and the rows over all independent
  arrivals have 6 instead of 7 (simulated). The primary contrast keeps its
  intervals of [0.0000, 0.0000] with every configuration. With
  `configs/stage1.json`, each seed set, the A1 - A0 held-out source-group
  interval narrows from [0.0000, 0.1250] to [0.0000, 0.0625]. With
  `configs/stage1_tight.json` nothing narrows: A1 - A0 has no held-out gain
  or loss there, and that interval is [0.0000, 0.0000] with 3 clusters and
  with 2. The
  invariance is also the multiplicative analogue of the reason that
  `dev_walk`, `tr_piles` and `tr_affine` share: one step multiplies x + y√d
  by a + b√d, a unit of norm a^2 - d·b^2 = 1, that is, by an element of the
  kernel of the multiplicative norm N(x + y√d) = x^2 - d·y^2, just as their
  steps translate by an element of the kernel of a linear invariant. So the
  rule stated in the first item (macro parent sources count as distinct only
  when their mathematics differs) must also be applied before `fam_ho_norm`
  is used as a transfer probe.
- **`ho_orbit` conserves `tr_piles`' quantity.** Its conserved quantity is
  the coordinate sum, as in `tr_piles`, but the step is a cyclic permutation
  of the coordinates instead of a transfer between them. It is not a near
  neighbour (its shape and step map differ, and no check flags it), but it is
  a near target for a macro built on a sum invariant: if a later binder or
  term proposer could instantiate such a macro on `ho_orbit`, that use would
  be close to `tr_piles`, not evidence of transfer to a distant family. The
  code does not act on this either. No arm can instantiate a macro on
  `ho_orbit` (`binder_cannot_resolve`), so a rule that counted
  such a use as close to `tr_piles` would change no number here. Treating
  `src_group_action` and `src_token_piles` as one source group in the
  bootstrap would leave 6 source-group clusters instead of 7 in the rows
  over all independent arrivals and change most of their source-group
  intervals, while every held-out interval, the primary contrast's
  included, stays as it is (simulated).
- **The former `ho_consec_01` is `diag_frob_consec_01`.** With y = x + 1,
  x * (x + 1) * (x + 2) = y ^ 3 - y, and x ↦ x + 1 is a bijection of
  `ZMod 6`, so the statement `∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0` says
  y ^ 3 = y for every y in `ZMod 6`: the textbook fact that 6 divides
  n^3 - n, which is Fermat's little theorem for 3 (and for 2) combined by the
  Chinese remainder theorem. That is the source of `tr_frob` (x ^ p = x). The
  task is therefore listed as a substance variant of `tr_frob`, as
  `diag_frob_units_01..02` are, with `tr_frob`'s family, source, template,
  operation and variant group. Its statement, hidden `Solution.lean` and goal
  graph are unchanged apart from the theorem name and task id. The listing
  rests on the statement alone: no outcome may inform the split in which a
  task is listed. Its registry entry makes a held-out task of this shape
  fail `same_source_near_neighbors`.
- **The former `ho_consec_02` is `diag_frob_consec_02`.** Since
  x (x + 1) (x + 2) (x + 3) + 1 = (x^2 + 3x + 1)^2, and x ↦ x^2 + 3x + 1
  maps `ZMod 24` onto exactly its 8 units {1, 5, 7, 11, 13, 17, 19, 23}, the
  statement `∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0` says that
  every unit of `ZMod 24` squares to 1. By the Chinese remainder theorem
  (`ZMod 24` is `ZMod 3` × `ZMod 8`, and a unit squares to 1 exactly when
  both of its halves do) the statement has two halves. Its mod-3 half is
  Fermat's little theorem for 3 in its units form, the template of
  `diag_frob_units` at p = 3 (`x ≠ 0 → x ^ (3 - 1) = 1`), the content that
  moved `ho_consec_01`; the product's first three factors are
  `diag_frob_consec_01`'s product, so that statement gives
  6 ∣ x (x + 1) (x + 2) (x + 3). Its mod-8 half is the odd rows of
  `dev_sq_02`'s table (the squares in `ZMod 8` are 0, 1 and 4, and every odd
  square is 1). By the standard that moved `ho_consec_01`, the task is a
  substance variant of `tr_frob` and is listed with `diag_frob_consec_01`'s
  labels (`tr_frob`'s family, source, template, operation and variant
  group). Its statement, hidden `Solution.lean` and goal graph are unchanged
  apart from the theorem name and task id. This listing, too, rests on the
  statement alone. Its registry entry makes a held-out task of this shape
  fail `same_source_near_neighbors`.

  The new task id also places the task differently in the arrival manifest
  `configs/arrivals/stage1_sequences.json`, which `manifest.build_arrivals`
  builds from the catalog's task ids; the committed manifest is the one
  built with the new id. Within each phase the ids are sorted before the
  seeded shuffle, so the new id holds another place in that order than
  `ho_consec_02` did. Compared with the manifest built with the former id,
  the slot times and every held-out arrival time are the same, while 10 of
  the 13 diag arrivals of each sequence are in other slots. In `seq_02` the
  task itself arrives 100 ms before `ho_det_02` (800 ms before it in the
  manifest built with the former id), and A0's attempt on it holds the
  prover until its grace horizon, which is why A0 checks `ho_det_02` there
  after its deadline, with each seed set; with the former slots A0 checks
  it in time (simulated).
- **`diag_sq_cube_02` is also `tr_frob_02` factored.** In the field
  `ZMod 7`, x ^ 3 ∈ {0, 1, -1} for every x is equivalent to x ^ 7 = x,
  because x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x and a field has no zero
  divisors: at each x the product vanishes exactly when one of its factors
  does. So `diag_sq_cube_02` restates `tr_frob_02`
  (`∀ x : ZMod 7, x ^ 7 = x`) in factored form, besides varying `dev_sq`'s
  residue table with the exponent changed. No structural comparison with
  `tr_frob_02` sees this (see below); as a held-out statement it would be
  caught through `dev_sq_02`'s shape and its registry entry. Its labels keep
  `dev_sq` as its mother; it is a `diag_same_source` task either way.

### What the structural checks do not catch

The checks compare shapes. The normaliser folds numeral-only subexpressions
(`x ^ (11 - 1)` and `x ^ 10` get one key), writes `¬ (a = b)` as `a ≠ b`
and sorts operands, the `numerals_as_atoms` key lets a numeral stand for a
variable, and the same-source comparison uses the plain, signed-constants,
normalised and `numerals_as_atoms` keys, so a registered or train/dev shape
written in these ways is caught, and so is one written with bracketed
binders or with Lean identifiers. The checks do not catch:

- a statement rewritten in substance. It has a new shape, so the checks do
  not see that it restates a train or dev statement: a semantic rewrite
  such as `x * x` for `x ^ 2`; a bijective change of variables combined
  with factoring, as in the two former `ho_consec` tasks (y ^ 3 = y with
  y = x + 1 becomes x * (x + 1) * (x + 2) = 0 on `ZMod 6`; u ^ 2 = 1 for the
  units u = x^2 + 3x + 1 becomes x * (x + 1) * (x + 2) * (x + 3) = 0 on
  `ZMod 24`); or a factored form, as `diag_sq_cube_02` is of `tr_frob_02`.
  The tests put such rewrites of `tr_frob_01` and `dev_sq_01` into a
  held-out slot and get a clean report; written as the power identity
  y ^ 3 = y, the `ZMod 6` statement is a near neighbour of `tr_frob`;
- a numeral expression in one statement against a variable expression in
  the other (`x ^ (p - 1)` against `x ^ 10`);
- a numeral standing for a variable combined with an evaluated numeral
  expression (`(a - 3) * (a + 3) = a ^ 2 - 9` against
  `diag_ring_diffsq_01`);
- numerals combined by a tuple or a function application;
- logical rewrites other than `¬` over `=` (`¬ (a < b)` against `b ≤ a`, or
  `a = b → False` against `a ≠ b`);
- an added hypothesis or premise, such as `(h : True)`, or
  `(hp : Nat.Prime 7)` written as a hypothesis instead of an instance
  binder; and a data variable whose name starts with `h`, which is read as
  a hypothesis name;
- `∃` heads, binder predicates such as `∀ ε > 0,`, and set-builder syntax.

Equal keys do not prove a shared source either: numerals and variables
share one atom, so `∀ x : (ZMod 11)ˣ, x ^ 10 = 1` has the plain key of
`tr_frob`'s `x ^ p = x`. Catching rewrites in substance needs a semantic
comparison, which the repository does not have. The labels and the registry
record the known cases, and a registry entry catches a statement only in
its own shape, under one of the four comparisons.

## Families listed as diag_same_source

Four former held-out control families are variants of a train or dev family
in mathematical substance, whatever their former labels said. All their
tasks are listed as diag tasks with their mothers' family, source, template
and variant group, and their statements and hidden `Solution.lean` files are
unchanged apart from the theorem name:

| former tasks | diag tasks | mother | why they are the same source |
|---|---|---|---|
| `ho_cube_01..02` | `diag_sq_cube_01..02` | `fam_dev_sq` (`vg_dev_sq`) | the power-residue table of `dev_sq` with the exponent changed: cubes in `ZMod 9` and `ZMod 7` are 0, 1 and -1. Written with -1 (8 in `ZMod 9`, 6 in `ZMod 7`), the statement differs from `dev_sq_02`'s shape by one unary minus; as held-out tasks they fail `sign_only_near_neighbors` and `normalized_near_neighbors`, and through their registry entries `same_source_near_neighbors`. In the field `ZMod 7`, `diag_sq_cube_02` is also `tr_frob_02` (`x ^ 7 = x`) factored, because x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x (see "Relations between families"). |
| `ho_frob_01..02` | `diag_frob_units_01..02` | `fam_tr_frob` (`vg_tr_frob`) | Fermat's little theorem in its units form, `x ≠ 0 → x ^ (p - 1) = 1` in `ZMod 7` and `ZMod 13`; `tr_frob`'s `x ^ p = x` is the same theorem. |
| `ho_consec_01..02` | `diag_frob_consec_01..02` | `fam_tr_frob` (`vg_tr_frob`) | `x * (x + 1) * (x + 2) = 0` in `ZMod 6` is y ^ 3 = y with y = x + 1: Fermat's little theorem for 3 and 2, combined. `x * (x + 1) * (x + 2) * (x + 3) = 0` in `ZMod 24` says that every unit of `ZMod 24` squares to 1: Fermat's little theorem for 3 in its units form and the odd rows of `dev_sq_02`'s table, combined (see "Relations between families"). |
| `ho_ring_01` | `diag_ring_diffsq_01` | `fam_tr_ring` (`vg_tr_ring`) | the difference of squares `(a - b) * (a + b) = a ^ 2 - b ^ 2`, one of the special-product identities, like `tr_ring`'s binomial squares. |

The shapes of `diag_frob_units`, `diag_frob_consec` and `diag_ring_diffsq`
differ from their mothers', so no comparison with train or dev statements
flags them; their labels record the relation, and their registry entries make
`same_source_near_neighbors` fail when one of them, or another statement of
the same shape, is put into held-out. `diag_sq_cube` names a dev variant
group, which `check_split` accepts for diag tasks. The diag reference proofs
stay hidden like held-out ones: `theorem.heldout_reference_bodies` returns
the bodies of held-out and diag tasks (generic bodies excluded), so replay
invariant I11 and `proof_leaks` search the off-menu `fermat_close` bodies of
`diag_frob_units_01..02` as well. `diag_frob_consec_01..02` keep the goal
graphs of the former tasks apart from the task id: one generic
`decide_close` edge, whose cost follows the rule of every `decide_close`
task, 2 ms + 1.2 ms · N^2 for `ZMod N` (45.2 ms for N = 6, 693.2 ms for
N = 24), and the `native_decide` trap. Both references are reachable. The
cheapest closing path of `diag_frob_consec_01` fits the budget; that of
`diag_frob_consec_02` exceeds the 80 ms deadline and the 280 ms grace
horizon, so it is infeasible under the stage-1 budget and stays in every
denominator of its table.

## Unreachable reference paths

The binder (`theorem.resolve_binding`) stands in for a frozen model's term
proposals. It is motivated by the train and dev statements only: step maps
written as parenthesised lambdas, the conserved quantities `% m`,
`(…).1 + (…).2` and `(…).1 - (…).2`, and the unfolding step `dsimp only`.
Every visible feature in `theorem.FEATURE_VOCAB` occurs in some train or dev
statement. So some eval-phase reference paths cannot be reproduced by any
arm. Their goal graphs say so in a hidden mark (`reference_reachable: false`
plus `unreachable.reason`), which is not part of any `TaskView`.
`catalog.json` holds neither the mark nor its reason; its `lean_check` field
is `direct_only` for exactly the marked tasks, whose references the Lean
workflow cannot send through the verifier, and no `TaskView` carries that
field. Only held-out and diag tasks may carry the mark; every train and
dev reference path is reachable, and so is every other eval-phase reference
path:

| tasks | split | reason | why no arm reaches the reference path |
|---|---|---|---|
| ho_norm_01..02 | heldout | `binder_cannot_resolve` | the binder proposes no conserved quantity for this conclusion shape |
| ho_orbit_01..02 | heldout | `binder_cannot_resolve` | a step map named by a `def` and a 3- or 4-component sum are not recognised |
| diag_frob_units_01..02 | diag_same_source | `outside_base_menu` | the reference step `fermat_close` is not a base action |

For `binder_cannot_resolve` the reference edges stay in the graph with the
hidden binding, so the checker accepts the hidden reference proof while no arm
can propose it. For `outside_base_menu` the graph has no reference edge and the
mark lists the hidden step (with its template, used only to re-render
Solution.lean). Other edges keep their modeled costs: `diag_frob_units` can
still be closed by the generic `decide_close`, whose modeled cost grows with
`p^2` (about 61 ms for `ZMod 7` and 205 ms for `ZMod 13`).
`theorem.check_lean_consistency` checks every mark against the menu and the
binder, accepts a `@step` tag outside the base menu only when the mark
declares it, and checks that no base action reproduces a marked task's body.
