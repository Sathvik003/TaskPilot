"""
Tests for the desktop backend runner (Phase 1D-1).

Run with the backend venv (from the backend folder):
    venv\\Scripts\\python.exe -m unittest discover -s ..\\frontend\\electron\\python -p "test_run_backend.py" -v

The end-to-end tests start run_backend.py with a small FastAPI test app (written to a
temporary folder) on a random loopback port. "Long-running file operations" are simulated
with sleeps plus a marker file in that temporary folder. No TaskPilot route, database or
user file is touched.
"""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import run_backend as rb  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _control_lines(text: str):
    out = []
    for line in text.splitlines():
        if line.startswith(rb.CONTROL_PREFIX):
            out.append(json.loads(line[len(rb.CONTROL_PREFIX):]))
    return out


def _target_in(module_name):
    def target():
        pass

    target.__module__ = module_name
    return target


class FakeServer:
    should_exit = False


# ── pure helpers ────────────────────────────────────────────────────────────


class HelperTests(unittest.TestCase):
    def test_parse_port(self):
        self.assertEqual(rb.parse_port(None), 8000)
        self.assertEqual(rb.parse_port("8765"), 8765)
        for bad in ("80", "70000", "abc", "1e4", "-5"):
            with self.assertRaises(ValueError):
                rb.parse_port(bad)

    def test_parse_app_ref(self):
        self.assertEqual(rb.parse_app_ref(None), "main:app")
        self.assertEqual(rb.parse_app_ref("pkg.mod:app"), "pkg.mod:app")
        for bad in ("main", "main:app;import os", "os.system('x'):a", ":app"):
            with self.assertRaises(ValueError):
                rb.parse_app_ref(bad)

    def test_host_is_fixed_to_loopback(self):
        self.assertEqual(rb.HOST, "127.0.0.1")

    def test_classify_job_thread(self):
        cases = [
            (threading.Thread(target=_target_in("organizer.execution_jobs"), name="Thread-9"), "execution"),
            (threading.Thread(target=_target_in("conversion.conversion_service")), "conversion"),
            (threading.Thread(target=_target_in("organizer.scan_jobs")), "scan"),
            (threading.Thread(target=lambda: None, name="taskpilot-job-123"), "job"),
            (threading.Thread(target=lambda: None, name="anyio-worker"), None),
            (threading.Thread(target=_target_in("organizer.execution_jobs"), name=rb.CONTROL_THREAD_NAME), None),
            (threading.Thread(target=lambda: None, name=rb.DRAIN_THREAD_NAME), None),
        ]
        for thread, expected in cases:
            self.assertEqual(rb.classify_job_thread(thread), expected, thread.name)

    def test_active_job_kinds_only_counts_live_job_threads(self):
        release = threading.Event()
        job = threading.Thread(target=release.wait, name="taskpilot-exec-1", daemon=True)
        other = threading.Thread(target=release.wait, name="worker", daemon=True)
        finished = threading.Thread(target=lambda: None, name="taskpilot-done")
        job.start()
        other.start()
        finished.start()
        finished.join()
        try:
            self.assertEqual(rb.active_job_kinds([job, other, finished]), ["job"])
        finally:
            release.set()
            job.join()
            other.join()
        self.assertEqual(rb.active_job_kinds([job]), [])

    def test_wait_for_jobs_blocks_until_jobs_finish(self):
        states = [["execution"], ["execution"], ["rollback", "execution"], []]
        sleeps, sent = [], []
        rb.wait_for_jobs(lambda: states.pop(0), sleep=sleeps.append, emitter=sent.append, interval=0.5)
        self.assertEqual(sleeps, [0.5, 0.5, 0.5])
        self.assertEqual([m["active_jobs"] for m in sent], [1, 2])

    def test_emit_format(self):
        buf = io.StringIO()
        rb.emit({"type": "x", "id": "1"}, stream=buf)
        line = buf.getvalue()
        self.assertTrue(line.startswith(rb.CONTROL_PREFIX + " "))
        self.assertEqual(json.loads(line[len(rb.CONTROL_PREFIX):]), {"id": "1", "type": "x"})

    def test_cors_origins_of_reads_backend_cors_policy(self):
        from fastapi import FastAPI
        from fastapi.middleware.cors import CORSMiddleware

        app = FastAPI()
        app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "*"])
        self.assertEqual(rb.cors_origins_of(app), ("http://localhost:5173",))
        self.assertEqual(rb.cors_origins_of(object()), ())

    def test_access_log_query_strings_are_redacted(self) -> None:
        import logging

        f = rb.QueryStringRedactionFilter()
        secret_path = "/api/auth/google/callback?code=SECRET-CODE&state=SECRET-STATE"
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:5", "GET", secret_path, "1.1", 302), None)
        self.assertTrue(f.filter(rec))
        line = rec.getMessage()
        self.assertNotIn("SECRET", line)
        self.assertIn("/api/auth/google/callback?[redacted]", line)
        plain = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                  '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:5", "GET", "/health", "1.1", 200), None)
        self.assertTrue(f.filter(plain))
        self.assertIn("/health HTTP", plain.getMessage())
        # Installing twice adds the filter once.
        rb.install_access_log_redaction()
        rb.install_access_log_redaction()
        access = logging.getLogger("uvicorn.access")
        self.assertEqual(sum(isinstance(x, rb.QueryStringRedactionFilter) for x in access.filters), 1)


