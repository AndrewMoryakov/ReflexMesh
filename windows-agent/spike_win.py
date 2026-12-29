"""Windows feasibility spike for ReflexMesh's process-control layer (stdlib + ctypes only).

Questions it answers, each with a measurement and not a claim:
  T1  Does a spawned worker share counters and a lock with its supervisor, and does a lock held by a
      dead worker fail fast on the supervisor side (the gate_unavailable design)?
  T2  Does a Job Object contain the whole tree (children, grandchildren, a detached child), and does
      terminating or closing it remove all of them? How fast?
  T3  Does a cancel file reach a worker without signals?
  T4  Can the worker's exit state be read through a held handle after it was killed?
  T5  (optional, --chrome PATH) Does the same hold for a real Chrome process tree?
"""
import ctypes
import json
import multiprocessing as mp
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if sys.platform != "win32":
    raise SystemExit("windows only")

from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
HANDLE = wintypes.HANDLE
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
k32.CreateJobObjectW.restype = HANDLE
k32.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
k32.SetInformationJobObject.restype = wintypes.BOOL
k32.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
k32.AssignProcessToJobObject.restype = wintypes.BOOL
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = HANDLE
k32.QueryInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
k32.QueryInformationJobObject.restype = wintypes.BOOL
k32.TerminateJobObject.argtypes = [HANDLE, wintypes.UINT]
k32.TerminateJobObject.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.WaitForSingleObject.argtypes = [HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeProcess.argtypes = [HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.GetCurrentProcess.restype = HANDLE
k32.IsProcessInJob.argtypes = [HANDLE, HANDLE, ctypes.POINTER(wintypes.BOOL)]
k32.IsProcessInJob.restype = wintypes.BOOL

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 0x102
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectBasicProcessIdList = 3
JobObjectExtendedLimitInformation = 9
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class PID_LIST(ctypes.Structure):
    _fields_ = [("NumberOfAssignedProcesses", wintypes.DWORD), ("NumberOfProcessIdsInList", wintypes.DWORD),
                ("ProcessIdList", ctypes.c_size_t * 512)]


def alive(pid):
    handle = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        return k32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
    finally:
        k32.CloseHandle(handle)


class Job:
    def __init__(self):
        self.handle = k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        info = EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(self.handle, JobObjectExtendedLimitInformation,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject")

    def assign(self, pid):
        handle = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
                                 | SYNCHRONIZE, False, pid)
        if not handle:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        if not k32.AssignProcessToJobObject(self.handle, handle):
            error = ctypes.get_last_error()
            k32.CloseHandle(handle)
            raise OSError(error, "AssignProcessToJobObject")
        return handle

    def pids(self):
        info = PID_LIST()
        if not k32.QueryInformationJobObject(self.handle, JobObjectBasicProcessIdList, ctypes.byref(info),
                                             ctypes.sizeof(info), None):
            raise OSError(ctypes.get_last_error(), "QueryInformationJobObject")
        return [int(info.ProcessIdList[i]) for i in range(info.NumberOfProcessIdsInList)]

    def terminate(self):
        return bool(k32.TerminateJobObject(self.handle, 1))

    def close(self):
        return bool(k32.CloseHandle(self.handle))


# ---- worker functions (top level: the spawn start method imports this module) ----
SLEEP = "import time; time.sleep(120)"
NESTED = ("import subprocess, sys, time; "
          "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); time.sleep(120)")


def hold_lock(lock, counter, ready):
    counter.value = 41
    lock.acquire()
    ready.set()
    time.sleep(120)


def tree_worker(go, pidfile, detached):
    go.wait(30)
    kids = [subprocess.Popen([sys.executable, "-c", SLEEP]) for _ in range(3)]
    kids.append(subprocess.Popen([sys.executable, "-c", NESTED]))
    if detached:
        kids.append(subprocess.Popen([sys.executable, "-c", SLEEP], close_fds=True,
                                     creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP))
    Path(pidfile).write_text(json.dumps([k.pid for k in kids]))
    time.sleep(120)


def chrome_worker(go, chrome, profile, pidfile):
    go.wait(30)
    process = subprocess.Popen([chrome, "--headless=new", "--no-first-run", "--disable-gpu",
                                "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Path(pidfile).write_text(json.dumps([process.pid]))
    time.sleep(120)


def cancel_worker(cancel_path, started):
    started.set()
    while not os.path.exists(cancel_path):
        time.sleep(0.05)
    sys.exit(0)


# ---- measurements ----
def wait_until(predicate, seconds, step=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def t1_shared_state(work):
    ctx = mp.get_context("spawn")
    lock, counter, ready = ctx.Lock(), ctx.Value("q", 0, lock=False), ctx.Event()
    child = ctx.Process(target=hold_lock, args=(lock, counter, ready))
    child.start()
    try:
        assert ready.wait(30), "worker never signalled"
        shared_value = counter.value
        started = time.monotonic()
        got_while_alive = lock.acquire(timeout=0.25)
        waited_alive = time.monotonic() - started
        child.kill()
        child.join(10)
        started = time.monotonic()
        got_after_death = lock.acquire(timeout=0.25)
        waited_dead = time.monotonic() - started
        return {"counter_visible_to_supervisor": shared_value == 41,
                "lock_refused_while_holder_alive": not got_while_alive, "waited_alive_s": round(waited_alive, 3),
                "lock_stays_held_after_holder_death": not got_after_death, "waited_dead_s": round(waited_dead, 3)}
    finally:
        if child.is_alive():
            child.kill()


def t2_job_tree(work, detached, how):
    ctx = mp.get_context("spawn")
    go, pidfile = ctx.Event(), str(work / f"pids-{how}.json")
    worker = ctx.Process(target=tree_worker, args=(go, pidfile, detached))
    worker.start()
    job = Job()
    handle = job.assign(worker.pid)
    go.set()
    expected = 1 + 3 + 2 + (1 if detached else 0)
    reached = wait_until(lambda: len(job.pids()) >= expected, 30)
    members = job.pids()
    result = {"expected_members": expected, "members_in_job": len(members), "all_started": reached,
              "all_alive_before": all(alive(pid) for pid in members)}
    started = time.monotonic()
    ok = job.terminate() if how == "terminate" else job.close()
    gone = wait_until(lambda: not any(alive(pid) for pid in members), 15, 0.02)
    result.update({how + "_call_ok": ok, "all_gone": gone, "seconds_to_all_gone": round(time.monotonic() - started, 3)})
    code = wintypes.DWORD()
    result["exit_code_readable_through_held_handle"] = bool(k32.GetExitCodeProcess(handle, ctypes.byref(code)))
    result["exit_code"] = code.value
    k32.CloseHandle(handle)
    if how == "terminate":
        job.close()
    return result


def t3_cancel_file(work):
    ctx = mp.get_context("spawn")
    started, cancel = ctx.Event(), work / "cancel"
    if cancel.exists():
        cancel.unlink()
    worker = ctx.Process(target=cancel_worker, args=(str(cancel), started))
    worker.start()
    assert started.wait(30)
    time.sleep(0.2)
    stamp = time.monotonic()
    cancel.write_text("")
    worker.join(10)
    return {"worker_exited": not worker.is_alive(), "exit_code": worker.exitcode,
            "seconds_from_cancel_to_exit": round(time.monotonic() - stamp, 3)}


def t5_chrome(work, chrome):
    ctx = mp.get_context("spawn")
    go, pidfile = ctx.Event(), str(work / "chrome-pids.json")
    profile = tempfile.mkdtemp(prefix="profile-", dir=str(work))
    worker = ctx.Process(target=chrome_worker, args=(go, chrome, profile, pidfile))
    worker.start()
    job = Job()
    handle = job.assign(worker.pid)
    go.set()
    time.sleep(6)
    members = job.pids()
    result = {"processes_in_job_after_6s": len(members), "all_alive_before": all(alive(p) for p in members)}
    started = time.monotonic()
    ok = job.terminate()
    gone = wait_until(lambda: not any(alive(pid) for pid in members), 20, 0.05)
    result.update({"terminate_ok": ok, "all_gone": gone, "seconds_to_all_gone": round(time.monotonic() - started, 3)})
    k32.CloseHandle(handle)
    job.close()
    return result


def main():
    chrome = sys.argv[sys.argv.index("--chrome") + 1] if "--chrome" in sys.argv else None
    work = Path(tempfile.mkdtemp(prefix="spike-", dir=str(Path(__file__).resolve().parent)))
    in_job = wintypes.BOOL()
    k32.IsProcessInJob(k32.GetCurrentProcess(), None, ctypes.byref(in_job))
    results = {"python": sys.version.split()[0], "supervisor_pid": os.getpid(),
               "supervisor_already_in_a_job": bool(in_job.value)}
    steps = [("T1_spawn_shared_state_and_dead_lock", lambda: t1_shared_state(work)),
             ("T2a_job_terminate_tree_with_detached_child", lambda: t2_job_tree(work, True, "terminate")),
             ("T2b_job_close_kills_tree_kill_on_close", lambda: t2_job_tree(work, False, "close")),
             ("T3_cancel_via_file", lambda: t3_cancel_file(work))]
    if chrome:
        steps.append(("T5_real_chrome_tree", lambda: t5_chrome(work, chrome)))
    for name, run in steps:
        try:
            results[name] = run()
        except Exception as exc:
            results[name] = {"error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    mp.freeze_support()
    main()
