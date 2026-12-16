"""Plumbing shared by the LSF-like command-line clients."""

import getpass
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ..client import call
from ..config import Roots
from ..errors import LsfError
from ..output import HostRow, QueueRow, UserRow
from .helptext import COMMAND_HELP, HELP_STOP_AT_POSITIONAL, HELP_VALUE_OPTIONS

#: The help spellings IBM documents for LSF commands: ``-h[elp]``. The
#: double-dash form is not documented for LSF commands and stays unsupported.
_HELP_TOKENS = ("-h", "-help")


def print_help_if_requested(
    argv: list[str],
    text: str,
    *,
    value_options: frozenset[str] = frozenset(),
    stop_at_positional: bool = False,
) -> bool:
    """Print ``text`` to stderr when ``argv`` asks for help, LSF-style.

    LSF displays help on standard error. The scan skips option values and,
    for commands such as bsub whose first positional token starts the job
    command, stops there: a ``-h`` after the command belongs to the job.
    Anything after the help token (``all``, a category, an option name in
    real LSF) is ignored; this emulator has the one subset text.
    """
    pos = 0
    while pos < len(argv):
        token = argv[pos]
        if token in _HELP_TOKENS:
            print(text, file=sys.stderr, end="" if text.endswith("\n") else "\n")
            return True
        if token == "--":
            return False
        if token in value_options:
            pos += 2
            continue
        if not token.startswith("-") or token == "-":
            if stop_at_positional:
                return False
        pos += 1
    return False


def run_main(fn: Callable[[list[str]], int]) -> int:
    """Run ``fn`` on the process arguments, reporting LSF errors as LSF does."""
    argv = sys.argv[1:]
    try:
        # Every LSF-like command shares this entry point, and its function
        # name (_bjobs, _bsub, ...) is the command name. Help is answered
        # here, before the command can touch stdin or the daemon.
        name = fn.__name__.lstrip("_")
        if name in COMMAND_HELP and print_help_if_requested(
            argv,
            COMMAND_HELP[name],
            value_options=HELP_VALUE_OPTIONS.get(name, frozenset()),
            stop_at_positional=name in HELP_STOP_AT_POSITIONAL,
        ):
            return 0
        return fn(argv)
    except LsfError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return 1


def parse_job_ids(tokens: Iterable[str]) -> tuple[tuple[int, int | None], ...]:
    """Job selectors from the command line.

    ``123`` selects every element of submission 123, ``123[4]`` one element,
    and ``123[1-3]`` several; each becomes ``(id, index-or-None)``.
    """
    ids: list[tuple[int, int | None]] = []
    for token in tokens:
        text = token.strip()
        try:
            if text.endswith("]") and "[" in text:
                id_text, _, rest = text.partition("[")
                job_id = int(id_text)
                index_text = rest[:-1]
                if "-" in index_text:
                    start_text, _, end_text = index_text.partition("-")
                    start, end = int(start_text), int(end_text)
                    if end < start:
                        raise ValueError(text)
                    ids.extend((job_id, index) for index in range(start, end + 1))
                else:
                    ids.append((job_id, int(index_text)))
            else:
                ids.append((int(text), None))
        except ValueError:
            raise LsfError(f"Bad job ID <{text}>.") from None
    return tuple(ids)


def missing_job_ids(
    requested: Iterable[tuple[int, int | None]],
    found: Iterable[tuple[int, int]],
) -> list[tuple[int, int | None]]:
    """The selectors in ``requested`` with no match among ``found`` elements.

    A selector without an index matches any element of that job.
    """
    available = set(found)
    matching_ids = {job_id for job_id, _ in available}
    return [
        (job_id, index)
        for job_id, index in dict.fromkeys(requested)
        if (
            (index is not None and (job_id, index) not in available)
            or (index is None and job_id not in matching_ids)
        )
    ]


def format_job_selector(job_id: int, index: int | None) -> str:
    """A job selector as LSF displays it: ``12`` or ``12[4]``."""
    return str(job_id) if index is None else f"{job_id}[{index}]"


def parse_options(
    argv: list[str],
    *,
    flag_options: set[str],
    value_options: set[str] | None = None,
    conflicts: Iterable[frozenset[str]] = (),
) -> tuple[dict[str, str], set[str], list[str]]:
    """Split a cluster-view command line into values, flags and names.

    Anything that is not a known flag or value option fails loudly, matching
    the older commands: an unsupported option is never silently ignored.
    Options in the same conflict group replace one another, so the last one
    on the command line wins.
    """
    values: dict[str, str] = {}
    flags: set[str] = set()
    names: list[str] = []
    wanted = value_options or set()
    position = 0
    while position < len(argv):
        token = argv[position]
        if token in wanted:
            if position + 1 >= len(argv):
                raise LsfError(f"Option <{token}> requires an argument.")
            for group in conflicts:
                if token in group:
                    for other in group:
                        if other != token:
                            values.pop(other, None)
            values[token] = argv[position + 1]
            position += 2
            continue
        if token in flag_options:
            flags.add(token)
        elif token.startswith("-"):
            raise LsfError(f"Option <{token}> is not supported.")
        else:
            names.append(token)
        position += 1
    return values, flags, names


