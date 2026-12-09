"""lshosts: display static host information in the LSF emulator."""

from dataclasses import dataclass

from ..config import Roots
from ..output import lshosts_long, lshosts_table, version_line
from .common import (
    fetch_cluster,
    host_rows,
    parse_options,
    report_missing,
    run_main,
    select_named,
)


@dataclass(frozen=True)
class LshostsOptions:
    names: tuple[str, ...] = ()
    wide: bool = False
    long: bool = False


def parse_lshosts(argv: list[str]) -> LshostsOptions:
    _, flags, names = parse_options(argv, flag_options={"-l", "-w"})
    return LshostsOptions(
        names=tuple(names), wide="-w" in flags, long="-l" in flags
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_lshosts)


def _lshosts(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("lshosts"))
        return 0
    opts = parse_lshosts(argv)
    cluster = fetch_cluster(Roots.discover())
    selected, missing = select_named(host_rows(cluster), opts.names, "name")
    if selected:
        if opts.long:
            print(lshosts_long(selected))
        else:
            print(lshosts_table(selected, wide=opts.wide))
    report_missing("Host", missing)
    return 0 if selected else 1


if __name__ == "__main__":
    raise SystemExit(main())
