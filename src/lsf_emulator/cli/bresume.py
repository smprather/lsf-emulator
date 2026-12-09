"""bresume: resume jobs suspended by bstop in the LSF emulator."""

from ..config import Roots
from .common import (
    JobControlOptions,
    execute_job_control,
    parse_job_control,
    run_main,
)


def parse_bresume(argv: list[str]) -> JobControlOptions:
    """One bresume command line as job selectors."""
    return parse_job_control(argv)


def main(argv: list[str] | None = None) -> int:
    return run_main(_bresume)


def _bresume(argv: list[str]) -> int:
    return execute_job_control(
        Roots.discover(), "resume", parse_bresume(argv), "resumed"
    )


if __name__ == "__main__":
    raise SystemExit(main())
