"""
TaskPilot desktop backend runner (Phase 1D-1)
---------------------------------------------
Started by the Electron backend supervisor (frontend/electron/backendSupervisor.cjs)
with the backend folder as the working directory. It serves the existing, unchanged
FastAPI app (``main:app``) behind a small request gate, and adds a private control
channel on stdin/stdout.

Safety rules:
- Always binds to 127.0.0.1 (not configurable). Never uses auto-reload.
- The port comes from TASKPILOT_BACKEND_PORT (not a secret); nothing secret is read
  from the command line.
- Every state-changing HTTP request (anything but GET/HEAD/OPTIONS), from any client,
  is counted at the ASGI boundary until the application has completely finished it.
  The request keeps running even if its connection or task is cancelled.
- Shutdown is a drain, never a cut-off:
    RUNNING  --shutdown-->  DRAINING  --(no active requests and no job threads)-->  STOPPING
  While DRAINING, new state-changing requests are refused (HTTP 503) atomically with the
  state change; GET requests (status, health, job progress) keep working. The HTTP server
  is only told to stop once nothing that can change files is running, so no file
  operation, move, copy or rollback is ever cancelled by an HTTP timeout.
  ``cancel_shutdown`` returns DRAINING to RUNNING (not possible once STOPPING, and not
  after stdin closed).
- Organizer, converter, scan, execution and rollback jobs run in daemon threads; the
  runner never exits while such a thread is alive. When Electron disappears (stdin
  closes) the same drain runs.

Control channel (one command per line on stdin):
  status [id]           -> state, active requests and running job threads
  shutdown [id]         -> start draining, then stop when idle
  cancel_shutdown [id]  -> leave the draining state if the server is not stopping yet
Replies are single stdout lines: ``@@TASKPILOT_CONTROL@@ {json}``.

Phase 1D-2: query strings are stripped from uvicorn access-log lines, so one-time OAuth
values (codes, states, onboarding tokens) never reach the backend log file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import threading
import time
from typing import Callable, Iterable, List, Optional, Sequence

CONTROL_PREFIX = "@@TASKPILOT_CONTROL@@"
HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_APP = "main:app"
_APP_REF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")

# Background job threads of the existing backend (identified without modifying it)
JOB_THREAD_PREFIX = "taskpilot-"
JOB_MODULE_KINDS = {
    "organizer.execution_jobs": "execution",
    "organizer.scan_jobs": "scan",
    "conversion.conversion_service": "conversion",
}
CONTROL_THREAD_NAME = "desktop-control-reader"
DRAIN_THREAD_NAME = "desktop-shutdown-drain"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
STATE_RUNNING = "running"
STATE_DRAINING = "draining"
STATE_STOPPING = "stopping"

# Only GET/HEAD/OPTIONS can still be open once STOPPING is reached (state-changing
# requests are finished by then), so this timeout never cuts off a file operation.
GRACEFUL_TIMEOUT_AFTER_DRAIN = 5
DRAIN_POLL_SECONDS = 0.2


def parse_port(raw: Optional[str]) -> int:
    if raw is None or not str(raw).strip():
        return DEFAULT_PORT
    text = str(raw).strip()
    if not text.isdigit():
        raise ValueError("TASKPILOT_BACKEND_PORT must be a number.")
    port = int(text)
    if not 1024 <= port <= 65535:
        raise ValueError("TASKPILOT_BACKEND_PORT must be between 1024 and 65535.")
    return port


# The desktop backend is always the local one: this computer's files and local SQLite
# databases. Set before the app is imported, so neither an inherited variable nor
# backend/.env (python-dotenv never overrides a variable that is already set) can turn it
# into the cloud service or point it at a remote database. The Electron supervisor sets the
# same values; this is the second line of defence for any way the runner is started.
DESKTOP_PINNED_ENV = {
    "TASKPILOT_RUNTIME_MODE": "desktop",
    "DATABASE_URL": "",
    "TASKPILOT_DB_MIGRATIONS": "auto",
}
CLOUD_ROUTE_PREFIX = "/api/cloud"


def pin_desktop_environment(environ=None) -> List[str]:
    """Forces desktop mode; returns the names whose inherited value was overridden."""
    env = os.environ if environ is None else environ
    changed = [k for k, v in DESKTOP_PINNED_ENV.items() if k in env and env[k] != v]
    env.update(DESKTOP_PINNED_ENV)
    return sorted(changed)


# Paths the cloud service always serves; used to ask each route whether it would answer.
CLOUD_PROBE_PATHS = ("/api/cloud/limits", "/api/cloud/jobs", "/api/cloud/jobs/probe")


def _route_paths(routes, prefix: str = "", depth: int = 0):
    """Every route path, also inside included routers and mounts. Recent FastAPI versions
    keep an included router as one entry (with no path of its own) that holds the
    original router; older versions copy its routes into the app."""
    if depth > 20:
        return
    for route in routes or []:
        path = getattr(route, "path", None)
        if isinstance(path, str) and path:
            yield prefix + path
        inner = getattr(route, "original_router", None)
        if inner is not None:
            context = getattr(route, "include_context", None)
            yield from _route_paths(getattr(inner, "routes", None), prefix + str(getattr(context, "prefix", "") or ""), depth + 1)
        elif getattr(route, "routes", None) and isinstance(path, str):
            yield from _route_paths(route.routes, prefix + path, depth + 1)


def _answers_cloud_path(route) -> bool:
    matches = getattr(route, "matches", None)
    if not callable(matches):
        return False
    for probe in CLOUD_PROBE_PATHS:
        for method in ("GET", "POST"):
            scope = {"type": "http", "path": probe, "method": method, "root_path": "", "headers": [], "query_string": b""}
            try:
                match, _child = matches(scope)
            except Exception:
                continue
            if getattr(match, "value", match):
                return True
    return False


def assert_desktop_app(app) -> None:
    """Refuses to serve an app that exposes the cloud service's routes."""
    routes = getattr(app, "routes", None) or []
    for path in _route_paths(routes):
        if path == CLOUD_ROUTE_PREFIX or path.startswith(CLOUD_ROUTE_PREFIX + "/"):
            raise RuntimeError("The TaskPilot desktop backend must run in desktop mode, not as the cloud service.")
    if any(_answers_cloud_path(route) for route in routes):
        raise RuntimeError("The TaskPilot desktop backend must run in desktop mode, not as the cloud service.")


