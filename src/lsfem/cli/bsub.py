"""bsub: submit jobs to the LSF emulator."""

import getpass
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..models import JobName, parse_job_name
from .common import run_main

#: Options that take a value; everything else starting with "-" is rejected.
_VALUE_OPTIONS = {"-J", "-q", "-n", "-R", "-M", "-W", "-o", "-e", "-P", "-i", "-sp"}
#: Options that are flags.
_FLAG_OPTIONS = {"-K"}


@dataclass(frozen=True)
class BsubOptions:
    """Everything one bsub command line said, with defaults filled in."""

    job_name: JobName
    queue: str
    slots: int
    mem_request_mb: int
    mem_limit_mb: int | None
    runtime_limit_s: int | None
    project: str
    stdout: str | None
    stderr: str | None
    stdin: str | None
    cwd: str
    priority: int
    wait: bool
    command: str | None
    script: str | None


def parse_job_name_option(text: str) -> JobName:
    return parse_job_name(text)


def parse_resource_requirement(text: str) -> int:
    """The requested memory in MB from an LSF ``-R`` string.

    Only the requirements a single local host can satisfy are understood:
    ``rusage[mem=N]`` and ``span[hosts=1]``.
    """
    memory = 0
    for token in text.split():
        if token.startswith("rusage[mem=") and token.endswith("]"):
            value = token[len("rusage[mem="):-1]
            try:
                memory = int(value)
            except ValueError:
                raise LsfError(
                    f"Invalid resource requirement <{token}>. Job not submitted."
                ) from None
            if memory < 0:
                raise LsfError(
                    f"Invalid resource requirement <{token}>. Job not submitted."
                )
        elif token == "span[hosts=1]":
            continue
        else:
            raise LsfError(f"Unsupported resource requirement <{token}>. Job not submitted.")
    return memory


def parse_runtime_limit(text: str) -> int:
    """Seconds from LSF's ``[hour:]minute`` runtime limit."""
    parts = text.split(":")
    try:
        if len(parts) == 1:
            minutes = int(parts[0])
        elif len(parts) == 2:
            minutes = int(parts[0]) * 60 + int(parts[1])
        else:
            raise ValueError(text)
    except ValueError:
        raise LsfError(f"Invalid runtime limit {text}. Job not submitted.") from None
    if minutes < 0:
        raise LsfError(f"Invalid runtime limit {text}. Job not submitted.")
    return minutes * 60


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
        values = {**directive_values, **values}
        flags = flags | directive_flags
    command = " ".join(command_tokens) if command_tokens else None
    return BsubOptions(
        job_name=parse_job_name(values["-J"]) if "-J" in values else JobName("", None, 0),
        queue=values.get("-q", "normal"),
        slots=_positive_int(values.get("-n", "1"), "-n"),
        mem_request_mb=(
            parse_resource_requirement(values["-R"]) if "-R" in values else 0
        ),
        mem_limit_mb=(
            _positive_int(values["-M"], "-M") if "-M" in values else None
        ),
        runtime_limit_s=(
            _runtime_limit(values["-W"]) if "-W" in values else None
        ),
        project=values.get("-P", "default"),
        stdout=values.get("-o"),
        stderr=values.get("-e"),
        stdin=(
            os.path.abspath(values["-i"]) if "-i" in values else None
        ),
        cwd=os.getcwd(),
        priority=_int(values.get("-sp", "0"), "-sp"),
        wait="-K" in flags,
        command=command,
        script=script,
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
            values[token] = tokens[position + 1]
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
    stdin_text = None if sys.stdin.isatty() else sys.stdin.read()
    opts = parse_bsub(argv, stdin_text)
    if opts.stdin is not None and not Path(opts.stdin).is_file():
        raise LsfError(f"Input file <{opts.stdin}> does not exist. Job not submitted.")
    roots = Roots.discover()
    result = call(
        roots,
        "submit",
        command=opts.command,
        script=opts.script,
        name=opts.job_name.name,
        indices=list(opts.job_name.indices) if opts.job_name.indices else None,
        max_running=opts.job_name.max_running,
        queue=opts.queue,
        slots=opts.slots,
        mem_request_mb=opts.mem_request_mb,
        mem_limit_mb=opts.mem_limit_mb,
        runtime_limit_s=opts.runtime_limit_s,
        project=opts.project,
        stdout=opts.stdout,
        stderr=opts.stderr,
        stdin_path=opts.stdin,
        cwd=opts.cwd,
        priority=opts.priority,
        user=getpass.getuser(),
        env=dict(os.environ),
    )
    print(f"Job <{result['id']}> is submitted to queue <{opts.queue}>.", flush=True)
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
