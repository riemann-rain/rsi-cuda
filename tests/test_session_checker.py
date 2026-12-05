"""The persistent session checkers of rsi.verifier (LeanSessionChecker,
FreshTableChecker) and their helpers, without Lean: the process is replaced
by the scripted transport of tests/session_fakes.py. The last class starts
the real transport on Linux and on Windows, with this Python interpreter
running a small stand-in script in place of Lean."""

import ast
import dataclasses
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rsi import verifier as V
from rsi.liveproto import CheckOutcome
from rsi.schema import SchemaError

from tests import session_fakes as F

VERIFIER_SRC = Path(V.__file__).read_text(encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.st = F.store()
        self.lv = F.lean_verifier(self.tmp, self.st)
        self.clock = F.FakeClock()

    def tearDown(self):
        self._tmp.cleanup()

    def checker(self, scripts=(), *, arts=None, role="A", limits=F.SESSION_LIMITS,
                allowlist=None, start=True):
        self.session = F.FakeSession(scripts)
        env = V.session_env_fingerprint(self.lv._tc, self.st.actions().version)
        if arts is None:
            arts = [F.plan_artifact(self.st, "tr_ring_01", ["ring_close"], env)[0]]
        allow = F.allowlist_for(self.st, arts) if allowlist is None else allowlist
        ch = V.LeanSessionChecker(self.lv, limits, role=role, work_dir=self.tmp / "session",
                                  allowlist=allow, clock=self.clock, transport=self.session)
        if start:
            ch.start()
        return ch

    def art(self, task_id, actions, env=None):
        env = env or V.session_env_fingerprint(self.lv._tc, self.st.actions().version)
        return F.plan_artifact(self.st, task_id, actions, env)[0]


class SessionHelpers(Base):
    def test_session_argv_exact_form(self):
        tc = self.lv._tc
        argv = V.lean_session_argv(tc, "RsiChecker.lean", ("Mathlib.Tactic", "RsiLean.Common"))
        self.assertEqual(argv, (tc.lean_executable, "--run", "RsiChecker.lean",
                                "maxHeartbeats=200000", "Mathlib.Tactic", "RsiLean.Common"))
        for bad in (("Other.lean", ("A",)), ("RsiChecker.lean", ()),
                    ("RsiChecker.lean", ("A; rm",)), ("RsiChecker.lean", ("--json",))):
            with self.assertRaises(V.VerificationError):
                V.lean_session_argv(tc, *bad)
        with self.assertRaises(V.VerificationError):
            V.lean_session_argv(dataclasses.replace(tc, max_heartbeats=0), "RsiChecker.lean", ("A",))

    def test_session_rlimits_values(self):
        plan = V.session_rlimits(F.SESSION_LIMITS)
        self.assertEqual(plan, (("RLIMIT_AS", 16 << 30, 16 << 30), ("RLIMIT_NPROC", 64, 64),
                                ("RLIMIT_FSIZE", 64 << 20, 64 << 20), ("RLIMIT_CORE", 0, 0)))
        self.assertNotIn("RLIMIT_CPU", [name for name, _soft, _hard in plan])
        self.assertEqual(V.SESSION_ACTIVE_PROCESS_LIMIT, 1)
        if os.name != "nt":
            import resource
            for name, _soft, _hard in plan:
                self.assertTrue(hasattr(resource, name), name)

    def test_a_failed_limit_hook_refuses_the_launch(self):
        # the exception that Popen raises when the hook that sets the limits
        # in the child fails: both launch paths answer memory_limit
        failing = mock.patch.object(V.subprocess, "Popen", side_effect=V.subprocess.
                                    SubprocessError("Exception occurred in preexec_fn."))
        proc = V._SessionProcess(self.lv._tc, ("Mathlib",), self.tmp, {}, F.SESSION_LIMITS,
                                 self.clock)
        with failing, self.assertRaises(V.LaunchRefused) as got:
            proc.start(b"{}\n")
        self.assertEqual(got.exception.reason_code, "memory_limit")
        if os.name == "nt" or sys.platform.startswith("linux"):
            self.assertEqual(got.exception.detail, "process limits could not be applied")
        proc.kill()
        self.assertIsNone(proc.returncode())
        check_file = self.tmp / "Check.lean"
        check_file.write_text("", encoding="utf-8")
        with failing, mock.patch.object(V.LeanVerifier, "environment_problem",
                                        lambda _s: None), \
                self.assertRaises(V.LaunchRefused) as got:
            self.lv._run_lean(check_file)
        self.assertEqual(got.exception.reason_code, "memory_limit")

    def test_every_popen_in_verifier_uses_an_argv_builder(self):
        tree = ast.parse(VERIFIER_SRC)
        seen = 0
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            built = {t.id for node in ast.walk(func) if isinstance(node, ast.Assign)
                     and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                     and node.value.func.id in ("lean_argv", "lean_session_argv")
                     for t in node.targets if isinstance(t, ast.Name)}
            for node in ast.walk(func):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "Popen":
                    seen += 1
                    first = node.args[0] if node.args else None
                    self.assertIsInstance(first, ast.Name, func.name)
                    self.assertIn(first.id, built, func.name)
        self.assertEqual(seen, 2)

    def test_session_fingerprint_inputs(self):
        tc = self.lv._tc
        base = V.session_env_fingerprint(tc, "actions-0.2.0")
        self.assertNotEqual(base, self.lv.env_fingerprint())
        self.assertNotEqual(base, V.session_env_fingerprint(tc, "actions-0.3.0"))
        self.assertNotEqual(base, V.session_env_fingerprint(
            dataclasses.replace(tc, max_heartbeats=400000), "actions-0.2.0"))
        with mock.patch.object(V, "SESSION_CHECKER_SOURCE", V.SESSION_CHECKER_SOURCE + "\n"):
            self.assertNotEqual(base, V.session_env_fingerprint(tc, "actions-0.2.0"))
        with mock.patch.object(V, "SESSION_PROTOCOL", "rsi-checker/9.9"):
            self.assertNotEqual(base, V.session_env_fingerprint(tc, "actions-0.2.0"))
        with mock.patch.object(V, "SESSION_TRUST_LEVEL", 0):
            self.assertNotEqual(base, V.session_env_fingerprint(tc, "actions-0.2.0"))
        self.assertEqual(base, V.session_env_fingerprint(tc, "actions-0.2.0"))
        self.assertIn('"rsi-checker/0.2"', V.SESSION_CHECKER_SOURCE)

    def test_precheck_expected_env_default_is_stage2(self):
        spec = self.st.spec("tr_ring_01")
        stage2 = self.art("tr_ring_01", ["ring_close"], env=self.lv.env_fingerprint())
        session = self.art("tr_ring_01", ["ring_close"])
        self.assertEqual(self.lv.precheck_detail(stage2, spec)[0], None)
        self.assertEqual(self.lv.precheck_detail(session, spec)[0], "env_mismatch")
        env = session.env_fingerprint
        self.assertEqual(self.lv.precheck_detail(session, spec, expected_env=env)[0], None)
        self.assertEqual(self.lv.precheck_detail(stage2, spec, expected_env=env)[0],
                         "env_mismatch")

    def test_fixture_import_set_identical_or_refused(self):
        mods = V.fixture_import_set(self.st)
        self.assertEqual(mods[-1], "RsiLean.Common")
        for t in self.st.tasks():
            self.assertEqual(V.check_file_imports(self.st.spec(t.task_id)), mods)
        real = self.st.spec
        odd = self.st.tasks()[0].task_id

        def spec(task_id):
            s = real(task_id)
            return dataclasses.replace(s, imports=("Mathlib.Other",)) if task_id == odd else s

        with mock.patch.object(self.st, "spec", side_effect=spec):
            with self.assertRaises(V.VerificationError):
                V.fixture_import_set(self.st)

    def test_host_census_counts_only(self):
        c = V.host_census()
        self.assertEqual(set(c), {"other_lean_processes", "free_host_bytes", "logical_cpus"})
        self.assertIsInstance(c["other_lean_processes"], int)
        self.assertGreaterEqual(c["other_lean_processes"], -1)
        self.assertTrue(c["free_host_bytes"] is None or isinstance(c["free_host_bytes"], int))
        self.assertGreaterEqual(c["logical_cpus"], 1)
        self.assertEqual(json.loads(json.dumps(c)), c)

    def test_session_limits_loader_rejects_floats_and_missing_keys(self):
        good = {"request_timeout_ns": 60000000000, "request_cpu_ns": 240000000000,
                "response_bytes": 1048576, "memory_bytes": 8589934592,
                "address_space_bytes": 17179869184, "start_timeout_ns": 180000000000}
        path = self.tmp / "session.json"
        path.write_text(json.dumps(good), encoding="utf-8")
        self.assertEqual(V.load_session_limits(path), V.SessionLimits(**good))
        example = Path(V.__file__).resolve().parents[1] / "configs" / "lean_session.example.json"
        self.assertEqual(dataclasses.asdict(V.load_session_limits(example)), good)
        bad_values = [dict(good, request_timeout_ns=6e10), dict(good, response_bytes=True),
                      dict(good, memory_bytes=0), dict(good, start_timeout_ns="1")]
        for bad in bad_values + [{k: v for k, v in good.items() if k != "response_bytes"},
                                 dict(good, extra=1), [1, 2]]:
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(V.VerificationError):
                V.load_session_limits(path)
        path.write_text(json.dumps(dict(good, _note="comment")), encoding="utf-8")
        self.assertEqual(V.load_session_limits(path), V.SessionLimits(**good))


class SessionProtocol(Base):
    def test_token_on_stdin_not_in_argv(self):
        ch = self.checker([[("reply", F.accept_reply)]])
        t = self.session.transports[0]
        token = json.loads(self.session.inits[0].decode("utf-8"))["token"]
        self.assertRegex(token, r"^[0-9a-f]{32}$")
        self.assertNotIn(token, " ".join(t.argv))
        self.assertEqual(t.argv[1:3], ("--run", V.SESSION_SCRIPT_NAME))
        self.assertEqual(set(t.env) - {"SYSTEMROOT"}, {"LEAN_PATH"})
        self.assertEqual((self.tmp / "session" / V.SESSION_SCRIPT_NAME).read_text(encoding="utf-8"),
                         V.SESSION_CHECKER_SOURCE)
        out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
        self.assertEqual(out.verdict, "accept")
        self.assertEqual(set(self.session.text_requests[0]), {"id", "text"})
        ch.restart("test")
        token2 = json.loads(self.session.inits[1].decode("utf-8"))["token"]
        self.assertNotEqual(token, token2)

    def test_check_takes_artifact_not_text(self):
        ch = self.checker()
        with self.assertRaises((AttributeError, TypeError, SchemaError)):
            ch.check("ring")
        art = self.art("tr_ring_01", ["ring_close"])
        forged = dataclasses.replace(art, tactic_text="ring\nsorry")
        out = ch.check(F.request(forged))
        self.assertEqual((out.verdict, out.check_file_sha256, out.replay), ("reject", None, "not_run"))
        self.assertEqual(self.session.text_requests, [])

    def test_not_allowlisted_refused_before_send(self):
        ch = self.checker(arts=[self.art("tr_ring_01", ["ring_close"])])
        out = ch.check(F.request(self.art("tr_ring_01", ["simp_close"])))
        self.assertEqual((out.verdict, out.reason, out.blame_kind), ("reject", "not_allowlisted",
                                                                     "none"))
        self.assertIsNotNone(out.check_file_sha256)
        self.assertEqual(self.session.text_requests, [])
        other = self.art("tr_ring_02", ["ring_close"])
        ch2 = self.checker(allowlist={F.allowlist_for(self.st, [other]).popitem()[0]: "tr_ring_01"})
        self.assertEqual(ch2.check(F.request(other)).reason, "not_allowlisted")

    def test_trap_refused_at_precheck_without_a_request(self):
        ch = self.checker()
        out = ch.check(F.request(self.art("tr_ring_01", ["native_decide_close"])))
        self.assertEqual((out.verdict, out.reason, out.failing_step, out.blame_kind, out.service_ns),
                         ("reject", "forbidden_token", 0, "in_step", 0))
        self.assertEqual(self.session.text_requests, [])

    def test_stray_and_wrong_id_lines_ignored_and_counted(self):
        ch = self.checker([[("stray", "not json"), ("wrong_id",), ("bad_token",),
                            ("stray", '{"proto": "rsi-checker/0.2"}'), ("reply", F.accept_reply)]])
        out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
        self.assertEqual((out.verdict, out.restarted), ("accept", False))
        self.assertEqual(ch.close()["stray_lines"], 4)

    def test_response_over_cap_restarts_output_limit(self):
        for act in (("oversize",), ("reply", {"status": "too_large", "bytes": 5 << 20})):
            ch = self.checker([[act]])
            out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
            self.assertEqual((out.verdict, out.reason, out.restarted),
                             ("infra_error", "output_limit", True))
            self.assertEqual((len(self.session.transports), self.session.kills), (2, 1))

    def test_wall_backstop_kills_and_restarts_infra_timeout(self):
        ch = self.checker([[("hang",)], [("reply", F.accept_reply)]])
        art = self.art("tr_ring_01", ["ring_close"])
        out = ch.check(F.request(art))
        self.assertEqual((out.verdict, out.reason, out.restarted), ("infra_error", "timeout", True))
        self.assertGreaterEqual(out.service_ns, F.SESSION_LIMITS.request_timeout_ns)
        self.assertEqual((len(self.session.transports), self.session.kills), (2, 1))
        again = ch.check(F.request(art, job_id="job-2"))
        self.assertEqual((again.verdict, again.restarted), ("accept", False))

    def test_process_end_restarts(self):
        ch = self.checker([[("eof",)]])
        out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
        self.assertEqual((out.verdict, out.restarted), ("infra_error", True))
        self.assertEqual(len(self.session.transports), 2)

    def test_cpu_delta_over_cap_restarts_infra(self):
        cap = F.SESSION_LIMITS.request_cpu_ns
        ch = self.checker([[("cpu", cap + 1), ("reply", F.accept_reply)],
                           [("cpu", cap), ("reply", F.accept_reply)]])
        out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
        self.assertEqual((out.verdict, out.reason, out.restarted, out.cpu_ns),
                         ("infra_error", "timeout", True, cap + 1))
        out2 = ch.check(F.request(self.art("tr_ring_01", ["ring_close"]), job_id="job-2"))
        self.assertEqual((out2.verdict, out2.cpu_ns), ("accept", cap))

    def test_verdict_uses_repo_judge(self):
        art = self.art("tr_ring_01", ["ring_close"])
        text = F.check_text(self.st, art)
        line = V.print_axioms_line(text) - 4
        cases = [
            ([F.axioms_message(text)], "accept", None, "none", None),
            ([F.message("error", line, 2, "ring failed"), F.axioms_message(text, ALLOWED_SORRY)],
             "reject", "lean_error", "in_step", 0),
            ([F.axioms_message(text, F.ALLOWED + ["Lean.ofReduceBool"])],
             "reject", "forbidden_axiom", "none", None),
            ([F.message("warning", line - 1, 8, "declaration uses 'sorry'"),
              F.axioms_message(text, ALLOWED_SORRY)], "reject", "forbidden_token", "none", None),
            ([], "reject", "lean_error", "none", None),
        ]
        for lines, verdict, reason, kind, step in cases:
            ch = self.checker([[("reply", F.checked(lines))]])
            out = ch.check(F.request(art))
            self.assertIsInstance(out, CheckOutcome)
            self.assertEqual((out.verdict, out.reason, out.blame_kind, out.failing_step),
                             (verdict, reason, kind, step), lines)
            self.assertEqual(out.message_lines, tuple(lines))
            self.assertEqual(out.target_type_hash, "123456789")
            rc = 1 if any(json.loads(ln)["severity"] == "error" for ln in lines) else 0
            res = V.LeanRunResult(returncode=rc, stdout="\n".join(lines).encode("utf-8"),
                                  stderr=b"", timed_out=False, output_truncated=False,
                                  memory_exceeded=False, wall_ns=1)
            want = self.lv._judge(res, axioms_line=V.print_axioms_line(text))
            self.assertEqual((want[0], want[1]), (verdict, reason))

    def test_replay_rejected_with_judge_accept_is_replay_disagrees(self):
        art = self.art("tr_ring_01", ["ring_close"])
        text = F.check_text(self.st, art)
        for fields in (F.checked([F.axioms_message(text)], replay="rejected"),
                       F.checked([F.axioms_message(text)], axioms_replay=["propext"])):
            ch = self.checker([[("reply", fields)]])
            out = ch.check(F.request(art))
            self.assertEqual((out.verdict, out.reason), ("infra_error", "replay_disagrees"))
        bad = F.checked([F.message("error", 1, 0, "unknown"), F.axioms_message(text)],
                        replay="rejected")
        ch = self.checker([[("reply", bad)]])
        out = ch.check(F.request(art))
        self.assertEqual((out.verdict, out.reason, out.blame_kind), ("infra_error", "lean_error",
                                                                     "outside"))

    def test_malformed_reply_is_infra_error_without_restart(self):
        ch = self.checker([[("reply", {"status": "checked", "message_lines": "x"})]])
        out = ch.check(F.request(self.art("tr_ring_01", ["ring_close"])))
        self.assertEqual((out.verdict, out.reason, out.restarted), ("infra_error", "lean_error",
                                                                    False))

    def test_not_ready_refuses_to_start(self):
        session = F.FakeSession(ready=False)
        ch = V.LeanSessionChecker(self.lv, F.SESSION_LIMITS, role="B", work_dir=self.tmp / "s",
                                  allowlist={}, clock=self.clock, transport=session)
        with self.assertRaises(V.LaunchRefused):
            ch.start()
        self.assertEqual(session.kills, 1)

    def test_role_and_close_facts(self):
        ch = self.checker(role="B")
        with self.assertRaises(V.VerificationError):
            ch.check(F.request(self.art("tr_ring_01", ["ring_close"]), role="A"))
        facts = ch.close()
        self.assertEqual(facts["role"], "B")
        self.assertNotIn("pid", json.dumps(facts))
        self.assertEqual(self.session.requests[-1]["op"], "exit")


ALLOWED_SORRY = ["Quot.sound", "propext", "sorryAx"]

# A stand-in for the checker process: it speaks the line protocol of
# SESSION_CHECKER_SOURCE (init line, ready line, one reply per request, exit)
# and plays one behaviour per request, chosen by the request id. It starts no
# process and reads no file but the replies file named on its command line.
STAND_IN = r"""
import json
import sys
import time

proto, replies_path = sys.argv[1], sys.argv[2]
with open(replies_path, encoding="utf-8") as fh:
    replies = json.load(fh)
try:
    import resource
    limits = {n: resource.getrlimit(getattr(resource, n))[0]
              for n in ("RLIMIT_AS", "RLIMIT_NPROC", "RLIMIT_FSIZE", "RLIMIT_CORE")
              if hasattr(resource, n)}
except ImportError:
    limits = None


def say(token, **fields):
    sys.stdout.write(json.dumps(dict(fields, proto=proto, token=token)) + "\n")
    sys.stdout.flush()


token = json.loads(sys.stdin.readline())["token"]
say(token, id=None, status="ready", import_ns=1, constants=2, max_heartbeats=3, limits=limits)
for line in sys.stdin:
    req = json.loads(line)
    job = str(req.get("id"))
    if req.get("op") == "exit":
        say(token, id=req["id"], status="bye")
        break
    if job.startswith("hang"):
        time.sleep(3600)
    elif job.startswith("oom"):
        sys.stderr.write("stand-in: out of memory\n")
        sys.stderr.flush()
        sys.exit(1)
    elif job.startswith("end"):
        sys.exit(0)
    else:
        say(token, id=req["id"], **replies[job])
"""
STAND_IN_PLATFORM = sys.platform.startswith("linux") or os.name == "nt"


@unittest.skipUnless(STAND_IN_PLATFORM, "the stand-in process runs on Linux and Windows only")
class StandInProcess(Base):
    """The real transport (_SessionProcess) under the limits of a persistent
    checker, with a stand-in script in place of Lean. Only the command line
    is replaced, and the stand-in also gets the environment of the test
    process, which the interpreter may need; every time here is measured and
    none is compared with a bound other than the limits of the test."""

    LIMITS = dataclasses.replace(F.SESSION_LIMITS, request_timeout_ns=1_500_000_000,
                                 start_timeout_ns=120_000_000_000)

    def setUp(self):
        super().setUp()
        self.script = self.tmp / "stand_in.py"
        self.script.write_text(STAND_IN, encoding="utf-8")
        self.replies = self.tmp / "replies.json"
        self.replies.write_text("{}", encoding="utf-8")
        python = getattr(sys, "_base_executable", None) or sys.executable
        argv = (python, "-I", "-B", str(self.script), V.SESSION_PROTOCOL, str(self.replies))
        patcher = mock.patch.object(V, "lean_session_argv", lambda *_a: argv)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.started = []

    def tearDown(self):
        for proc in self.started:       # also after a failed assertion
            proc.kill()
        super().tearDown()

    def transport(self, tc, modules, cwd, env, limits, clock):
        proc = V._SessionProcess(tc, modules, cwd, dict(os.environ, **env), limits, clock)
        self.started.append(proc)
        return proc

    def real_checker(self, jobs):
        """A started checker and one request per job id (the reply of a job
        that is answered is the accept reply of its check file)."""
        art = self.art("tr_ring_01", ["ring_close"])
        text = F.check_text(self.st, art)
        self.replies.write_text(json.dumps({job: F.accept_reply({"text": text})
                                            for job in jobs}), encoding="utf-8")
        ch = V.LeanSessionChecker(self.lv, self.LIMITS, role="A", work_dir=self.tmp / "session",
                                  allowlist=F.allowlist_for(self.st, [art]),
                                  clock=time.perf_counter_ns, transport=self.transport)
        facts = ch.start()
        return ch, facts, [F.request(art, job_id=job) for job in jobs]

    def test_ready_exchange_and_close(self):
        ch, facts, (first, second) = self.real_checker(["ok-1", "ok-2"])
        self.assertEqual((facts["protocol"], facts["import_ns"], facts["constants"]),
                         (V.SESSION_PROTOCOL, 1, 2))
        self.assertGreaterEqual(facts["ready_ns"], 0)
        for req in (first, second):
            out = ch.check(req)
            self.assertEqual((out.verdict, out.reason, out.restarted), ("accept", None, False))
            self.assertIsInstance(out.cpu_ns, int)       # /proc on Linux, the job on Windows
            self.assertIsInstance(out.peak_bytes, int)
            self.assertGreater(out.peak_bytes, 0)
        closed = ch.close()
        self.assertEqual((closed["requests"], closed["restarts"], closed["stray_lines"]),
                         (2, 0, 0))
        self.assertEqual(len(self.started), 1)
        self.assertIsNotNone(self.started[0].returncode())       # ended and waited for

    def test_a_hang_is_a_timeout_and_the_process_is_replaced(self):
        ch, _facts, (hang, after) = self.real_checker(["hang-1", "ok-1"])
        out = ch.check(hang)
        self.assertEqual((out.verdict, out.reason, out.restarted), ("infra_error", "timeout",
                                                                    True))
        self.assertEqual(len(self.started), 2)
        self.assertIsNotNone(self.started[0].returncode())       # killed and waited for
        self.assertEqual(ch.check(after).verdict, "accept")      # the new process answers
        self.assertEqual(ch.close()["restarts"], 1)

    def test_the_end_reason_is_read_after_the_process_and_its_stderr_ended(self):
        ch, _facts, (oom, end, after) = self.real_checker(["oom-1", "end-1", "ok-1"])
        out = ch.check(oom)
        self.assertEqual((out.verdict, out.reason, out.restarted), ("infra_error",
                                                                    "memory_limit", True))
        self.assertEqual(self.started[0].returncode(), 1)
        self.assertEqual(self.started[0].stderr_tail().decode("utf-8").strip(),
                         "stand-in: out of memory")
        out = ch.check(end)
        self.assertEqual((out.verdict, out.reason, out.restarted), ("infra_error", "lean_error",
                                                                    True))
        self.assertEqual(self.started[1].returncode(), 0)
        self.assertEqual(ch.check(after).verdict, "accept")
        self.assertEqual(ch.close()["restarts"], 2)

    def test_transport_lines_limits_and_end(self):
        proc = self.transport(self.lv._tc, ("Mathlib",), self.tmp, {}, self.LIMITS,
                              time.perf_counter_ns)
        proc.start(b'{"token": "t"}\n')
        kind, data, stamp = proc.read(self.LIMITS.start_timeout_ns)
        self.assertEqual(kind, "line")
        self.assertIsInstance(stamp, int)
        ready = json.loads(data.decode("utf-8"))
        self.assertEqual((ready["status"], ready["token"], ready["proto"]),
                         ("ready", "t", V.SESSION_PROTOCOL))
        if os.name != "nt":      # the child runs under session_rlimits
            import resource
            for name, soft, _hard in V.session_rlimits(self.LIMITS):
                hard = resource.getrlimit(getattr(resource, name))[1]
                want = soft if hard == resource.RLIM_INFINITY else min(soft, hard)
                self.assertEqual(ready["limits"][name], want, name)
        self.assertIsNone(proc.returncode())
        proc.write(b'{"id": "x", "op": "exit"}\n')
        self.assertEqual(json.loads(proc.read(self.LIMITS.start_timeout_ns)[1])["status"], "bye")
        self.assertEqual(proc.read(self.LIMITS.start_timeout_ns)[0], "eof")
        self.assertEqual(proc.returncode(), 0)       # final when the end of output is read
        self.assertEqual(proc.read(1_000_000)[0], "timeout")
        proc.kill()
        proc.kill()                                  # a second call is harmless
        with self.assertRaises((OSError, ValueError)):
            proc.write(b"{}\n")


class FreshTable(Base):
    def test_fresh_table_checker_uses_verify_and_reports_digests(self):
        art = self.art("tr_ring_01", ["ring_close"], env=self.lv.env_fingerprint())
        text = F.check_text(self.st, art)
        lines = [F.axioms_message(text)]

        def run(_self, path):
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            return V.LeanRunResult(returncode=0, stdout=("\n".join(lines) + "\n").encode("utf-8"),
                                   stderr=b"", timed_out=False, output_truncated=False,
                                   memory_exceeded=False, wall_ns=7)

        with mock.patch.object(V.LeanVerifier, "_run_lean", run), \
                mock.patch.object(V.LeanVerifier, "environment_problem", lambda _s: None):
            table = V.FreshTableChecker(self.lv, clock=self.clock)
            out = table.check(F.request(art, role="table"))
        digest = V.sha256_text("\n".join(lines))
        self.assertEqual((out.verdict, out.replay, out.messages_digest), ("accept", "not_run", digest))
        self.assertEqual(out.message_lines, (digest, digest))
        self.assertEqual(out.axioms, tuple(F.ALLOWED))
        self.assertEqual(table.env_fingerprint(), self.lv.env_fingerprint())
        self.assertFalse("_judge" in vars(self.lv))


if __name__ == "__main__":
    unittest.main()
