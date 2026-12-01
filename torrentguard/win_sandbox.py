"""Native Windows process sandbox using an AppContainer.

The Linux build uses bubblewrap.  Windows has a different primitive: an
AppContainer token has no access to the user's profile unless an ACL grants it,
and can be given only the internetClient/privateNetworkClientServer
capabilities.  This module creates that profile, grants read/write access to
the exact paths a job needs, and launches the child inside a kill-on-close Job
Object.

Only used on Windows; callers should treat `available()` as a capability test.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes

PROFILE = "TorrentGuard.Sandbox"
DISPLAY = "TorrentGuard sandbox"
DESCRIPTION = "TorrentGuard isolated worker"
CAP_INTERNET = "S-1-15-3-1"
CAP_PRIVATE_NETWORK = "S-1-15-3-2"
CAP_INTERNET_SERVER = "S-1-15-3-3"
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_STILL_ACTIVE = 259
_INFINITE = 0xFFFFFFFF

_sid_cache: ctypes.c_void_p | None = None
_granted: set[tuple[str, str]] = set()


class SandboxError(RuntimeError):
    pass


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW),
                ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD)]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p),
                ("Capabilities", ctypes.POINTER(_SID_AND_ATTRIBUTES)),
                ("CapabilityCount", wintypes.DWORD),
                ("Reserved", wintypes.DWORD)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _local_free(ptr: ctypes.c_void_p) -> None:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.LocalFree(ptr)


def _sid_string(sid: ctypes.c_void_p) -> str:
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    out = wintypes.LPWSTR()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(out)):
        raise SandboxError(f"cannot format AppContainer SID ({ctypes.get_last_error()})")
    try:
        return out.value
    finally:
        _local_free(out)


def _profile_sid() -> ctypes.c_void_p:
    global _sid_cache
    if _sid_cache is not None:
        return _sid_cache
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    sid = ctypes.c_void_p()
    create = userenv.CreateAppContainerProfile
    create.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                       ctypes.c_void_p, wintypes.DWORD,
                       ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    result = create(PROFILE, DISPLAY, DESCRIPTION, None, 0, ctypes.byref(sid))
    if (result & 0xFFFFFFFF) == 0x800700B7:      # ERROR_ALREADY_EXISTS
        derive = userenv.DeriveAppContainerSidFromAppContainerName
        derive.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        derive.restype = ctypes.c_long
        result = derive(PROFILE, ctypes.byref(sid))
    if result != 0 or not sid.value:
        raise SandboxError(
            f"CreateAppContainerProfile failed ({result & 0xFFFFFFFF:#x})")
    _sid_cache = sid
    return sid


def available() -> bool:
    if os.name != "nt":
        return False
    try:
        _profile_sid()
        return True
    except (OSError, AttributeError, SandboxError):
        return False


def _parents(path: str) -> list[str]:
    out: list[str] = []
    current = os.path.dirname(os.path.abspath(path))
    while current:
        out.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return out


def _grant(path: str, rights: str, *, recursive: bool = False) -> None:
    path = os.path.abspath(path)
    key = (path, rights, recursive)
    if key in _granted:
        return
    text = _sid_string(_profile_sid())
    command = ["icacls", path, "/grant", f"*{text}:{rights}"]
    if recursive:
        command.append("/T")
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SandboxError(f"cannot grant sandbox access to {path}: {exc}") from None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:300]
        raise SandboxError(f"cannot grant sandbox access to {path}: {detail}")
    _granted.add(key)


def _grant_read(path: str) -> None:
    if os.path.isdir(path):
        _grant(path, "(OI)(CI)RX", recursive=True)
    else:
        _grant(path, "R")


def _grant_write(path: str) -> None:
    if os.path.isdir(path):
        _grant(path, "(OI)(CI)M", recursive=True)
    else:
        _grant(path, "M")


def _grant_parents(path: str) -> None:
    for parent in _parents(path):
        try:
            _grant(parent, "RX")
        except SandboxError as exc:
            if os.environ.get("TG_DEBUG"):
                print(f"win_sandbox parent ACL failed: {parent}: {exc}",
                      file=sys.stderr, flush=True)


def _env_block(values: dict[str, str]) -> ctypes.Array:
    text = "\0".join(f"{key}={value}" for key, value in values.items()
                     if key and "=" not in key and "\0" not in value)
    text += "\0\0"
    return ctypes.create_string_buffer(text.encode("utf-16le"))


def _capability_sid(text: str) -> ctypes.c_void_p:
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    sid = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW(text, ctypes.byref(sid)):
        raise SandboxError(f"cannot create capability SID {text}")
    return sid


def _make_job(kernel32) -> wintypes.HANDLE:
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return wintypes.HANDLE(0)
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        return wintypes.HANDLE(0)
    return job


def run(argv: list[str], *, read_dirs: list[str], write_dirs: list[str],
        read_files: list[str] | None = None,
        env: dict[str, str] | None = None, cwd: str | None = None) -> int:
    """Run `argv` in an AppContainer and return its exit code.

    Raises SandboxError if the profile, ACLs, or process launch fail.  The
    child is assigned to a kill-on-close Job Object, so killing the launcher
    also kills the sandboxed worker.
    """
    if os.name != "nt":
        raise SandboxError("AppContainer is Windows-only")
    if not argv:
        raise SandboxError("empty sandbox command")
    sid = _profile_sid()
    app_root = (os.path.dirname(os.path.abspath(sys.executable))
                if getattr(sys, "frozen", False)
                else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for directory in [app_root, *read_dirs]:
        _grant_parents(directory)
        _grant_read(directory)
    for directory in write_dirs:
        os.makedirs(directory, exist_ok=True)
        _grant_parents(directory)
        _grant_write(directory)
    for path in read_files or []:
        _grant_parents(path)
        _grant_read(path)

    app = os.path.abspath(argv[0])
    if os.environ.get("TG_DEBUG"):
        print("win_sandbox", {"app_root": app_root, "app": app,
                              "read_dirs": read_dirs, "write_dirs": write_dirs,
                              "read_files": read_files, "cwd": cwd,
                              "state": write_dirs[0] if write_dirs else None},
              file=sys.stderr)
    if not os.path.isfile(app):
        raise SandboxError(f"sandbox executable not found: {app}")
    command = subprocess.list2cmdline([app, *argv[1:]])
    child_env = dict(os.environ if env is None else env)
    state = (child_env.get("TORRENTGUARD_STATE_DIR")
             or (write_dirs[0] if write_dirs else app_root))
    child_env.update({
        "TORRENTGUARD_STATE_DIR": state,
        "TEMP": os.path.join(state, "tmp"),
        "TMP": os.path.join(state, "tmp"),
        "USERPROFILE": state,
        "HOME": state,
        "APPDATA": state,
        "LOCALAPPDATA": state,
        "PYTHONPATH": app_root,
        "TG_SANDBOXED": "1",
    })
    os.makedirs(os.path.join(state, "tmp"), exist_ok=True)
    _grant_write(os.path.join(state, "tmp"))

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION)]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t)]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                            ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    caps = (ctypes.c_void_p * 3)(
        _capability_sid(CAP_INTERNET),
        _capability_sid(CAP_PRIVATE_NETWORK),
        _capability_sid(CAP_INTERNET_SERVER))
    attrs = (_SID_AND_ATTRIBUTES * 3)()
    for index in range(3):
        attrs[index].Sid = caps[index]
        attrs[index].Attributes = 1
    security = _SECURITY_CAPABILITIES(sid, attrs, 3, 0)

    size = ctypes.c_size_t()
    kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attr_buffer = ctypes.create_string_buffer(size.value)
    attr_list = ctypes.cast(attr_buffer, ctypes.c_void_p)
    if not kernel32.InitializeProcThreadAttributeList(
            attr_list, 1, 0, ctypes.byref(size)):
        raise SandboxError("cannot initialize AppContainer attributes")
    if not kernel32.UpdateProcThreadAttribute(
            attr_list, 0, _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
            ctypes.byref(security), ctypes.sizeof(security), None, None):
        kernel32.DeleteProcThreadAttributeList(attr_list)
        raise SandboxError("cannot attach AppContainer capabilities")

    startup = _STARTUPINFOEXW()
    startup.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
    startup.lpAttributeList = attr_list
    process = _PROCESS_INFORMATION()
    env_buffer = _env_block(child_env)
    command_buffer = ctypes.create_unicode_buffer(command)
    work = cwd or app_root
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE]
    job = _make_job(kernel32)
    try:
        ok = kernel32.CreateProcessW(
            app, command_buffer, None, None, False,
            _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT,
            ctypes.cast(env_buffer, ctypes.c_void_p), work,
            ctypes.byref(startup), ctypes.byref(process))
        if not ok:
            raise SandboxError(
                f"cannot start AppContainer process ({ctypes.get_last_error()})")
        if job:
            kernel32.AssignProcessToJobObject(job, process.hProcess)
        kernel32.WaitForSingleObject(process.hProcess, _INFINITE)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(process.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        if process.hThread:
            kernel32.CloseHandle(process.hThread)
        if process.hProcess:
            kernel32.CloseHandle(process.hProcess)
        if job:
            kernel32.CloseHandle(job)
        kernel32.DeleteProcThreadAttributeList(attr_list)
        for cap in caps:
            _local_free(cap)