def parse_app_ref(raw: Optional[str]) -> str:
    ref = (raw or DEFAULT_APP).strip()
    if not _APP_REF_RE.match(ref):
        raise ValueError("TASKPILOT_BACKEND_APP must look like 'module:attribute'.")
    return ref


def classify_job_thread(thread: threading.Thread) -> Optional[str]:
    """Returns the job kind for a running backend job thread, or None."""
    if thread.name in (CONTROL_THREAD_NAME, DRAIN_THREAD_NAME):
        return None
    target = getattr(thread, "_target", None)  # set while the thread is running
    module = getattr(target, "__module__", "") or ""
    if module in JOB_MODULE_KINDS:
        return JOB_MODULE_KINDS[module]
    if thread.name.startswith(JOB_THREAD_PREFIX):
        return "job"
    return None


def active_job_kinds(threads: Optional[Iterable[threading.Thread]] = None) -> List[str]:
    current = threading.current_thread()
    pool = threading.enumerate() if threads is None else threads
    kinds: List[str] = []
    for thread in pool:
        if thread is current or not thread.is_alive():
            continue
        kind = classify_job_thread(thread)
        if kind:
            kinds.append(kind)
    return kinds


def emit(message: dict, stream=None) -> None:
    out = stream or sys.stdout
    out.write(f"{CONTROL_PREFIX} {json.dumps(message, sort_keys=True)}\n")
    out.flush()


