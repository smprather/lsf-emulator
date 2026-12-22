"""bsub: submit jobs to the LSF emulator."""

import getpass
import os
import re
import shlex
import sys
from dataclasses import dataclass

from ..client import call
from ..config import Roots, load_settings, memory_to_mb, parse_minutes
from ..errors import LsfError
from ..models import JobName, parse_job_name
from ..resources import resource_sections, selection
from .common import run_main

#: Memory suffixes LSF accepts, mapped to the unit they mean.
_MEMORY_SUFFIXES = {
    "K": "KB", "KB": "KB",
    "M": "MB", "MB": "MB",
    "G": "GB", "GB": "GB",
    "T": "TB", "TB": "TB",
    "P": "PB", "PB": "PB",
    "E": "EB", "EB": "EB",
    "Z": "ZB", "ZB": "ZB",
}

_MEMORY_RE = re.compile(r"(\d+(?:\.\d+)?)([A-Za-z]*)")

#: Options that take a value; everything else starting with "-" is rejected.
_VALUE_OPTIONS = {
    "-J", "-q", "-n", "-R", "-M", "-W", "-ptl", "-o", "-oo", "-e", "-eo",
    "-P", "-i", "-sp", "-cwd", "-outdir", "-w",
}
#: Options that are flags.
_FLAG_OPTIONS = {"-K"}
#: Alternative spellings for one stream; the last option in a group wins.
_STREAM_OPTION_GROUPS = (
    frozenset({"-o", "-oo"}),
    frozenset({"-e", "-eo"}),
)


@dataclass(frozen=True)
class BsubOptions:
    """Everything one bsub command line said, with defaults filled in."""

    job_name: JobName
    #: The ``-q`` queue, or None to use the configured default queue.
    queue: str | None
    slots: int
    mem_request_mb: float
    mem_request_unit: str | None
    mem_limit_mb: float | None
    mem_limit_unit: str | None
    runtime_limit_s: int | None
    project: str
    stdout: str | None
    stderr: str | None
    stdin: str | None
    cwd: str
    priority: int
    wait: bool
    dependencies: str
    command: str | None
    script: str | None
    resource_requirement: str = ""
    stdout_overwrite: bool = False
    stderr_overwrite: bool = False
    pending_limit_s: int | None = None


def parse_job_name_option(text: str) -> JobName:
    return parse_job_name(text)


def parse_memory(text: str) -> tuple[float, str | None]:
    """A memory amount and its explicit unit: ``512``, ``512M``, ``10GB``."""
    match = _MEMORY_RE.fullmatch(text.strip())
    if match is None:
        raise ValueError(text)
    suffix = match.group(2).upper()
    if not suffix:
        return float(match.group(1)), None
    unit = _MEMORY_SUFFIXES.get(suffix)
    if unit is None:
        raise ValueError(text)
    return float(match.group(1)), unit


def parse_resource_requirement(text: str) -> tuple[float, str | None]:
    """The requested memory and its unit from an LSF ``-R`` string.

    Memory is accounted separately from the host selection expression.
    """
    memory: float = 0
    unit: str | None = None
    selection(text)
    for section, expression in resource_sections(text):
        token = f"{section}[{expression}]"
        if section == "rusage" and (usage := re.fullmatch(r"mem\s*=\s*(.+)", expression)):
            value = usage[1]
            try:
                memory, unit = parse_memory(value)
            except ValueError:
                raise LsfError(
                    f"Invalid resource requirement <{token}>. Job not submitted."
                ) from None
            if memory < 0:
                raise LsfError(
                    f"Invalid resource requirement <{token}>. Job not submitted."
                )
        elif section in ("select", "order", "same") or (
            section == "span" and re.fullmatch(r"hosts\s*=\s*1", expression)
        ):
            continue
        else:
            raise LsfError(f"Unsupported resource requirement <{token}>. Job not submitted.")
    return memory, unit


def parse_runtime_limit(text: str) -> int:
    """Seconds from LSF's ``[hour:]minute`` runtime limit."""
    try:
        minutes = parse_minutes(text)
    except ValueError:
        raise LsfError(f"Invalid runtime limit {text}. Job not submitted.") from None
    return minutes * 60


