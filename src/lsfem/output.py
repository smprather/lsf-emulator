"""LSF-like table formatting for the command-line clients."""

import signal
import time
from dataclasses import dataclass

from . import __version__, EMULATOR_NAME
from .models import FINISHED, PEND, PSUSP, Job

#: The bjobs columns and their fixed widths, in LSF's default layout.
_BJOBS_COLUMNS = (
    ("JOBID", 8),
    ("USER", 8),
    ("STAT", 6),
    ("QUEUE", 11),
    ("FROM_HOST", 12),
    ("EXEC_HOST", 12),
    ("JOB_NAME", 11),
)


def format_time(ts: float) -> str:
    """A timestamp the way LSF prints them: ``Dec  8 02:34``."""
    return time.strftime("%b %e %H:%M", time.localtime(ts))


def format_full_time(ts: float) -> str:
    """The long-format timestamp: ``Mon Nov 29 14:08:35``."""
    return time.strftime("%a %b %e %H:%M:%S", time.localtime(ts))


def truncate_name(name: str, width: int) -> str:
    """LSF's long-name display: a leading ``*`` and the name's tail."""
    if len(name) <= width:
        return name
    return "*" + name[-(width - 1):]


def bjobs_table(jobs: list[Job], *, host: str, wide: bool = False) -> str:
    """The default bjobs table: header plus one row per job."""
    rows = [
        [
            job.display_id(),
            job.user,
            job.status,
            job.queue,
            host,
            job.exec_host or "",
            job.name,
        ]
        for job in jobs
    ]
    widths: list[int] = []
    for position, (_, base) in enumerate(_BJOBS_COLUMNS):
        content = max((len(row[position]) for row in rows), default=0)
        if wide:
            widths.append(max(base, content))
        elif position == 0:
            # The job ID column grows so array elements stay aligned.
            widths.append(max(base, content))
        else:
            widths.append(base)

    def line(values: list[str]) -> str:
        cells = []
        for position, value in enumerate(values):
            width = widths[position]
            if _BJOBS_COLUMNS[position][0] == "JOB_NAME":
                value = truncate_name(value, width)
            cells.append(value[:width].ljust(width))
        return "".join(cells)

    lines = [line([header for header, _ in _BJOBS_COLUMNS]) + "SUBMIT_TIME"]
    lines.extend(
        line(row) + format_time(job.submit_time)
        for row, job in zip(rows, jobs)
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class StateTotals:
    """One bhist row: seconds spent in each state by one job."""

    display_id: str
    user: str
    name: str
    states: dict[str, int]
    total: int


#: bhist's state columns, in LSF's order.
_BHIST_STATES = ("PEND", "PSUSP", "RUN", "USUSP", "SSUSP", "UNKWN")


#: Continuation lines of bjobs -l align here, as in LSF's output.
_LONG_INDENT = " " * 21


def bjobs_long(jobs: list[Job], *, host: str, home: str) -> str:
    """The bjobs -l long format: one block per job, separated by blank lines."""
    return "\n\n".join(_long_entry(job, host=host, home=home) for job in jobs)


def _long_entry(job: Job, *, host: str, home: str) -> str:
    lines = [
        f"Job <{job.display_id()}>, User <{job.user}>, Project <{job.project}>,"
        f" Status <{job.status}>, Queue <{job.queue}>, Command <{job.command}>"
    ]
    lines.append(
        f"{_LONG_INDENT}{format_full_time(job.submit_time)}:"
        f" Submitted from host <{host}>, CWD <{job.cwd}>;"
    )
    if job.start_time is not None:
        lines.append(
            f"{_LONG_INDENT}{format_full_time(job.start_time)}:"
            f" Started on <{job.exec_host or host}>, Execution Home <{home}>,"
            f" Execution CWD <{job.cwd}>;"
        )
    if job.status in FINISHED and job.end_time is not None:
        lines.append(
            f"{_LONG_INDENT}{format_full_time(job.end_time)}: {_completion(job)}"
        )
    if job.status in (PEND, PSUSP) and job.reason:
        lines.extend(
            [
                "",
                "PENDING REASON",
                f"The job was not dispatched for reason: {job.reason}.",
            ]
        )
    return "\n".join(lines)


def _completion(job: Job) -> str:
    """LSF's closing line for a finished job."""
    if job.term_signal is not None:
        if job.reason in ("TERM_ADMIN", "TERM_RUNLIMIT"):
            text = f"Killed by {job.reason}."
        else:
            text = f"Terminated by signal {_signal_name(job.term_signal)}."
    elif job.exit_code:
        text = f"Exited with exit code {job.exit_code}."
    else:
        text = "Done successfully."
    if job.cpu_s is not None:
        text += f" The CPU time used is {job.cpu_s:.1f} seconds."
    return text


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name.removeprefix("SIG")
    except ValueError:
        return str(number)


def bhist_table(rows: list[StateTotals]) -> str:
    """The bhist summary table of state durations."""
    header = (
        f"{'JOBID':<8}{'USER':<8}{'JOB_NAME':<10}"
        + "".join(f"{state:<8}" for state in _BHIST_STATES)
        + "TOTAL"
    )
    lines = ["Summary of time in seconds spent in various states:", header]
    for row in rows:
        cells = "".join(f"{row.states.get(state, 0):<8}" for state in _BHIST_STATES)
        lines.append(
            f"{row.display_id:<8}{row.user:<8}"
            f"{truncate_name(row.name, 10):<10}{cells}{row.total}"
        )
    return "\n".join(lines)


def version_line(command: str) -> str:
    """A ``-V`` line that is honest about being an emulator."""
    return f"{command} {__version__} ({EMULATOR_NAME})"
