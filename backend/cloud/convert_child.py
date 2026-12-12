"""
Phase 4 — child process for one sandboxed cloud conversion (see cloud/sandbox.py).

Started as `python -I convert_child.py <request.json>` with a minimal environment. On
Linux it first limits its own resources (inherited by LibreOffice), then runs the same
conversion functions the desktop converter uses and writes a small JSON result file.
Uploaded files are read as data only; nothing from them is executed.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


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


def _write(result_path: str, payload: dict) -> None:
    tmp = result_path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, result_path)


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result_path = request["result_path"]
    try:
        _apply_limits()
        sys.path.insert(0, str(BACKEND_DIR))  # -I does not add the script folder
        from conversion.conversion_service import _convert_merge_pdf, _convert_pdf_single, _convert_single_item
        from conversion.conversion_validators import validate_conversion_source_file

        out_dir = request["out_dir"]
        reserved = set(request.get("reserved") or [])
        warnings: list = []
        if request["op"] == "merge":
            sources = [validate_conversion_source_file(s) for s in request["sources"]]
            output = _convert_merge_pdf(sources, out_dir, reserved)
        elif request["op"] == "item":
            src = validate_conversion_source_file(request["source"])
            target = request["target"]
            if request["source_format"] == "PDF" and target == "DOCX":
                output = _convert_pdf_single(src, target, out_dir, reserved,
                                             conversion_mode=request.get("mode") or "editable", warnings_out=warnings)
            else:
                output = _convert_single_item(src, request["source_format"], target, out_dir, reserved)
        else:
            raise ValueError("unknown operation")
        _write(result_path, {"ok": True, "output": str(output), "warnings": [str(w) for w in warnings]})
        return 0
    except BaseException as exc:  # noqa: BLE001 - report the class only, never paths or contents
        try:
            _write(result_path, {"ok": False, "error": exc.__class__.__name__})
        except OSError:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
