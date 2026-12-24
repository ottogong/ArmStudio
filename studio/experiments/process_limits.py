"""进程寿命和计算配额。所有环境与优先级调整只影响实验子进程。"""
import os
import sys


MIB = 1 << 20


def processors():
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as wt
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wt.HANDLE
        kernel.GetProcessAffinityMask.argtypes = [wt.HANDLE, ct.c_void_p, ct.c_void_p]
        allowed, system = ct.c_size_t(), ct.c_size_t()
        if kernel.GetProcessAffinityMask(kernel.GetCurrentProcess(), ct.byref(allowed), ct.byref(system)):
            return [i for i in range(allowed.value.bit_length()) if allowed.value & (1 << i)]
    if hasattr(os, "sched_getaffinity"):
        return sorted(os.sched_getaffinity(0))
    return list(range(os.cpu_count() or 1))


def child_limits(cpu, memory_mb):
    if os.name != "nt":
        import resource
        if hasattr(os, "sched_setaffinity"):
            os.sched_setaffinity(0, [cpu])
        os.nice(5)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if sys.platform.startswith("linux"):
            limit = memory_mb * MIB
            hard = resource.getrlimit(resource.RLIMIT_AS)[1]
            if hard != resource.RLIM_INFINITY:
                limit = min(limit, hard)
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def protect(process, cpu, memory_mb):
    """Called before sending the first byte. A child waiting for setup exits on pipe EOF."""
    if sys.platform.startswith("linux"):
        from ..linux_script_guard import LinuxWorkerGuard
        return LinuxWorkerGuard(process)
    if os.name != "nt":
        return None
    import ctypes as ct
    from ctypes import wintypes as wt
    from types import SimpleNamespace
    from ..script_process import WindowsWorkerJob, _ExtendedLimits

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    # Open a separate handle with PROCESS_SET_QUOTA and PROCESS_TERMINATE.
    handle = kernel.OpenProcess(0x100 | 0x1, False, process.pid)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        job = WindowsWorkerJob(SimpleNamespace(sentinel=handle))
    finally:
        kernel.CloseHandle(handle)
    try:
        limits = _ExtendedLimits()
        basic = limits.BasicLimitInformation
        # KILL_ON_JOB_CLOSE | JOB_MEMORY | AFFINITY. No silent breakaway.
        basic.LimitFlags = 0x2000 | 0x200 | 0x10
        basic.Affinity = 1 << cpu
        limits.JobMemoryLimit = memory_mb * MIB
        if not job.kernel.SetInformationJobObject(job.handle, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        return job
    except BaseException:
        job.close()
        raise


def check_worker(job, pid):
    """A Windows venv launcher can start a second process before joining our job."""
    if os.name != "nt":
        return
    import ctypes as ct
    from ctypes import wintypes as wt
    kernel = job.kernel
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.IsProcessInJob.argtypes = [wt.HANDLE, wt.HANDLE, ct.POINTER(wt.BOOL)]
    process = kernel.OpenProcess(0x400 | 0x100 | 0x1, False, pid)
    if not process:
        raise ct.WinError(ct.get_last_error())
    try:
        member = wt.BOOL()
        if not kernel.IsProcessInJob(process, job.handle, ct.byref(member)):
            raise ct.WinError(ct.get_last_error())
        if not member.value and not kernel.AssignProcessToJobObject(job.handle, process):
            raise ct.WinError(ct.get_last_error())
    finally:
        kernel.CloseHandle(process)


def close_guard(job, pid):
    """Wait for the actual interpreter to release files, even with a venv launcher."""
    if os.name != "nt" or not pid:
        job.close()
        return
    from ctypes import wintypes as wt
    kernel = job.kernel
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    process = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    try:
        job.close()
        if process and kernel.WaitForSingleObject(process, 2000) != 0:
            raise RuntimeError("工作解释器未能及时退出")
    finally:
        if process:
            kernel.CloseHandle(process)
