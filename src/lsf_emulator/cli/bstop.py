"""bstop: suspend pending or running jobs in the LSF emulator."""

from ..config import Roots
from .common import (
    JobControlOptions,
    execute_job_control,
    parse_job_control,
    run_main,
)


def parse_bstop(argv: list[str]) -> JobControlOptions:
    """One bstop command line as job selectors."""
    return parse_job_control(argv)


def main(argv: list[str] | None = None) -> int:
    return run_main(_bstop)


def _bstop(argv: list[str]) -> int:
    return execute_job_control(Roots.discover(), "stop", parse_bstop(argv), "suspended")


if __name__ == "__main__":
    raise SystemExit(main())
