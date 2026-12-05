"""Boundary and hygiene checks over the repository (see README.md, "Safety",
and SECURITY.md).

- the only module that may start a process is rsi/verifier.py;
- no shell, eval/exec, pickle, sockets, network clients or numpy in rsi/;
- the proposer and routers never touch hidden fixture material;
- every text file is UTF-8 without BOM, LF only, with a final newline;
- no absolute local paths;
- no build-process notes;
- optionally, no word of a deny list that is kept outside the repository:
  set the environment variable RSI_LEAN_DENY_FILE to a UTF-8 file with one
  word per line (a byte-order mark, blank lines and lines starting with '#'
  are ignored).

The checks cover every file outside .git/ and the paths that .gitignore
ignores (GITIGNORED, which a test keeps equal to the entries of .gitignore);
the build-note check skips this file, which holds the patterns.
"""

import ast
import contextlib
import fnmatch
import importlib
import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
RSI = REPO / "rsi"
THIS_FILE = Path(__file__).resolve()
TEXT_SUFFIXES = {".py", ".json", ".md", ".lean", ".toml", ".txt", ".cfg", ".yml", ".yaml",
                 ".cff"}
TEXT_NAMES = {".gitignore", ".gitattributes", "LICENSE", "lean-toolchain"}
# The entries of .gitignore, in gitignore syntax (a test checks that the two
# lists agree): a name with a trailing '/' matches a directory of that name at
# any depth; a name without '/' matches a file or directory at any depth; a
# path with an inner '/' matches relative to the repository root, '*' never
# matching a '/'. repo_files skips every path they match, and .git as well
# (SKIP_ALWAYS), and does not enter a skipped directory.
GITIGNORED = ("runs/", "__pycache__/", "build/", "dist/", "*.egg-info/", ".venv/", "venv/",
              ".lake/", ".idea/", ".vscode/", "Thumbs.db", "desktop.ini", ".DS_Store",
              "configs/*.local.json")
SKIP_ALWAYS = (".git",)
DENY_ENV = "RSI_LEAN_DENY_FILE"
# Built at runtime so this file does not itself contain a local path.
_HOME = "|".join(["home", "users"])
LOCAL_PATH = re.compile(r"(?i)(?<![a-z0-9])[a-z]:[\\/]{1,2}[a-z0-9_.\-]|[\\/](" + _HOME
                        + r")[\\/][a-z0-9_.\-]")
# Build-process notes: references to numbered sections of documents that are
# not in the repository, process phrases, owner or spec labels, the
# abbreviation and phrases of _PULL_REQUESTS, status tied to a time or a commit
# (_TIME_STATUS) and wording about unfinished code (_UNFINISHED). Every
# pattern is assembled from fragments so that this file does not match
# itself. All patterns ignore case, except the two label words and the
# abbreviation of _PULL_REQUESTS.
#   _DOC_SECTION: a word naming a document (_DOC_WORDS, optionally plural)
#     followed within 40 characters on the same line by the word section or
#     the sign § and then, after optional spaces, a digit;
#   _DOC_NUMBER: the first word of _DOC_WORDS directly followed by a number;
#   _NUMBER_OF_DOC: the sign §, a number, then the words of the and a word
#     of _DOC_WORDS;
#   _PROCESS_PHRASES: the two-word phrases listed there;
#   _LABEL_LINE: a label word of _LABELS and a colon at the start of a line,
#     after optional spaces and comment or list markers;
#   _LABEL_COMMENT: the same label anywhere after # or // on a line;
#   _PULL_REQUESTS: the two-letter abbreviation, with or without a plural s,
#     as a whole word, or directly followed by a digit, in capitals only; and
#     the word 'pull' or 'merge' followed by whitespace (line breaks included)
#     or hyphens and 'request' or 'requests', in any case. The GitHub Actions
#     trigger name, written with an underscore, does not match;
#   _TIME_STATUS: phrases that tie a status to a time or a commit (see the
#     tuple): a status given as of the commit of a version, of the time of
#     writing, or of a version or commit; the adverbs of time 'so' + 'far'
#     and 'for' + 'now'; the word run or ran after the words not and yet; the
#     word run directly after has, have or had and not (yet allowed between);
#     run, ran, built or compiled after has, have or had and never (been
#     allowed between); and the Chinese phrases of _TIME_STATUS_ZH;
#   _UNFINISHED: wording about code a test waits for: implemented or
#     generated with the words not and yet, a collaborator that is not ready
#     or missing, and test names with a 'when implemented' or 'when
#     available' suffix.
_DOC_WORDS = ("des" + "ign", "rep" + "ort", "sp" + "ec", "sp" + "ecification",
              "pl" + "an", "br" + "ief")
_DOC = r"\b(?:" + "|".join(_DOC_WORDS) + r")s?\b"
_DOC_SECTION = _DOC + r"[^\n]{0,40}?(?:sec" + r"tion|§)[ \t]*\d"
_DOC_NUMBER = r"\b" + _DOC_WORDS[0] + r"\s+\d+(?:\.\d+)*\b"
_NUMBER_OF_DOC = r"§[ \t]*\d+(?:\.\d+)*[ \t]+of[ \t]+the[ \t]+" + _DOC
_PROCESS_PHRASES = (r"\brev" + r"iew\s+ro" + r"und", r"\bfi" + r"x\s+ro" + r"und",
                    r"\bsecu" + r"rity\s+rev" + r"iew")