# ── request gate ────────────────────────────────────────────────────────────


class RequestGateTests(unittest.TestCase):
    def test_counts_only_state_changing_requests(self):
        gate = rb.RequestGate(None)
        for method in ("GET", "HEAD", "OPTIONS", "get"):
            self.assertTrue(gate.try_admit(method))
        self.assertEqual(gate.snapshot()["active_requests"], 0)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertTrue(gate.try_admit(method))
        self.assertEqual(gate.snapshot()["active_requests"], 4)
        for _ in range(4):
            gate.release()
        self.assertEqual(gate.snapshot()["active_requests"], 0)

    def test_draining_refuses_state_changing_requests_but_allows_reads(self):
        gate = rb.RequestGate(None)
        self.assertEqual(gate.begin_draining(), rb.STATE_DRAINING)
        self.assertFalse(gate.try_admit("POST"))
        self.assertFalse(gate.try_admit("DELETE"))
        self.assertTrue(gate.try_admit("GET"))
        self.assertEqual(gate.snapshot(), {"state": "draining", "active_requests": 0, "rejected_requests": 2})

    def test_cancel_draining_and_final_drain(self):
        gate = rb.RequestGate(None)
        gate.begin_draining()
        self.assertTrue(gate.cancel_draining())
        self.assertTrue(gate.try_admit("POST"))
        gate.release()
        gate.begin_draining(final=True)  # stdin closed
        self.assertFalse(gate.cancel_draining())
        self.assertEqual(gate.state, rb.STATE_DRAINING)

    def test_stop_only_when_no_request_and_no_job(self):
        gate = rb.RequestGate(None)
        self.assertFalse(gate.try_stop(lambda: []))  # not draining
        self.assertTrue(gate.try_admit("POST"))
        gate.begin_draining()
        self.assertFalse(gate.try_stop(lambda: []))  # request still active
        gate.release()
        self.assertFalse(gate.try_stop(lambda: ["rollback"]))  # job still running
        self.assertTrue(gate.try_stop(lambda: []))
        self.assertEqual(gate.state, rb.STATE_STOPPING)
        self.assertFalse(gate.cancel_draining())  # too late once stopping
        self.assertFalse(gate.try_admit("POST"))
        self.assertTrue(gate.try_admit("GET"))

    def test_drain_is_atomic_under_concurrency(self):
        """After begin_draining() returns, no state-changing request is ever admitted."""
        gate = rb.RequestGate(None)
        drained = threading.Event()
        violations = []
        admitted_total = [0]
        lock = threading.Lock()

        def client():
            local = 0
            for _ in range(3000):
                seen_drained = drained.is_set()
                ok = gate.try_admit("POST")
                if ok:
                    local += 1
                    gate.release()
                if ok and seen_drained:
                    violations.append("admitted after drain")
            with lock:
                admitted_total[0] += local

        threads = [threading.Thread(target=client) for _ in range(8)]
        for t in threads:
            t.start()
        time.sleep(0.01)
        gate.begin_draining()
        drained.set()
        for t in threads:
            t.join()
        self.assertEqual(violations, [])
        self.assertEqual(gate.snapshot()["active_requests"], 0)
        self.assertGreater(admitted_total[0] + gate.snapshot()["rejected_requests"], 0)


