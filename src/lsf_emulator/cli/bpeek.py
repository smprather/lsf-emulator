"""bpeek: show the output and error text a job has produced so far."""

import sys
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from .common import parse_job_ids, parse_options, resolve_user, run_main


@dataclass(frozen=True)
class BpeekOptions:
    ids: tuple[tuple[int, int | None], ...]
    user: str | None
    name: str | None


def parse_bpeek(argv: list[str]) -> BpeekOptions:
    """One bpeek command line as job selectors."""
    values, _flags, names = parse_options(
        argv, flag_options=set(), value_options={"-J", "-u"}
    )
    return BpeekOptions(
        ids=parse_job_ids(names),
        user=resolve_user(values.get("-u")),
        name=values.get("-J"),
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bpeek)


def _bpeek(argv: list[str]) -> int:
    opts = parse_bpeek(argv)
    if not opts.ids and opts.name is None:
        raise LsfError("No job ID specified.")
    result = call(
        Roots.discover(),
        "peek",
        ids=[list(pair) for pair in opts.ids] or None,
        user=opts.user,
        name=opts.name,
    )
    for job in result["jobs"]:
        sys.stdout.write(job["stdout"])
        sys.stdout.write(job["stderr"])
    for display in result["not_found"]:
        print(f"Job <{display}> is not found", file=sys.stderr)
    return 0 if result["jobs"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
