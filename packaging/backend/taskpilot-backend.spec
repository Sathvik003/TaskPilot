# -*- mode: python ; coding: utf-8 -*-
"""
TaskPilot desktop backend — PyInstaller one-folder build (Phase 4 Step 6).

Built by packaging/build-desktop.mjs with a dedicated build virtualenv (never backend/venv):
    python -I -m PyInstaller --noconfirm --clean --distpath <out> --workpath <work> taskpilot-backend.spec

Output: <out>/taskpilot-backend/taskpilot-backend.exe (+ _internal/). Electron starts it with
the backend runner built in (frontend/electron/python/run_backend.py) and no arguments.

What goes in: the backend packages (auth, local_data, organizer, conversion, cloud), main,
db_migrations, optimizer_service, security_headers, the SQL migrations, and their
dependencies (uvicorn, FastAPI, PyJWT, cryptography, ...).
What never goes in (checked at the end; the build fails otherwise): .env files, private keys
and certificates (.pem/.key/.p12/.pfx), databases (.db/.sqlite*), backups, test modules,
the backend venv, and any key or JWKS cache.
"""
import os
import re

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))  # noqa: F821 (SPEC is set by PyInstaller)
REPO = os.path.abspath(os.path.join(SPEC_DIR, "..", ".."))
BACKEND = os.path.join(REPO, "backend")
RUNNER = os.path.join(REPO, "frontend", "electron", "python", "run_backend.py")

TEST_MODULE = re.compile(r"(^|\.)(test_[^.]*|tests?|conftest)($|\.)")


def _backend_modules(package):
    return [m for m in collect_submodules(package) if not TEST_MODULE.search(m)]


hiddenimports = [
    # run_backend imports the app dynamically ("main:app"), so PyInstaller cannot see it.
    "main",
    "db_migrations",
    "optimizer_service",
    "security_headers",
    # Explicitly required by the verify-only desktop backend.
    "auth.desktop_verify",
    "jwt",
    "jwt.algorithms",
    "cryptography.hazmat.primitives.asymmetric.ed25519",
    "cryptography.hazmat.primitives.serialization",
]
for package in ("auth", "local_data", "organizer", "conversion", "cloud"):
    hiddenimports += _backend_modules(package)
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("jwt")

datas = [
    (os.path.join(BACKEND, "auth", "migrations", "*.sql"), os.path.join("auth", "migrations")),
    (os.path.join(BACKEND, "cloud", "migrations", "*.sql"), os.path.join("cloud", "migrations")),
]

a = Analysis(  # noqa: F821
    [RUNNER],
    pathex=[BACKEND],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "_tkinter", "pytest", "IPython", "matplotlib", "test", "lib2to3", "pydoc_data"],
    noarchive=False,
    optimize=0,
)

# ── Exclusion guard ─────────────────────────────────────────────────────────
FORBIDDEN_FILE = re.compile(
    r"(^|[\\/])(\.env(\..*)?|.*\.(pem|key|p12|pfx|db|db-wal|db-shm|db-journal|sqlite|sqlite3|sqlite-wal|sqlite3-wal)"
    r"|remote_jwks_cache\.json|jwt_dev.*|.*dev_signing.*)$",
    re.IGNORECASE,
)
FORBIDDEN_DIR = re.compile(r"(^|[\\/])(backups|venv|\.venv|taskpilot_backups)([\\/]|$)", re.IGNORECASE)


def _is_ours(name):
    root = name.split(".")[0]
    return root.startswith("test_") or root in ("auth", "local_data", "organizer", "conversion", "cloud", "tests")


def _is_test_module(name):
    """TaskPilot's own test modules (third-party packages keep their internal modules)."""
    return _is_ours(name) and bool(TEST_MODULE.search(name))


a.pure = [entry for entry in a.pure if not _is_test_module(entry[0])]
a.datas = [entry for entry in a.datas if not (FORBIDDEN_FILE.search(entry[0]) or FORBIDDEN_DIR.search(entry[0]))]

leaked = [e[0] for e in a.datas + a.binaries if FORBIDDEN_FILE.search(e[0]) or FORBIDDEN_DIR.search(e[0])]
leaked += [e[0] for e in a.pure if _is_test_module(e[0])]
if leaked:
    raise SystemExit(f"Refusing to bundle forbidden files: {leaked[:10]}")

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    # -u (unbuffered stdout/stderr): the supervisor reads the control channel line by line.
    [("u", None, "OPTION")],
    exclude_binaries=True,
    name="taskpilot-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # stdio pipes for the control channel; Electron starts it hidden
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="taskpilot-backend",
)