def cors_origins_of(app) -> Sequence[str]:
    """Allowed CORS origins configured on the backend app (read-only introspection)."""
    for middleware in getattr(app, "user_middleware", None) or []:
        cls = getattr(middleware, "cls", None)
        if getattr(cls, "__name__", "") == "CORSMiddleware":
            origins = (getattr(middleware, "kwargs", None) or {}).get("allow_origins") or []
            return tuple(str(o) for o in origins if o != "*")
    return ()


class RequestGate:
    """
    ASGI wrapper that counts state-changing requests and implements the drain.

    All state lives under one lock, shared by the event-loop thread (requests) and the
    control/drain threads, so "begin draining" and "admit a request" can never interleave.
    """

    REJECT_BODY = json.dumps(
        {
            "detail": "TaskPilot is closing. Changes are paused until it is started again.",
            "code": "TASKPILOT_SHUTTING_DOWN",
        }
    ).encode("utf-8")

    def __init__(self, app, *, allowed_origins: Sequence[str] = ()) -> None:
        self.app = app
        self._allowed_origins = frozenset(allowed_origins)
        self._lock = threading.Lock()
        self._state = STATE_RUNNING
        self._final = False  # set when stdin closed: the drain can no longer be cancelled
        self._active = 0
        self._admitted_total = 0
        self._rejected_total = 0

    # ── state (thread-safe) ─────────────────────────────────────────────
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "active_requests": self._active,
                "rejected_requests": self._rejected_total,
            }

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def begin_draining(self, *, final: bool = False) -> str:
        with self._lock:
            if final:
                self._final = True
            if self._state == STATE_RUNNING:
                self._state = STATE_DRAINING
            return self._state

    def cancel_draining(self) -> bool:
        with self._lock:
            if self._state == STATE_DRAINING and not self._final:
                self._state = STATE_RUNNING
                return True
            return False

    def try_stop(self, job_probe: Callable[[], List[str]]) -> bool:
        """DRAINING -> STOPPING only when no request is active and no job thread runs.

        The job probe runs under the lock: job threads are only started by requests, and no
        request can be admitted while DRAINING, so the answer cannot change underneath us.
        """
        with self._lock:
            if self._state != STATE_DRAINING or self._active:
                return False
            if job_probe():
                return False
            self._state = STATE_STOPPING
            return True

    def try_admit(self, method: str) -> bool:
        if method.upper() in SAFE_METHODS:
            return True
        with self._lock:
            if self._state != STATE_RUNNING:
                self._rejected_total += 1
                return False
            self._active += 1
            self._admitted_total += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._active -= 1

    # ── ASGI ───────────────────────────────────────────────────────────
    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        method = str(scope.get("method", "GET"))
        if method.upper() in SAFE_METHODS:
            return await self.app(scope, receive, send)
        if not self.try_admit(method):
            return await self._reject(scope, send)

        # Run the request in its own task and shield it: if this task is cancelled
        # (client disconnect, server timeout), the operation still runs to completion and
        # stays counted until it has really finished.
        task = asyncio.ensure_future(self.app(scope, receive, send))
        task.add_done_callback(lambda _t: self.release())
        task.add_done_callback(_consume_exception)
        await asyncio.shield(task)

    async def _reject(self, scope, send):
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(self.REJECT_BODY)).encode("ascii")),
            (b"retry-after", b"5"),
            (b"connection", b"close"),
        ]
        origin = _header(scope, b"origin")
        if origin and origin in self._allowed_origins:
            # Same origins the backend's own CORS policy allows, so the app can show the message.
            headers += [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"access-control-allow-credentials", b"true"),
                (b"vary", b"Origin"),
            ]
        await send({"type": "http.response.start", "status": 503, "headers": headers})
        await send({"type": "http.response.body", "body": self.REJECT_BODY})


