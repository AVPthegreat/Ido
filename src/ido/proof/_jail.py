"""Unprivileged process jail for proof tests (stdlib only, runs as a script).

Usage (by ido.proof.sandbox, never by hand):

    python -I _jail.py <config.json> -- <argv...>

The helper locks ITSELF down and then execs argv, so the test process and
every process it starts inherit all of it:

1. resource limits: CPU seconds, address space, file size, open files,
   process count, no core dumps;
2. no_new_privs (setuid binaries cannot raise privileges);
3. Landlock (Linux >= 5.13, unprivileged): the file system becomes
   read-only allowlisted paths (the repo copy, the interpreter, system
   libraries) plus one writable scratch directory. Everything else
   (the Ido worker's /proc/<pid>/environ, .env files, keys, the docker
   socket) cannot be opened. TCP bind/connect is denied (ABI >= 4) and
   signals and abstract unix sockets cannot leave the jail (ABI >= 6).
   ABI 6 is REQUIRED by default (min_landlock_abi): older kernels fail
   closed;
4. seccomp: socket(2) fails with EACCES for every address family (no
   network, no unix sockets such as /var/run/docker.sock), and ptrace,
   process_vm_readv/writev, io_uring, bpf, perf_event_open, keyrings,
   setsid, setpgid, setns, memfd_create and memfd_secret fail with EPERM
   (a memfd is under neither the scratch quota nor RLIMIT_AS). So does
   every call that changes file METADATA (chmod, chown, xattrs, utimes: Landlock does not
   cover them, so without this a test could chmod a file it cannot open),
   kill() with a negative pid (-1 = everything this uid may signal, -pgid =
   another process group), pidfd_send_signal, pidfd_getfd,
   rt_(tg)sigqueueinfo, and
   unshare/clone with CLONE_NEWUSER; clone3 gets ENOSYS (libc falls back
   to clone, whose flags seccomp can check).

Optional, before all of the above: join a leaf cgroup (memory.max,
pids.max) and drop to a separate unprivileged uid:gid (when the worker
runs as root, e.g. the Docker image), so the test cannot touch the
worker's own files even through a hole in the layers above.

It writes one status line to stderr before exec ("ido-jail: ...") so the
caller can record what was applied. If a REQUIRED layer cannot be applied
it exits 125 without running anything (fail closed).

Config keys: ro (paths), rw (paths), cwd, env, cpu_seconds, memory_bytes,
stack_bytes, fsize_bytes, nofile, nproc_extra, require_landlock (bool), min_landlock_abi,
uid / gid, cgroup (path), keep_fds (descriptors left open across exec).
"""

from __future__ import annotations

import ctypes
import errno
import json
import os
import platform
import resource
import struct
import sys

EXIT_JAIL_FAILED = 125

# --- seccomp -----------------------------------------------------------------

_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2

_BPF_LD_W_ABS = 0x20
_BPF_JEQ_K = 0x15
_BPF_JGE_K = 0x35
_BPF_RET_K = 0x06

_RET_ALLOW = 0x7FFF0000
_RET_KILL_PROCESS = 0x80000000
_RET_ERRNO = 0x00050000

_BPF_JSET_K = 0x45
_CLONE_NEWUSER = 0x10000000
_SECCOMP_ARG0_LO = 16  # offsetof(struct seccomp_data, args[0]), low 32 bits (little endian)

# Syscalls that always fail with EPERM inside the jail. Landlock does not
# cover file metadata (chmod, chown, xattrs, timestamps): without these a
# test could chmod/chown/touch files OUTSIDE the allowlist it cannot open.
_DENY_COMMON = (
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
    "io_uring_setup",
    "bpf",
    "perf_event_open",
    "add_key",
    "request_key",
    "keyctl",
    "setsid",
    "setpgid",
    "setns",
    # file metadata
    "fchmod",
    "fchmodat",
    "fchmodat2",
    "fchown",
    "fchownat",
    "setxattr",
    "lsetxattr",
    "fsetxattr",
    "setxattrat",
    "removexattr",
    "lremovexattr",
    "fremovexattr",
    "removexattrat",
    "utimensat",
    # anonymous memory files: not under the scratch quota, not under
    # RLIMIT_AS (a memfd's pages are not in the address space until mapped)
    "memfd_create",
    "memfd_secret",
    # signals with a queued payload / to a pidfd: nothing in a test needs them
    "pidfd_send_signal",
    "pidfd_getfd",  # copying another process's descriptor (the result channel)
    "rt_sigqueueinfo",
    "rt_tgsigqueueinfo",
)
# legacy syscalls that only exist on x86_64
_DENY_X86_ONLY = ("chmod", "chown", "lchown", "utime", "utimes", "futimesat")

