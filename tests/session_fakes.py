"""Test doubles for the persistent session checkers (rsi.verifier).

FakeSession is a transport factory for LeanSessionChecker: each start of a
checker process creates a FakeTransport, which starts no process. It answers
the ready line by itself and plays one script per check request: reply lines
(with the process token and the request id), stray lines, lines with a wrong
id or token, oversized lines, end of output, a hang (the read times out on
the fake clock) and CPU time. ``ready_limit`` makes only the first starts
ready, and ``stderr`` is what every fake process "wrote" to stderr.
"""

import collections
import hashlib
import json
from pathlib import Path

from rsi import verifier as V
from rsi.liveproto import CheckRequest
from rsi.schema import Artifact
from rsi.theorem import FixtureStore

REPO = Path(__file__).resolve().parents[1]
LIMITS = V.LeanLimits(timeout_ns=60_000_000_000, memory_bytes=4 << 30, output_bytes=1 << 20)
SESSION_LIMITS = V.SessionLimits(request_timeout_ns=60_000_000_000,
                                 request_cpu_ns=240_000_000_000, response_bytes=1 << 20,
                                 memory_bytes=8 << 30, address_space_bytes=16 << 30,
                                 start_timeout_ns=180_000_000_000)
ALLOWED = ["Classical.choice", "Quot.sound", "propext"]


class FakeClock:
    """A clock that moves forward by ``step`` ns on every reading."""

    def __init__(self, start=1_000_000, step=1_000):
        self.t = start
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t

    def advance(self, ns):
        self.t += max(int(ns), 0)


def message(severity, line, column, data):
    """One message line in the form ``lean --json`` prints."""
    return json.dumps({"severity": severity, "pos": {"line": line, "column": column},
                       "kind": "[anonymous]", "keepFullRange": False, "fileName": "Check.lean",
                       "endPos": {"line": line, "column": column + 1}, "data": data,
                       "caption": ""}, ensure_ascii=False, separators=(",", ":"))


def axioms_message(text, axioms=ALLOWED):
    line = V.print_axioms_line(text)
    return message("information", line, 0, "'RsiLean.Check.rsi_check_target' depends on axioms: ["
                   + ", ".join(axioms) + "]")


def checked(lines, *, replay="ok", axioms=ALLOWED, axioms_replay=None, type_hash=123456789,
            present=True):
    """The fields of a "checked" reply."""
    target = {"name": "RsiLean.Check.rsi_check_target", "present": present}
    if present:
        target.update(kind="theorem", type_hash=type_hash, axioms=list(axioms),
                      axioms_replay=list(axioms if axioms_replay is None else axioms_replay)
                      if replay == "ok" else None)
    n_err = sum(1 for ln in lines if json.loads(ln).get("severity") == "error")
    return {"status": "checked", "message_lines": list(lines), "n_errors": n_err,
            "replay": replay, "replay_error": "" if replay == "ok" else "(kernel) refused",
            "target": target}


def accept_reply(request):
    return checked([axioms_message(request["text"])])


