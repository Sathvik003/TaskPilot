"""
Owner-only, atomic storage for the development Ed25519 signing key (Phase 1D-2).

Windows ignores the POSIX mode passed to os.open, so a file created there simply
inherits the folder's permissions (which can include other local accounts or groups).
This module therefore:

- creates new key files with an explicit, *protected* DACL that grants access only to
  the current Windows user (no inherited entries), set atomically at creation time;
- checks existing key files and, when they are owned by the current user but carry
  broader permissions, replaces only their permissions (never their contents) with the
  same owner-only DACL, then re-reads and verifies the result;
- publishes a new key with a no-replace rename, so a key file is either absent or
  complete and an existing key is never overwritten (safe for concurrent startups).

On other systems the equivalent is mode 0600 and os.link for the no-replace publish.
Nothing here ever reads, logs or returns key material.
"""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path
from typing import BinaryIO, Optional

IS_WINDOWS = os.name == "nt"


class KeyFilePermissionError(RuntimeError):
    """The key file's permissions are not (and could not be made) owner-only."""


def _recovery_text(path: Path) -> str:
    return (
        f"Recovery: make sure TaskPilot runs as the Windows user who owns {path}, or move that file "
        "out of the folder (do not delete it if you may still need it) so a new development key is "
        "created with owner-only permissions. Desktop sign-ins made with the old key then need to "
        "sign in again. The key contents were not changed."
    )


# ── Windows security API (ctypes) ────────────────────────────────────────────
if IS_WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _TOKEN_QUERY = 0x0008
    _TOKEN_USER_CLASS = 1
    _SE_FILE_OBJECT = 1
    _OWNER_SECURITY_INFORMATION = 0x00000001
    _DACL_SECURITY_INFORMATION = 0x00000004
    _PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
    _SDDL_REVISION_1 = 1
    _GENERIC_WRITE = 0x40000000
    _CREATE_NEW = 1
    _FILE_ATTRIBUTE_NORMAL = 0x80
    _ERROR_FILE_EXISTS = 80
    _ERROR_ALREADY_EXISTS = 183
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG),
    ]
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.ULONG),
    ]
    _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
    ]
    _advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID,
    ]
    _advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.GetSecurityDescriptorDacl.argtypes = [
        wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.BOOL),
    ]
    _advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL

    def _win_error(what: str) -> OSError:
        code = ctypes.get_last_error()
        return OSError(code, f"{what} failed (Windows error {code})")

    def current_user_sid() -> str:
        """String SID of the user this process runs as (e.g. S-1-5-21-...)."""
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            raise _win_error("OpenProcessToken")
        try:
            size = wintypes.DWORD(0)
            _advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not _advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, buf, size, ctypes.byref(size)):
                raise _win_error("GetTokenInformation")
            psid = ctypes.cast(buf, ctypes.POINTER(wintypes.LPVOID))[0]  # TOKEN_USER.User.Sid
            text = wintypes.LPWSTR()
            if not _advapi32.ConvertSidToStringSidW(psid, ctypes.byref(text)):
                raise _win_error("ConvertSidToStringSidW")
            try:
                return str(text.value)
            finally:
                _kernel32.LocalFree(ctypes.cast(text, wintypes.LPVOID))
        finally:
            _kernel32.CloseHandle(token)

    def _owner_only_sddl(sid: str) -> str:
        # D: DACL, P: protected (no inheritance), one ACE: allow full access to this user.
        return f"D:P(A;;FA;;;{sid})"

    def _security_descriptor(sddl: str) -> wintypes.LPVOID:
        psd = wintypes.LPVOID()
        if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, _SDDL_REVISION_1, ctypes.byref(psd), None
        ):
            raise _win_error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
        return psd

    def _read_sddl(path: Path, info: int) -> str:
        psd = wintypes.LPVOID()
        rc = _advapi32.GetNamedSecurityInfoW(str(path), _SE_FILE_OBJECT, info, None, None, None, None, ctypes.byref(psd))
        if rc != 0:
            raise OSError(rc, f"GetNamedSecurityInfoW failed (Windows error {rc})")
        try:
            text = wintypes.LPWSTR()
            if not _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                psd, _SDDL_REVISION_1, info, ctypes.byref(text), None
            ):
                raise _win_error("ConvertSecurityDescriptorToStringSecurityDescriptorW")
            try:
                return str(text.value)
            finally:
                _kernel32.LocalFree(ctypes.cast(text, wintypes.LPVOID))
        finally:
            _kernel32.LocalFree(psd)

    def file_owner_sid(path: Path) -> str:
        sddl = _read_sddl(path, _OWNER_SECURITY_INFORMATION)
        return sddl[2:] if sddl.startswith("O:") else sddl

    def file_dacl_sddl(path: Path) -> str:
        return _read_sddl(path, _DACL_SECURITY_INFORMATION)

    def _apply_owner_only_dacl(path: Path, sid: str) -> None:
        psd = _security_descriptor(_owner_only_sddl(sid))
        try:
            present, defaulted = wintypes.BOOL(), wintypes.BOOL()
            pdacl = wintypes.LPVOID()
            if not _advapi32.GetSecurityDescriptorDacl(psd, ctypes.byref(present), ctypes.byref(pdacl), ctypes.byref(defaulted)):
                raise _win_error("GetSecurityDescriptorDacl")
            rc = _advapi32.SetNamedSecurityInfoW(
                ctypes.create_unicode_buffer(str(path)),
                _SE_FILE_OBJECT,
                _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                None, None, pdacl, None,
            )
            if rc != 0:
                raise OSError(rc, f"SetNamedSecurityInfoW failed (Windows error {rc})")
        finally:
            _kernel32.LocalFree(psd)

    def _create_owner_only_exclusive(path: Path) -> BinaryIO:
        psd = _security_descriptor(_owner_only_sddl(current_user_sid()))
        try:
            sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), psd, False)
            handle = _kernel32.CreateFileW(
                str(path), _GENERIC_WRITE, 0, ctypes.byref(sa), _CREATE_NEW, _FILE_ATTRIBUTE_NORMAL, None
            )
            if handle == _INVALID_HANDLE_VALUE or handle is None:
                code = ctypes.get_last_error()
                if code in (_ERROR_FILE_EXISTS, _ERROR_ALREADY_EXISTS):
                    raise FileExistsError(str(path))
                raise OSError(code, f"CreateFileW failed (Windows error {code})")
        finally:
            _kernel32.LocalFree(psd)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except Exception:
            _kernel32.CloseHandle(handle)
            raise
        return os.fdopen(fd, "wb")


