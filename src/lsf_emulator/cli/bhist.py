"""bhist: display job history from the LSF emulator."""

import getpass
import os
import sys
import time
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..output import StateTotals, bhist_long, bhist_table, version_line
from .common import format_job_selector, missing_job_ids, parse_job_ids, run_main

#: bhist looks this many hours back unless LSB_BHIST_HOURS says otherwise.
DEFAULT_HOURS = 168


@dataclass(frozen=True)
class BhistOptions:
    ids: tuple[tuple[int, int | None], ...]
    all_users: bool
    user: str | None
    long: bool = False


def parse_bhist(argv: list[str]) -> BhistOptions:
    ids: list[str] = []
    all_users = False
    long = False
    user = None
    position = 0
    while position < len(argv):
        token = argv[position]
        if token == "-u":
            if position + 1 >= len(argv):
                raise LsfError("Option <-u> requires an argument.")
            user = argv[position + 1]
            position += 2
            continue
        if token == "-a":
            all_users = True
        elif token == "-l":
            long = True
        elif token.startswith("-"):
            raise LsfError(f"Option <{token}> is not supported.")
        else:
            ids.append(token)
        position += 1
    return BhistOptions(
        ids=parse_job_ids(ids), all_users=all_users, user=user, long=long
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bhist)


def _bhist(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bhist"))
        return 0
    opts = parse_bhist(argv)
    if opts.user == "all" or opts.all_users:
        user = None
    elif opts.user is not None:
        user = opts.user
    else:
        user = getpass.getuser()
    since = None
    if not opts.ids:
        try:
            hours = int(os.environ.get("LSB_BHIST_HOURS", DEFAULT_HOURS))
        except ValueError:
            raise LsfError("Invalid LSB_BHIST_HOURS value.") from None
        since = time.time() - hours * 3600
    roots = Roots.discover()
    result = call(
        roots,
        "history",
        ids=[list(pair) for pair in opts.ids] or None,
        user=user,
        since=since,
        long=opts.long,
    )
    history = result["rows"]
    if opts.long and history:
        print(bhist_long(history))
        return _report(history, opts)
    rows = [
        StateTotals(
            display_id=row["display_id"],
            user=row["user"],
            name=row["name"],
            states=row["states"],
            total=row["total"],
        )
        for row in history
    ]
    if rows:
        print(bhist_table(rows))
    return _report(history, opts)


def _report(rows: list[dict], opts: BhistOptions) -> int:
    if not rows and not opts.ids:
        print("No job found")
        return 1
    missing = missing_job_ids(opts.ids, ((row["id"], row["index"]) for row in rows))
    for job_id, index in missing:
        print(f"Job <{format_job_selector(job_id, index)}> is not found", file=sys.stderr)
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
