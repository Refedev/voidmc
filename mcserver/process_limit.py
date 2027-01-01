"""Process memory enforcement for the managed CLI only."""
import sys


def limit_process_memory(size: int) -> str:
    if sys.platform == "win32":
        _windows_limit(size)
        return "commit"
    if sys.platform.startswith("linux"):
        import resource
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        ceiling = size if hard == resource.RLIM_INFINITY else min(hard, size)
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, hard))
        return "address-space"
    raise ValueError("Managed memory limits require Windows or Linux")


def _windows_limit(size):
    import ctypes as c
    from ctypes.wintypes import BOOL, DWORD, HANDLE

    class BasicLimits(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", DWORD),
            ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
            ("processes", DWORD), ("affinity", c.c_size_t), ("priority", DWORD), ("scheduler", DWORD),
        ]

    class ExtendedLimits(c.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", c.c_ulonglong * 6),
            ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
            ("peak_process", c.c_size_t), ("peak_job", c.c_size_t),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = [c.c_void_p, c.c_wchar_p], HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes, configure.restype = [HANDLE, c.c_int, c.POINTER(ExtendedLimits), DWORD], BOOL
    assign = kernel.AssignProcessToJobObject
    assign.argtypes, assign.restype = [HANDLE, HANDLE], BOOL
    kernel.GetCurrentProcess.restype = HANDLE
    kernel.CloseHandle.argtypes = [HANDLE]
    limits = ExtendedLimits()
    limits.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.process_memory = size
    if limits.process_memory != size:
        raise ValueError("Memory limit exceeds pointer width")
    job = create(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        if not configure(job, 9, c.byref(limits), c.sizeof(limits)):  # JobObjectExtendedLimitInformation
            raise c.WinError(c.get_last_error())
        if not assign(job, kernel.GetCurrentProcess()):
            raise c.WinError(c.get_last_error())
    finally:
        # The job remains in force while it has a member process.
        kernel.CloseHandle(job)