class RequestGateAsgiTests(unittest.TestCase):
    def _call(self, gate, method="POST", headers=()):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": method, "path": "/x", "headers": list(headers)}
        asyncio.run(gate(scope, receive, send))
        return sent

    def test_rejection_is_a_clear_503_with_cors_only_for_allowed_origins(self):
        async def app(scope, receive, send):
            raise AssertionError("must not be reached while draining")

        gate = rb.RequestGate(app, allowed_origins=("http://localhost:5173",))
        gate.begin_draining()
        sent = self._call(gate, headers=[(b"origin", b"http://localhost:5173")])
        start, body = sent
        self.assertEqual(start["status"], 503)
        headers = dict(start["headers"])
        self.assertEqual(headers[b"access-control-allow-origin"], b"http://localhost:5173")
        self.assertEqual(json.loads(body["body"])["code"], "TASKPILOT_SHUTTING_DOWN")

        sent = self._call(gate, headers=[(b"origin", b"https://evil.example")])
        self.assertNotIn(b"access-control-allow-origin", dict(sent[0]["headers"]))

    def test_reads_pass_through_while_draining(self):
        calls = []

        async def app(scope, receive, send):
            calls.append(scope["method"])
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        gate = rb.RequestGate(app)
        gate.begin_draining()
        self.assertEqual(self._call(gate, method="GET")[0]["status"], 200)
        self.assertEqual(calls, ["GET"])

    def test_cancelled_request_keeps_running_and_stays_counted_until_done(self):
        """A connection/timeout cancellation must not cut off the operation or its accounting."""
        gate_holder = {}
        finished = []

        async def app(scope, receive, send):
            await asyncio.sleep(0.3)  # the "file operation"
            finished.append(True)

        async def scenario():
            gate = rb.RequestGate(app)
            gate_holder["gate"] = gate

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(_m):
                pass

            outer = asyncio.ensure_future(gate({"type": "http", "method": "POST", "headers": []}, receive, send))
            await asyncio.sleep(0.05)
            outer.cancel()  # e.g. client disconnected or server timeout
            with self.assertRaises(asyncio.CancelledError):
                await outer
            self.assertEqual(gate.snapshot()["active_requests"], 1)  # still counted
            gate.begin_draining()
            self.assertFalse(gate.try_stop(lambda: []))  # cannot stop yet
            await asyncio.sleep(0.4)
            self.assertEqual(finished, [True])
            self.assertEqual(gate.snapshot()["active_requests"], 0)
            self.assertTrue(gate.try_stop(lambda: []))

        asyncio.run(scenario())


# ── controller ──────────────────────────────────────────────────────────────


