# Security

## What the code can do

- **Processes.** The package can start exactly one kind of process: the
  pinned Lean executable, launched by `rsi.verifier.LeanVerifier._run_lean`.
  No run of an arm reaches it: `run-arm`, `replay`, `summarize`,
  `validate-manifest` and `verify` with the stage-1 checker start no
  process, and neither does any code of the physical command (`physical
  pin`, `run` and `compare`). Lean is started in three places only, and each needs a toolchain
  record:
  - `python -m rsi verify --verifier lean`, when the environment variable
    `RSI_LEAN_TOOLCHAIN_FILE` names a usable record;
  - the live Lean test (`tests/test_verifier.py`, `LeanVerifierLiveTests`),
    when that variable or `configs/lean_toolchain.local.json` supplies one;
  - the helper of the Lean workflow,
    `.github/scripts/lean_fixture_check.py check`. The helper starts no
    process itself: it calls `LeanVerifier`.

  The launch uses a fixed argv (`lean --json -DmaxHeartbeats=<n> Check.lean`)
  with `shell=False`, a fresh working directory, closed stdin, and an
  environment that holds only `LEAN_PATH` (plus `SYSTEMROOT` on Windows).
  There is no wrapper command.
- **Checks before every launch.** The disk is compared with the toolchain
  record, and when a check fails Lean is not started:
  - The executable's SHA-256 must equal the recorded value. If the
    executable is absent or differs, the result is `infra_error` with
    reason `toolchain_missing`.
  - Every `lean_path` entry of the record must be an absolute path of an
    existing directory (`rsi.verifier.lean_path_problem`). Lean is started
    in a fresh working directory, where a relative entry would point at
    nothing. A record that fails this gives `infra_error` with reason
    `toolchain_missing` as well; the `detail` of the diagnostic starts with
    `lean_path_invalid` and names the entry by its position, never by its
    path.
  - The `.olean` tree digest over the recorded `LEAN_PATH`
    (`rsi.verifier.olean_tree_digest`) and the SHA-256 of
    `fixtures/lean/RsiLean/Common.lean` are recomputed and must equal the
    record. If either differs, the result is `infra_error` with reason
    `env_changed`.

  `LeanVerifier.verify` checks the executable and the library path before
  anything else, and `_run_lean` repeats all of these checks before each of
  its two launches. Every key of `configs/lean_toolchain.example.json`,
  including `common_lean_sha256`, is required, and placeholders are refused.
  These checks compare the disk with a local record; they are consistency
  checks, not a trust anchor.
- **Limits.** Every launch has a wall-clock timeout and an output cap; when
  either is hit, the whole process tree is killed.
  - POSIX: `RLIMIT_AS` (the configured memory limit), `RLIMIT_CPU` (the
    timeout rounded up to whole seconds, plus one; the hard limit is one
    second higher), `RLIMIT_NPROC` 64, `RLIMIT_FSIZE` 64 MiB and
    `RLIMIT_CORE` 0, each lowered to the current hard limit when that is
    lower. On Linux, `RLIMIT_NPROC` counts every process and thread of the
    user account, so run Lean under an account that runs little else. The
    helper of the Lean workflow prints the account's thread count before
    its first case. Of the two workflows, only the Lean workflow starts a
    Lean process under these limits, and it runs on Linux; the test suite
    checks their values and names without starting a process.
  - Windows: a job object with the configured per-process memory limit, a
    job user-time limit as long as the POSIX CPU limit, at most 4 active
    processes, and kill-on-close. Lean is created suspended and resumed only
    after it has joined the job.
  - If the limits cannot be applied (no POSIX resource module, a missing
    limit name, or a job object that cannot be created or joined), Lean is
    not started, or the suspended process is killed before it runs, and the
    result is `infra_error` with reason `memory_limit`.
  - A limit hit is reported as `infra_error` (`timeout`, `output_limit` or
    `memory_limit`), never as a kernel rejection. On POSIX, SIGXCPU counts
    as `timeout`, SIGXFSZ as `output_limit`, and a SIGKILL or SIGSEGV that
    the verifier did not send, or an out-of-memory message, as
    `memory_limit`. On Windows, the job time-limit exit status counts as
    `timeout`, and a failed exit with peak memory at the cap, or an
    out-of-memory message, as `memory_limit`.