def _header(scope, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            try:
                return value.decode("latin-1")
            except Exception:
                return None
    return None


def _consume_exception(task: "asyncio.Future") -> None:
    # The awaiting side re-raises it; this only avoids "exception never retrieved" noise
    # when the awaiting side was cancelled.
    if not task.cancelled():
        task.exception()


class Controller:
    """Handles control commands; never touches files or databases."""

    def __init__(
        self,
        server,
        gate: RequestGate,
        *,
        job_probe: Callable[[], List[str]] = active_job_kinds,
        emitter: Callable[[dict], None] = emit,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = DRAIN_POLL_SECONDS,
    ) -> None:
        self._server = server
        self._gate = gate
        self._job_probe = job_probe
        self._emit = emitter
        self._sleep = sleep
        self._poll = poll_seconds
        self._drain_lock = threading.Lock()
        self._drain_thread: Optional[threading.Thread] = None

    def _activity(self) -> dict:
        snap = self._gate.snapshot()
        kinds = self._job_probe()
        return {
            "state": snap["state"],
            "draining": snap["state"] != STATE_RUNNING,
            "active_requests": snap["active_requests"],
            "active_jobs": len(kinds),
            "kinds": sorted(set(kinds)),
        }

    def status(self, request_id: str = "") -> dict:
        reply = {"type": "status", "id": request_id, **self._activity()}
        self._emit(reply)
        return reply

    def begin_shutdown(self, reason: str, *, final: bool = False) -> None:
        state = self._gate.begin_draining(final=final)
        self._emit({"type": "draining", "reason": reason, "state": state})
        self._ensure_drain_thread()

    def _ensure_drain_thread(self) -> None:
        # The drain thread clears _drain_thread under the same lock when it ends, so a new
        # shutdown can never be lost to a thread that is just finishing after a cancel.
        with self._drain_lock:
            if self._drain_thread is not None:
                return
            self._drain_thread = threading.Thread(target=self.drain, name=DRAIN_THREAD_NAME, daemon=True)
            self._drain_thread.start()

    def drain(self) -> bool:
        """Waits until idle, then tells the HTTP server to stop. False if the drain was cancelled."""
        announced = None
        while True:
            with self._drain_lock:
                if self._gate.state == STATE_RUNNING:
                    self._drain_thread = None
                    return False  # cancel_shutdown
            if self._gate.try_stop(self._job_probe):
                self._emit({"type": "stopping"})
                self._server.should_exit = True
                return True
            activity = self._activity()
            key = (activity["active_requests"], activity["active_jobs"])
            if key != announced:
                announced = key
                self._emit({"type": "waiting_for_work", **activity})
            self._sleep(self._poll)

    def handle_line(self, line: str) -> None:
        command, _, request_id = line.strip().partition(" ")
        request_id = request_id.strip()[:64]
        if command == "status":
            self.status(request_id)
        elif command == "shutdown":
            self._gate.begin_draining()  # atomic: no state-changing request is admitted after this
            self._emit({"type": "shutdown_ack", "id": request_id, **self._activity()})
            self._ensure_drain_thread()
        elif command == "cancel_shutdown":
            ok = self._gate.cancel_draining()
            self._emit({"type": "cancel_shutdown", "id": request_id, "ok": ok, **self._activity()})
        elif command:
            self._emit({"type": "error", "id": request_id, "error": "unknown command"})

    def run_reader(self, stream=None) -> None:
        source = stream or sys.stdin
        for line in source:
            self.handle_line(line)
        # stdin closed: the Electron app is gone. Drain (cannot be cancelled), then stop.
        self.begin_shutdown("stdin_closed", final=True)


def take_control_stdin():
    """Returns a private stream for the control channel and detaches the process's stdin.

    Windows serialises synchronous I/O on one file object: while the control thread is
    blocked reading the stdin pipe, any other thread that touches the same handle (for
    example a native library probing the standard handles while its DLL loads, as numpy
    does when the converter first imports it) blocks until Electron writes the next line,
    which hangs that request. So the control thread reads from a duplicate of the pipe, and
    fd 0 / the process's standard input handle are pointed at NUL for everybody else.
    Elsewhere (or if anything fails) the plain stdin is used, as before.
    """
    if os.name != "nt":
        return sys.stdin
    try:
        import ctypes
        import msvcrt

        control = os.fdopen(os.dup(sys.stdin.fileno()), "r", encoding="utf-8", errors="replace")
        null_fd = os.open(os.devnull, os.O_RDONLY)
        try:
            os.dup2(null_fd, 0)
        finally:
            os.close(null_fd)
        std_input_handle = ctypes.c_ulong(-10 & 0xFFFFFFFF)  # STD_INPUT_HANDLE
        ctypes.windll.kernel32.SetStdHandle(std_input_handle, ctypes.c_void_p(msvcrt.get_osfhandle(0)))
        return control
    except (OSError, ValueError, AttributeError):
        return sys.stdin


def wait_for_jobs(
    job_probe: Callable[[], List[str]] = active_job_kinds,
    *,
    sleep: Callable[[float], None] = time.sleep,
    emitter: Callable[[dict], None] = emit,
    interval: float = 1.0,
) -> None:
    """Blocks until no backend job thread is running (never abandons a running job)."""
    announced = None
    while True:
        kinds = job_probe()
        if not kinds:
            return
        if announced != len(kinds):
            announced = len(kinds)
            emitter({"type": "waiting_for_jobs", "active_jobs": len(kinds), "kinds": sorted(set(kinds))})
        sleep(interval)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass

    port = parse_port(os.environ.get("TASKPILOT_BACKEND_PORT"))
    overridden = pin_desktop_environment()
    if overridden:
        # Names only, never values (DATABASE_URL may hold a password).
        print(f"desktop backend: ignored non-desktop settings: {', '.join(overridden)}", file=sys.stderr)
    if getattr(sys, "frozen", False):
        # Phase 4 Step 6: the installed backend (PyInstaller) always serves the bundled
        # main:app and imports only bundled code: no app override, nothing from the working
        # directory.
        app_ref = DEFAULT_APP
    else:
        app_ref = parse_app_ref(os.environ.get("TASKPILOT_BACKEND_APP"))
        backend_dir = os.getcwd()
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

    import uvicorn  # imported after sys.path is set up
    from uvicorn.importer import import_from_string

    app = import_from_string(app_ref)
    assert_desktop_app(app)
    gate = RequestGate(app, allowed_origins=cors_origins_of(app))
    config = uvicorn.Config(
        gate,
        host=HOST,
        port=port,
        reload=False,
        workers=1,
        log_level="info",
        timeout_graceful_shutdown=GRACEFUL_TIMEOUT_AFTER_DRAIN,
    )
    # uvicorn.Config has configured its loggers by now: strip query strings from access
    # log lines so one-time values (OAuth codes, states, onboarding tokens) never reach
    # the backend log file.
    install_access_log_redaction()
    server = uvicorn.Server(config)
    controller = Controller(server, gate)
    control_stream = take_control_stdin()
    threading.Thread(
        target=controller.run_reader, args=(control_stream,), name=CONTROL_THREAD_NAME, daemon=True
    ).start()

    emit({"type": "starting", "host": HOST, "port": port})
    server.run()
    # Defensive: the drain already waited for jobs, but the server can also stop for other
    # reasons (e.g. a console interrupt). Never exit while a job thread is alive.
    wait_for_jobs()
    emit({"type": "exited"})
    return 0


class QueryStringRedactionFilter(logging.Filter):
    """Removes the query string from uvicorn access-log records.

    uvicorn.access records carry args (client_addr, method, full_path, http_version,
    status_code); full_path includes the query string. Only that argument is rewritten;
    the record is never dropped.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            path = args[2].split("?", 1)[0]
            record.args = args[:2] + (f"{path}?[redacted]",) + args[3:]
        return True


def install_access_log_redaction() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, QueryStringRedactionFilter) for f in access.filters):
        access.addFilter(QueryStringRedactionFilter())


if __name__ == "__main__":
    sys.exit(main())
