"""bkill: terminate or signal jobs in the LSF emulator."""

import getpass
import signal
import sys
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..executor import parse_signal
from .common import parse_job_ids, run_main


@dataclass(frozen=True)
class BkillOptions:
    ids: tuple[tuple[int, int | None], ...]
    name: str | None
    queue: str | None
    user: str | None
    pending_only: bool
    running_only: bool
    signal: int


def parse_bkill(argv: list[str]) -> BkillOptions:
    id_tokens: list[str] = []
    name = queue = user = None
    pending_only = running_only = False
    sig = signal.SIGTERM
    position = 0
    while position < len(argv):
        token = argv[position]
        if token in ("-s", "-J", "-q", "-u"):
            if position + 1 >= len(argv):
                raise LsfError(f"Option <{token}> requires an argument.")
            value = argv[position + 1]
            if token == "-s":
                sig = parse_signal(value)
            elif token == "-J":
                name = value
            elif token == "-q":
                queue = value
            else:
                user = value
            position += 2
            continue
        if token == "-p":
            pending_only = True
        elif token == "-r":
            running_only = True
        elif token.startswith("-"):
            raise LsfError(f"Option <{token}> is not supported.")
        else:
            id_tokens.append(token)
        position += 1
    return BkillOptions(
        ids=parse_job_ids(id_tokens),
        name=name,
        queue=queue,
        user=user,
        pending_only=pending_only,
        running_only=running_only,
        signal=sig,
    )


def main(argv: list[str] | None = None) -> int:
    return run_main(_bkill)


def _bkill(argv: list[str]) -> int:
    opts = parse_bkill(argv)
    # A bare bkill must not select everything; filter-only forms (-J, -q)
    # still act on every job they match.
    if not opts.ids and opts.name is None and opts.queue is None:
        raise LsfError("No job ID specified.")
    if opts.user == "all":
        user = None
    elif opts.user is not None:
        user = opts.user
    else:
        user = getpass.getuser()
    roots = Roots.discover()
    result = call(
        roots,
        "kill",
        ids=[list(pair) for pair in opts.ids] or None,
        name=opts.name,
        queue=opts.queue,
        user=user,
        pending_only=opts.pending_only,
        running_only=opts.running_only,
        signal=opts.signal,
    )
    verb = (
        "terminated"
        if opts.signal in (signal.SIGTERM, signal.SIGKILL)
        else "signaled"
    )
    for display in result["matched"]:
        print(f"Job <{display}> is being {verb}")
    for display in result["not_found"]:
        print(f"Job <{display}> is not found", file=sys.stderr)
    return 0 if result["matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
