"""Local execution of job scripts: spawn, wait and signal process groups.

Every job runs as ``/bin/sh <script>`` in a process group of its own, so the
spawned pid is also the process group id. The daemon signals the whole group to
reach the job's grandchildren as well.
"""

import os
import shlex
import signal
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import LsfError
from .models import Job


@dataclass(frozen=True)
class Spawned:
    """A started job process; ``pgid`` equals ``pid`` in its own group."""

    pid: int
    pgid: int


@dataclass(frozen=True)
class JobExit:
    """How a job process ended, with the resources it used.

    Exactly one of ``exit_code`` and ``term_signal`` is set: the exit code for
    a normal exit, the signal number for a killed process.
    """

    exit_code: int | None
    term_signal: int | None
    cpu_s: float
    maxrss_kb: int


def build_script(command: str, cwd: str, mem_limit_mb: int | None) -> str:
    """The ``/bin/sh`` script the executor runs for one job.

    The script changes into the job's directory and, when the job has a memory
    limit, caps the address space with ``ulimit -v`` (in KB, as LSF's ``-M`` is
    in MB). Commands that cannot honour the cap simply ignore the error.
    """
    lines = ["#!/bin/sh", f"cd -- {shlex.quote(cwd)} || exit 126"]
    if mem_limit_mb is not None:
        lines.append(f"ulimit -v {mem_limit_mb * 1024} 2>/dev/null")
    lines.append(command)
    return "\n".join(lines) + "\n"


def job_environment(
    base: Mapping[str, str], job: Job, *, hostname: str, script_path: Path
) -> dict[str, str]:
    """The submitting environment with LSF's job-execution variables set.

    Every inherited ``LSB_`` variable is dropped first, so a job submitted from
    inside another job never sees its parent's values.
    """
    env = {key: value for key, value in base.items() if not key.startswith("LSB_")}
    env.update(
        {
            "LSB_JOBID": str(job.id),
            "LSB_JOBINDEX": str(job.index),
            "LSB_JOBNAME": job.name,
            "LSB_QUEUE": job.queue,
            "LSB_PROJECT": job.project,
            "LSB_HOSTS": " ".join([hostname] * job.slots),
            "LSB_SUBMIT_HOST": hostname,
            "LSB_EXEC_HOST": hostname,
            "LSB_SUBMIT_DIR": job.cwd,
            "LSB_JOBFILENAME": str(script_path),
            "LSB_OUTPUTFILE": (
                job.stdout_path if job.stdout_path is not None else job.output_spool
            ),
            "LSB_ERRORFFILE": (
                job.stderr_path if job.stderr_path is not None else job.error_spool
            ),
        }
    )
    if job.array_id is not None:
        env["LSB_ARRAY_JOBID"] = str(job.id)
    return env


def spawn(
    script_path: Path,
    env: Mapping[str, str],
    *,
    stdin_path: Path,
    stdout_path: Path,
    stderr_path: Path,
) -> Spawned:
    """Start ``script_path`` in a new process group with its streams redirected.

    Uses ``posix_spawn`` rather than ``fork`` because the daemon is
    multi-threaded. ``setpgroup=0`` makes the child the leader of a fresh
    process group, so its pid is the pgid callers should signal. (``setsid``
    would isolate the session too, but ``posix_spawn`` only supports it on
    platforms providing ``POSIX_SPAWN_SETSID``; this one does not.)
    """
    file_actions = [
        (os.POSIX_SPAWN_OPEN, 0, str(stdin_path), os.O_RDONLY, 0o666),
        (
            os.POSIX_SPAWN_OPEN,
            1,
            str(stdout_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o644,
        ),
        (
            os.POSIX_SPAWN_OPEN,
            2,
            str(stderr_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o644,
        ),
    ]
    pid = os.posix_spawn(
        "/bin/sh",
        ["/bin/sh", str(script_path)],
        dict(env),
        file_actions=file_actions,
        setpgroup=0,
    )
    return Spawned(pid=pid, pgid=pid)


def wait(pid: int) -> JobExit:
    """Wait for the child ``pid`` to finish and report how it ended.

    Safe to call concurrently from different threads for different pids: each
    call waits on its own child.
    """
    while True:
        try:
            _, status, usage = os.wait4(pid, 0)
        except InterruptedError:
            continue
        break
    code = os.waitstatus_to_exitcode(status)
    return JobExit(
        exit_code=code if code >= 0 else None,
        term_signal=-code if code < 0 else None,
        cpu_s=usage.ru_utime + usage.ru_stime,
        maxrss_kb=usage.ru_maxrss,
    )


def signal_group(pgid: int, sig: int) -> None:
    """Send ``sig`` to every process in the group.

    ``ProcessLookupError`` propagates when the group is already gone; callers
    decide whether that is an error.
    """
    os.killpg(pgid, sig)


def parse_signal(text: str) -> int:
    """A signal number from a name (``"TERM"``, case-insensitive) or a number."""
    if text.isascii() and text.isdigit():
        return int(text)
    value = getattr(signal, "SIG" + text.upper(), None)
    if isinstance(value, signal.Signals):
        return int(value)
    raise LsfError(f"Unknown signal {text}.")
