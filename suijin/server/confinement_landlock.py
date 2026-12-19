"""Linux filesystem jail via Landlock, as a tiny exec helper.

Landlock (Linux >= 5.13) is a kernel LSM every process can opt into with no
privileges, no setuid and no user namespace - so it works on a normal host
AND inside a container, the two places the agent actually runs on Linux
(bwrap needs a user namespace, which docker's default seccomp drops).

Usage (built by :func:`suijin.server.confinement.wrap_exec`)::

    python -m suijin.server.confinement_landlock --allow DIR [--allow DIR ...] -- CMD...

The helper restricts ITSELF to deny-by-default file writes/removals/creations
everywhere, re-allowing the given directories (and their submounts), then
execs CMD - children inherit the domain, so a ``/bin/sh -c 'x > /etc/y'``
wrapper is covered exactly like the macOS sandbox-exec profile.

Only the write-ish rights are handled: reads and network stay free (the
agent probes targets for a living), matching ``confinement._sandbox_profile``.

Honesty is the contract (confinement.py's own): if the jail cannot be
applied the helper exits 126 with the reason on stderr - it NEVER runs the
command unsandboxed.
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys

#: landlock_create_ruleset / add_rule / restrict_self syscall numbers by machine
_SYSCALLS = {
    "x86_64": (444, 445, 446),
    "aarch64": (444, 445, 446),
    "riscv64": (444, 445, 446),
    "loongarch64": (444, 445, 446),
    "i686": (442, 443, 444),
    "i386": (442, 443, 444),
}

_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1

# fs access bits (landlock(7)); WRITE/REMOVE/MAKE_* exist since ABI 1, REFER since 2, TRUNCATE since 3
_FS_WRITE_FILE = 1 << 1
_FS_REMOVE_DIR = 1 << 4
_FS_REMOVE_FILE = 1 << 5
_FS_MAKE_CHAR = 1 << 6
_FS_MAKE_DIR = 1 << 7
_FS_MAKE_REG = 1 << 8
_FS_MAKE_SOCK = 1 << 9
_FS_MAKE_FIFO = 1 << 10
_FS_MAKE_BLOCK = 1 << 11
_FS_MAKE_SYM = 1 << 12
_FS_REFER = 1 << 13
_FS_TRUNCATE = 1 << 14

_PR_SET_NO_NEW_PRIVS = 38


def abi_version() -> int:
    """The Landlock ABI the running kernel supports, or 0 when it does not.

    Honest probe, never a platform guess: a positive answer IS the ABI
    version; ENOSYS/EPERM/EOPNOTSUPP all mean "not available here"."""
    nums = _SYSCALLS.get(platform.machine())
    if nums is None:
        return 0
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        result = libc.syscall(nums[0], None, ctypes.c_size_t(0), ctypes.c_uint32(_CREATE_RULESET_VERSION))
        return int(result) if result and int(result) > 0 else 0
    except Exception:  # noqa: BLE001 - a failed probe is an honest no
        return 0


def write_rights(abi: int) -> int:
    """The handled (and allowed) write-ish access bits for this ABI."""
    rights = (_FS_WRITE_FILE | _FS_REMOVE_DIR | _FS_REMOVE_FILE | _FS_MAKE_CHAR | _FS_MAKE_DIR
              | _FS_MAKE_REG | _FS_MAKE_SOCK | _FS_MAKE_FIFO | _FS_MAKE_BLOCK | _FS_MAKE_SYM)
    if abi >= 2:
        rights |= _FS_REFER  # a cross-directory rename inside the folder would be denied without it
    if abi >= 3:
        rights |= _FS_TRUNCATE  # truncate(2)/O_TRUNC would otherwise escape the jail
    return rights


def apply(allow_dirs: list[str]) -> None:
    """Restrict this process. Raises OSError with the exact reason on failure."""
    nums = _SYSCALLS.get(platform.machine())
    if nums is None:
        raise OSError(f"no landlock syscall numbers for {platform.machine()}")
    abi = abi_version()
    if abi < 1:
        raise OSError("landlock is not available on this kernel")
    rights = write_rights(abi)
    libc = ctypes.CDLL(None, use_errno=True)

    class _RulesetAttr(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    attr = _RulesetAttr(rights)
    ruleset_fd = libc.syscall(nums[0], ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if ruleset_fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, f"landlock_create_ruleset: {os.strerror(err)}")

    class _PathBeneathAttr(ctypes.Structure):
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    try:
        for directory in allow_dirs:
            # O_PATH opens a directory without needing read access or following what is not there
            fd = os.open(directory, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = _PathBeneathAttr(rights, fd)
                if libc.syscall(nums[1], ruleset_fd, _RULE_PATH_BENEATH, ctypes.byref(rule), ctypes.c_uint32(0)) < 0:
                    err = ctypes.get_errno()
                    raise OSError(err, f"landlock_add_rule({directory}): {os.strerror(err)}")
            finally:
                os.close(fd)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            err = ctypes.get_errno()
            raise OSError(err, f"prctl(NO_NEW_PRIVS): {os.strerror(err)}")
        if libc.syscall(nums[2], ruleset_fd, ctypes.c_uint32(0)) < 0:
            err = ctypes.get_errno()
            raise OSError(err, f"landlock_restrict_self: {os.strerror(err)}")
    finally:
        os.close(ruleset_fd)


def main(argv: list[str]) -> int:
    allow: list[str] = []
    rest = list(argv)
    while rest and rest[0] != "--":
        if rest[0] == "--allow" and len(rest) > 1:
            allow.append(rest[1])
            rest = rest[2:]
        else:
            rest = rest[1:]
    command = rest[1:] if rest and rest[0] == "--" else []
    if not command:
        print("usage: confinement_landlock --allow DIR [...] -- CMD [...]", file=sys.stderr)
        return 126
    try:
        apply(allow)
    except OSError as error:
        # FAIL CLOSED, and say why: never run the command unsandboxed.
        print(f"landlock jail failed: {error}", file=sys.stderr)
        return 126
    try:
        os.execvp(command[0], command)
    except OSError as error:
        print(f"landlock helper could not exec {command[0]}: {error}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