- **Proof text on the Lean path.** Only fixed-menu text reaches Lean.
  `LeanVerifier.precheck` checks, in order: `wrong_goal`, `env_mismatch`,
  `missing_proof`, the lexical filter below, then the fixed-menu binding.
  The binding requires every step to be a base action of
  `fixtures/actions.json`; macro steps are refused (`not_allowlisted`). It
  also requires the tactic text to equal the menu's
  rendering of the steps, with every slot value re-derived from the target
  statement by the same binder the stage-1 checker uses
  (`artifact_inconsistent` otherwise). The statement comes from the fixture,
  never from the candidate. Anything else is rejected before a file is
  written.
- **Lexical filter (second layer).** `rsi.verifier.lexical_trust_check` runs
  on both verifiers' input. It is a second layer behind the fixed-menu
  binding above: on the Lean path it runs before the binding, but the
  binding is the guarantee. The filter is not a parser and is not complete
  on its own; it cannot judge, for example, what `exact foo bar` refers to.
  Its checks run in this order, and the first problem found is the result:
  1. `FORBIDDEN_TOKENS` (`forbidden_token`): `sorry`, `sorryAx`, `admit`,
     `axiom`, `native_decide`, `native`, `decide +native`, `ofReduceBool`,
     `ofReduceNat`, `implemented_by`, `extern`, `unsafe`, `opaque`,
     `run_cmd`, `run_tac`, `elab`, `by_elab` (runs elaborator code),
     `macro`, `syntax`, `set_option`, `import`, `open`, `open private`, `in`,
     `attribute`, `@[`, `IO.`, `System.`, `Lean.Elab`, `Lean.Meta`,
     `debug.`, `decreasing_by`, `termination_by`, `polyrith` (sends the goal
     to a network service), `bv_decide` (starts an external SAT solver),
     `bv_check` (reads a certificate file), `config` (a tactic option that
     can switch on native evaluation, also positionally), `disch` and its
     long spelling `discharger` (a tactic option that runs an arbitrary
     tactic as a side-goal discharger), `says` (`X says Y` runs the tactic
     `Y` written after the word, where the head check does not look),
     `#eval`, `#exit`, `#print`, `#check`, `#reduce`, and any `#`, `/-`,
     double quote, backtick, `«`, `»` or `$`.
  2. `COMMAND_KEYWORDS` anywhere in the text (`forbidden_token`): `def`,
     `theorem`, `lemma`, `abbrev`, `instance`, `example`, `structure`,
     `class`, `inductive`, `mutual`, `deriving`, `noncomputable`, `private`,
     `protected`, `partial`, `nonrec`, `namespace`, `section`, `end`,
     `variable`, `universe`, `export`, `scoped`, `local`, `omit`, `include`,
     `alias`, `notation`, `infix`, `infixl`, `infixr`, `prefix`, `postfix`,
     `initialize`, `builtin_initialize`, `elab_rules`, `macro_rules`,
     `declare_syntax_cat`, `add_decl_doc`, `register_simp_attr`,
     `irreducible_def`, `library_note` and `assert_not_exists`. In Lean a
     command keyword ends the tactic block and starts a new command, also in
     the middle of a line or after an unclosed bracket.
  3. Identifiers, or components of dotted names, that start with `unsafe`,
     `run_`, `simproc` or `dsimproc` after any leading underscores
     (`forbidden_token`).
  4. Char literals (`forbidden_token`).
  5. Tactic heads outside `ALLOWED_TACTICS` (`not_allowlisted`), and a case
     arm without `=>`.

  Entries that are words match on ASCII identifier boundaries: not preceded
  by an ASCII letter, digit, `_` or `'`, and not followed by an ASCII
  letter, digit, `_`, `'`, `!` or `?`. A word written right after a Greek
  letter or a subscript, which Lean reads as part of one identifier, is
  therefore refused as well: the filter errs toward refusing. So `native`
  is refused with any spacing and in a configuration such as
  `(config := { native := true })` (reported as `native`, which comes
  before `config` in the list); `config`, `disch` and `discharger` are
  refused as words anywhere, which covers every tactic option written with
  them; `says` is refused as a word anywhere, while identifiers such as
  `says_lemma` pass; and neither `by_cases` counts as `by` nor
  `configuration_lemma` as `config`. The other entries match as substrings.

  For the head check, `--` comments are removed first, and the brackets `(`,
  `[`, `{`, `⟨` and their closing partners are counted. The tactic blocks
  are the whole text, at depth 0; every `by`, as a block at the bracket
  depth of that `by` that ends at the bracket closing around it, or at the
  end of the text; and every `(` or `{` that starts a segment, as a block one
  level deeper that ends at its closing bracket. Each block is split into
  segments at `;`, `<;>`, `<|>` and line breaks that lie at the block's own
  depth, and before every `|` at that depth that is not part of `<|>`,
  `<|`, `|>` or `||`: such a `|` starts a case arm. In each segment, after
  leading whitespace and `·` or `.` bullets: a case arm must have its `=>`
  at the block's depth (`case arm without =>` otherwise), and the text
  after `=>` is checked as a segment; a segment that starts with `(` or `{`
  is a nested block; otherwise the first token must be the first word of an
  `ALLOWED_TACTICS` entry (`intro`, `intros`, `induction`, `cases`,
  `rcases`, `obtain`, `rw`, `rewrite`, `simp`, `simp only`, `simpa`,
  `omega`, `decide`, `ring`, `ring_nf`, `norm_num`, `exact`, `apply`,
  `refine`, `have`, `haveI`, `show`, `calc`, `constructor`, `use`,
  `linarith`, `nlinarith`, `push_cast`, `rfl`, `subst`, `interval_cases`,
  `fin_cases`, `change`, `unfold`, `dsimp`, `dsimp only`, `simp_all`).
  Search tactics such as `exact?` are not allowlisted. The arm rule is
  conservative: every `|` at a block's depth counts as a case arm, so an
  alternative pattern such as `rcases h with h | h` and an absolute-value
  bar at that depth are refused, and the text after the `=>` of a
  term-level match arm must also start with an allowlisted word.

  Two things are not checked: the first token of a line that starts inside
  a bracket holding no open tactic block (a term continuation); and every
  token after the first in a segment, or after the first token that follows
  an arm's `=>`, such as terms, lemma lists, `at`, `with` and `using`
  clauses, and option names and values other than `config`, `disch`,
  `discharger` and the word `native`. Only checks 1-4 apply to those
  tokens; check 1 refuses `says` there too.
