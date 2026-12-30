"""Owned Windows service tree, adapted from windows-agent/spike_win.py.

The child bootstrap cannot service requests until assigned. The dedicated
operator browser must be launched separately, never assigned to this job.
A job is containment/cleanup, not a sandbox or proof of website effects.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from ctypes import wintypes


class _IO(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _IO),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class WindowsJob:
    def __init__(self):
        if os.name != "nt":
            raise OSError("Windows Job Object requires Windows")
        self._lock = threading.Lock()
        k = self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, args, restype in (
            ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            ("SetInformationJobObject", [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ):
            fn = getattr(k, name)
            fn.argtypes, fn.restype = args, restype
        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def assign(self, pid):
        # The Popen object still owns its process handle; PID identity is pinned.
        process = self.kernel.OpenProcess(0x0100 | 0x0001, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.kernel.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.kernel.CloseHandle(process)

    def close(self):
        with self._lock:
            if self.handle:
                if not self.kernel.CloseHandle(self.handle):
                    raise ctypes.WinError(ctypes.get_last_error())
                self.handle = None


class SupervisedProcess:
    """Popen-compatible poll/wait for the single Workbench runtime service."""
    def __init__(self, process, job):
        self.process, self.job = process, job

    @classmethod
    def launch(cls, args, *, operator_key=None, **kwargs):
        job = WindowsJob()
        process = None
        try:
            process = subprocess.Popen([*args, "--wait-supervisor"], stdin=subprocess.PIPE, **kwargs)
            job.assign(process.pid)
            # Separate operator credential travels only through the inherited bootstrap pipe.
            if operator_key is not None:
                if type(operator_key) is not str or len(operator_key) != 64:
                    raise ValueError("invalid operator credential")
                bytes.fromhex(operator_key)
            process.stdin.write(b"start\n" + (operator_key.encode("ascii") + b"\n" if operator_key else b""))
            process.stdin.flush()
            process.stdin.close()
            return cls(process, job)
        except BaseException:
            try:
                if process is not None:
                    if process.stdin:
                        process.stdin.close()
                    process.terminate()
                    process.wait(timeout=5)
            finally:
                job.close()
            raise

    def poll(self):
        code = self.process.poll()
        if code is not None:
            self.job.close()
        return code

    def wait(self, timeout=None):
        code = self.process.wait(timeout=timeout)
        self.job.close()
        return code
