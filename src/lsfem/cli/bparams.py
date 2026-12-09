"""bparams: display configurable system parameters of the emulator."""

from dataclasses import dataclass

from ..config import Roots
from ..errors import LsfError
from ..output import (
    ClusterParams,
    bparams_all,
    bparams_long,
    bparams_short,
    version_line,
)
from .common import fetch_cluster, parse_options, run_main


@dataclass(frozen=True)
class BparamsOptions:
    all: bool = False
    long: bool = False


def parse_bparams(argv: list[str]) -> BparamsOptions:
    _, flags, names = parse_options(argv, flag_options={"-a", "-l"})
    if names:
        raise LsfError(f"Option <{names[0]}> is not supported.")
    return BparamsOptions(all="-a" in flags, long="-l" in flags)


def main(argv: list[str] | None = None) -> int:
    return run_main(_bparams)


def _bparams(argv: list[str]) -> int:
    if "-V" in argv:
        print(version_line("bparams"))
        return 0
    opts = parse_bparams(argv)
    params = cluster_params(fetch_cluster(Roots.discover()))
    if opts.all:
        print(bparams_all(params))
    elif opts.long:
        print(bparams_long(params))
    else:
        print(bparams_short(params))
    return 0


def cluster_params(cluster: dict) -> ClusterParams:
    """Effective bparams values from the daemon's cluster snapshot.

    File values from ``lsb.params`` win; the dispatch interval falls back to
    the emulator's scheduler interval and the checking interval to that
    interval, and ``-a`` gains any of those the file left unset.
    """
    raw = dict(cluster["params"])
    mbd = _float_or(raw.get("MBD_SLEEP_TIME"), float(cluster["sched_interval"]))
    checking = _float_or(raw.get("SBD_SLEEP_TIME"), mbd)
    default_queues = raw.get("DEFAULT_QUEUE") or cluster["default_queue"]
    all_params = list(raw.items())
    known = {key for key, _ in all_params}
    if "DEFAULT_QUEUE" not in known:
        all_params.append(("DEFAULT_QUEUE", default_queues))
    if "MBD_SLEEP_TIME" not in known:
        all_params.append(("MBD_SLEEP_TIME", f"{mbd:g}"))
    return ClusterParams(
        default_queues=default_queues,
        mbd_sleep_s=mbd,
        checking_s=checking,
        accept_interval=raw.get("JOB_ACCEPT_INTERVAL", "0"),
        all_params=tuple(all_params),
    )


def _float_or(text: str | None, fallback: float) -> float:
    if text is None:
        return fallback
    try:
        return float(text)
    except ValueError:
        return fallback


if __name__ == "__main__":
    raise SystemExit(main())
