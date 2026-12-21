"""The job data model and LSF job-name/array parsing."""

import re
from dataclasses import MISSING, dataclass

from .errors import LsfError

PEND, RUN, DONE, EXIT = "PEND", "RUN", "DONE", "EXIT"
PSUSP, USUSP, SSUSP, UNKWN = "PSUSP", "USUSP", "SSUSP", "UNKWN"
FINISHED = (DONE, EXIT)
SUSPENDED = (PSUSP, USUSP, SSUSP)

_BAD_JOB_NAME = "Bad job name. Job not submitted."
_ARRAY_NAME = re.compile(
    r"^(?P<name>[^\[\]]*)\[(?P<indices>[^\[\]]*)\](?:%(?P<max_running>\d+))?\Z"
)


@dataclass(frozen=True)
class JobName:
    """A parsed LSF ``-J`` job name, with array indices when present."""

    name: str
    indices: tuple[int, ...] | None
    max_running: int = 0


@dataclass(frozen=True)
class Job:
    """Everything known about one submitted job or array element."""

    id: int
    index: int
    array_id: int | None
    name: str
    user: str
    queue: str
    project: str
    status: str
    submit_time: float
    start_time: float | None
    end_time: float | None
    exit_code: int | None
    term_signal: int | None
    slots: int
    mem_request_mb: int
    mem_limit_mb: int | None
    runtime_limit_s: int | None
    command: str
    cwd: str
    stdin_path: str | None
    stdout_path: str | None
    stderr_path: str | None
    output_spool: str
    error_spool: str
    pgid: int | None
    exec_host: str | None
    priority: int
    reason: str
    cpu_s: float | None = None
    maxrss_kb: int | None = None
    dependencies: str = ""
    resource_requirement: str = ""
    stdout_overwrite: bool = False
    stderr_overwrite: bool = False
    output_note: str = ""
    pending_limit_s: int | None = None

    def display_id(self) -> str:
        """The ID LSF shows: ``12`` for a job, ``12[4]`` for an array element."""
        if self.index == 0 and self.array_id is None:
            return str(self.id)
        return f"{self.id}[{self.index}]"


def job_from_dict(data: dict) -> Job:
    """Rebuild a Job from its JSON form (see ``daemon.job_dict``).

    Fields added after the data was written fall back to their defaults, so
    an older daemon's reply still decodes; a missing required field fails.
    """
    values = {}
    for name, field in Job.__dataclass_fields__.items():
        if name in data:
            values[name] = data[name]
        elif field.default is MISSING:
            raise KeyError(name)
        else:
            values[name] = field.default
    return Job(**values)


def parse_job_name(text: str) -> JobName:
    """Parse LSF ``-J`` syntax such as ``name[1-10:2,20]%5``."""
    if "[" not in text:
        return JobName(text, None, 0)
    match = _ARRAY_NAME.match(text)
    if match is None:
        raise LsfError(_BAD_JOB_NAME)
    return JobName(
        name=match.group("name"),
        indices=_parse_indices(match.group("indices")),
        max_running=int(match.group("max_running") or 0),
    )


def _parse_indices(text: str) -> tuple[int, ...]:
    indices: list[int] = []
    for part in text.split(","):
        indices.extend(_parse_index_part(part.strip()))
    if len(set(indices)) != len(indices):
        raise LsfError(_BAD_JOB_NAME)
    return tuple(indices)


def _parse_index_part(part: str) -> list[int]:
    bounds, has_step, step_text = part.partition(":")
    if has_step and ":" in step_text:
        raise LsfError(_BAD_JOB_NAME)
    start_text, has_range, end_text = bounds.partition("-")
    if not has_range:
        if has_step:
            raise LsfError(_BAD_JOB_NAME)
        return [_positive_int(start_text)]
    start = _positive_int(start_text)
    end = _positive_int(end_text)
    step = _positive_int(step_text) if has_step else 1
    if end < start:
        raise LsfError(_BAD_JOB_NAME)
    return list(range(start, end + 1, step))


def _positive_int(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise LsfError(_BAD_JOB_NAME)
    value = int(text)
    if value <= 0:
        raise LsfError(_BAD_JOB_NAME)
    return value
