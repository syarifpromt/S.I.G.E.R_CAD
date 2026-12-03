"""Read the SOLIDWORKS process lifetime without COM or CAD operations."""
import ctypes
import os
from ctypes import wintypes


def get_solidworks_session_id() -> str | None:
    if os.name != "nt":
        return None
    class ProcessEntry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("exe", wintypes.WCHAR * 260)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ("Process32FirstW", "Process32NextW"):
        fn = getattr(kernel, name)
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        fn.restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return None
    identities = []
    try:
        row = ProcessEntry()
        row.size = ctypes.sizeof(row)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(row))
        while more:
            if row.exe.casefold() == "sldworks.exe":
                process = kernel.OpenProcess(0x1000, False, row.pid)
                if process:
                    try:
                        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
                        if kernel.GetProcessTimes(process, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(system), ctypes.byref(user)):
                            stamp = (created.dwHighDateTime << 32) | created.dwLowDateTime
                            identities.append(f"{row.pid}:{stamp}")
                    finally:
                        kernel.CloseHandle(process)
            more = kernel.Process32NextW(snapshot, ctypes.byref(row))
    finally:
        kernel.CloseHandle(snapshot)
    return "solidworks:" + ",".join(sorted(identities)) if identities else None
