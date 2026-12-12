"""Compile in a Windows job so cancel also terminates gcc, cc1 and linker children."""
import ctypes
from ctypes import wintypes as w
import os
import json
import subprocess
import sys


def own_process_job():
    from ctypes import c_size_t as SIZE
    class Basic(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit',ctypes.c_int64),('PerJobUserTimeLimit',ctypes.c_int64),
                    ('LimitFlags',w.DWORD),('MinimumWorkingSetSize',SIZE),('MaximumWorkingSetSize',SIZE),
                    ('ActiveProcessLimit',w.DWORD),('Affinity',SIZE),('PriorityClass',w.DWORD),
                    ('SchedulingClass',w.DWORD)]
    class Extended(ctypes.Structure):
        _fields_ = [('BasicLimitInformation',Basic),('IoInfo',ctypes.c_uint64*6),
                    ('ProcessMemoryLimit',SIZE),('JobMemoryLimit',SIZE),('PeakProcessMemoryUsed',SIZE),
                    ('PeakJobMemoryUsed',SIZE)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p,w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE,w.HANDLE]
    kernel.GetCurrentProcess.restype = w.HANDLE
    job = kernel.CreateJobObjectW(None,None)
    limits=Extended()
    limits.BasicLimitInformation.LimitFlags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not job or not kernel.SetInformationJobObject(job,9,ctypes.byref(limits),ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(job,kernel.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
    return job  # OS closes this handle on process exit; children do not inherit it.


if __name__ == '__main__':
    job = own_process_job() if os.name == 'nt' else None
    if sys.argv[1] == '--probe':
        cli = sys.argv[2]
        version = subprocess.check_output([cli, 'version']).decode('utf8').strip()
        data = json.loads(subprocess.check_output([cli, 'core', 'list', '--json']))
        cores, boards = [], []
        for platform in data['platforms']:
            release = platform.get('installed_version')
            if release:
                cores.append(platform['id']+'@'+release)
                boards.extend(b['fqbn'] for b in platform['releases'][release].get('boards', []) if 'fqbn' in b)
        print(json.dumps(dict(version=version, cores=cores, boards=boards)))
        raise SystemExit(0)
    raise SystemExit(subprocess.call(sys.argv[1:]))