# (audit arch, syscall numbers) per machine
_ARCH = {
    "aarch64": (
        0xC00000B7,
        {
            "socket": 198,
            "ptrace": 117,
            "process_vm_readv": 270,
            "process_vm_writev": 271,
            "io_uring_setup": 425,
            "bpf": 280,
            "perf_event_open": 241,
            "add_key": 217,
            "request_key": 218,
            "keyctl": 219,
            "setsid": 157,
            "setpgid": 154,
            "setns": 268,
            "fchmod": 52,
            "fchmodat": 53,
            "fchmodat2": 452,
            "fchown": 55,
            "fchownat": 54,
            "setxattr": 5,
            "lsetxattr": 6,
            "fsetxattr": 7,
            "setxattrat": 463,
            "removexattr": 14,
            "lremovexattr": 15,
            "fremovexattr": 16,
            "removexattrat": 466,
            "utimensat": 88,
            "memfd_create": 279,
            "memfd_secret": 447,
            "pidfd_send_signal": 424,
            "pidfd_getfd": 438,
            "rt_sigqueueinfo": 138,
            "rt_tgsigqueueinfo": 240,
            "kill": 129,
            "unshare": 97,
            "clone": 220,
            "clone3": 435,
        },
    ),
    "x86_64": (
        0xC000003E,
        {
            "socket": 41,
            "ptrace": 101,
            "process_vm_readv": 310,
            "process_vm_writev": 311,
            "io_uring_setup": 425,
            "bpf": 321,
            "perf_event_open": 298,
            "add_key": 248,
            "request_key": 249,
            "keyctl": 250,
            "setsid": 112,
            "setpgid": 109,
            "setns": 308,
            "chmod": 90,
            "fchmod": 91,
            "fchmodat": 268,
            "fchmodat2": 452,
            "chown": 92,
            "fchown": 93,
            "lchown": 94,
            "fchownat": 260,
            "setxattr": 188,
            "lsetxattr": 189,
            "fsetxattr": 190,
            "setxattrat": 463,
            "removexattr": 197,
            "lremovexattr": 198,
            "fremovexattr": 199,
            "removexattrat": 466,
            "utime": 132,
            "utimes": 235,
            "utimensat": 280,
            "futimesat": 261,
            "memfd_create": 319,
            "memfd_secret": 447,
            "pidfd_send_signal": 424,
            "pidfd_getfd": 438,
            "rt_sigqueueinfo": 129,
            "rt_tgsigqueueinfo": 297,
            "kill": 62,
            "unshare": 272,
            "clone": 56,
            "clone3": 435,
        },
    ),
}
_ARCH["arm64"] = _ARCH["aarch64"]
_ARCH["amd64"] = _ARCH["x86_64"]