def parse_pending_limit(text: str) -> int:
    """Seconds from LSF's ``[hour:]minute`` pending limit; 0 stays zero."""
    try:
        return parse_minutes(text) * 60
    except ValueError:
        raise LsfError(
            f"Invalid pending time limit {text}. Job not submitted."
        ) from None


def bsub_directives(script: str) -> list[str]:
    """The option tokens of a script's ``#BSUB`` lines."""
    tokens: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("#BSUB") and (
            len(stripped) == 5 or stripped[5].isspace()
        ):
            try:
                tokens.extend(shlex.split(stripped[5:]))
            except ValueError:
                raise LsfError(
                    "Bad #BSUB directive. Job not submitted."
                ) from None
    return tokens


def _runtime_limit(text: str) -> int | None:
    """A -W runtime limit in seconds, or None when it means "no limit"."""
    return parse_runtime_limit(text) or None


def parse_bsub(argv: list[str], stdin_text: str | None) -> BsubOptions:
    """One bsub command line (and job script, if any) as options."""
    values, flags, command_tokens = _parse_tokens(argv)
    script = None
    if not command_tokens:
        if stdin_text is None:
            raise LsfError("No command or job script. Job not submitted.")
        script = stdin_text
        # Directives are defaults: the command line is applied after them.
        directive_values, directive_flags, _ = _parse_tokens(bsub_directives(script))
        values = _merge_values(directive_values, values)
        flags = flags | directive_flags
    command = shlex.join(command_tokens) if command_tokens else None
    mem_request, mem_request_unit = (
        parse_resource_requirement(values["-R"]) if "-R" in values else (0, None)
    )
    try:
        mem_limit, mem_limit_unit = (
            parse_memory(values["-M"]) if "-M" in values else (None, None)
        )
    except ValueError:
        raise LsfError(
            f"Invalid value <{values['-M']}> for -M. Job not submitted."
        ) from None
    if mem_limit is not None and mem_limit <= 0:
        raise LsfError(f"Invalid value <{values['-M']}> for -M. Job not submitted.")
    outdir = (
        os.path.abspath(values["-outdir"]) if "-outdir" in values else None
    )
    # -outdir supplies the default output and error files; an explicit
    # -o/-oo or -e/-eo for the same stream wins.
    stdout, stdout_overwrite = _stream_option(values, "-o", "-oo")
    stderr, stderr_overwrite = _stream_option(values, "-e", "-eo")
    if stdout is None and outdir is not None:
        stdout = f"{outdir}/%J.%I.out"
    if stderr is None and outdir is not None:
        stderr = f"{outdir}/%J.%I.err"
    return BsubOptions(
        job_name=parse_job_name(values["-J"]) if "-J" in values else JobName("", None, 0),
        queue=values.get("-q"),
        slots=_positive_int(values.get("-n", "1"), "-n"),
        mem_request_mb=mem_request,
        mem_request_unit=mem_request_unit,
        mem_limit_mb=mem_limit,
        mem_limit_unit=mem_limit_unit,
        runtime_limit_s=(
            _runtime_limit(values["-W"]) if "-W" in values else None
        ),
        project=values.get("-P", "default"),
        stdout=stdout,
        stderr=stderr,
        stdin=(
            os.path.abspath(values["-i"]) if "-i" in values else None
        ),
        cwd=os.path.abspath(values["-cwd"]) if "-cwd" in values else os.getcwd(),
        priority=_int(values.get("-sp", "0"), "-sp"),
        wait="-K" in flags,
        dependencies=values.get("-w", ""),
        command=command,
        script=script,
        resource_requirement=values.get("-R", ""),
        stdout_overwrite=stdout_overwrite,
        stderr_overwrite=stderr_overwrite,
        pending_limit_s=(
            parse_pending_limit(values["-ptl"]) if "-ptl" in values else None
        ),
    )


def _parse_tokens(tokens: list[str]) -> tuple[dict[str, str], set[str], list[str]]:
    values: dict[str, str] = {}
    flags: set[str] = set()
    command: list[str] = []
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if token == "--":
            command.extend(tokens[position + 1:])
            break
        if token in _VALUE_OPTIONS:
            if position + 1 >= len(tokens):
                raise LsfError(
                    f"Option <{token}> requires an argument. Job not submitted."
                )
            _set_value(values, token, tokens[position + 1])
            position += 2
            continue
        if token in _FLAG_OPTIONS:
            flags.add(token)
            position += 1
            continue
        if token.startswith("-") and token != "-":
            raise LsfError(f"Option <{token}> is not supported. Job not submitted.")
        command.extend(tokens[position:])
        break
    return values, flags, command


