"""bjobs: display jobs known to the LSF emulator."""

import getpass
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..models import DONE, EXIT, PEND, PSUSP, RUN, SSUSP, UNKWN, USUSP, job_from_dict
from ..output import bjobs_custom, bjobs_json, bjobs_long, bjobs_table, version_line
from .common import format_job_selector, missing_job_ids, parse_job_ids, run_main

#: The states bare bjobs shows: LSF's "pending, running and suspended"
#: (an UNKWN job from a daemon crash is shown too, so it can be cleaned up).
_ACTIVE = (PEND, PSUSP, RUN, USUSP, SSUSP, UNKWN)


@dataclass(frozen=True)
class BjobsOptions:
    ids: tuple[tuple[int, int | None], ...]
    all_users: bool
    user: str | None
    name: str | None
    pending: bool
    running: bool
    done: bool
    wide: bool
    long: bool
    fields: tuple[str, ...] | None = None
    json: bool = False
    no_header: bool = False


def parse_bjobs(argv: list[str]) -> BjobsOptions:
    ids: list[str] = []
    all_users = False
    user = None
    name = None
    fields: tuple[str, ...] | None = None
    pending = running = done = wide = long = as_json = no_header = False
    position = 0
    while position < len(argv):
        token = argv[position]
        if token in ("-u", "-J", "-o"):
            if position + 1 >= len(argv):
                raise LsfError(f"Option <{token}> requires an argument.")
            value = argv[position + 1]
            if token == "-u":
                user = value
            elif token == "-J":
                name = value
            else:
                fields = tuple(
                    part for part in value.replace(",", " ").split() if part
                )
            position += 2
            continue
        if token == "-a":
            all_users = True
        elif token == "-p":
            pending = True
        elif token == "-r":
            running = True
        elif token == "-d":
            done = True
        elif token == "-w":
            wide = True
        elif token == "-l":
            long = True
        elif token == "-json":
            as_json = True
        elif token == "-noheader":
            no_header = True
        elif token.startswith("-"):
            raise LsfError(f"Option <{token}> is not supported.")
        else:
            ids.append(token)
        position += 1
    if (as_json or fields is not None) and long:
        raise LsfError("Option -l cannot be combined with -o or -json.")
    if no_header and (as_json or long):
        output_format = "-json" if as_json else "-l"
        raise LsfError(f"Option -noheader cannot be combined with {output_format}.")
    return BjobsOptions(
        ids=parse_job_ids(ids),
        all_users=all_users,
        user=user,
        name=name,
        pending=pending,
        running=running,
        done=done,
        wide=wide,
        long=long,
        fields=fields,
        json=as_json,
        no_header=no_header,
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bjobs)


def _bjobs(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bjobs"))
        return 0
    opts = parse_bjobs(argv)
    statuses: list[str] | None = None
    if opts.pending or opts.running or opts.done:
        statuses = []
        if opts.pending:
            statuses.extend((PEND, PSUSP))
        if opts.running:
            statuses.extend((RUN, USUSP, SSUSP))
        if opts.done:
            statuses.extend((DONE, EXIT))
    elif opts.ids or opts.all_users:
        statuses = None
    else:
        statuses = list(_ACTIVE)
    if opts.user == "all" or opts.all_users:
        user = None
    elif opts.user is not None:
        user = opts.user
    else:
        user = getpass.getuser()
    roots = Roots.discover()
    result = call(
        roots,
        "query_jobs",
        ids=[list(pair) for pair in opts.ids] or None,
        user=user,
        name=opts.name,
        statuses=statuses,
    )
    jobs = [job_from_dict(job) for job in result["jobs"]]
    if opts.json and not jobs:
        # Machine output stays machine-readable even when nothing matched.
        print(bjobs_json(
            [], list(opts.fields) if opts.fields is not None else None,
            host=socket.gethostname(),
        ))
        for job_id, index in missing_job_ids(
            opts.ids, ((job.id, job.index) for job in jobs)
        ):
            print(
                f"Job <{format_job_selector(job_id, index)}> is not found",
                file=sys.stderr,
            )
        return 1
    if jobs:
        if opts.json:
            print(bjobs_json(
                jobs,
                list(opts.fields) if opts.fields is not None else None,
                host=socket.gethostname(),
            ))
        elif opts.fields is not None:
            print(bjobs_custom(
                jobs, list(opts.fields), host=socket.gethostname(),
                show_header=not opts.no_header,
            ))
        elif opts.long:
            print(bjobs_long(jobs, host=socket.gethostname(), home=str(Path.home())))
        else:
            print(bjobs_table(
                jobs, host=socket.gethostname(), wide=opts.wide,
                show_header=not opts.no_header,
            ))
    return _report(jobs, opts)


def _report(jobs: list, opts: BjobsOptions) -> int:
    if not jobs and not opts.ids:
        print("No job found")
        return 1
    missing = missing_job_ids(opts.ids, ((job.id, job.index) for job in jobs))
    for job_id, index in missing:
        print(f"Job <{format_job_selector(job_id, index)}> is not found", file=sys.stderr)
    return 0 if jobs else 1


if __name__ == "__main__":
    raise SystemExit(main())
