"""LSF-like table formatting for the command-line clients."""

import time
from dataclasses import dataclass

from . import __version__, EMULATOR_NAME
from .models import Job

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