_LABELS = r"(?-i:" + "Ow" + "ner|" + "Sp" + "ec):"
_LABEL_LINE = r"^[ \t]*(?:[#>*-]+|//)?[ \t]*" + _LABELS
_LABEL_COMMENT = r"(?:#|//)[^\n]*?\b" + _LABELS
_PULL_REQUESTS = (r"\b(?-i:P" + r"Rs?)\b", r"\b(?-i:P" + r"R)(?=\d)",
                  r"\b(?:pu" + r"ll|mer" + r"ge)[\s-]+requ" + r"ests?\b")
_RUN = r"(?:r" + r"un|r" + r"an)"
_TIME_STATUS_ZH = ("提交本" + "版本时", "尚" + "未", "至" + "今", "从" + "未", "目" + "前")
_TIME_STATUS = (r"\bwhen\s+this\s+vers" + r"ion\s+was\b", r"\bso\s+f" + r"ar\b",
                r"\bnot\s+y" + r"et\s+(?:been\s+)?" + _RUN + r"\b",
                r"\b(?:has|have|had)\s+not\s+(?:y" + r"et\s+)?r" + r"un\b",
                r"\bnot\s+r" + r"un\s+y" + r"et\b",
                r"\b(?:has|have|had)\s+nev" + r"er\s+(?:been\s+)?(?:" + _RUN + r"|bu" + r"ilt"
                + r"|comp" + r"iled)\b",
                r"\bat\s+the\s+time\s+of\s+wri" + r"ting\b",
                r"\bas\s+of\s+this\s+(?:wri" + r"ting|vers" + r"ion|com" + r"mit)\b",
                r"\bfor\s+n" + r"ow\b") + _TIME_STATUS_ZH
_UNFINISHED = (r"\bnot\s+(?:y" + r"et\s+impl" + r"emented|impl" + r"emented\s+y" + r"et)\b",
               r"\bnot\s+gene" + r"rated\s+y" + r"et\b",
               r"\bcollab" + r"orators?\s+(?:is\s+|are\s+)?(?:not\s+re" + r"ady|miss" + r"ing)\b",
               r"_when_(?:impl" + r"emented|avai" + r"lable)\b")
BUILD_NOTE = re.compile("|".join((_DOC_SECTION, _DOC_NUMBER, _NUMBER_OF_DOC)
                                 + _PROCESS_PHRASES + (_LABEL_LINE, _LABEL_COMMENT)
                                 + _PULL_REQUESTS + _TIME_STATUS + _UNFINISHED),
                        re.I | re.M)
_TOKEN_WORD = re.compile(r"[a-z0-9_\-]+")
# Runs of [a-z0-9_-] in lower-cased text, and identifiers as written.
_WORD_RUN = re.compile(r"[a-z0-9][a-z0-9_\-]*")
_IDENT_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]*")
# Inside an identifier: a lower-case letter followed by an upper-case one; an
# upper-case letter followed by an upper-case letter that a lower-case letter
# follows (the end of a run of capitals before a capitalised word: HTTPServer
# gives HTTP and Server); or a letter next to a digit.
_SUBWORD_BREAK = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
                            r"|(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])")


def ignored(parts, is_dir):
    """True if the path with these parts (relative to the repository root)
    is skipped: .git, or a match of an entry of GITIGNORED (see there)."""
    name = parts[-1]
    if is_dir and name in SKIP_ALWAYS:
        return True
    for entry in GITIGNORED:
        if entry.endswith("/") and "/" not in entry[:-1]:
            hit = is_dir and fnmatch.fnmatchcase(name, entry[:-1])
        elif "/" not in entry:
            hit = fnmatch.fnmatchcase(name, entry)
        else:
            pattern = entry.rstrip("/").split("/")
            hit = len(parts) == len(pattern) \
                and all(fnmatch.fnmatchcase(a, b) for a, b in zip(parts, pattern)) \
                and (is_dir or not entry.endswith("/"))
        if hit:
            return True
    return False


