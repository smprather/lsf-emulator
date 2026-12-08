"""bhist: display job history from the LSF emulator."""

import getpass
import os
import sys
import time
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..output import StateTotals, bhist_table, version_line
from .common import parse_job_ids, run_main

#: bhist looks this many hours back unless LSB_BHIST_HOURS says otherwise.
DEFAULT_HOURS = 168


@dataclass(frozen=True)
class BhistOptions:
    ids: tuple[tuple[int, int | None], ...]
    all_users: bool
    user: str | None


def parse_bhist(argv: list[str]) -> BhistOptions:
    ids: list[str] = []
    all_users = False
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
        elif token.startswith("-"):
            raise LsfError(f"Option <{token}> is not supported.")
        else:
            ids.append(token)
        position += 1
    return BhistOptions(ids=parse_job_ids(ids), all_users=all_users, user=user)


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
    )
    rows = [
        StateTotals(
            display_id=row["display_id"],
            user=row["user"],
            name=row["name"],
            states=row["states"],
            total=row["total"],
        )
        for row in result["rows"]
    ]
    if rows:
        print(bhist_table(rows))
    return _report(rows, opts)


def _report(rows: list[StateTotals], opts: BhistOptions) -> int:
    if not rows and not opts.ids:
        print("No job found")
        return 1
    found = {int(row.display_id.split("[")[0]) for row in rows}
    missing = [job_id for job_id, _ in opts.ids if job_id not in found]
    for job_id in dict.fromkeys(missing):
        print(f"Job <{job_id}> is not found", file=sys.stderr)
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
