"""Memory counters of the own process. Standard library only.

``process_memory`` reads how much memory this process holds and the largest
amount it has held. It only reads: nothing is allocated, changed or started,
and no other process is looked at.

* Windows: the process memory counters of the own process, through ``ctypes``
  (imported inside the function). Two system calls are made and no other:
  ``GetCurrentProcess`` and ``K32GetProcessMemoryInfo``.
* Linux: the kernel's status file of the own process, and ``getrusage`` for
  the peak when that file does not give one (kibibytes).
* macOS: ``getrusage`` (bytes); there is no current value.

The peak is a figure of the whole process lifetime: it includes everything
the process did before the call and cannot be attributed to a part of a run.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, Optional

MEMORY_SOURCES = ("windows_psapi", "proc", "getrusage", "not_available")
_STATUS_FILE = "/proc/self/status"


def _record(working_set: Optional[int], peak: Optional[int], commit: Optional[int],
            source: str) -> Dict[str, Any]:
    return {"working_set_bytes": working_set, "peak_working_set_bytes": peak,
            "commit_bytes": commit, "source": source}


def _windows() -> Optional[Dict[str, Any]]:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t)]

    # Private function objects with their own signatures: the shared
    # attributes of the system library object are left as they are.
    kernel32 = ctypes.windll.kernel32
    current_process = ctypes.WINFUNCTYPE(wintypes.HANDLE)(("GetCurrentProcess", kernel32))
    memory_info = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(Counters),
                                     wintypes.DWORD)(("K32GetProcessMemoryInfo", kernel32))
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    if not memory_info(current_process(), ctypes.byref(counters), counters.cb):
        return None
    return _record(int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize),
                   int(counters.PrivateUsage), "windows_psapi")


def _status_file() -> Dict[str, int]:
    """The kibibyte fields of the kernel's status file, in bytes."""
    with open(_STATUS_FILE, "r", encoding="ascii", errors="replace") as fh:
        lines = fh.read().splitlines()
    fields: Dict[str, int] = {}
    for line in lines:
        name, _, rest = line.partition(":")
        parts = rest.split()
        if len(parts) == 2 and parts[1] == "kB" and parts[0].isdigit():
            fields[name.strip()] = int(parts[0]) * 1024
    return fields


def _rusage_peak() -> Optional[int]:
    """The peak resident size from ``getrusage``, in bytes."""
    import resource as os_resource
    read = getattr(os_resource, "getrusage", None)
    if read is None:
        return None
    peak = int(read(os_resource.RUSAGE_SELF).ru_maxrss)
    if peak <= 0:
        return None
    return peak if sys.platform == "darwin" else peak * 1024


def _unix() -> Optional[Dict[str, Any]]:
    try:
        fields = _status_file()
    except (OSError, ValueError):
        fields = {}
    try:
        peak = _rusage_peak()
    except Exception:
        peak = None
    if "VmRSS" in fields:
        current = fields["VmRSS"]
        high = fields.get("VmHWM", peak)
        if high is not None and high < current:
            high = current
        return _record(current, high, None, "proc")
    if peak is not None:
        return _record(None, peak, None, "getrusage")
    return None


def process_memory() -> Dict[str, Any]:
    """``{"working_set_bytes", "peak_working_set_bytes", "commit_bytes", "source"}``.

    The three figures are integers (bytes) or ``None`` where the platform
    gives no such figure; ``source`` is one of MEMORY_SOURCES. Never raises:
    when nothing can be read, every figure is ``None`` and the source is
    ``not_available``."""
    try:
        found = _windows() if sys.platform == "win32" else _unix()
    except Exception:
        found = None
    return found if found is not None else _record(None, None, None, "not_available")
