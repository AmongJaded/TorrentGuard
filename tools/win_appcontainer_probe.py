"""Native Windows probe for AppContainer ACL + process launch (CI only)."""
import ctypes
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

if os.name != "nt":
    print("Windows only")
    raise SystemExit(0)

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)


class STARTUPINFOW(ctypes.Structure):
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


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p),
                ("Capabilities", ctypes.POINTER(SID_AND_ATTRIBUTES)),
                ("CapabilityCount", wintypes.DWORD),
                ("Reserved", wintypes.DWORD)]


def sid_string(sid):
    out = wintypes.LPWSTR()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(out)):
        raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW")
    try:
        return out.value
    finally:
        k32.LocalFree(out)


def capability_sid(text):
    sid = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW(text, ctypes.byref(sid)):
        raise OSError(ctypes.get_last_error(), "ConvertStringSidToSidW")
    return sid


def profile():
    sid = ctypes.c_void_p()
    f = userenv.CreateAppContainerProfile
    f.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                  ctypes.c_void_p, wintypes.DWORD,
                  ctypes.POINTER(ctypes.c_void_p)]
    f.restype = ctypes.c_long
    r = f("TorrentGuardProbe", "TorrentGuard Probe", "probe", None, 0,
          ctypes.byref(sid))
    if (r & 0xffffffff) == 0x800700B7:
        d = userenv.DeriveAppContainerSidFromAppContainerName
        d.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        d.restype = ctypes.c_long
        r = d("TorrentGuardProbe", ctypes.byref(sid))
    if r != 0:
        raise OSError(f"CreateAppContainerProfile {r & 0xffffffff:#x}")
    return sid


def launch(sandbox_sid, command, work):
    cap = capability_sid("S-1-15-3-1")  # internetClient
    attrs = (SID_AND_ATTRIBUTES * 1)()
    attrs[0].Sid = cap
    attrs[0].Attributes = 0x00000001  # SE_GROUP_ENABLED
    caps = SECURITY_CAPABILITIES(sandbox_sid, attrs, 1, 0)
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value)
    if not k32.InitializeProcThreadAttributeList(
            ctypes.cast(buf, ctypes.c_void_p), 1, 0, ctypes.byref(size)):
        raise OSError(ctypes.get_last_error(), "InitializeProcThreadAttributeList")
    if not k32.UpdateProcThreadAttribute(
            ctypes.cast(buf, ctypes.c_void_p), 0, 0x00020009,
            ctypes.byref(caps), ctypes.sizeof(caps), None, None):
        raise OSError(ctypes.get_last_error(), "UpdateProcThreadAttribute")
    si = STARTUPINFOEXW()
    si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
    si.lpAttributeList = ctypes.cast(buf, ctypes.c_void_p)
    pi = PROCESS_INFORMATION()
    cmdline = ctypes.create_unicode_buffer(command)
    if not k32.CreateProcessW(
            "C:\\Windows\\System32\\cmd.exe", cmdline, None, None, False,
            0x00080000 | 0x00000400 | 0x08000000, None, work,
            ctypes.byref(si), ctypes.byref(pi)):
        raise OSError(ctypes.get_last_error(), "CreateProcessW")
    try:
        k32.WaitForSingleObject(pi.hProcess, 30000)
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        return code.value
    finally:
        k32.CloseHandle(pi.hThread)
        k32.CloseHandle(pi.hProcess)
        k32.DeleteProcThreadAttributeList(ctypes.cast(buf, ctypes.c_void_p))
        k32.LocalFree(cap)


def main():
    temp = tempfile.mkdtemp(prefix="tg-ac-probe-")
    marker = os.path.join(temp, "ok.txt")
    sid = profile()
    text = sid_string(sid)
    print("SID", text)
    subprocess.run(["icacls", temp, "/grant", f"*{text}:(OI)(CI)M"],
                   check=True, capture_output=True, text=True)
    command = f'/c echo sandbox-ok > "{marker}"'
    code = launch(sid, command, temp)
    print("EXIT", code)
    time.sleep(0.2)
    print("MARKER", os.path.isfile(marker),
          open(marker).read().strip() if os.path.isfile(marker) else "")
    if code != 0 or not os.path.isfile(marker):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