def resolve_user(value: str | None, *, all_users: bool = False) -> str | None:
    """The ``-u`` argument as a daemon filter: ``all`` and ``-a`` mean None."""
    if all_users or value == "all":
        return None
    return value if value is not None else getpass.getuser()


@dataclass(frozen=True)
class JobControlOptions:
    """The selectors bkill-, bstop- and bresume-style commands share."""

    ids: tuple[tuple[int, int | None], ...]
    name: str | None
    queue: str | None
    user: str | None


def parse_job_control(argv: list[str]) -> JobControlOptions:
    """Job IDs plus ``-J``/``-q``/``-u`` selectors, failing loudly otherwise."""
    values, _flags, names = parse_options(
        argv, flag_options=set(), value_options={"-J", "-q", "-u"}
    )
    return JobControlOptions(
        ids=parse_job_ids(names),
        name=values.get("-J"),
        queue=values.get("-q"),
        user=resolve_user(values.get("-u")),
    )


def execute_job_control(
    roots: Roots, cmd: str, opts: JobControlOptions, verb: str
) -> int:
    """Run a matched/not-found job-control request and report like bkill."""
    if not opts.ids and opts.name is None and opts.queue is None:
        raise LsfError("No job ID specified.")
    result = call(
        roots,
        cmd,
        ids=[list(pair) for pair in opts.ids] or None,
        name=opts.name,
        queue=opts.queue,
        user=opts.user,
    )
    for display in result["matched"]:
        print(f"Job <{display}> is being {verb}")
    for display in result["not_found"]:
        print(f"Job <{display}> is not found", file=sys.stderr)
    return 0 if result["matched"] else 1


def fetch_cluster(roots: Roots) -> dict:
    """The daemon's queue, host, user and settings snapshot."""
    return call(roots, "cluster")


def queue_rows(cluster: dict) -> list[QueueRow]:
    """The daemon's queue dicts as output rows."""
    return [
        QueueRow(
            name=item["name"],
            priority=item["priority"],
            status=item["status"],
            max_jobs=item["max_jobs"],
            qjob_limit=item["qjob_limit"],
            ujob_limit=item["ujob_limit"],
            pjob_limit=item["pjob_limit"],
            hjob_limit=item["hjob_limit"],
            njobs=item["njobs"],
            pend=item["pend"],
            run=item["run"],
            susp=item["susp"],
            description=item["description"],
            users=tuple(item["users"]),
            hosts=tuple(item["hosts"]),
        )
        for item in cluster["queues"]
    ]


def host_rows(cluster: dict) -> list[HostRow]:
    """The daemon's host dicts as output rows."""
    return [
        HostRow(
            name=item["name"],
            slots=item["slots"],
            memory_mb=item["memory_mb"],
            max_jobs=item["max_jobs"],
            status=item["status"],
            njobs=item["njobs"],
            run=item["run"],
            ssusp=item["ssusp"],
            ususp=item["ususp"],
            rsv=item["rsv"],
            free_slots=item["free_slots"],
            host_type=item["host_type"],
            model=item["model"],
            cpu_factor=item["cpu_factor"],
        )
        for item in cluster["hosts"]
    ]


def user_rows(cluster: dict) -> list[UserRow]:
    """The daemon's user dicts as output rows."""
    return [
        UserRow(
            user=item["user"],
            njobs=item["njobs"],
            pend=item["pend"],
            run=item["run"],
            ssusp=item["ssusp"],
            ususp=item["ususp"],
            rsv=item["rsv"],
        )
        for item in cluster["users"]
    ]


def select_named(
    rows: list, names: tuple[str, ...], attribute: str
) -> tuple[list, list[str]]:
    """The rows named on the command line, plus the names that matched none.

    With no names every row is selected. ``attribute`` names the row field a
    name matches (``name`` for queues and hosts, ``user`` for users).
    """
    if not names:
        return list(rows), []
    by_name = {getattr(row, attribute): row for row in rows}
    selected = []
    missing = []
    for name in names:
        if name in by_name:
            if by_name[name] not in selected:
                selected.append(by_name[name])
        elif name not in missing:
            missing.append(name)
    return selected, missing


def report_missing(kind: str, missing: list[str]) -> None:
    """One ``Queue <x> does not exist.`` line per missing name, on stderr."""
    for name in missing:
        print(f"{kind} <{name}> does not exist.", file=sys.stderr)
