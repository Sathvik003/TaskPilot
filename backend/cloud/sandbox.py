"""
Phase 4 — isolated conversion runner for cloud jobs.

Every conversion (one uploaded file, or one PDF merge) runs in a separate Python child
process (cloud/convert_child.py):

- started with a minimal environment: no DATABASE_URL, keys, API tokens or other secrets;
- working directory, HOME and TMPDIR inside the job's own `work/` folder;
- LibreOffice gets a throw-away profile per job with macros disabled and untrusted
  external links blocked (TASKPILOT_LO_PROFILE_DIR);
- wall-clock timeout; on timeout the whole process group (including LibreOffice) is killed;
- on Linux the child also applies resource limits to itself before converting (address
  space, CPU time, largest file it may write, open files, no core dumps); they are
  inherited by LibreOffice;
- uploaded files are only ever passed as data to the converters; nothing is executed.

Not provided here (needs infrastructure outside one container): per-process network
isolation, a separate user per job, seccomp/gVisor style syscall filtering. See the
Phase 4 report.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_DIR = Path(__file__).resolve().parent.parent
CHILD_SCRIPT = Path(__file__).resolve().parent / "convert_child.py"

_LO_PROFILE_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""

# Environment variables passed through to the child (everything else is dropped).
_PASS_ENV = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "FONTCONFIG_PATH", "FONTCONFIG_FILE")

# Thread-count settings forced to 1 in the child (see child_environment).
_SINGLE_THREAD_ENV = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS", "OPENCV_FOR_THREADS_NUM",
)


class SandboxError(Exception):
    """The conversion did not produce a usable output (message is safe to log).

    kind:        failure category (convert_child.KIND_*: timeout, memory, too_large,
                 protected, unsupported, failed) used to pick the user's message;
    error_class: the child's exception class name, for logs only;
    returncode:  the child's exit status (negative: killed by that signal), for logs only.
    """

    def __init__(self, message: str, *, kind: str = "failed", error_class: Optional[str] = None,
                 returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.error_class = error_class
        self.returncode = returncode


def _kind_for_exit(returncode: Optional[int]) -> str:
    """Category of a child that ended without writing a result. On Linux a negative code
    is the signal that killed it: SIGKILL is the kernel's out-of-memory killer (our own
    timeout kill is reported separately), SIGXCPU the CPU-time limit, SIGXFSZ the
    largest-output limit, SIGSEGV/SIGABRT/SIGBUS usually a failed allocation under the
    address-space limit."""
    if returncode is None or returncode >= 0 or os.name != "posix":
        return "failed"
    sig = -returncode
    if sig == getattr(signal, "SIGXCPU", -1):
        return "timeout"
    if sig == getattr(signal, "SIGXFSZ", -1):
        return "too_large"
    if sig in (getattr(signal, "SIGKILL", -1), getattr(signal, "SIGSEGV", -1),
               getattr(signal, "SIGABRT", -1), getattr(signal, "SIGBUS", -1)):
        return "memory"
    return "failed"


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int((os.getenv(name) or "").strip() or default))
    except ValueError:
        return default


@dataclass(frozen=True)
class SandboxLimits:
    timeout_seconds: int = 180
    max_memory_mb: int = 3072
    max_output_mb: int = 1024
    max_open_files: int = 512

    @classmethod
    def from_env(cls) -> "SandboxLimits":
        return cls(
            timeout_seconds=_int_env("TASKPILOT_CONVERT_TIMEOUT_SECONDS", 180),
            max_memory_mb=_int_env("TASKPILOT_CONVERT_MAX_MEMORY_MB", 3072),
            max_output_mb=_int_env("TASKPILOT_CONVERT_MAX_OUTPUT_MB", 1024),
            max_open_files=_int_env("TASKPILOT_CONVERT_MAX_OPEN_FILES", 512),
        )


def prepare_work_dir(work_dir: Path) -> Dict[str, Path]:
    """home/, tmp/ and the LibreOffice profile (macros disabled) below work_dir."""
    dirs = {name: work_dir / name for name in ("home", "tmp", "lo-profile")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    user_dir = dirs["lo-profile"] / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    xcu = user_dir / "registrymodifications.xcu"
    if not xcu.exists():
        xcu.write_text(_LO_PROFILE_XCU, encoding="utf-8")
    return dirs


def child_environment(dirs: Dict[str, Path], limits: SandboxLimits) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _PASS_ENV if k in os.environ}
    home, tmp = str(dirs["home"]), str(dirs["tmp"])
    env.update({
        "HOME": home,
        "USERPROFILE": home,
        "TMPDIR": tmp,
        "TMP": tmp,
        "TEMP": tmp,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "TASKPILOT_LO_PROFILE_DIR": str(dirs["lo-profile"]),
        "TASKPILOT_SANDBOX_MAX_MEMORY_MB": str(limits.max_memory_mb),
        "TASKPILOT_SANDBOX_MAX_OUTPUT_MB": str(limits.max_output_mb),
        "TASKPILOT_SANDBOX_MAX_OPEN_FILES": str(limits.max_open_files),
        "TASKPILOT_SANDBOX_CPU_SECONDS": str(limits.timeout_seconds + 5),
    })
    # Native libraries (OpenBLAS/OpenMP, OpenCV, numexpr) size their thread
    # pools from the host CPU count and reserve address space per thread. On a
    # small container that still reports many CPUs this exhausts the RLIMIT_AS
    # cap before any real work is done (measured: PDF->DOCX failed at 3 GB but
    # needs ~210 MB with one thread). One conversion runs one thread.
    env.update({name: "1" for name in _SINGLE_THREAD_ENV})
    env.setdefault("LANG", "C.UTF-8")
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False, timeout=15)
    except (ProcessLookupError, OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_conversion(request: Dict[str, Any], *, work_dir: Path, limits: Optional[SandboxLimits] = None) -> Dict[str, Any]:
    """Runs one conversion request in a child process; returns
    {"output": first_path, "outputs": [every path, in page order], "warnings": [...],
     "quality": PDF -> DOCX quality report or None}.

    request: {"op": "item", "source": path, "source_format": "PNG", "target": "JPG",
              "mode": None, "out_dir": path, "reserved": [...]}
          or {"op": "merge", "sources": [paths], "out_dir": path, "reserved": [...]}
    """
    limits = limits or SandboxLimits.from_env()
    dirs = prepare_work_dir(work_dir)
    run_id = uuid.uuid4().hex
    request_path = dirs["tmp"] / f"request-{run_id}.json"
    result_path = dirs["tmp"] / f"result-{run_id}.json"
    request_path.write_text(json.dumps({**request, "result_path": str(result_path)}), encoding="utf-8")

    popen_kwargs: Dict[str, Any] = {}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    else:
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = subprocess.Popen(
        [sys.executable, "-I", str(CHILD_SCRIPT), str(request_path)],
        cwd=str(work_dir),
        env=child_environment(dirs, limits),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **popen_kwargs,
    )
    try:
        proc.wait(timeout=limits.timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.wait(timeout=30)
        result_path.unlink(missing_ok=True)
        raise SandboxError("conversion timed out", kind="timeout", returncode=proc.returncode) from None
    finally:
        request_path.unlink(missing_ok=True)

    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SandboxError(f"conversion process ended without a result (exit {proc.returncode})",
                           kind=_kind_for_exit(proc.returncode), returncode=proc.returncode) from None
    finally:
        result_path.unlink(missing_ok=True)
    if not result.get("ok"):
        error_class = str(result.get("error") or "error")[:80]
        kind = result.get("kind") if result.get("kind") in _KINDS else "failed"
        raise SandboxError(f"conversion failed ({error_class})", kind=kind, error_class=error_class,
                           returncode=proc.returncode)
    output = result.get("output")
    if not isinstance(output, str) or not output:
        raise SandboxError("conversion returned no output", returncode=proc.returncode)
    outputs = [p for p in result.get("outputs") or [] if isinstance(p, str) and p] or [output]
    warnings: List[str] = [w for w in result.get("warnings", []) if isinstance(w, str)]
    quality = result.get("quality") if isinstance(result.get("quality"), dict) else None
    return {"output": output, "outputs": outputs, "warnings": warnings, "quality": quality}


_KINDS = ("timeout", "memory", "too_large", "protected", "unsupported", "failed")
