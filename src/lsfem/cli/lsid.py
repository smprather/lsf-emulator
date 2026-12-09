"""lsid: display emulator version, cluster name and master host."""

from dataclasses import dataclass

from ..config import Roots
from ..errors import LsfError
from ..output import lsid_text, version_line
from .common import fetch_cluster, parse_options, run_main


@dataclass(frozen=True)
class LsidOptions:
    pass


def parse_lsid(argv: list[str]) -> None:
    _, _, names = parse_options(argv, flag_options=set())
    if names:
        raise LsfError(f"Option <{names[0]}> is not supported.")
    return None


def main(argv: list[str] | None = None) -> int:
    return run_main(_lsid)


def _lsid(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("lsid"))
        return 0
    parse_lsid(argv)
    cluster = fetch_cluster(Roots.discover())
    print(
        lsid_text(
            version=cluster["version"],
            cluster_name=cluster["cluster_name"],
            master_name=cluster["host_name"],
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