def repo_files(root=REPO):
    """Every file under ``root`` that is not ``ignored``: outside .git/ and
    every path that .gitignore ignores. Skipped directories are not entered."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root).parts
        dirnames[:] = [d for d in dirnames if not ignored(rel + (d,), True)]
        for name in filenames:
            p = Path(dirpath) / name
            if not ignored(rel + (name,), False) and p.is_file():
                out.append(p)
    return sorted(out)


def gitignore_entries(root=REPO):
    """The patterns of root/.gitignore, in order (blank lines and comments
    left out)."""
    lines = (root / ".gitignore").read_text(encoding="utf-8").split("\n")
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def text_files(root=REPO):
    return [p for p in repo_files(root) if p.suffix in TEXT_SUFFIXES or p.name in TEXT_NAMES]


def hygiene_problems(root=REPO):
    """'path: problem' for every text file of ``text_files(root)`` that starts
    with a byte-order mark, contains a carriage return, is not valid UTF-8 or
    does not end with a newline (an empty file needs none)."""
    problems = []
    for p in text_files(root):
        raw = p.read_bytes()
        rel = p.relative_to(root).as_posix()
        if raw.startswith(b"\xef\xbb\xbf"):
            problems.append(f"{rel}: byte-order mark")
        if b"\r" in raw:
            problems.append(f"{rel}: carriage return")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{rel}: not UTF-8")
        if raw and not raw.endswith(b"\n"):
            problems.append(f"{rel}: no final newline")
    return problems


def local_path_problems(root=REPO):
    """'path: match' for every text file of ``text_files(root)`` that contains
    an absolute local path."""
    problems = []
    for p in text_files(root):
        m = LOCAL_PATH.search(p.read_text(encoding="utf-8"))
        if m:
            problems.append(f"{p.relative_to(root).as_posix()}: {m.group(0)}")
    return problems


def rsi_sources():
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(RSI.glob("*.py"))}


def tokens(text):
    """Distinct lower-cased tokens of ``text`` in order of first occurrence:
    every run of [a-z0-9_-] of the lower-cased text that starts with a letter
    or digit, and its parts between '_' or '-'; then, from the text as
    written, the parts of every identifier split at '_', '-', lower-to-upper
    case changes, before the last capital of a run of capitals that a
    lower-case letter follows, and at letter/digit boundaries ('runFooBar2'
    gives 'run', 'foo', 'bar' and '2'; 'HTTPServer' gives 'http' and
    'server')."""
    seen = set()
    for tok in _WORD_RUN.findall(text.lower()):
        for t in [tok] + re.split(r"[_\-]", tok):
            if t and t not in seen:
                seen.add(t)
                yield t
    for ident in _IDENT_RUN.findall(text):
        for part in re.split(r"[_\-]", ident):
            for piece in _SUBWORD_BREAK.split(part):
                t = piece.lower()
                if t and t not in seen:
                    seen.add(t)
                    yield t


def load_deny_words(path):
    """(line number, casefolded word) for each word of a deny file (UTF-8; a
    byte-order mark is ignored)."""
    out = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        word = line.strip()
        if word and not word.startswith("#"):
            out.append((n, word.casefold()))
    return out


def deny_hits(words, text):
    """Deny-file line numbers of the words that occur in ``text``, case-insensitively.
    A word made only of [a-z0-9_-] must equal a token of ``tokens(text)`` (a
    whole token, a part of it between '_' or '-', or a part of an identifier
    split at lower-to-upper case changes, before the last capital of a run of
    capitals that a lower-case letter follows, and at letter/digit
    boundaries); any other word matches as a substring."""
    toks = set(tokens(text))
    low = text.casefold()
    return [n for n, w in words if (w in toks if _TOKEN_WORD.fullmatch(w) else w in low)]


def deny_problems(words, root=REPO):
    """Relative paths, and lines of text files, that contain a deny word.
    The report names the deny-file line, never the word."""
    problems = []
    for p in repo_files(root):
        rel = p.relative_to(root).as_posix()
        for n in deny_hits(words, rel):
            problems.append(f"{rel}: path matches deny-file line {n}")
    for p in text_files(root):
        rel = p.relative_to(root).as_posix()
        for i, line in enumerate(p.read_text(encoding="utf-8").split("\n"), 1):
            for n in deny_hits(words, line):
                problems.append(f"{rel}:{i}: matches deny-file line {n}")
    return problems


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class ProcessAndCodeBoundaries(unittest.TestCase):
    def test_subprocess_only_in_verifier(self):
        use = re.compile(r"^\s*(import subprocess|from subprocess)|subprocess\.[A-Za-z]", re.M)
        for name, src in rsi_sources().items():
            if name != "verifier.py":
                self.assertIsNone(use.search(src), name)
        self.assertIsNotNone(use.search(rsi_sources()["verifier.py"]))

    def test_no_shell_eval_pickle_network(self):
        banned = [r"shell\s*=\s*True", r"os\.system", r"os\.popen", r"(?<![\w.])eval\(",
                  r"(?<![\w.])exec\(", r"import pickle|pickle\.", r"import socket|socket\.",
                  r"urllib", r"http\.client", r"import numpy|from numpy", r"importlib",
                  r"__import__"]
        for name, src in rsi_sources().items():
            for pat in banned:
                self.assertIsNone(re.search(pat, src), (name, pat))
            if name not in CTYPES_MODULES:   # see test_ctypes_only_in_verifier_and_hostmem
                self.assertIsNone(re.search(r"^\s*import ctypes", src, re.M), name)

    def test_proposer_and_router_never_open_hidden_material(self):
        hidden = ["HiddenAccess", "grant_hidden", "goal_graph", "hidden_proof",
                  "fixtures/hidden", "fixtures/sim", "Solution.lean"]
        for name in ("proposer.py", "router.py"):
            src = rsi_sources()[name]
            for word in hidden:
                self.assertNotIn(word, src, (name, word))

    def test_hidden_access_purposes_outside_the_verifiers(self):
        allowed = {"theorem.py": None, "verifier.py": None,
                   "replay.py": {"sim_engine", "sim_verifier", "metrics_diagnostic",
                                 "consistency_check"},
                   "metrics.py": {"metrics_diagnostic"},
                   "cli.py": {"sim_verifier", "lean_verifier"}}
        for name, src in rsi_sources().items():
            purposes = set(re.findall(r"grant_hidden\(\"([a-z_]+)\"\)", src))
            if name not in allowed:
                self.assertEqual(purposes, set(), name)
            elif allowed[name] is not None:
                self.assertTrue(purposes <= allowed[name], (name, purposes))


class RepositoryLint(unittest.TestCase):
    def test_utf8_no_bom_lf_final_newline(self):
        self.assertGreater(len(text_files()), 50)
        self.assertEqual(hygiene_problems(), [])

    def test_skip_rules_agree_with_gitignore(self):
        # Every entry of .gitignore is a skip rule and every skip rule an entry
        # of .gitignore; only .git is skipped without one.
        entries = gitignore_entries()
        self.assertEqual(len(entries), len(set(entries)))
        self.assertEqual(set(entries), set(GITIGNORED))
        self.assertEqual(SKIP_ALWAYS, (".git",))
        self.assertFalse([e for e in entries if e.startswith("!")])   # no negations

    def test_ignored_paths_are_skipped(self):
        # Paths that .gitignore ignores (synthetic files in a temporary
        # directory) do not fail the text checks; the same file elsewhere does.
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            skipped = ("build/lib/rsi/cli.py", "dist/notes.txt", "x.egg-info/SOURCES.txt",
                       "rsi_lean.egg-info/top_level.txt", ".venv/lib/site.py",
                       "venv/lib/site.py", "src/build/gen.py", "runs/r0/host.json",
                       ".lake/build/lib/x.json", ".idea/notes.txt", ".vscode/settings.json",
                       "src/.vscode/launch.json", "configs/x.local.json",
                       "src/__pycache__/m.txt", ".git/HEAD.txt")
            binary = ("Thumbs.db", "src/desktop.ini", "docs/.DS_Store")
            kept = ("src/no_newline.py", "configs/x.json", "src/configs/x.local.json",
                    "src/venv.py", "build.py")
            for rel in skipped + binary + kept:
                _write(tree / rel, "no final newline")
            _write(tree / "src" / "ok.py", "x = 1\n")
            self.assertEqual([p.relative_to(tree).as_posix() for p in repo_files(tree)],
                             sorted(kept + ("src/ok.py",)))
            self.assertEqual(sorted(hygiene_problems(tree)),
                             sorted(f"{rel}: no final newline" for rel in kept))
            # with no skip rule, the same check flags every text file
            this = sys.modules[__name__]
            with mock.patch.object(this, "GITIGNORED", ()), \
                    mock.patch.object(this, "SKIP_ALWAYS", ()):
                flagged = hygiene_problems(tree)
                listed = [p.relative_to(tree).as_posix() for p in repo_files(tree)]
            self.assertEqual(sorted(flagged), sorted(f"{rel}: no final newline"
                                                     for rel in skipped + kept))
            self.assertEqual(sorted(listed), sorted(skipped + binary + kept + ("src/ok.py",)))

    def test_local_config_and_editor_folder_pass_the_lint(self):
        # A local toolchain config with an absolute path, and an editor
        # folder, are ignored by .gitignore, so neither fails the lint
        # (synthetic files in a temporary copy of the tree's layout).
        drive = chr(67) + ":" + "\\" + "toolchains\\lean"
        home = "/" + "home" + "/someone/.elan"
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            _write(tree / ".gitignore", (REPO / ".gitignore").read_text(encoding="utf-8"))
            _write(tree / "configs" / "stage1.json", "{}\n")
            _write(tree / "configs" / "lean_toolchain.local.json",
                   '{"lean_executable": "' + drive.replace("\\", "\\\\") + '"}')
            _write(tree / "configs" / "x.local.json", '{"lean_path": ["' + home + '"]}\n')
            _write(tree / ".vscode" / "settings.json", '{"path": "' + home + '"}')
            words = [(1, "someone"), (2, "toolchains")]
            self.assertEqual(local_path_problems(tree), [])
            self.assertEqual(hygiene_problems(tree), [])
            self.assertEqual(deny_problems(words, tree), [])
            self.assertEqual([p.relative_to(tree).as_posix() for p in repo_files(tree)],
                             [".gitignore", "configs/stage1.json"])
            # the same text in a tracked config is flagged
            _write(tree / "configs" / "x.json", '{"lean_path": ["' + home + '"]}\n')
            self.assertEqual(local_path_problems(tree), ["configs/x.json: " + home[:7]])
            self.assertEqual(deny_problems(words, tree), ["configs/x.json:1: matches deny-file line 1"])

    def test_no_local_paths(self):
        self.assertEqual(local_path_problems(), [])

    def test_no_build_process_notes(self):
        files = [p for p in text_files() if p.resolve() != THIS_FILE]
        rels = {p.relative_to(REPO).as_posix() for p in files}
        for must in ("README.md", "SECURITY.md", "docs/architecture.md",
                     ".github/workflows/tests.yml", ".github/workflows/lean.yml",
                     ".github/scripts/lean_fixture_check.py", "rsi/verifier.py"):
            self.assertIn(must, rels)
        self.assertNotIn("tests/test_boundaries.py", rels)
        for p in files:
            m = BUILD_NOTE.search(p.read_text(encoding="utf-8"))
            self.assertIsNone(m, (p.relative_to(REPO).as_posix(), m and m.group(0)))

    def test_lint_patterns_work(self):
        drive = chr(67) + ":" + "\\" + "data"
        self.assertTrue(LOCAL_PATH.search(drive))
        self.assertTrue(LOCAL_PATH.search("/" + "home" + "/someone"))
        self.assertFalse(LOCAL_PATH.search("theorem x : y := by ring"))
        self.assertFalse(LOCAL_PATH.search("runs/A0-fixed-abc-r0"))
        self.assertEqual(list(tokens("Sim_Check-label")),
                         ["sim_check-label", "sim", "check", "label"])
        self.assertEqual(list(tokens("runFooBar2")), ["runfoobar2", "run", "foo", "bar", "2"])
        des, rep, spe, pla, bri = ("des" + "ign", "rep" + "ort", "sp" + "ec", "pl" + "an",
                                   "br" + "ief")
        sec, own, spl = "sec" + "tion", "Ow" + "ner:", "Sp" + "ec:"
        rev, rnd = "rev" + "iew", "ro" + "und"
        pr, pul, req = "P" + "R", "pu" + "ll", "requ" + "est"
        for sample in (f"x {des} {sec} 1", f"x {des.upper()} 4", f"x {des} 4.2.1",
                       f"x ({rep} {sec} 7)", f"see the {des} notes, {sec} 4",
                       f"the {spe}ification (§ 3.2)", f"per the {pla}, §12", f"{bri}s §2",
                       f"{spe}: " + "y" * 30 + f" {sec}3", f"§4.2 of the {des}",
                       f"§ 7 of the {spe}s", f"after {rev} {rnd} 2", f"a fix {rnd}",
                       f"Security {rev}", f"{spl} x", f"  # {own} x", f"a\n-- {spl} x",
                       f"x = 1  # {own} y", f"call();  // see {spl} 4",
                       f"reserved for a later {pr}", f"see {pr}s 3 and 4", f"({pr}-2)",
                       f"open a {pul.title()} {req.title()}", f"two {pul} {req}s",
                       f"a {pul}\n{req}", f"{pul.upper()} {req.upper()}S"):
            self.assertTrue(BUILD_NOTE.search(sample), sample)
        for sample in ("See docs/architecture.md, section 4.", f"the {des} is fixed",
                       f"{des}s 4 ways", f"a {rep} on {sec} titles",
                       f"the {des} notes\n{sec} 4", f"the {spe} " + "y" * 41 + f" {sec} 2",
                       "§3 of the proof", f"a {rnd} of {rev}", f"the security of the {rev}",
                       "def f(spec: TaskSpec) -> None:", "    spec: TaskSpec,",
                       f"x  # Task{spl} y", f"x  # {own.lower()} y", f"{own} x".lower(),
                       f"on:\n  {pul}_{req}:", f"on: {pul}_{req}:", "PRNG", "SPRING",
                       "a prefix pr_", f"see {pr.lower()} 3", f"{pr}_LIMIT = 2",
                       f"{pul}ed {req}", f"a {pul} {req}er"):
            self.assertFalse(BUILD_NOTE.search(sample), sample)

    def test_status_and_unfinished_wording_patterns_work(self):
        # Samples are assembled from fragments, so this file has no match.
        run, ran, yet, far, nev = "r" + "un", "r" + "an", "y" + "et", "f" + "ar", "nev" + "er"
        ver, com, wri, now = "vers" + "ion", "com" + "mit", "wri" + "ting", "n" + "ow"
        impl, gen, collab = "impl" + "emented", "gene" + "rated", "collab" + "orator"
        pr, pul, mer, req = "P" + "R", "pu" + "ll", "mer" + "ge", "requ" + "est"
        zh_commit, zh_yet, zh_since, zh_never, zh_now = ("提交本" + "版本时", "尚" + "未",
                                                         "至" + "今", "从" + "未", "目" + "前")
        for sample in (f"had not {run} when this {ver} was committed", f"({nev} {run} so {far})",
                       f"the job is not {yet} {run}", f"not {yet} been {ran}",
                       f"it has not {run} {yet}", f"had not {run}", f"(not {run} {yet})",
                       f"has {nev} been {run}", f"have {nev} {ran}", f"has {nev} been bu" + "ilt",
                       f"had {nev} been comp" + "iled", f"at the time of {wri}",
                       f"as of this {com}", f"as of this {ver}", f"rejects it for {now}",
                       f"CI {zh_commit}{zh_yet}运行", f"{zh_never}运行", f"{zh_since}没有", f"{zh_now}",
                       f"not {impl} {yet}", f"not {yet} {impl}", f"fixtures not {gen} {yet}",
                       f"{collab} not re" + "ady", f"{collab}s are miss" + "ing",
                       f"def test_seed_when_{impl}(self):", "def test_key_when_avai" + "lable():",
                       f"a {pul}-{req}", f"open {pul.title()}-{req.title()}s", f"a {mer} {req}",
                       f"two {mer}-{req}s", f"see {pr}12", f"({pr}7)"):
            self.assertTrue(BUILD_NOTE.search(sample), sample)
        for sample in ("unverified until the workflow has passed on Linux and macOS",
                       f"the attempt {nev} {ran} (not an empty failure)",
                       f"feedback not {yet} consumed", f"a dependency not {yet} loaded",
                       f"Lean was not {run}.", f"(written, not {run})", f"{run}s only when dispatched",
                       f"as {far} as the binder goes", f"so {far}ther", f"a format for {now}here",
                       "it has been compiled", f"A4 is not {impl}", f"a test {collab}",
                       f"{pr}_12 = 1", f"{mer}d {req}s", f"{pul}_{req}", "从不" + "被合并",
                       "确定时还没有运行"):
            self.assertFalse(BUILD_NOTE.search(sample), sample)


class DenyList(unittest.TestCase):
    def test_no_denied_words(self):
        path = os.environ.get(DENY_ENV)
        if not path:
            self.skipTest(f"{DENY_ENV} is not set: the optional deny-list check reads a word "
                          "file kept outside the repository")
        try:
            words = load_deny_words(path)
        except (OSError, UnicodeDecodeError) as exc:
            # 'from None': the original error's message would name the file path
            raise self.failureException(f"{DENY_ENV} does not name a readable UTF-8 file "
                                        f"({type(exc).__name__})") from None
        if not words:
            self.skipTest(f"the file named by {DENY_ENV} lists no words")
        self.assertEqual(deny_problems(words), [])

    def test_deny_file_matching_on_made_up_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deny = root / "outside" / "deny.txt"
            _write(deny, "\ufeffquorvane\n# made-up words\n\nzorblax\n  qu.ix  \n")
            words = load_deny_words(deny)
            self.assertEqual(words, [(1, "quorvane"), (4, "zorblax"), (5, "qu.ix")])  # BOM dropped
            self.assertEqual(deny_hits(words, "the Zorblax-mode flag"), [4])   # token part
            self.assertEqual(deny_hits(words, "zorblaxes and quix"), [])       # no whole token
            self.assertEqual(deny_hits(words, "AQU.IXB"), [5])                 # substring
            self.assertEqual(deny_hits(words, "call runZorblaxNow()"), [4])    # camelCase join
            self.assertEqual(deny_hits(words, "zorblax2 and Quorvane7b"), [1, 4])  # digit suffixes
            self.assertEqual(deny_hits(words, "ZORBLAXmode and Zorblaxes"), [])  # no such part
            tree = root / "tree"
            _write(tree / "notes.md", "first line\nrun the zorblax step\n")
            _write(tree / "clean.md", "nothing to see\n")
            _write(tree / "qu.ix" / "data.bin", "x\n")
            _write(tree / "lib" / "QuorvaneCache.py", "x = 1\nload_quorvane2()\n")
            self.assertEqual(deny_problems(words, tree),
                             ["lib/QuorvaneCache.py: path matches deny-file line 1",
                              "qu.ix/data.bin: path matches deny-file line 5",
                              "lib/QuorvaneCache.py:2: matches deny-file line 1",
                              "notes.md:2: matches deny-file line 4"])

    def test_acronym_boundary_on_made_up_words(self):
        # A run of capitals ends before the capital that starts a capitalised
        # word (made-up words only; matching stays token-based, never substring).
        words = [(1, "quorvane")]
        self.assertEqual(list(tokens("HTTPQuorvane")), ["httpquorvane", "http", "quorvane"])
        self.assertEqual(list(tokens("ABCQuorvaneX")), ["abcquorvanex", "abc", "quorvane", "x"])
        self.assertEqual(list(tokens("QUORVANECache")), ["quorvanecache", "quorvane", "cache"])
        for text in ("HTTPQuorvane", "ABCQuorvaneX", "QUORVANECache", "loadHTTPQuorvane2()"):
            self.assertEqual(deny_hits(words, text), [1], text)
        for text in ("QUORVANEX", "Quorvanes", "XQUORVANEcache"):   # no boundary after the word
            self.assertEqual(deny_hits(words, text), [], text)

    def test_unreadable_deny_file_fails_without_naming_its_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "zorblax-list.txt"
            undecodable = Path(tmp) / "quorvane-list.txt"
            undecodable.write_bytes(b"\xff\xfe\xfa\n")
            for path, error in ((missing, "FileNotFoundError"),
                                (undecodable, "UnicodeDecodeError")):
                result = unittest.TestResult()
                with mock.patch.dict(os.environ, {DENY_ENV: str(path)}):
                    DenyList("test_no_denied_words").run(result)
                self.assertEqual((len(result.failures), len(result.errors)), (1, 0), path.name)
                report = result.failures[0][1]
                self.assertIn(f"does not name a readable UTF-8 file ({error})", report)
                self.assertNotIn(path.name, report)
                self.assertNotIn("During handling", report)


# The physical layer: the optional libraries, the device transfers, the
# process-memory reader and the clock.
OPTIONAL_LIBRARIES = ("torch", "transformers", "tokenizers", "safetensors", "huggingface_hub")
PHYSICAL_MODULES = ("backend.py", "executor.py", "toy_backend.py", "torch_backend.py",
                    "modelpin.py", "hostmem.py", "workload.py", "physical.py", "physmetrics.py")
# The modules of stage fixed_library_online. The Lean-backed checkers and the
# scorer are built by cli.py and passed in, so none of these names Lean or
# hidden fixture material.
LIVE_MODULES = ("liveproto.py", "grammar.py", "scorer.py", "live.py", "pilot.py",
                "livemetrics.py", "livereplay.py")
# verifier.py: the Windows Job objects for the Lean limits, their accounting
# and the host census; hostmem.py: two read-only calls on the own process.
CTYPES_MODULES = ("verifier.py", "hostmem.py")
HOSTMEM_CALLS = {"GetCurrentProcess", "K32GetProcessMemoryInfo"}
CTYPES_IMPORT = re.compile(r"^\s*(import ctypes|from ctypes)", re.M)
_TORCH_DOT = "torch" + "."
TEXT_BANS = (r"(?<![\w.])torch\.load\(",
             r"trust_remote_code\s*=\s*True", r"weights_only\s*=\s*False", r"\.generate\(",
             r"apply_chat_template", r"hf_hub_download", r"snapshot_download",
             r"cached_download", r"hf_hub_url", r"device_map", r"\b(?:https?|ftp)://")
FROM_PRETRAINED = re.compile(r"from_pretrained\(")
MOVER_FUNCTIONS = {"_h2d", "_d2h", "_place_model"}
MOVER_ATTRIBUTES = {"to", "cuda", "cpu", "item", "tolist", "numpy", "pin_memory"}
LOADER_WORDS = re.compile(r"LoadLibrary|\bCDLL\b|\bWinDLL\b|\bOleDLL\b|\bPyDLL\b|\bcdll\b|"
                          r"\boledll\b|find_library|CreateProcess|ShellExecute|WinExec|"
                          r"OpenProcess|\bspawn")
HIDDEN_WORDS = ("HiddenAccess", "grant_hidden", "goal_graph", "hidden_proof", "fixtures/hidden",
                "fixtures/sim", "Solution.lean", "LeanVerifier", "lean_argv", "subprocess")


def text_ban_problems(name, src):
    """The banned call forms found in one module of rsi/ (pattern, module)."""
    found = []
    for pat in TEXT_BANS:
        if re.search(pat, src):
            found.append((name, pat))
    if name != "torch_backend.py" and FROM_PRETRAINED.search(src):
        found.append((name, "from_pretrained("))
    return found


def optional_imports(tree):
    """(line, library, inside a function) for each import of an optional library."""
    out = []

    def visit(node, in_function):
        for child in ast.iter_child_nodes(node):
            inner = in_function or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                      ast.Lambda))
            names = []
            if isinstance(child, ast.Import):
                names = [a.name for a in child.names]
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                names = [child.module]
            for n in names:
                top = n.split(".")[0]
                if top in OPTIONAL_LIBRARIES:
                    out.append((child.lineno, top, in_function))
            visit(child, inner)

    visit(tree, False)
    return out


def mover_calls(tree):
    """(enclosing function name or None, attribute) for each attribute call of a
    transfer name."""
    out = []

    def visit(node, func):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef,
                                                     ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) \
                    and child.func.attr in MOVER_ATTRIBUTES:
                out.append((func, child.func.attr))
            visit(child, inner)

    visit(tree, None)
    return out


def kernel32_names(tree):
    """Function names reached through ``kernel32``: attributes of that name, and
    the name in a ``("Name", kernel32)`` prototype pair."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id == "kernel32":
            names.add(node.attr)
        if isinstance(node, ast.Tuple) and len(node.elts) == 2 \
                and isinstance(node.elts[1], ast.Name) and node.elts[1].id == "kernel32" \
                and isinstance(node.elts[0], ast.Constant):
            names.add(node.elts[0].value)
    return names


