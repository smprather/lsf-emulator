"""bacct: display accounting data for finished jobs."""

import getpass
import os
import sys
import time
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..models import job_from_dict
from ..output import bacct_long, bacct_table, version_line
from .common import (
    format_job_selector,
    missing_job_ids,
    parse_job_ids,
    parse_options,
    resolve_user,
    run_main,
)

#: bacct looks this many hours back unless LSB_BHIST_HOURS says otherwise.
DEFAULT_HOURS = 168


@dataclass(frozen=True)
class BacctOptions:
    ids: tuple[tuple[int, int | None], ...]
    user: str | None
    name: str | None
    long: bool


def parse_bacct(argv: list[str]) -> BacctOptions:
    """One bacct command line as job selectors."""
    values, flags, names = parse_options(
        argv, flag_options={"-a", "-l"}, value_options={"-J", "-u"}
    )
    return BacctOptions(
        ids=parse_job_ids(names),
        user=resolve_user(values.get("-u"), all_users="-a" in flags),
        name=values.get("-J"),
        long="-l" in flags,
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bacct)


def _bacct(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bacct"))
        return 0
    opts = parse_bacct(argv)
    since = None
    if not opts.ids:
        try:
            hours = int(os.environ.get("LSB_BHIST_HOURS", DEFAULT_HOURS))
        except ValueError:
            raise LsfError("Invalid LSB_BHIST_HOURS value.") from None
        since = time.time() - hours * 3600
    result = call(
        Roots.discover(),
        "accounting",
        ids=[list(pair) for pair in opts.ids] or None,
        user=opts.user,
        name=opts.name,
        since=since,
    )
    jobs = [job_from_dict(job) for job in result["jobs"]]
    if jobs:
        print(bacct_long(jobs) if opts.long else bacct_table(jobs))
    if not jobs and not opts.ids:
        print("No job found")
        return 1
    missing = missing_job_ids(opts.ids, ((job.id, job.index) for job in jobs))
    for job_id, index in missing:
        print(f"Job <{format_job_selector(job_id, index)}> is not found", file=sys.stderr)
    return 0 if jobs else 1


if __name__ == "__main__":
    raise SystemExit(main())
