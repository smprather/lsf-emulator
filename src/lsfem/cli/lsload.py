"""lsload: display host load in the LSF emulator."""

from dataclasses import dataclass

from ..config import Roots
from ..hostload import read_host_load
from ..output import lsload_long, lsload_table, version_line
from .common import (
    fetch_cluster,
    host_rows,
    parse_options,
    report_missing,
    run_main,
    select_named,
)


@dataclass(frozen=True)
class LsloadOptions:
    names: tuple[str, ...] = ()
    wide: bool = False
    long: bool = False
    all_hosts: bool = False


def parse_lsload(argv: list[str]) -> LsloadOptions:
    _, flags, names = parse_options(argv, flag_options={"-l", "-w", "-a"})
    return LsloadOptions(
        names=tuple(names),
        wide="-w" in flags,
        long="-l" in flags,
        all_hosts="-a" in flags,
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_lsload)


def _lsload(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("lsload"))
        return 0
    opts = parse_lsload(argv)
    cluster = fetch_cluster(Roots.discover())
    # -a asks for every host including unavailable ones; the emulator has
    # exactly one host and it is available, so the selection is unchanged.
    selected, missing = select_named(host_rows(cluster), opts.names, "name")
    if selected:
        load = read_host_load()
        loads = {row.name: load for row in selected}
        if opts.long:
            print(lsload_long(selected, loads))
        else:
            print(lsload_table(selected, loads, wide=opts.wide))
    report_missing("Host", missing)
    return 0 if selected else 1


if __name__ == "__main__":
    raise SystemExit(main())