class PhysicalBoundaries(unittest.TestCase):
    def test_rsi_is_flat(self):
        nested = [p.relative_to(REPO).as_posix() for p in RSI.rglob("*.py")
                  if p.parent != RSI and "__pycache__" not in p.parts]
        self.assertEqual(nested, [])
        for name in PHYSICAL_MODULES:
            self.assertIn(name, rsi_sources())

    def test_optional_libraries_only_in_torch_backend_inside_functions(self):
        seen = []
        for name, src in rsi_sources().items():
            for line, lib, in_function in optional_imports(ast.parse(src)):
                self.assertEqual(name, "torch_backend.py", (name, line, lib))
                self.assertTrue(in_function, (name, line, lib))
                seen.append(lib)
        self.assertIn("torch", seen)
        # the check sees both import forms, at any depth
        sample = "import torch\ndef f():\n    from transformers import x\n    import os\n"
        self.assertEqual(optional_imports(ast.parse(sample)),
                         [(1, "torch", False), (3, "transformers", True)])

    def test_modules_import_with_optional_libraries_blocked(self):
        from rsi import cli as live_cli
        blocked = {n: None for n in OPTIONAL_LIBRARIES}
        stale = {k: None for k in sys.modules if k == "rsi" or k.startswith("rsi.")}
        with mock.patch.dict(sys.modules, blocked):
            for k in stale:
                del sys.modules[k]
            for name in rsi_sources():
                if name != "__main__.py":
                    importlib.import_module("rsi." + name[:-3])
            cli = sys.modules["rsi.cli"]
            self.assertIsNot(cli, live_cli)
            for name in OPTIONAL_LIBRARIES:
                self.assertIsNone(sys.modules[name])
            with tempfile.TemporaryDirectory() as tmp:
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main(["--repo-root", str(REPO), "physical", "run", "--config",
                                     "configs/physical.json", "--backend", "torch",
                                     "--runs-root", tmp, "--model-config",
                                     str(Path(tmp) / "absent.local.json")])
                text = out.getvalue() + err.getvalue()
                self.assertEqual(code, 3)
                self.assertEqual(len(text.strip().splitlines()), 1, text)
                self.assertNotIn("Traceback", text)
                self.assertNotIn(tmp, text)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main(["--repo-root", str(REPO), "physical", "run", "--config",
                                     "configs/physical.json", "--backend", "toy", "--smoke",
                                     "--runs-root", tmp])
                self.assertEqual(code, 0, err.getvalue())
            for name in OPTIONAL_LIBRARIES:
                self.assertIsNone(sys.modules[name])
        for k in stale:
            self.assertIn(k, sys.modules)

    def test_no_checkpoint_loader_generation_or_hub_calls(self):
        for name, src in rsi_sources().items():
            self.assertEqual(text_ban_problems(name, src), [], name)
        self.assertTrue(FROM_PRETRAINED.search(rsi_sources()["torch_backend.py"]))

    def test_device_transfers_only_in_the_mover_functions(self):
        src = rsi_sources()["torch_backend.py"]
        calls = mover_calls(ast.parse(src))
        self.assertTrue(calls)
        for func, attr in calls:
            self.assertIn(func, MOVER_FUNCTIONS, attr)
        self.assertNotIn("print(", src)
        sample = "def _h2d(x):\n    return x.to(1)\ndef g(y):\n    return y.cpu()\n"
        self.assertEqual(mover_calls(ast.parse(sample)), [("_h2d", "to"), ("g", "cpu")])

    def test_physical_modules_avoid_hidden_material_and_lean(self):
        sources = rsi_sources()
        for name in PHYSICAL_MODULES:
            for word in HIDDEN_WORDS:
                self.assertNotIn(word, sources[name], (name, word))
            self.assertEqual(set(re.findall(r"grant_hidden\(\"([a-z_]+)\"\)", sources[name])),
                             set(), name)

    def test_ctypes_only_in_verifier_and_hostmem(self):
        users = {name for name, src in rsi_sources().items() if CTYPES_IMPORT.search(src)}
        self.assertEqual(users, set(CTYPES_MODULES))
        for sample in ("import ctypes\n", "    from ctypes import wintypes\n",
                       "x = 1\n  import ctypes.util\n"):
            self.assertTrue(CTYPES_IMPORT.search(sample), sample)
        self.assertFalse(CTYPES_IMPORT.search("# a note on ctypes\nimport os\n"))

    def test_hostmem_calls_are_on_the_allow_list(self):
        src = rsi_sources()["hostmem.py"]
        self.assertEqual(kernel32_names(ast.parse(src)), HOSTMEM_CALLS)
        self.assertIsNone(LOADER_WORDS.search(src))
        for sample in ("ctypes.CDLL(x)", "kernel32.LoadLibraryW", "ctypes.WinDLL('k')",
                       "CreateProcessW", "os.spawnv"):
            self.assertTrue(LOADER_WORDS.search(sample), sample)
        self.assertEqual(kernel32_names(ast.parse("k = kernel32.OpenProcess\n")),
                         {"OpenProcess"})

    def test_physical_modules_use_no_coarse_clock(self):
        sources = rsi_sources()
        for name in PHYSICAL_MODULES:
            self.assertNotIn("time.monotonic", sources[name], name)
            if name != "physical.py":
                self.assertNotIn("time.time_ns", sources[name], name)

    def test_new_ban_patterns_work(self):
        torch_load = _TORCH_DOT + "load("
        for sample in ("x = " + torch_load + "f)", "m." + "generate(ids)",
                       "trust_remote_code" + "=True", "weights_only = " + "False",
                       "tok.apply_chat" + "_template(x)", "hf_hub" + "_download(r)",
                       "device" + "_map='auto'", "u = 'https" + "://example.org'"):
            self.assertTrue(text_ban_problems("x.py", sample), sample)
        for sample in ("safetensors." + torch_load + "b)", "generated = 1",
                       "trust_remote_code=False", "a device mapping"):
            self.assertEqual(text_ban_problems("x.py", sample), [], sample)
        self.assertTrue(text_ban_problems("x.py", "M.from_pre" + "trained(d)"))
        self.assertEqual(text_ban_problems("torch_backend.py", "M.from_pre" + "trained(d)"), [])


class LiveBoundaries(unittest.TestCase):
    def test_live_modules_avoid_hidden_material_lean_and_coarse_clocks(self):
        sources = rsi_sources()
        for name in LIVE_MODULES:
            self.assertIn(name, sources)
            for word in HIDDEN_WORDS + ("ctypes", "time.monotonic", "time.time_ns"):
                self.assertNotIn(word, sources[name], (name, word))


if __name__ == "__main__":
    unittest.main()