def _bpf(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("=HBBI", code, jt, jf, k)


def _deny_if_arg0(nr: int, mask: int, err: int) -> list[bytes]:
    """nr with (arg0 & mask) != 0 -> errno, nr otherwise -> allow. Only the
    low 32 bits are tested: the kernel reads pid_t / clone flags as int."""
    return [
        _bpf(_BPF_JEQ_K, 0, 4, nr),
        _bpf(_BPF_LD_W_ABS, 0, 0, _SECCOMP_ARG0_LO),
        _bpf(_BPF_JSET_K, 0, 1, mask),
        _bpf(_BPF_RET_K, 0, 0, _RET_ERRNO | err),
        _bpf(_BPF_RET_K, 0, 0, _RET_ALLOW),
    ]


def denied_syscalls(machine: str) -> list[str]:
    """Names that always fail (EACCES for socket, EPERM for the rest)."""
    names = ["socket", *_DENY_COMMON]
    if machine in ("x86_64", "amd64"):
        names += list(_DENY_X86_ONLY)
    return names


def seccomp_program(machine: str) -> bytes:
    arch, nrs = _ARCH[machine]
    prog = [
        _bpf(_BPF_LD_W_ABS, 0, 0, 4),  # seccomp_data.arch
        _bpf(_BPF_JEQ_K, 1, 0, arch),
        _bpf(_BPF_RET_K, 0, 0, _RET_KILL_PROCESS),  # other ABIs (i386, x32): kill
        _bpf(_BPF_LD_W_ABS, 0, 0, 0),  # seccomp_data.nr
    ]
    if machine in ("x86_64", "amd64"):
        prog += [_bpf(_BPF_JGE_K, 0, 1, 0x40000000), _bpf(_BPF_RET_K, 0, 0, _RET_KILL_PROCESS)]
    for name in denied_syscalls(machine):
        err = errno.EACCES if name == "socket" else errno.EPERM
        prog += [_bpf(_BPF_JEQ_K, 0, 1, nrs[name]), _bpf(_BPF_RET_K, 0, 0, _RET_ERRNO | err)]
    # clone3 passes its flags in memory seccomp cannot read: ENOSYS makes
    # glibc fall back to clone(2), whose flags it can
    prog += [
        _bpf(_BPF_JEQ_K, 0, 1, nrs["clone3"]),
        _bpf(_BPF_RET_K, 0, 0, _RET_ERRNO | errno.ENOSYS),
    ]
    # these load arg0, so each block ends in a return
    # kill(pid < 0): -1 is "every process I may signal", -pgid another group
    prog += _deny_if_arg0(nrs["kill"], 0x80000000, errno.EPERM)
    # no new user namespace (it would hand the test fresh capabilities)
    prog += _deny_if_arg0(nrs["unshare"], _CLONE_NEWUSER, errno.EPERM)
    prog += _deny_if_arg0(nrs["clone"], _CLONE_NEWUSER, errno.EPERM)
    prog.append(_bpf(_BPF_RET_K, 0, 0, _RET_ALLOW))
    return b"".join(prog)


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def apply_seccomp(libc: ctypes.CDLL) -> None:
    machine = platform.machine().lower()
    if machine not in _ARCH:
        raise OSError(f"seccomp: unsupported machine {machine}")
    raw = seccomp_program(machine)
    buf = ctypes.create_string_buffer(raw, len(raw))
    prog = _SockFprog(len(raw) // 8, ctypes.cast(buf, ctypes.c_void_p))
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter refused")


# --- landlock ----------------------------------------------------------------

_SYS_CREATE_RULESET = 444  # same number on every architecture (generic table)
_SYS_ADD_RULE = 445
_SYS_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1

_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_TRUNCATE = 1 << 14
_FS_IOCTL_DEV = 1 << 15
_FILE_ONLY = _FS_EXECUTE | _FS_WRITE_FILE | _FS_READ_FILE | _FS_TRUNCATE | _FS_IOCTL_DEV


def _fs_mask(abi: int) -> int:
    if abi >= 5:
        return (1 << 16) - 1
    if abi >= 3:
        return (1 << 15) - 1
    if abi >= 2:
        return (1 << 14) - 1
    return (1 << 13) - 1


def landlock_abi(libc: ctypes.CDLL) -> int:
    abi = libc.syscall(_SYS_CREATE_RULESET, None, 0, _CREATE_RULESET_VERSION)
    return int(abi) if abi > 0 else 0


def apply_landlock(libc: ctypes.CDLL, abi: int, ro: list[str], rw: list[str]) -> list[str]:
    handled_fs = _fs_mask(abi)
    handled_net = 0b11 if abi >= 4 else 0  # bind + connect TCP: no rule = denied
    scoped = 0b11 if abi >= 6 else 0  # abstract unix sockets + signals
    if abi >= 6:
        attr = struct.pack("=QQQ", handled_fs, handled_net, scoped)
    elif abi >= 4:
        attr = struct.pack("=QQ", handled_fs, handled_net)
    else:
        attr = struct.pack("=Q", handled_fs)
    abuf = ctypes.create_string_buffer(attr, len(attr))
    fd = libc.syscall(_SYS_CREATE_RULESET, abuf, len(attr), 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    read = _FS_EXECUTE | _FS_READ_FILE | _FS_READ_DIR
    applied = [f"landlock-abi{abi}"]
    try:
        for paths, access in ((ro, read), (rw, handled_fs)):
            for path in paths:
                try:
                    pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
                except OSError:
                    continue  # optional system path missing on this host
                try:
                    allowed = access & handled_fs
                    if not os.path.isdir(path):
                        allowed &= _FILE_ONLY
                    rule = ctypes.create_string_buffer(struct.pack("=Qi", allowed, pfd), 12)
                    if libc.syscall(_SYS_ADD_RULE, fd, _RULE_PATH_BENEATH, rule, 0) != 0:
                        raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}")
                finally:
                    os.close(pfd)
        if libc.syscall(_SYS_RESTRICT_SELF, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)
    if handled_net:
        applied.append("landlock-net")
    if scoped:
        applied.append("landlock-scope")
    return applied


# --- rlimits -----------------------------------------------------------------


def _uid_thread_count() -> int:
    """Threads of this uid: RLIMIT_NPROC counts threads, not processes."""
    uid = os.getuid()
    count = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0
    for name in names:
        if not name.isdigit():
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid == uid:
                count += len(os.listdir(f"/proc/{name}/task"))
        except OSError:
            continue
    return count


# the Linux default `ulimit -s`; see apply_rlimits
DEFAULT_STACK_BYTES = 8 * 1024 * 1024


def apply_rlimits(cfg: dict) -> None:
    def cap(which: int, value: int) -> None:
        _soft, hard = resource.getrlimit(which)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(which, (value, value))

    cap(resource.RLIMIT_CORE, 0)
    cap(resource.RLIMIT_CPU, int(cfg.get("cpu_seconds", 60)))
    if cfg.get("memory_bytes"):
        cap(resource.RLIMIT_AS, int(cfg["memory_bytes"]))
    # glibc reserves RLIMIT_STACK of address space for every new thread, and
    # Node starts several: a host with `ulimit -s` 16 MB (GitHub's runner)
    # would eat into RLIMIT_AS twice as fast. A fixed cap keeps the address
    # space a test gets the same on every host.
    cap(resource.RLIMIT_STACK, int(cfg.get("stack_bytes", DEFAULT_STACK_BYTES)))
    cap(resource.RLIMIT_FSIZE, int(cfg.get("fsize_bytes", 8 * 1024 * 1024)))
    cap(resource.RLIMIT_NOFILE, int(cfg.get("nofile", 64)))
    # RLIMIT_NPROC counts every thread of this uid, so the cap is "what
    # already runs + a small margin": a fork bomb stops after the margin
    cap(resource.RLIMIT_NPROC, _uid_thread_count() + int(cfg.get("nproc_extra", 16)))


def drop_privileges(uid: int, gid: int) -> None:
    """Become uid:gid for good (needs root / CAP_SETUID; raises otherwise)."""
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() != uid or os.geteuid() != uid or os.getgid() != gid:
        raise OSError(errno.EPERM, f"still uid {os.geteuid()} after setuid({uid})")
    try:
        os.setuid(0)
    except PermissionError:
        return
    raise OSError(errno.EPERM, "could regain root after dropping privileges")


def join_cgroup(path: str) -> None:
    """Move this process (and so everything it starts) into a leaf cgroup the
    caller created with memory.max / pids.max."""
    with open(os.path.join(path, "cgroup.procs"), "w", encoding="ascii") as fh:
        fh.write(str(os.getpid()))


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--":
        print("usage: _jail.py <config.json> -- argv...", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        cfg = json.load(fh)
    cmd = argv[3:]
    applied: list[str] = []
    try:
        libc = _libc()
        if cfg.get("cgroup"):
            join_cgroup(str(cfg["cgroup"]))
            applied.append("cgroup")
        if cfg.get("uid") is not None:
            drop_privileges(int(cfg["uid"]), int(cfg.get("gid", cfg["uid"])))
            applied.append(f"uid{int(cfg['uid'])}")
        apply_rlimits(cfg)
        applied.append("rlimits")
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "no_new_privs")
        abi = landlock_abi(libc)
        min_abi = int(cfg.get("min_landlock_abi", 6))
        if cfg.get("require_landlock", True) and abi < max(1, min_abi):
            if not abi:
                raise OSError(errno.ENOSYS, "landlock not available on this kernel")
            raise OSError(
                errno.ENOSYS,
                f"landlock ABI {abi} is below the required {min_abi} "
                "(signal and abstract-socket scoping need ABI 6, Linux 6.12+)",
            )
        if abi:
            applied += apply_landlock(libc, abi, list(cfg.get("ro", [])), list(cfg.get("rw", [])))
        apply_seccomp(libc)
        applied.append("seccomp")
    except Exception as exc:  # noqa: BLE001 - any failure means: do not run the test
        print(f"ido-jail: FAILED {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return EXIT_JAIL_FAILED
    for fd in cfg.get("keep_fds") or []:
        os.set_inheritable(int(fd), True)  # the result channel (see sandbox.run_jail)
    print(f"ido-jail: applied {','.join(applied)}", file=sys.stderr, flush=True)
    os.chdir(cfg.get("cwd") or "/")
    env = {str(k): str(v) for k, v in dict(cfg.get("env") or {}).items()}
    try:
        os.execve(cmd[0], cmd, env)
    except OSError as exc:
        print(f"ido-jail: exec failed: {exc}", file=sys.stderr, flush=True)
        return 126
    return 0  # pragma: no cover - execve does not return


if __name__ == "__main__":
    sys.exit(main(sys.argv))