class ControllerTests(unittest.TestCase):
    def _controller(self, jobs=None):
        sent = []
        server = FakeServer()
        gate = rb.RequestGate(None)
        jobs = jobs if jobs is not None else []
        ctl = rb.Controller(server, gate, job_probe=lambda: list(jobs), emitter=sent.append, poll_seconds=0.01)
        return ctl, gate, server, sent, jobs

    def _wait(self, predicate, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_status_reports_state_requests_and_jobs(self):
        ctl, gate, _server, sent, jobs = self._controller(["execution", "execution", "scan"])
        gate.try_admit("POST")
        ctl.handle_line("status r1\n")
        self.assertEqual(
            sent[-1],
            {
                "type": "status",
                "id": "r1",
                "state": "running",
                "draining": False,
                "active_requests": 1,
                "active_jobs": 3,
                "kinds": ["execution", "scan"],
            },
        )

    def test_shutdown_drains_then_stops_only_when_idle(self):
        ctl, gate, server, sent, jobs = self._controller(["rollback"])
        gate.try_admit("POST")
        ctl.handle_line("shutdown r2")
        ack = next(m for m in sent if m["type"] == "shutdown_ack")
        self.assertEqual((ack["id"], ack["state"], ack["active_requests"], ack["active_jobs"]), ("r2", "draining", 1, 1))
        self.assertFalse(gate.try_admit("POST"))  # refused immediately after the ack
        time.sleep(0.1)
        self.assertFalse(server.should_exit)  # request + job still running
        gate.release()
        time.sleep(0.1)
        self.assertFalse(server.should_exit)  # job still running
        jobs.clear()
        self.assertTrue(self._wait(lambda: server.should_exit))
        self.assertEqual(gate.state, rb.STATE_STOPPING)
        self.assertTrue(any(m["type"] == "waiting_for_work" for m in sent))
        self.assertEqual(sent[-1]["type"], "stopping")

    def test_cancel_shutdown_before_stopping(self):
        ctl, gate, server, sent, jobs = self._controller(["execution"])
        ctl.handle_line("shutdown a")
        ctl.handle_line("cancel_shutdown b")
        reply = next(m for m in sent if m["type"] == "cancel_shutdown")
        self.assertEqual((reply["id"], reply["ok"], reply["state"]), ("b", True, "running"))
        self.assertTrue(gate.try_admit("POST"))
        gate.release()
        jobs.clear()
        time.sleep(0.1)
        self.assertFalse(server.should_exit)  # the cancelled drain never stops the server
        # A new shutdown after a cancel is never lost.
        ctl.handle_line("shutdown c")
        self.assertTrue(self._wait(lambda: server.should_exit))

    def test_stdin_eof_drains_and_cannot_be_cancelled(self):
        ctl, gate, server, sent, jobs = self._controller(["execution"])
        ctl.run_reader(io.StringIO("status a\n"))
        self.assertEqual(sent[0]["type"], "status")
        self.assertIn({"type": "draining", "reason": "stdin_closed", "state": "draining"}, sent)
        self.assertFalse(gate.cancel_draining())
        self.assertFalse(server.should_exit)
        jobs.clear()
        self.assertTrue(self._wait(lambda: server.should_exit))

    def test_unknown_command(self):
        ctl, _gate, server, sent, _jobs = self._controller()
        ctl.handle_line("bogus r9")
        self.assertEqual(sent[-1]["type"], "error")
        self.assertFalse(server.should_exit)


# ── end to end: real uvicorn + run_backend.py ───────────────────────────────

TEST_APP = textwrap.dedent(
    '''
    import threading, time
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware

    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5199"], allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    MARKERS = Path(__file__).with_name("markers")
    MARKERS.mkdir(exist_ok=True)

    @app.get("/health")
    def health():
        return {"status": "healthy"}

    @app.post("/slow-op")
    def slow_op(seconds: float = 1.0, tag: str = "op"):
        # Stands in for a long move/copy/rollback; it runs in a worker thread like the real routes.
        time.sleep(seconds)
        (MARKERS / f"{tag}.done").write_text("done", encoding="utf-8")
        return {"done": True, "tag": tag}

    @app.post("/start-job")
    def start_job(seconds: float = 1.5):
        threading.Thread(target=time.sleep, args=(seconds,), name="taskpilot-test-job", daemon=True).start()
        return {"started": True}

    @app.post("/quick")
    def quick():
        return {"ok": True}
    '''
)


class RunnerEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tp-runner-test-")
        Path(self.tmp, "test_app.py").write_text(TEST_APP, encoding="utf-8")
        self.port = _free_port()
        env = {
            **os.environ,
            "TASKPILOT_BACKEND_PORT": str(self.port),
            "TASKPILOT_BACKEND_APP": "test_app:app",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "run_backend.py")],
            cwd=self.tmp,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        self.lines = []
        self.replies = {}
        self.reply_cv = threading.Condition()
        threading.Thread(target=self._pump, daemon=True).start()
        end = time.time() + 30
        while time.time() < end:
            if self.proc.poll() is not None:
                self.fail("runner exited early:\n" + "\n".join(self.lines))
            try:
                if self.request("GET", "/health", timeout=0.5)[0] == 200:
                    return
            except OSError:
                time.sleep(0.1)
        self.fail("runner never became healthy")

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump(self):
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            self.lines.append(line)
            if line.startswith(rb.CONTROL_PREFIX):
                msg = json.loads(line[len(rb.CONTROL_PREFIX):])
                if msg.get("id"):
                    with self.reply_cv:
                        self.replies[msg["id"]] = msg
                        self.reply_cv.notify_all()

    def control(self, command, request_id, timeout=5):
        self.proc.stdin.write(f"{command} {request_id}\n")
        self.proc.stdin.flush()
        with self.reply_cv:
            self.assertTrue(self.reply_cv.wait_for(lambda: request_id in self.replies, timeout), f"no reply to {command}")
            return self.replies[request_id]

    def status(self):
        self._seq = getattr(self, "_seq", 0) + 1
        return self.control("status", f"s{self._seq}")

    def wait_status(self, predicate, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            st = self.status()
            if predicate(st):
                return st
            time.sleep(0.05)
        self.fail("status condition not reached")

    def request(self, method, path, timeout=30, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read(), dict(resp.getheaders())
        finally:
            conn.close()

    def in_background(self, method, path, results, key):
        def run():
            try:
                results[key] = self.request(method, path)
            except Exception as exc:  # recorded for the assertion
                results[key] = exc

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    def wait_exit(self, timeout=30):
        self.proc.wait(timeout)
        time.sleep(0.2)  # let the pump read the last lines
        return _control_lines("\n".join(self.lines))

    def marker(self, tag):
        return Path(self.tmp, "markers", f"{tag}.done").exists()

    # ── tests ──────────────────────────────────────────────────────────
    def test_binds_loopback_and_reports_status(self):
        st = self.status()
        self.assertEqual((st["state"], st["active_requests"], st["active_jobs"]), ("running", 0, 0))
        self.control("shutdown", "x1")
        msgs = self.wait_exit()
        self.assertEqual(self.proc.returncode, 0)
        self.assertEqual(msgs[0], {"type": "starting", "host": "127.0.0.1", "port": self.port})
        self.assertEqual([m["type"] for m in msgs][-2:], ["stopping", "exited"])

    def test_long_operation_from_another_client_is_awaited_not_cancelled(self):
        # 7 s is longer than uvicorn's graceful timeout (5 s): it must still complete.
        results = {}
        t = self.in_background("POST", "/slow-op?seconds=7&tag=long", results, "slow")
        self.wait_status(lambda s: s["active_requests"] == 1)
        t0 = time.time()
        ack = self.control("shutdown", "x1")
        self.assertEqual((ack["state"], ack["active_requests"]), ("draining", 1))

        # Draining: new file-changing requests are refused, reads still work.
        status, body, headers = self.request("POST", "/quick", headers={"Origin": "http://localhost:5199"})
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "TASKPILOT_SHUTTING_DOWN")
        self.assertEqual(headers.get("access-control-allow-origin"), "http://localhost:5199")
        self.assertEqual(self.request("GET", "/health")[0], 200)
        self.assertEqual(self.status()["state"], "draining")

        msgs = self.wait_exit(40)
        t.join(5)
        self.assertEqual(self.proc.returncode, 0)
        self.assertEqual(results["slow"][0], 200)  # the client got its real response
        self.assertEqual(json.loads(results["slow"][1]), {"done": True, "tag": "long"})
        self.assertTrue(self.marker("long"))
        self.assertGreaterEqual(time.time() - t0, 5.5)
        joined = "\n".join(self.lines)
        self.assertNotIn("timeout graceful shutdown exceeded", joined)
        self.assertEqual(msgs[-1]["type"], "exited")

    def test_client_disconnect_does_not_cancel_the_operation(self):
        sock = socket.create_connection(("127.0.0.1", self.port))
        sock.sendall(b"POST /slow-op?seconds=2&tag=orphan HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\n\r\n")
        self.wait_status(lambda s: s["active_requests"] == 1)
        sock.close()  # the client goes away mid-operation
        time.sleep(0.3)
        self.assertEqual(self.status()["active_requests"], 1)  # still running and counted
        self.control("shutdown", "x1")
        self.wait_exit()
        self.assertEqual(self.proc.returncode, 0)
        self.assertTrue(self.marker("orphan"))

    def test_concurrent_requests_all_finish_before_exit(self):
        results, threads = {}, []
        for i in range(5):
            threads.append(self.in_background("POST", f"/slow-op?seconds=1.5&tag=c{i}", results, i))
        self.wait_status(lambda s: s["active_requests"] == 5)
        ack = self.control("shutdown", "x1")
        self.assertEqual(ack["active_requests"], 5)
        self.wait_exit()
        for t in threads:
            t.join(5)
        self.assertEqual(sorted(r[0] for r in results.values()), [200] * 5)
        self.assertTrue(all(self.marker(f"c{i}") for i in range(5)))

    def test_shutdown_race_admits_nothing_after_draining(self):
        """Clients hammer the API while shutdown begins: each request is either completed
        normally (admitted before the drain) or refused with 503 - never cut off."""
        outcomes = {i: [] for i in range(3)}
        stop = threading.Event()

        def client(i):
            n = 0
            while not stop.is_set():
                n += 1
                try:
                    status, body, _ = self.request("POST", f"/slow-op?seconds=0.05&tag=r{i}-{n}", timeout=10)
                    outcomes[i].append((status, f"r{i}-{n}"))
                except (ConnectionError, OSError):
                    outcomes[i].append(("closed", None))
                    return

        threads = [threading.Thread(target=client, args=(i,), daemon=True) for i in range(3)]
        for t in threads:
            t.start()
        time.sleep(0.6)
        self.control("shutdown", "x1")
        self.wait_exit()
        stop.set()
        for t in threads:
            t.join(10)

        total_ok = 0
        for i, seq in outcomes.items():
            statuses = [s for s, _ in seq]
            self.assertTrue(set(statuses) <= {200, 503, "closed"}, statuses)
            if 503 in statuses:
                first_refusal = statuses.index(503)
                self.assertNotIn(200, statuses[first_refusal:], f"client {i} admitted after drain")
            for status, tag in seq:
                if status == 200:
                    total_ok += 1
                    self.assertTrue(self.marker(tag), f"{tag} answered 200 but did not finish")
        self.assertGreater(total_ok, 0)
        self.assertEqual(self.proc.returncode, 0)

    def test_shutdown_waits_for_running_job_thread(self):
        self.assertEqual(self.request("POST", "/start-job?seconds=1.5")[0], 200)
        ack = self.control("shutdown", "x1")
        self.assertEqual((ack["active_jobs"], ack["kinds"]), (1, ["job"]))
        t0 = time.time()
        msgs = self.wait_exit()
        self.assertGreaterEqual(time.time() - t0, 1.0)
        self.assertTrue(any(m["type"] == "waiting_for_work" for m in msgs))
        self.assertEqual(self.proc.returncode, 0)

    def test_cancel_shutdown_restores_normal_service(self):
        results = {}
        t = self.in_background("POST", "/slow-op?seconds=2&tag=keep", results, "slow")
        self.wait_status(lambda s: s["active_requests"] == 1)
        self.control("shutdown", "x1")
        self.assertEqual(self.request("POST", "/quick")[0], 503)
        reply = self.control("cancel_shutdown", "x2")
        self.assertEqual((reply["ok"], reply["state"]), (True, "running"))
        self.assertEqual(self.request("POST", "/quick")[0], 200)
        t.join(10)
        self.assertEqual(results["slow"][0], 200)
        time.sleep(0.5)
        self.assertIsNone(self.proc.poll())  # still serving after the cancelled drain
        self.control("shutdown", "x3")
        self.wait_exit()
        self.assertEqual(self.proc.returncode, 0)

    def test_stdin_close_drains_gracefully(self):
        results = {}
        t = self.in_background("POST", "/slow-op?seconds=1.5&tag=eof", results, "slow")
        self.wait_status(lambda s: s["active_requests"] == 1)
        self.proc.stdin.close()  # Electron disappeared
        msgs = self.wait_exit()
        t.join(5)
        self.assertEqual(self.proc.returncode, 0)
        self.assertIn({"type": "draining", "reason": "stdin_closed", "state": "draining"}, msgs)
        self.assertEqual(results["slow"][0], 200)
        self.assertTrue(self.marker("eof"))


class DesktopModeTests(unittest.TestCase):
    """Phase 4: the runner always serves the desktop app, never the cloud service."""

    def test_pin_overrides_cloud_settings_and_reports_only_names(self):
        env = {"TASKPILOT_RUNTIME_MODE": "cloud", "DATABASE_URL": "postgresql://u:pw@remote/db", "OTHER": "x"}
        changed = rb.pin_desktop_environment(env)
        self.assertEqual(changed, ["DATABASE_URL", "TASKPILOT_RUNTIME_MODE"])
        self.assertEqual(env["TASKPILOT_RUNTIME_MODE"], "desktop")
        self.assertEqual(env["DATABASE_URL"], "")
        self.assertEqual(env["TASKPILOT_DB_MIGRATIONS"], "auto")
        self.assertEqual(env["OTHER"], "x")
        self.assertNotIn("pw", " ".join(changed))

    def test_pin_is_quiet_when_already_desktop(self):
        env = dict(rb.DESKTOP_PINNED_ENV)
        self.assertEqual(rb.pin_desktop_environment(env), [])
        self.assertEqual(rb.pin_desktop_environment({}), [])

    def test_assert_desktop_app_refuses_cloud_routes(self):
        class Route:
            def __init__(self, path):
                self.path = path

        class App:
            def __init__(self, *paths):
                self.routes = [Route(p) for p in paths]

        rb.assert_desktop_app(App("/", "/health", "/organizer/scan", "/api/auth/me", "/api/cloudy"))
        for bad in ("/api/cloud", "/api/cloud/jobs", "/api/cloud/jobs/{job_id}/export"):
            with self.assertRaises(RuntimeError):
                rb.assert_desktop_app(App("/health", bad))
        rb.assert_desktop_app(object())  # no routes: nothing to refuse

    def test_assert_desktop_app_sees_routes_inside_included_routers(self):
        from fastapi import APIRouter, FastAPI

        local = APIRouter()

        @local.post("/scan")
        def scan():
            return {}

        desktop = FastAPI()
        desktop.include_router(local, prefix="/organizer")
        rb.assert_desktop_app(desktop)
        self.assertIn("/organizer/scan", list(rb._route_paths(desktop.routes)))

        cloud = APIRouter(prefix="/api/cloud")

        @cloud.post("/jobs/{job_id}/analyze")
        def analyze(job_id: str):
            return {}

        outer = APIRouter()
        outer.include_router(cloud)
        app = FastAPI()
        app.include_router(outer)
        with self.assertRaises(RuntimeError):
            rb.assert_desktop_app(app)

    def test_cloud_routes_are_refused_even_when_their_paths_cannot_be_listed(self):
        from fastapi import FastAPI

        app = FastAPI()

        @app.get("/api/cloud/jobs")
        def jobs():
            return []

        original = rb._route_paths
        rb._route_paths = lambda routes, *a, **k: iter(())  # only the matches() probe remains
        try:
            with self.assertRaises(RuntimeError):
                rb.assert_desktop_app(app)
        finally:
            rb._route_paths = original


if __name__ == "__main__":
    unittest.main()
