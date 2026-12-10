"""Tie a child process to this program with a Windows Job Object: when PeelStudio ends, however it ends
(closed, crashed, killed from the task manager), Windows ends the child too."""
from __future__ import annotations

import ctypes
import logging
import subprocess
from ctypes import wintypes

log = logging.getLogger("peel.winjob")
KILL_ON_JOB_CLOSE = 0x2000
EXTENDED_LIMIT_INFORMATION = 9
_job = None  # the handle stays open for the life of this program: closing it is what ends the children


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Io(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def bind(proc: subprocess.Popen) -> bool:
    """Put proc into this program's job -> False (and a warning in the log) when Windows refuses."""
    global _job
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    if _job is None:
        job = k.CreateJobObjectW(None, None)
        info = _Extended()
        info.Basic.LimitFlags = KILL_ON_JOB_CLOSE
        if not job or not k.SetInformationJobObject(job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)):
            log.warning("could not create the job object (error %s): the child may outlive a crash", ctypes.get_last_error())
            return False
        _job = job
    if not k.AssignProcessToJobObject(_job, int(proc._handle)):
        log.warning("could not put the child into the job object (error %s): it may outlive a crash", ctypes.get_last_error())
        return False
    return True
