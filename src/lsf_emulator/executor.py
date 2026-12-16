"""Local execution of job scripts: spawn, wait and signal process groups.

Every job runs as ``/bin/sh <script>`` in a process group of its own, so the
spawned pid is also the process group id. The daemon signals the whole group to
reach the job's grandchildren as well.
"""

import contextlib
import logging
import os
import shlex
import signal
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .errors import LsfError
from .models import Job


@dataclass(frozen=True)
class Spawned:
    """A started job process; ``pgid`` equals ``pid`` in its own group."""

    pid: int
    pgid: int
    output_writers: tuple[threading.Thread, ...] = ()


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
    base: Mapping[str, str], job: Job, *, hostname: str, script_path: Path,
    submit_host: str | None = None,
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
            "LSB_SUBMIT_HOST": submit_host or hostname,
            "LSB_EXEC_HOST": hostname,
            "LSB_SUBMIT_DIR": job.cwd,
            "LSB_JOBFILENAME": str(script_path),
            "LSB_OUTPUTFILE": (
                job.stdout_path if job.stdout_path is not None else job.output_spool
            ),
            "LSB_ERRORFILE": (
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
    stdout_destination: Path | None = None,
    stderr_destination: Path | None = None,
    stdout_overwrite: bool = False,
    stderr_overwrite: bool = False,
    command: list[str] | None = None,
) -> Spawned:
    """Start ``script_path`` in a new process group with its streams redirected.

    Uses ``posix_spawn`` rather than ``fork`` because the daemon is
    multi-threaded. ``setpgroup=0`` makes the child the leader of a fresh
    process group, so its pid is the pgid callers should signal. (``setsid``
    would isolate the session too, but ``posix_spawn`` only supports it on
    platforms providing ``POSIX_SPAWN_SETSID``; this one does not.)
    """
    command = command or ["/bin/sh", str(script_path)]
    file_actions = [(os.POSIX_SPAWN_OPEN, 0, str(stdin_path), os.O_RDONLY, 0o666)]
    writers = []
    output_writers = []
    streams = (
        (1, stdout_path, stdout_destination, stdout_overwrite),
        (2, stderr_path, stderr_destination, stderr_overwrite),
    )
    # An overwrite target shared by both streams is truncated exactly once,
    # before either writer starts; all handles then append to the file.
    overwrite_targets: dict[Path, bool] = {}
    for _fd, _spool, destination, overwrite in streams:
        if destination is not None:
            overwrite_targets[destination] = (
                overwrite_targets.get(destination, False) or overwrite
            )
    for destination, overwrite in overwrite_targets.items():
        if overwrite:
            with destination.open("wb"):
                pass
    with contextlib.ExitStack() as cleanup, contextlib.ExitStack() as child_fds:
        for fd, spool, destination, _overwrite in streams:
            if destination is None:
                file_actions.append((
                    os.POSIX_SPAWN_OPEN, fd, str(spool),
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644,
                ))
                continue
            # The destination may be shared by many jobs. Keep a separate
            # spool for bpeek and append to the user's file.
            files = cleanup.enter_context(contextlib.ExitStack())
            target = files.enter_context(destination.open("ab"))
            capture = files.enter_context(spool.open("wb"))
            reader, writer = os.pipe()
            child_fds.callback(os.close, writer)
            source = files.enter_context(os.fdopen(reader, "rb", buffering=0))
            file_actions.append((os.POSIX_SPAWN_DUP2, writer, fd))
            writers.append((files, source, capture, target))
        pid = os.posix_spawn(
            command[0], command, dict(env), file_actions=file_actions, setpgroup=0,
        )
        for files, source, capture, target in writers:
            writer = threading.Thread(
                target=_mirror_output, args=(files.pop_all(), source, capture, target),
                daemon=True,
            )
            writer.start()
            output_writers.append(writer)
    return Spawned(pid=pid, pgid=pid, output_writers=tuple(output_writers))


def _mirror_output(
    files: contextlib.ExitStack, source: BinaryIO, spool: BinaryIO, target: BinaryIO
) -> None:
    with files:
        destinations = [spool, target]
        while chunk := source.read(65536):
            for destination in destinations[:]:
                try:
                    destination.write(chunk)
                    destination.flush()
                except OSError:
                    logging.exception("could not write job output to %s", destination.name)
                    destinations.remove(destination)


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
