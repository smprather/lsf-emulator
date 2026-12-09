"""bhosts: display batch hosts in the LSF emulator."""

from dataclasses import dataclass

from ..config import Roots
from ..hostload import read_host_load
from ..output import bhosts_long, bhosts_table, version_line
from .common import (
    fetch_cluster,
    host_rows,
    parse_options,
    report_missing,
    run_main,
    select_named,
)


@dataclass(frozen=True)
class BhostsOptions:
    names: tuple[str, ...] = ()
    wide: bool = False
    long: bool = False


def parse_bhosts(argv: list[str]) -> BhostsOptions:
    _, flags, names = parse_options(argv, flag_options={"-l", "-w"})
    return BhostsOptions(names=tuple(names), wide="-w" in flags, long="-l" in flags)


def main(argv: list[str] | None = None) -> int:
    return run_main(_bhosts)


def _bhosts(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bhosts"))
        return 0
    opts = parse_bhosts(argv)
    cluster = fetch_cluster(Roots.discover())
    selected, missing = select_named(host_rows(cluster), opts.names, "name")
    if selected:
        if opts.long:
            load = read_host_load()
            loads = {row.name: load for row in selected}
            print(bhosts_long(selected, loads))
        else:
            print(bhosts_table(selected, wide=opts.wide))
    report_missing("Host", missing)
    return 0 if selected else 1


if __name__ == "__main__":
    raise SystemExit(main())