- **Axiom report.** The axiom list is accepted only from the information
  message at the line of the `#print axioms` command that the verifier
  appends to the check file. Axiom-like text in any other message is
  ignored. Without exactly one such message the check is rejected with
  `lean_error`.
- **Isolation.** The Lean process is not sandboxed. It runs with the network
  and file access of the account that starts it. Where that matters, run it
  on a host or in a container without network access. The Lean workflow
  runs it on a hosted runner; the job's token can only read the
  repository's contents (`permissions: contents: read`).
- **Inputs.** The code never executes model-generated shell and never
  evaluates fixture or log content. It loads no library beyond the
  standard library, with one exception: `physical run --backend torch`
  imports the optional libraries `torch`, `transformers`, `tokenizers`,
  `safetensors` and `huggingface_hub` by fixed name, inside functions of
  `rsi/torch_backend.py` only (see "The physical command and the local
  model pin"). Nothing generates text: the model only scores a fixed menu.
- **Network.** The code of the package makes no network connections, and
  neither does the helper `.github/scripts/lean_fixture_check.py`. The
  optional libraries of the torch backend contain network clients; the
  backend sets their offline switches and refuses to start when the hub
  library does not report offline mode, but these libraries are not
  audited here, so only a host or container without network access gives a
  hard guarantee. The test workflow,
  `.github/workflows/tests.yml`, installs and starts no Lean; it fetches
  only its pinned actions and the Python interpreter that
  `actions/setup-python` provides. The Lean workflow,
  `.github/workflows/lean.yml`, downloads the following, and each download
  is pinned as stated:
  - **The elan installer script**, `elan-init.sh`. It is fetched with `curl`
    from the repository `leanprover/elan` at the commit `ELAN_INIT_COMMIT`
    and checked with `sha256sum -c` against `ELAN_INIT_SHA256` before it
    runs; a script that differs stops the step. Pinned by commit and by
    SHA-256.
  - **The elan binary.** The installer script downloads the elan release
    that is the latest when it runs. Not pinned: the content of the script
    is fixed, the release it fetches is not.
  - **The Lean toolchain.** elan downloads the toolchain named in
    `LEAN_TOOLCHAIN` when `lake` first runs in the prepared project. Pinned
    by name; the archive is not compared with a digest.
  - **Mathlib and its dependencies.** `lake update` fetches Mathlib at the
    commit `MATHLIB_REV`, and its dependencies at the revisions that Lake
    resolves and writes to `lake-manifest.json`. Mathlib is pinned by
    commit.
  - **Mathlib's build cache.** `lake exe cache get` downloads prebuilt
    `.olean` files. The workflow does not compare them with a digest.
  - **The workflow actions** `actions/checkout`, `actions/setup-python` and
    `actions/upload-artifact`. Each is pinned to the full commit SHA of its
    release tag, which a trailing comment names, and both workflows use the
    same pins.

  The values of the four pins are in the `env` block of the workflow file
  and in the README ("The Lean check"). The toolchain record in the
  workflow's report holds the SHA-256 of the Lean executable, the hash of
  `lake-manifest.json` and the `.olean` digest over the library path. It
  says what a run used; it records the downloads that are not pinned, it
  does not pin them. The job uploads the report directory as the artifact
  `lean-report`. The files of the repository state no result of a workflow
  run; results are on the repository's Actions page.
- **Enforcement.** On every test run, `tests/test_boundaries.py` checks:
  - the process and import boundaries: `subprocess` only in
    `rsi/verifier.py`; an import of `ctypes` (either form, `import ctypes`
    or `from ctypes`) only in `rsi/verifier.py` (the Windows job object)
    and `rsi/hostmem.py` (the memory counters of the own process), and
    `rsi/hostmem.py` calls `GetCurrentProcess` and
    `K32GetProcessMemoryInfo` and no other system function and names no
    process-start or library-loading interface; no `shell=True`, `os.system`,
    `os.popen`, `eval`, `exec`, `pickle`, sockets, URL clients,
    `importlib`, `__import__` or numpy anywhere in `rsi/`;
  - the hidden-material boundary: routers and proposers never open hidden
    fixtures, and outside `rsi/theorem.py` and `rsi/verifier.py` every module
    requests hidden access only for its allowlisted purposes;
  - every text file (Python, JSON, Markdown, Lean, TOML, YAML, CFF and the
    other text files): UTF-8 without BOM, LF line endings and a final
    newline, no absolute local path, and no build-process note. These
    checks, and the optional deny-list check below, cover every file
    outside `.git/` and the paths that `.gitignore` ignores: the
    directories `runs/`, `__pycache__/`, `build/`, `dist/`, `*.egg-info/`
    (any directory whose name ends in `.egg-info`), `.venv/`, `venv/`,
    `.lake/`, `.idea/` and `.vscode/`, skipped at any depth and not
    entered; the files `Thumbs.db`, `desktop.ini` and `.DS_Store` at any
    depth; and `configs/*.local.json` (directly under `configs/`).
    `tests/test_boundaries.py` keeps its skip rules equal to the entries of
    `.gitignore`, in both directions; only `.git/` is skipped without an
    entry. The note patterns ignore case, except in the two label words of
    5 and 6 and the abbreviation of 7:
    1. one of the document words design, report, spec, specification, plan
       or brief, optionally plural, as a whole word, followed on the same
       line, after at most 40 characters, by section (also as the end of a
       longer word such as subsection) or `§`, then optional spaces or tabs
       and a digit;
    2. the word design followed by whitespace and a number, which may have
       dotted parts;
    3. `§`, optional spaces or tabs and a number, which may have dotted
       parts, followed by of the and a document word as in 1;
    4. the word review or fix followed by round, or security followed by
       review, with any whitespace between the two words, line breaks
       included; the second word may run on, as in rounds or reviewer;
    5. the label word Owner or Spec, capitalised exactly so and followed by
       a colon, at the start of a line after optional spaces and an optional
       run of `#`, `>`, `*`, `-` or `//`;
    6. the same label at a word boundary anywhere after `#` or `//` on a
       line;
    7. the capital letters P and R written together as a whole word, with
       or without a plural s, or directly followed by a digit, in capitals
       only;
    8. the word pull or merge, then whitespace (line breaks included) or
       hyphens, then request or requests, in any case. The GitHub Actions
       trigger name, which joins pull and request with an underscore, does
       not match;
    9. status tied to a time or a commit: the words when, this, version
       and was in a row; so and far together; for and now together; at
       followed by the time of writing; as, of and this followed by
       writing, version or commit; run or ran after not and yet (been may
       come between); run between not and yet; run after has, have or had
       and not (yet may come between); run, ran, built or compiled after
       has, have or had and never (been may come between); and the Chinese
       phrase for at the commit of this version and the two-character
       Chinese words for not yet, to date, never and at present;
    10. wording about code that a test waits for: implemented or generated
        with not and yet; a collaborator that is not ready or missing; and
        test names that end in when_implemented or when_available.

    The test file that holds these patterns is skipped by this check.

  `tests/test_workflows.py` reads the two workflow files as text and checks
  the triggers, the job names and the read-only token; that every action is
  pinned to a 40-hex commit, with its tag named, and to the same commit in
  both files; that the Lean workflow fetches the installer at a 40-hex
  commit and checks it against a 64-hex SHA-256 before it runs, and holds
  no other `curl` or `wget` command; that Mathlib is pinned by a 40-hex
  commit and the toolchain by name; and that the test workflow has no Lean
  step. `tests/test_lean_fixture_check.py` checks that the source of the
  helper holds no `subprocess`, `os.system`, `os.popen`, `eval`, `exec`,
  `pickle`, socket, URL client or `shell=True`.

  `tests/test_verifier.py` checks, without starting a process, the
  fixed-menu binding, the lexical filter, the limit values, the environment
  check, the library-path check and the axiom-report binding. One test of
  that file starts Lean, and only when a toolchain record is supplied
  (`LeanVerifierLiveTests`). For the lexical filter the file renders
  every task's menu steps (single steps, ordered pairs and block form) and
  requires every rendering to pass. It also checks that the filter refuses
  payloads that hide code behind a hash command, a block comment or a
  string, put a tactic into a `by` block inside brackets, ask for native
  evaluation, run elaborator or network code, start a command inside an
  unclosed bracket, hide a tactic behind `<|>`, in a case arm or after
  `says`, or set the tactic option `config`, `disch` or `discharger`, and
  that with the filter switched off the fixed-menu binding still refuses
  each of them.
- **Optional deny-list check.** `tests/test_boundaries.py` can also check
  that no text file, and no relative path of a file, outside the paths that
  the text checks skip contains a word from a list kept outside the
  repository. Set the environment variable `RSI_LEAN_DENY_FILE`
  to a UTF-8 file with one word per line; a byte-order mark, blank lines and
  lines starting with `#` are ignored. Matching ignores case. A word made
  only of letters, digits, `_` and `-` must equal a token of the text: a
  whole run of those characters that starts with a letter or digit, a part
  of such a run between `_` or `-`, or a part of an identifier split at `_`
  and `-`; between a lower-case letter and the upper-case letter after it;
  between an upper-case letter and an upper-case letter that a lower-case
  letter follows, so that a run of capitals ends before the capital that
  starts a capitalised word (`HTTPServer` gives `HTTP` and `Server`); and
  between a letter and a digit. So a word also matches as one part of a
  camelCase name, after an acronym or before a digit suffix, but never as
  a substring. Any other word matches anywhere in the text. A failure names
  the file, the line and the line number in the deny file, never the word.
  The check is skipped when the variable is unset or the file lists no
  words. It fails when the variable names a file that cannot be read as
  UTF-8, and that failure names only the error type, not the file's path.

## The physical command and the local model pin

Stage `physical_factorial` adds the entry point `python -m rsi physical`
(`pin`, `run`, `compare`). Its toy backend is standard-library code on a
fake clock and loads no model. Its torch backend runs a frozen local model,
for scoring only.

- **Core and optional libraries.** The core stays standard-library only
  and imports without the optional libraries; `pyproject.toml` declares
  them as the extra `torch` and keeps `dependencies` empty. Only
  `rsi/torch_backend.py` may import them, and only inside function bodies
  (a syntax-tree check in `tests/test_boundaries.py`); every module of
  `rsi/` imports with them blocked. A major version other than the ones
  the adapter supports (torch 2, transformers 5, tokenizers 0,
  safetensors 0) is refused with `stack_unsupported`. These libraries are
  third-party code and are not audited here.
- **The pin.** `physical pin --model-dir DIR` writes a local pin file
  (default `configs/model.local.json`, which `.gitignore` ignores; a pin
  can also live outside the tree). It holds the absolute model directory,
  the expected model type, the dtype `float16`, the prepend token ids, and
  the size and SHA-256 of every file of the directory, plus optionally the
  exact library versions. `configs/model.example.json` is a template with
  placeholders; text in angle brackets refuses with `model_placeholder`.
  No committed file names a model.
- **Checks before any optional import**, standard library only: the model
  directory is absolute, an existing plain directory outside the
  repository and holds no symbolic link; it holds exactly the pinned files;
  every file name ends in `.json`, `.safetensors`, `.txt` or `.md`, or is
  exactly `LICENSE` or `NOTICE` (those two are hashed like every other file
  and never opened by the loader); at least one `.safetensors` file,
  `config.json` and `tokenizer.json` are present; size and SHA-256 of
  every file equal the pin; the model type equals the pinned value and the
  config has no `auto_map` key (`model_remote_code`). Any failure refuses
  with a reason code and exit 3 before anything is imported. These are
  consistency checks of the disk against a local file you wrote, not a
  trust anchor. After the session the files are compared again
  (`model_changed`).
- **Loading.** Weights are read from safetensors files only, without
  memory mapping, with remote code disabled, local files only and no
  stored token; the tokenizer is read from `tokenizer.json`; no chat
  template is rendered and nothing is generated. Before the first optional
  import the backend sets the offline variables (`HF_HUB_OFFLINE=1`,
  `HF_HUB_DISABLE_IMPLICIT_TOKEN=1`, `HF_HUB_DISABLE_TELEMETRY=1`,
  `TOKENIZERS_PARALLELISM=false`); nothing is downloaded at run time.
  `tests/test_boundaries.py` bans the checkpoint loader call, generation,
  chat templates, hub download helpers, `device_map`, remote code, URL
  literals and `from_pretrained(` outside `rsi/torch_backend.py`, and
  allows device transfers only inside the backend's two transfer
  functions and its model placement function.
- **Messages.** An exception from the optional libraries becomes a fixed
  reason code plus the exception class name; its message, which can hold
  paths or memory figures, is dropped.
- **Host memory.** `rsi/hostmem.py` reads the memory counters of its own
  process: on Windows through `ctypes`, with the two read-only calls
  `GetCurrentProcess` and `K32GetProcessMemoryInfo`; on Linux from the
  kernel's status file of the own process and `getrusage`; on macOS from
  `getrusage`. It allocates, changes and starts nothing and looks at no
  other process. It is the one module besides `rsi/verifier.py` allowed to
  use `ctypes`: without it the host memory peak could not be read on
  Windows.
- **Where device facts go.** Device name and memory, runtime and library
  versions, the model type, setup times and every measured number are
  written only to the session directory under the runs root, which is
  `runs/` (git-ignored) or a directory outside the repository; a runs
  root inside the repository that is not under `runs/` is refused. Device
  facts stay in `host.json`; the other files of a session, standard output
  and error messages hold no path, no host name, no user name and no
  device fact. Values that cannot be read without starting a process
  (driver version, power source, process priority) are written as
  `not_recorded`.

## The local toolchain record

A toolchain record holds local paths: the Lean executable and the library
directories. Keep it out of version control.

- `lean_fixture_check.py check --write-toolchain FILE` writes a record.
  Inside the checkout it accepts only `configs/<name>.local.json`, and
  `.gitignore` ignores every `configs/*.local.json`.
- A record can live outside the tree instead: the environment variable
  `RSI_LEAN_TOOLCHAIN_FILE` names it for `verify --verifier lean` and for
  the live Lean test. The record names the executable that these two
  start, so point the variable only at a record you wrote.
- A message about a record never prints its path. An unusable record is
  named by an error type, by the loader's message or by the position of a
  library-path entry.
- The report that the helper writes, `lean_report.json`, holds the record
  without its local paths: the digests, the toolchain name, the Mathlib
  commit and the number of library-path entries. What Lean itself wrote can
  name local directories, so the helper prints it to the terminal only, and
  only for a case that came out differently.
- The check files (`work/` in the report directory of the helper, and
  `runs/verify/` for `verify`) hold the fixture statement and fixed-menu
  tactic text, and no path.

`.gitignore` also ignores `runs/`, `__pycache__/`, the build outputs
`build/`, `dist/` and `*.egg-info/`, the virtual environments `.venv/` and
`venv/`, a Lake build directory `.lake/`, the editor folders `.idea/` and
`.vscode/`, and the system files `Thumbs.db`, `desktop.ini` and
`.DS_Store`. The text checks above skip every path that `.gitignore`
ignores.

## Reporting a problem

Please use GitHub's private vulnerability reporting on this repository (the
Security tab, "Report a vulnerability"). If that is not available, open an
issue that asks for a private contact, and leave exploit details out of it.

Only the default branch is maintained. There are no releases.
