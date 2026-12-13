"""bwait: wait until jobs finish, then report their exit status."""

import sys
import time
from dataclasses import dataclass, replace

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..models import DONE, FINISHED, job_from_dict
from .common import (
    format_job_selector,
    missing_job_ids,
    parse_job_ids,
    parse_options,
    resolve_user,
    run_main,
)

_POLL_SECONDS = 0.2


@dataclass(frozen=True)
class BwaitOptions:
    ids: tuple[tuple[int, int | None], ...]
    user: str | None
    name: str | None


def parse_bwait(argv: list[str]) -> BwaitOptions:
    """One bwait command line as job selectors."""
    values, flags, names = parse_options(
        argv, flag_options={"-a"}, value_options={"-J", "-u"}
    )
    return BwaitOptions(
        ids=parse_job_ids(names),
        user=resolve_user(values.get("-u"), all_users="-a" in flags),
        name=values.get("-J"),
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bwait)


def _bwait(argv: list[str]) -> int:
    opts = parse_bwait(argv)
    roots = Roots.discover()
    try:
        return _wait(roots, opts)
    except KeyboardInterrupt:
        return 130


def _query(roots: Roots, opts: BwaitOptions) -> list:
    result = call(
        roots,
        "query_jobs",
        ids=[list(pair) for pair in opts.ids] or None,
        user=opts.user,
        name=opts.name,
    )
    return [job_from_dict(job) for job in result["jobs"]]


def _wait(roots: Roots, opts: BwaitOptions) -> int:
    jobs = _query(roots, opts)
    if not jobs and not opts.ids:
        print("No job found", file=sys.stderr)
        return 1
    missing = missing_job_ids(opts.ids, ((job.id, job.index) for job in jobs))
    for job_id, index in missing:
        print(f"Job <{format_job_selector(job_id, index)}> is not found", file=sys.stderr)
    if missing and not jobs:
        return 1
    # Snapshot the selection now: jobs submitted later are not waited for.
    selected = tuple((job.id, job.index) for job in jobs)
    opts = replace(opts, ids=selected, name=None)
    while True:
        if len(jobs) != len(selected):
            raise LsfError("A selected job is no longer available.")
        if all(job.status in FINISHED for job in jobs):
            return _exit_code(jobs)
        time.sleep(_POLL_SECONDS)
        jobs = _query(roots, opts)


def _exit_code(jobs: list) -> int:
    """The exit status bwait reports: the first failing job's, LSF-style."""
    code = 0
    for job in jobs:
        if job.status == DONE:
            continue
        if job.start_time is None:
            value = 126
        elif job.exit_code is not None:
            value = job.exit_code
        elif job.term_signal is not None:
            value = 128 + job.term_signal
        else:
            value = 1
        if value and not code:
            code = value
    return code


if __name__ == "__main__":
    raise SystemExit(main())
