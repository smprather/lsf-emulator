"""Launch jobs in a private Linux mount and hostname namespace."""

import ctypes
import os
import shutil
import socket
import sys
from pathlib import Path

# Linux mount(2) flags.
_MS_RDONLY = 1
_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8


def command(
    hostname: str, hidden_paths: tuple[Path, ...],
    script: Path | None = None, stdin: Path | None = None,
) -> list[str]:
    unshare = shutil.which("unshare")
    if unshare is None:
        raise FileNotFoundError("the unshare executable is required")
    argv = [
        os.path.abspath(unshare), "--user", "--map-root-user", "--mount", "--uts",
        "--propagation", "private", "--", sys.executable, "-I", str(Path(__file__).resolve()),
        hostname, str(script or ""), str(stdin or ""),
    ]
    # A mount on an ancestor already hides all its descendants.
    paths = set(hidden_paths)
    argv.extend(str(path) for path in hidden_paths if paths.isdisjoint(path.parents))
    return argv


def _configure(hostname: str, paths: list[str]) -> None:
    socket.sethostname(hostname)
    os.chdir("/")
    if not paths:
        return
    mount = ctypes.CDLL(None, use_errno=True).mount
    mount.argtypes = (
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p,
    )
    flags = _MS_RDONLY | _MS_NOSUID | _MS_NODEV | _MS_NOEXEC
    for path in paths:
        if mount(b"tmpfs", os.fsencode(path), b"tmpfs", flags, b"size=4k") != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), path)


def _run() -> int:
    hostname, script, stdin, *paths = sys.argv[1:]
    try:
        if not script:
            _configure(hostname, paths)
            return 0
        # Open the spool script before hiding paths. Open the job's input
        # after mounting so it is read from the execution host's view.
        with open(script, "rb") as source:
            _configure(hostname, paths)
            if stdin:
                with open(stdin, "rb") as job_input:
                    os.dup2(job_input.fileno(), 0)
            fd = source.fileno()
            os.set_inheritable(fd, True)
            os.execv("/bin/sh", ["/bin/sh", f"/proc/self/fd/{fd}"])
    except OSError as exc:
        print(f"Execution host <{hostname}>: {exc}", file=sys.stderr)
        return 126


if __name__ == "__main__":
    raise SystemExit(_run())
