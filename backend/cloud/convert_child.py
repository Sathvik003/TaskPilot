"""
Phase 4 — child process for one sandboxed cloud conversion (see cloud/sandbox.py).

Started as `python -I convert_child.py <request.json>` with a minimal environment. On
Linux it first limits its own resources (inherited by LibreOffice), then runs the same
conversion functions the desktop converter uses and writes a small JSON result file.
Uploaded files are read as data only; nothing from them is executed.

Result file: {"ok": true, "output": first_path, "outputs": [every path], "warnings": [...],
"quality": PDF -> DOCX quality report or null}
          or {"ok": false, "error": exception class name, "kind": failure category}
Never a message, a path or file contents: exception text can quote either.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Failure categories understood by cloud/service.py (anything else is "failed").
KIND_TIMEOUT = "timeout"
KIND_MEMORY = "memory"
KIND_TOO_LARGE = "too_large"
KIND_PROTECTED = "protected"
KIND_UNSUPPORTED = "unsupported"
KIND_FAILED = "failed"


def _apply_limits() -> None:
    if os.name != "posix":
        return
    import resource

    def lim(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name) or default)
        except ValueError:
            return default

    mb = 1024 * 1024
    limits = (
        (resource.RLIMIT_AS, lim("TASKPILOT_SANDBOX_MAX_MEMORY_MB", 3072) * mb),
        (resource.RLIMIT_CPU, lim("TASKPILOT_SANDBOX_CPU_SECONDS", 185)),
        (resource.RLIMIT_FSIZE, lim("TASKPILOT_SANDBOX_MAX_OUTPUT_MB", 1024) * mb),
        (resource.RLIMIT_NOFILE, lim("TASKPILOT_SANDBOX_MAX_OPEN_FILES", 512)),
        (resource.RLIMIT_CORE, 0),
    )
    for which, value in limits:
        soft, hard = resource.getrlimit(which)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(which, (value, value if hard == resource.RLIM_INFINITY else hard))
    _prefer_sacrificing_this_process()


def _prefer_sacrificing_this_process() -> None:
    """Small containers (512 MB): RLIMIT_AS bounds address space, not real memory, so a
    large file can still exhaust the container. Make the conversion (and LibreOffice,
    which inherits this) the kernel's first choice when memory runs out, so the API
    process survives and reports the failure; and give it a lower CPU priority so status
    requests stay responsive while it runs. Raising one's own OOM score and niceness needs
    no privileges. Best effort: either may be unavailable."""
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as fh:
            fh.write("1000")
    except OSError:
        pass
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass


def classify_failure(exc: BaseException) -> str:
    """A coarse, safe category for a failed conversion (used for the user's message)."""
    if isinstance(exc, MemoryError):
        return KIND_MEMORY
    if isinstance(exc, subprocess.TimeoutExpired):
        return KIND_TIMEOUT
    if isinstance(exc, OSError) and exc.errno in (errno.EFBIG, errno.ENOSPC):
        return KIND_TOO_LARGE
    text = str(exc).lower()
    if "password" in text or "encrypted" in text:
        return KIND_PROTECTED
    if "cannot allocate memory" in text or "out of memory" in text or "bad_alloc" in text:
        return KIND_MEMORY
    if text.startswith("unsupported") or "not supported" in text or "is required for this conversion" in text:
        return KIND_UNSUPPORTED
    return KIND_FAILED


def _write(result_path: str, payload: dict) -> None:
    tmp = result_path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, result_path)


def _discard(paths: list) -> None:
    """Removes the outputs of a conversion that did not finish (no half-converted sets)."""
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def _public_quality(quality):
    """The quality report without anything path-like (the result crosses the sandbox boundary)."""
    if not isinstance(quality, dict):
        return None
    keep = ("grade", "label", "score", "summary", "engine", "strategy", "pdf_pages", "estimated_docx_pages",
            "text_coverage", "reading_order", "warnings")
    return {k: quality[k] for k in keep if k in quality}


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result_path = request["result_path"]
    produced: list = []
    try:
        _apply_limits()
        sys.path.insert(0, str(BACKEND_DIR))  # -I does not add the script folder
        from conversion.conversion_service import _convert_merge_pdf, _convert_pdf_single, _convert_single_item
        from conversion.conversion_validators import validate_conversion_source_file

        out_dir = request["out_dir"]
        reserved = set(request.get("reserved") or [])
        warnings: list = []
        report: dict = {}
        if request["op"] == "merge":
            sources = [validate_conversion_source_file(s) for s in request["sources"]]
            output = _convert_merge_pdf(sources, out_dir, reserved)
        elif request["op"] == "item":
            src = validate_conversion_source_file(request["source"])
            target = request["target"]
            if request["source_format"] == "PDF" and target == "DOCX":
                # The editable DOCX first, then any exact-layout companion copy.
                output = _convert_pdf_single(src, target, out_dir, reserved,
                                             conversion_mode=request.get("mode") or "editable", warnings_out=warnings,
                                             outputs_out=produced, report_out=report)
            else:
                # Multi-page PDF -> images and PPTX -> PNG write one file per page/slide.
                output = _convert_single_item(src, request["source_format"], target, out_dir, reserved,
                                              outputs_out=produced)
        else:
            raise ValueError("unknown operation")
        outputs = [str(p) for p in produced] or [str(output)]
        if str(output) not in outputs:
            outputs.insert(0, str(output))
        _write(result_path, {"ok": True, "output": str(output), "outputs": outputs,
                             "warnings": [str(w) for w in warnings], "quality": _public_quality(report.get("quality"))})
        return 0
    except BaseException as exc:  # noqa: BLE001 - report the class and category only, never paths or contents
        _discard(produced)
        try:
            _write(result_path, {"ok": False, "error": exc.__class__.__name__, "kind": classify_failure(exc)})
        except OSError:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