def dacl_is_owner_only(dacl_sddl: str, sid: str) -> bool:
    """True when the DACL is protected (no inheritance) and every entry is an allow entry
    for exactly `sid`. Any inherited, deny/other-type or other-principal entry fails."""
    match = re.fullmatch(r"D:([A-Z]*)((?:\([^()]*\))+)", dacl_sddl or "")
    if not match or "P" not in match.group(1):
        return False
    for ace in re.findall(r"\(([^()]*)\)", match.group(2)):
        parts = ace.split(";")
        if len(parts) < 6 or parts[0] != "A" or "ID" in parts[1] or parts[5] != sid:
            return False
    return True


def is_owner_only(path: Path) -> bool:
    if IS_WINDOWS:
        return dacl_is_owner_only(file_dacl_sddl(path), current_user_sid())
    return (os.stat(path).st_mode & 0o077) == 0


def ensure_owner_only(path: Path) -> None:
    """Makes an existing key file owner-only, changing permissions only (never contents).

    Refuses (KeyFilePermissionError) when the file belongs to another user or when the
    permissions cannot be applied and verified; it never silently continues with broader
    permissions.
    """
    path = Path(path)
    try:
        if IS_WINDOWS:
            sid = current_user_sid()
            owner = file_owner_sid(path)
            if owner != sid:
                raise KeyFilePermissionError(
                    "The development signing key file is owned by a different Windows account, so "
                    "TaskPilot will not use or change it. " + _recovery_text(path)
                )
            if not dacl_is_owner_only(file_dacl_sddl(path), sid):
                _apply_owner_only_dacl(path, sid)
        else:
            st = os.stat(path)
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise KeyFilePermissionError(
                    "The development signing key file is owned by a different user. " + _recovery_text(path)
                )
            if st.st_mode & 0o077:
                os.chmod(path, 0o600)
        ok = is_owner_only(path)
    except KeyFilePermissionError:
        raise
    except OSError as exc:
        raise KeyFilePermissionError(
            "TaskPilot could not restrict the development signing key file to your account "
            f"({exc.__class__.__name__}). " + _recovery_text(path)
        ) from None
    if not ok:
        raise KeyFilePermissionError(
            "The development signing key file still allows access by other accounts after "
            "TaskPilot tried to restrict it. " + _recovery_text(path)
        )


def create_private_temp(directory: Path, stem: str) -> tuple[Path, BinaryIO]:
    """Creates a new, empty, owner-only temporary file next to the key (never reused)."""
    directory = Path(directory)
    for _ in range(8):
        tmp = directory / f".{stem}.{secrets.token_hex(8)}.tmp"
        try:
            if IS_WINDOWS:
                return tmp, _create_owner_only_exclusive(tmp)
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            return tmp, os.fdopen(fd, "wb")
        except FileExistsError:
            continue
    raise RuntimeError("Could not create a temporary file for the development signing key.")


def publish_no_replace(tmp: Path, target: Path) -> bool:
    """Atomically gives the complete temp file the final name, unless `target` already
    exists. Returns True when published, False when another process published first
    (the temp file is then removed). Never overwrites an existing key."""
    try:
        if IS_WINDOWS:
            os.rename(tmp, target)  # MoveFileEx without REPLACE_EXISTING: fails if target exists
        else:
            os.link(tmp, target)  # atomic, fails if target exists
            os.unlink(tmp)
        return True
    except FileExistsError:
        remove_quietly(tmp)
        return False


def remove_quietly(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass
