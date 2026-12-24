"""Is the KiCad that started us the one that answers at its API address?

On Windows every KiCad uses the same address, a named pipe called api.sock:
KiCad only picks another name if a *file* with that name exists, and a named
pipe is not a file. So a second KiCad can't open its API server, but still
passes the address to its plugins, which then talk to the first KiCad. If that
one is a leftover process that never finished closing, every request ends in
"Timed out".

Everything here is best effort: when in doubt, there is no conflict.
"""

from __future__ import annotations

import logging
import sys
from typing import Dict, Optional, Tuple

log = logging.getLogger("auto_silkscreen")

KICAD_PROGRAMS = ("kicad.exe", "pcbnew.exe")


def other_kicad(socket_path: Optional[str]) -> Optional[int]:
    """Process id of the other KiCad that answers at `socket_path`, or None if
    it is the one that started this plugin (or that can't be told)."""
    if sys.platform != "win32" or not socket_path:
        return None
    try:
        ours, server = _parent_kicad(), _pipe_server(socket_path)
    except (OSError, AttributeError) as e:
        log.debug("cannot tell which KiCad owns %s: %s", socket_path, e)
        return None
    if ours is None or server is None or ours == server:
        return None
    log.warning("%s belongs to process %d, but this plugin was started by KiCad process %d",
                socket_path, server, ours)
    return server


def _parent_kicad() -> Optional[int]:
    """The nearest KiCad above this process. Not simply the parent: the
    python.exe of a virtual environment starts the real Python as its child."""
    import os
    processes = _processes()
    pid, seen = os.getpid(), set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, name = processes[pid]
        if name.lower() in KICAD_PROGRAMS:
            return pid
        pid = parent
    return None


def _processes() -> Dict[int, Tuple[int, str]]:
    """{process id: (parent id, program name)}"""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    entry_pointer = ctypes.POINTER(PROCESSENTRY32W)
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, entry_pointer]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)                 # TH32CS_SNAPPROCESS
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    out = {}
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            out[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return out


def _pipe_server(socket_path: str) -> Optional[int]:
    """Process that opened the named pipe behind an ipc:// address."""
    import ctypes
    from ctypes import wintypes
    if not socket_path.startswith("ipc://"):
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    pipe = kernel32.CreateFileW("\\\\.\\pipe\\" + socket_path[len("ipc://"):],
                                0x80000000, 0, None, 3, 0, None)         # GENERIC_READ, OPEN_EXISTING
    if pipe == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        pid = wintypes.ULONG()
        return pid.value if kernel32.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid)) else None
    finally:
        kernel32.CloseHandle(pipe)