def _set_value(values: dict[str, str], token: str, value: str) -> None:
    """Store one option value, dropping another spelling of the same stream."""
    for group in _STREAM_OPTION_GROUPS:
        if token in group:
            for other in group:
                if other != token:
                    values.pop(other, None)
    values[token] = value


def _merge_values(
    defaults: dict[str, str], overrides: dict[str, str]
) -> dict[str, str]:
    merged = dict(defaults)
    for token, value in overrides.items():
        _set_value(merged, token, value)
    return merged


def _stream_option(
    values: dict[str, str], append_key: str, overwrite_key: str
) -> tuple[str | None, bool]:
    """The resolved path and overwrite mode for one output stream."""
    if overwrite_key in values:
        return values[overwrite_key], True
    if append_key in values:
        return values[append_key], False
    return None, False


def _int(text: str, option: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise LsfError(f"Invalid value <{text}> for {option}. Job not submitted.") from None


def _positive_int(text: str, option: str) -> int:
    value = _int(text, option)
    if value <= 0:
        raise LsfError(f"Invalid value <{text}> for {option}. Job not submitted.")
    return value


def main(argv: list[str] | None = None) -> int:
    return run_main(_bsub)


def _bsub(argv: list[str]) -> int:
    _, _, command = _parse_tokens(argv)
    stdin_text = None if command or sys.stdin.isatty() else sys.stdin.read()
    opts = parse_bsub(argv, stdin_text)
    roots = Roots.discover()
    # LSF interprets memory values in LSF_UNIT_FOR_LIMITS unless they carry
    # their own suffix; the daemon stores megabytes.
    settings = load_settings(roots)
    unit = settings.unit_for_limits
    queue = opts.queue or settings.default_queue
    mem_request_mb = memory_to_mb(opts.mem_request_mb, opts.mem_request_unit or unit)
    mem_limit_mb = (
        memory_to_mb(opts.mem_limit_mb, opts.mem_limit_unit or unit)
        if opts.mem_limit_mb is not None
        else None
    )
    result = call(
        roots,
        "submit",
        command=opts.command,
        script=opts.script,
        name=opts.job_name.name,
        indices=list(opts.job_name.indices) if opts.job_name.indices else None,
        max_running=opts.job_name.max_running,
        queue=queue,
        slots=opts.slots,
        mem_request_mb=mem_request_mb,
        mem_limit_mb=mem_limit_mb,
        runtime_limit_s=opts.runtime_limit_s,
        project=opts.project,
        stdout=opts.stdout,
        stderr=opts.stderr,
        stdout_overwrite=opts.stdout_overwrite,
        stderr_overwrite=opts.stderr_overwrite,
        pending_limit_s=opts.pending_limit_s,
        stdin_path=opts.stdin,
        cwd=opts.cwd,
        dependencies=opts.dependencies,
        resource_requirement=opts.resource_requirement,
        priority=opts.priority,
        user=getpass.getuser(),
        env=dict(os.environ),
    )
    print(f"Job <{result['id']}> is submitted to queue <{queue}>.", flush=True)
    if not opts.wait:
        return 0
    print("Waiting for dispatch", file=sys.stderr)
    finished = call(
        roots, "wait_jobs", ids=[[result["id"], None]], timeout=None
    )
    print("Job is finished", file=sys.stderr)
    return _wait_exit_code(finished["jobs"])


def _wait_exit_code(jobs: list[dict]) -> int:
    """The exit status bsub -K reports for its job: the job's own, LSF-style."""
    code = 0
    for job in jobs:
        if job["status"] == "DONE":
            continue
        if job.get("start_time") is None:
            # A job that never ran but was killed (for example while pending).
            value = 126
        elif job.get("exit_code") is not None:
            value = job["exit_code"]
        elif job.get("term_signal") is not None:
            value = 128 + job["term_signal"]
        else:
            value = 1
        if value and not code:
            code = value
    return code


if __name__ == "__main__":
    raise SystemExit(main())
