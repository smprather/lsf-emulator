"""busers: display per-user job counts in the LSF emulator."""

import getpass
from dataclasses import dataclass

from ..config import Roots
from ..output import UserRow, busers_long, busers_table, version_line
from .common import (
    fetch_cluster,
    parse_options,
    report_missing,
    run_main,
    user_rows,
)


@dataclass(frozen=True)
class BusersOptions:
    names: tuple[str, ...] = ()
    wide: bool = False
    long: bool = False


def parse_busers(argv: list[str]) -> BusersOptions:
    _, flags, names = parse_options(argv, flag_options={"-l", "-w"})
    return BusersOptions(names=tuple(names), wide="-w" in flags, long="-l" in flags)


def main(argv: list[str] | None = None) -> int:
    return run_main(_busers)


def _busers(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("busers"))
        return 0
    opts = parse_busers(argv)
    cluster = fetch_cluster(Roots.discover())
    by_name = {row.user: row for row in user_rows(cluster)}
    me = getpass.getuser()
    # The current user always has a busers row, jobs or not.
    by_name.setdefault(me, UserRow(user=me))
    if not opts.names:
        selected, missing = [by_name[me]], []
    elif "all" in opts.names:
        selected, missing = [by_name[name] for name in sorted(by_name)], []
    else:
        selected, missing = [], []
        for name in opts.names:
            if name in by_name:
                if by_name[name] not in selected:
                    selected.append(by_name[name])
            elif name not in missing:
                missing.append(name)
    if selected:
        if opts.long:
            print(busers_long(selected))
        else:
            print(busers_table(selected, wide=opts.wide))
    report_missing("User", missing)
    return 0 if selected else 1


if __name__ == "__main__":
    raise SystemExit(main())
