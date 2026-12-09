"""Load information for the one local host, read from ``/proc``.

The emulator's cluster is this machine, so the client that prints load
figures reads them itself instead of asking the daemon. A few LSF load
indices have no cheap local equivalent (the 15-second run queue, paging
rate, login count, disk I/O): the 1-minute load stands in for the first and
the rest read as zero, as the README documents.
"""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HostLoad:
    """One snapshot of the load indices ``lsload`` displays."""

    r15s: float
    r1m: float
    r15m: float
    ut: float
    pg: float = 0.0
    ls: int = 0
    it: float = 100.0
    io: int = 0
    tmp: str = "-"
    swp: str = "-"
    mem: str = "-"


def format_size_mb(megabytes: float) -> str:
    """A size in MB the way LSF prints it: ``512M``, or ``2G`` when exact."""
    whole = int(round(megabytes))
    if whole >= 1024 and whole % 1024 == 0:
        return f"{whole // 1024}G"
    return f"{whole}M"


def read_host_load() -> HostLoad:
    """The current load of this host."""
    try:
        load1, _load5, load15 = os.getloadavg()
    except OSError:
        load1 = load15 = 0.0
    cpus = os.cpu_count() or 1
    ut = min(100.0, load1 / cpus * 100.0)
    meminfo = _meminfo_kb()
    return HostLoad(
        r15s=load1,
        r1m=load1,
        r15m=load15,
        ut=ut,
        it=max(0.0, 100.0 - ut),
        tmp=format_size_mb(_free_mb(Path(os.environ.get("TMPDIR", "/tmp")))),
        swp=format_size_mb(meminfo.get("SwapFree", 0) / 1024),
        mem=format_size_mb(meminfo.get("MemAvailable", 0) / 1024),
    )


def _meminfo_kb() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        text = Path("/proc/meminfo").read_text()
    except OSError:
        return values
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        fields = rest.split()
        if fields and fields[0].isdigit():
            values[key.strip()] = int(fields[0])
    return values


def _free_mb(path: Path) -> float:
    try:
        stats = os.statvfs(path)
    except OSError:
        return 0.0
    return stats.f_bavail * stats.f_frsize / (1024 * 1024)