class FakeTransport:
    def __init__(self, session, toolchain, modules, cwd, env, limits, clock):
        self.session = session
        self.argv = V.lean_session_argv(toolchain, V.SESSION_SCRIPT_NAME, modules)
        self.cwd = Path(cwd)
        self.env = dict(env)
        self.limits = limits
        self.clock = clock
        self.token = None
        self.pending = collections.deque()
        self.cpu = 0
        self.killed = False

    def _line(self, fields, token=None):
        body = {"proto": V.SESSION_PROTOCOL, "token": token or self.token}
        body.update(fields)
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    def start(self, init_line):
        self.session.inits.append(init_line)
        self.token = json.loads(init_line.decode("utf-8"))["token"]
        limit = self.session.ready_limit
        if self.session.ready and (limit is None or len(self.session.transports) <= limit):
            self.pending.append(("line", self._line({"id": None, "status": "ready",
                                                     "import_ns": 5, "constants": 7,
                                                     "max_heartbeats": 200000})))

    def write(self, data):
        if self.killed:
            raise OSError("the fake process was killed")
        req = json.loads(data.decode("utf-8"))
        self.session.requests.append(req)
        if req.get("op") == "exit":
            self.pending.append(("line", self._line({"id": req["id"], "status": "bye"})))
            return
        for act in self.session.next_script():
            kind = act[0]
            if kind == "reply":
                fields = act[1](req) if callable(act[1]) else act[1]
                self.pending.append(("line", self._line(dict(fields, id=req["id"]))))
            elif kind == "stray":
                self.pending.append(("line", act[1].encode("utf-8")))
            elif kind == "wrong_id":
                self.pending.append(("line", self._line({"id": "job-other", "status": "checked"})))
            elif kind == "bad_token":
                self.pending.append(("line", self._line(dict(accept_reply(req), id=req["id"]),
                                                        token="f" * 32)))
            elif kind in ("oversize", "eof", "hang"):
                self.pending.append((kind, None))
            elif kind == "cpu":
                self.cpu += act[1]

    def read(self, timeout_ns):
        if not self.pending or self.pending[0][0] == "hang":
            self.clock.advance(timeout_ns)
            return ("timeout", None, self.clock())
        kind, data = self.pending.popleft()
        return (kind, data, self.clock())

    def cpu_ns(self):
        return self.cpu

    def peak_bytes(self):
        return 1 << 30

    def returncode(self):
        return None

    def stderr_tail(self):
        return self.session.stderr

    def kill(self):
        self.killed = True
        self.session.kills += 1


class FakeSession:
    """Transport factory: ``scripts`` holds one list of actions per check
    request, in order (an empty list when they run out)."""

    def __init__(self, scripts=(), *, ready=True, ready_limit=None, stderr=b""):
        self.scripts = collections.deque(scripts)
        self.ready = ready
        self.ready_limit = ready_limit
        self.stderr = stderr
        self.transports = []
        self.inits = []
        self.requests = []
        self.kills = 0

    def next_script(self):
        return self.scripts.popleft() if self.scripts else []

    def __call__(self, toolchain, modules, cwd, env, limits, clock):
        t = FakeTransport(self, toolchain, modules, cwd, env, limits, clock)
        self.transports.append(t)
        return t

    @property
    def text_requests(self):
        return [r for r in self.requests if "text" in r]


def fake_toolchain(tmp):
    """A toolchain record whose executable is a small file under ``tmp``
    (lean_available is true for it) and whose lean_path is ``tmp``."""
    tmp = Path(tmp)
    exe = tmp / "lean-exe"
    exe.write_bytes(b"not a real executable\n")
    sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    return V.LeanToolchain(lean_executable=str(exe), lean_sha256=sha,
                           toolchain_name="leanprover/lean4:vSYNTHETIC", mathlib_rev="a" * 40,
                           lake_manifest_sha256="b" * 64, lean_path=(str(tmp),),
                           olean_digest="c" * 64, max_heartbeats=200000,
                           common_lean_sha256="d" * 64)


def store():
    return FixtureStore(REPO / "fixtures")


def lean_verifier(tmp, st=None):
    st = st or store()
    return V.LeanVerifier(fake_toolchain(tmp), LIMITS, st, st.grant_hidden("lean_verifier"),
                          Path(tmp) / "work")


def plan_artifact(st, task_id, action_ids, env):
    """The artifact of a menu plan with the binder's bindings."""
    menu = st.actions()
    view = st.view_of(task_id)
    from rsi.theorem import resolve_binding
    from rsi.schema import Step
    steps = [Step(action_id=a, binding=resolve_binding(menu.get(a), view)) for a in action_ids]
    return Artifact(task_id=task_id, theorem_fingerprint=st.spec(task_id).task.theorem_fingerprint,
                    env_fingerprint=env, steps=tuple(s.to_dict() for s in steps),
                    tactic_text=menu.render_steps(steps)), steps


def check_text(st, art):
    return V.check_file_text(st.spec(art.task_id), art.tactic_text)


def allowlist_for(st, arts):
    return {hashlib.sha256(check_text(st, a).encode("utf-8")).hexdigest(): a.task_id for a in arts}


def request(art, job_id="job-1", role="A", submitted_ns=0):
    return CheckRequest(job_id=job_id, role=role, artifact=art, submitted_ns=submitted_ns)
