"""Irreversible Linux network denial, installed before importing Cactus.

The worker has only pipes, no inherited network descriptors. The filter is
inherited by all subsequently created threads and child processes. This is a
network boundary, not a complete hostile-code/filesystem sandbox.
"""
import ctypes
import errno
import os
import sys


def deny_network() -> None:
    if sys.platform != "linux":
        raise RuntimeError("The inference worker requires Linux seccomp")
    # Do NOT use ctypes.util.find_library: it may spawn external commands.
    lib = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_rule_add.restype = ctypes.c_int
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_load.restype = ctypes.c_int
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "Cannot set no_new_privs")
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("seccomp_init failed")
    try:
        # socketpair is also blocked: no Unix socket path to a proxy. io_uring
        # is blocked so socket operations cannot bypass the syscall filter.
        # (socketcall is intentionally absent: the supported 64-bit ABIs use
        # direct socket syscalls; adding its legacy 32-bit number on x86_64
        # could deny an unrelated native syscall.)
        names = (
            "socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
            "sendto", "sendmsg", "sendmmsg", "recvfrom", "recvmsg", "recvmmsg",
            "io_uring_setup", "io_uring_enter", "io_uring_register",
            "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd",
        )
        for name in names:
            number = lib.seccomp_syscall_resolve_name(name.encode())
            if number < 0:  # Not a native syscall on this architecture.
                continue
            result = lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, number, 0)
            if result != 0:
                raise OSError(-result, f"Cannot deny {name}")
        result = lib.seccomp_load(ctx)
        if result != 0:
            raise OSError(-result, "Cannot load seccomp filter")
    finally:
        lib.seccomp_release(ctx)
    os.environ.update({
        "CACTUS_TELEMETRY": "0", "DO_NOT_TRACK": "1",
        "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "TRANSFORMERS_OFFLINE": "1",
    })
