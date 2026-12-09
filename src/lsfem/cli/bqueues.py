"""bqueues: display batch queues in the LSF emulator."""

from dataclasses import dataclass

from ..config import Roots
from ..output import bqueues_long, bqueues_table, version_line
from .common import (
    fetch_cluster,
    parse_options,
    queue_rows,
    report_missing,
    run_main,
    select_named,
)


@dataclass(frozen=True)
class BqueuesOptions:
    names: tuple[str, ...] = ()
    wide: bool = False
    long: bool = False


def parse_bqueues(argv: list[str]) -> BqueuesOptions:
    _, flags, names = parse_options(argv, flag_options={"-l", "-w"})
    return BqueuesOptions(
        names=tuple(names), wide="-w" in flags, long="-l" in flags
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bqueues)


def _bqueues(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bqueues"))
        return 0
    opts = parse_bqueues(argv)
    cluster = fetch_cluster(Roots.discover())
    selected, missing = select_named(queue_rows(cluster), opts.names, "name")
    if selected:
        if opts.long:
            print(bqueues_long(selected))
        else:
            print(bqueues_table(selected, wide=opts.wide))
    report_missing("Queue", missing)
    return 0 if selected else 1


if __name__ == "__main__":
    raise SystemExit(main())
