"""LSF-like table formatting for the command-line clients."""

import json
import signal
import time
from dataclasses import dataclass

from collections.abc import Callable, Mapping

from . import __version__, EMULATOR_NAME
from .errors import LsfError
from .hostload import HostLoad
from .models import EXIT, FINISHED, PEND, PSUSP, Job

#: The bjobs columns and their fixed widths, in LSF's default layout.
_BJOBS_COLUMNS = (
    ("JOBID", 8),
    ("USER", 8),
    ("STAT", 6),
    ("QUEUE", 11),
    ("FROM_HOST", 12),
    ("EXEC_HOST", 12),
    ("JOB_NAME", 11),
)


def _time_or_dash(ts: float | None) -> str:
    return "-" if ts is None else format_time(ts)


#: The field names ``bjobs -o`` accepts, mapped to their cell values.
BJOBS_FIELDS: dict[str, Callable[["Job", str], str]] = {
    "JOBID": lambda job, host: job.display_id(),
    "USER": lambda job, host: job.user,
    "JOB_NAME": lambda job, host: job.name,
    "STAT": lambda job, host: job.status,
    "QUEUE": lambda job, host: job.queue,
    "FROM_HOST": lambda job, host: host,
    "EXEC_HOST": lambda job, host: job.exec_host or "-",
    "PROJECT": lambda job, host: job.project,
    "SUBMIT_TIME": lambda job, host: format_time(job.submit_time),
    "START_TIME": lambda job, host: _time_or_dash(job.start_time),
    "END_TIME": lambda job, host: _time_or_dash(job.end_time),
    "EXIT_CODE": lambda job, host: "-" if job.exit_code is None else str(job.exit_code),
    "SLOTS": lambda job, host: str(job.slots),
    "MEM_REQ_MB": lambda job, host: str(job.mem_request_mb),
    "COMMAND": lambda job, host: job.command,
    "PEND_REASON": lambda job, host: job.reason if job.status in (PEND, PSUSP) and job.reason else "-",
    "COMBINED_RESREQ": lambda job, host: job.resource_requirement or "-",
}


def bjobs_custom(
    jobs: list[Job], fields: list[str], *, host: str, show_header: bool = True,
) -> str:
    """The ``bjobs -o`` table: exactly the requested fields, in order."""
    columns: list[Callable[[Job, str], str]] = []
    for field in fields:
        column = BJOBS_FIELDS.get(field.upper())
        if column is None:
            raise LsfError(f"Unknown output field <{field}>.")
        columns.append(column)
    rows = [[column(job, host) for column in columns] for job in jobs]
    widths = [
        max([len(field)] + [len(row[i]) for row in rows])
        for i, field in enumerate(fields)
    ]

    def line(values: list[str]) -> str:
        return " ".join(
            value.ljust(width) for value, width in zip(values, widths)
        ).rstrip()

    lines = [line([field.upper() for field in fields])] if show_header else []
    lines.extend(line(row) for row in rows)
    return "\n".join(lines)


#: The fields ``bjobs -json`` shows without an explicit ``-o`` list.
_BJOBS_DEFAULT_FIELDS = (
    "JOBID", "USER", "STAT", "QUEUE", "FROM_HOST", "EXEC_HOST", "JOB_NAME", "SUBMIT_TIME",
)


def bjobs_json(jobs: list[Job], fields: list[str] | None = None, *, host: str) -> str:
    """LSF's ``-json`` envelope: COMMAND/JOBS/RECORDS with the -o fields as keys.

    Without ``-o``, the default bjobs fields appear, as in LSF's own default
    output format. Record values are the same formatted strings ``-o`` prints.
    """
    names = [field.upper() for field in (fields or _BJOBS_DEFAULT_FIELDS)]
    columns: list[Callable[[Job, str], str]] = []
    for field in names:
        column = BJOBS_FIELDS.get(field)
        if column is None:
            raise LsfError(f"Unknown output field <{field}>.")
        columns.append(column)
    records = [
        {field: column(job, host) for field, column in zip(names, columns)} for job in jobs
    ]
    return json.dumps({"COMMAND": "bjobs", "JOBS": len(jobs), "RECORDS": records}, indent=2)


def format_time(ts: float) -> str:
    """A timestamp the way LSF prints them: ``Dec  8 02:34``."""
    return time.strftime("%b %e %H:%M", time.localtime(ts))


def format_full_time(ts: float) -> str:
    """The long-format timestamp: ``Mon Nov 29 14:08:35``."""
    return time.strftime("%a %b %e %H:%M:%S", time.localtime(ts))


def truncate_name(name: str, width: int) -> str:
    """LSF's long-name display: a leading ``*`` and the name's tail."""
    if len(name) <= width:
        return name
    return "*" + name[-(width - 1):]


def bjobs_table(
    jobs: list[Job], *, host: str, wide: bool = False, show_header: bool = True,
) -> str:
    """The default bjobs table with one row per job and an optional header."""
    rows = [
        [
            job.display_id(),
            job.user,
            job.status,
            job.queue,
            host,
            job.exec_host or "",
            job.name,
        ]
        for job in jobs
    ]
    widths: list[int] = []
    for position, (_, base) in enumerate(_BJOBS_COLUMNS):
        content = max((len(row[position]) for row in rows), default=0)
        if wide:
            widths.append(max(base, content))
        elif position == 0:
            # The job ID column grows so array elements stay aligned.
            widths.append(max(base, content))
        else:
            widths.append(base)

    def line(values: list[str]) -> str:
        cells = []
        for position, value in enumerate(values):
            width = widths[position]
            if _BJOBS_COLUMNS[position][0] == "JOB_NAME":
                value = truncate_name(value, width)
            cells.append(value[:width].ljust(width))
        return "".join(cells)

    lines = []
    if show_header:
        lines.append(line([header for header, _ in _BJOBS_COLUMNS]) + "SUBMIT_TIME")
    lines.extend(
        line(row) + format_time(job.submit_time)
        for row, job in zip(rows, jobs)
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class StateTotals:
    """One bhist row: seconds spent in each state by one job."""

    display_id: str
    user: str
    name: str
    states: dict[str, int]
    total: int


#: bhist's state columns, in LSF's order.
_BHIST_STATES = ("PEND", "PSUSP", "RUN", "USUSP", "SSUSP", "UNKWN")


#: Continuation lines of bjobs -l align here, as in LSF's output.
_LONG_INDENT = " " * 21


def bjobs_long(jobs: list[Job], *, host: str, home: str) -> str:
    """The bjobs -l long format: one block per job, separated by blank lines."""
    return "\n\n".join(_long_entry(job, host=host, home=home) for job in jobs)


def _long_entry(job: Job, *, host: str, home: str) -> str:
    lines = [
        f"Job <{job.display_id()}>, User <{job.user}>, Project <{job.project}>,"
        f" Status <{job.status}>, Queue <{job.queue}>, Command <{job.command}>"
    ]
    # LSF names the processor count only above one slot: "4 Processors
    # Requested" at submit and "Started on 4 Hosts/Processors <4*host>".
    processors = f", {job.slots} Processors Requested" if job.slots > 1 else ""
    lines.append(
        f"{_LONG_INDENT}{format_full_time(job.submit_time)}:"
        f" Submitted from host <{host}>, CWD <{job.cwd}>{processors};"
    )
    if job.output_note:
        lines.append(f"{_LONG_INDENT}{job.output_note};")
    if job.dependencies:
        lines.append(f"{_LONG_INDENT}Dependency <{job.dependencies}>;")
    if job.resource_requirement:
        lines.append(f"{_LONG_INDENT}Combined resource requirement <{job.resource_requirement}>;")
    if job.start_time is not None:
        exec_host = job.exec_host or host
        if job.slots > 1:
            started_on = f"{job.slots} Hosts/Processors <{job.slots}*{exec_host}>"
        else:
            started_on = f"<{exec_host}>"
        lines.append(
            f"{_LONG_INDENT}{format_full_time(job.start_time)}:"
            f" Started on {started_on}, Execution Home <{home}>,"
            f" Execution CWD <{job.cwd}>;"
        )
    if job.status in FINISHED and job.end_time is not None:
        lines.append(
            f"{_LONG_INDENT}{format_full_time(job.end_time)}: {_completion(job)}"
        )
    if job.status in (PEND, PSUSP) and job.reason:
        lines.extend(
            [
                "",
                "PENDING REASON",
                f"The job was not dispatched for reason: {job.reason}.",
            ]
        )
    return "\n".join(lines)


def _completion(job: Job) -> str:
    """LSF's closing line for a finished job."""
    if job.term_signal is not None:
        if job.reason in ("TERM_ADMIN", "TERM_RUNLIMIT"):
            text = f"Killed by {job.reason}."
        else:
            text = f"Terminated by signal {_signal_name(job.term_signal)}."
    elif job.exit_code:
        text = f"Exited with exit code {job.exit_code}."
    elif job.status == EXIT and job.reason:
        text = f"Killed: {job.reason}."
    else:
        text = "Done successfully."
    if job.cpu_s is not None:
        text += f" The CPU time used is {job.cpu_s:.1f} seconds."
    return text


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name.removeprefix("SIG")
    except ValueError:
        return str(number)


def bhist_long(rows: list[dict]) -> str:
    """The bhist -l long format: every recorded transition per job."""
    blocks = []
    for row in rows:
        lines = [
            f"Job <{row['display_id']}>, User <{row['user']}>," f" Job Name <{row['name']}>"
        ]
        for event in row["events"]:
            text = f"{event['kind']}".upper()
            if event["reason"]:
                text += f": {event['reason']}"
            lines.append(f"{_LONG_INDENT}{format_full_time(event['time'])}: {text}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


_BACCT_COLUMNS = [
    ("JOBID", 8), ("USER", 8), ("JOB_NAME", 14), ("QUEUE", 11),
    ("STAT", 6), ("EXIT_CODE", 10), ("CPU_TIME", 10), ("MAX_MEM_KB", 11),
]


def _dash(value: object) -> str:
    return "-" if value is None else str(value)


def bacct_table(jobs: list[Job]) -> str:
    """The default bacct table: one row per finished job element."""
    return _table(
        _BACCT_COLUMNS,
        [
            [
                job.display_id(),
                job.user,
                truncate_name(job.name, 14),
                job.queue,
                job.status,
                _dash(job.exit_code),
                "-" if job.cpu_s is None else f"{job.cpu_s:.1f}",
                _dash(job.maxrss_kb),
            ]
            for job in jobs
        ],
    )


def bacct_long(jobs: list[Job]) -> str:
    """The bacct -l long format: one detailed block per finished job."""
    blocks = []
    for job in jobs:
        lines = [
            f"Job <{job.display_id()}>, User <{job.user}>,"
            f" Project <{job.project}>, Status <{job.status}>,"
            f" Queue <{job.queue}>, Command <{job.command}>"
        ]
        lines.append(
            f"{_LONG_INDENT}{format_full_time(job.submit_time)}:"
            f" Submitted from CWD <{job.cwd}>;"
        )
        if job.start_time is not None:
            lines.append(
                f"{_LONG_INDENT}{format_full_time(job.start_time)}:"
                f" Started on <{job.exec_host or '-'}>;"
            )
        if job.end_time is not None:
            lines.append(
                f"{_LONG_INDENT}{format_full_time(job.end_time)}:"
                f" {_completion(job)}"
            )
        lines.append(
            f"{_LONG_INDENT}Slots <{job.slots}>,"
            f" Memory request <{job.mem_request_mb} MB>,"
            f" Memory limit <{_dash(job.mem_limit_mb)}>,"
            f" Max memory <{_dash(job.maxrss_kb)} KB>;"
        )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def bhist_table(rows: list[StateTotals]) -> str:
    """The bhist summary table of state durations."""
    header = (
        f"{'JOBID':<8}{'USER':<8}{'JOB_NAME':<10}"
        + "".join(f"{state:<8}" for state in _BHIST_STATES)
        + "TOTAL"
    )
    lines = ["Summary of time in seconds spent in various states:", header]
    for row in rows:
        cells = "".join(f"{row.states.get(state, 0):<8}" for state in _BHIST_STATES)
        lines.append(
            f"{row.display_id:<8}{row.user:<8}"
            f"{truncate_name(row.name, 10):<10}{cells}{row.total}"
        )
    return "\n".join(lines)


def version_line(command: str) -> str:
    """A ``-V`` line that is honest about being an emulator."""
    return f"{command} {__version__} ({EMULATOR_NAME})"


# -- Cluster views (M2) ---------------------------------------------------


def _limit(value: int | None) -> str:
    """A bqueues/bhosts limit cell: ``-`` when there is no limit."""
    return "-" if value is None else str(value)


def _table(
    columns: list[tuple[str, int]], rows: list[list[str]], *, wide: bool = False
) -> str:
    """A fixed-width table; ``wide`` grows each column to fit its content."""
    widths = []
    for position, (header, base) in enumerate(columns):
        if wide:
            content = max((len(row[position]) for row in rows), default=0)
            widths.append(max(base, len(header), content))
        else:
            widths.append(base)

    def line(values: list[str]) -> str:
        cells = [value[:width].ljust(width) for value, width in zip(values, widths)]
        return "".join(cells).rstrip()

    lines = [line([header for header, _ in columns])]
    lines.extend(line(row) for row in rows)
    return "\n".join(lines)


@dataclass(frozen=True)
class QueueRow:
    """One bqueues row: a queue's configuration and active job counts."""

    name: str
    priority: int
    status: str = "Open:Active"
    max_jobs: int | None = None
    qjob_limit: int | None = None
    ujob_limit: int | None = None
    pjob_limit: int | None = None
    hjob_limit: int | None = None
    njobs: int = 0
    pend: int = 0
    run: int = 0
    susp: int = 0
    description: str = ""
    users: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()


_BQUEUES_COLUMNS = [
    ("QUEUE_NAME", 15), ("PRIO", 10), ("STATUS", 12), ("MAX", 10),
    ("JL/U", 10), ("JL/P", 10), ("JL/H", 10), ("NJOBS", 10),
    ("PEND", 10), ("RUN", 10), ("SUSP", 10),
]


def bqueues_table(rows: list[QueueRow], *, wide: bool = False) -> str:
    """The default bqueues table."""
    return _table(
        _BQUEUES_COLUMNS,
        [
            [
                row.name, str(row.priority), row.status, _limit(row.max_jobs),
                _limit(row.ujob_limit), _limit(row.pjob_limit),
                _limit(row.hjob_limit), str(row.njobs), str(row.pend),
                str(row.run), str(row.susp),
            ]
            for row in rows
        ],
        wide=wide,
    )


def _names(names: tuple[str, ...]) -> str:
    """A USERS/HOSTS list as bqueues -l prints it."""
    if not names or "all" in names:
        return "all"
    return " ".join(names)


def bqueues_long(rows: list[QueueRow]) -> str:
    """The bqueues long format: one labelled block per queue."""
    blocks = []
    for row in rows:
        lines = [
            f"QUEUE: {row.name}",
            f"PRIO: {row.priority}",
            f"STATUS: {row.status}",
            f"MAX_JOBS: {_limit(row.max_jobs)}",
            f"QJOB_LIMIT: {_limit(row.qjob_limit)}",
            f"UJOB_LIMIT: {_limit(row.ujob_limit)}",
            f"PJOB_LIMIT: {_limit(row.pjob_limit)}",
            f"HJOB_LIMIT: {_limit(row.hjob_limit)}",
            f"NJOBS: {row.njobs} PEND: {row.pend} RUN: {row.run}"
            f" SUSP: {row.susp}",
        ]
        if row.description:
            lines.append(f"DESCRIPTION: {row.description}")
        lines.append(f"USERS: {_names(row.users)}")
        lines.append(f"HOSTS: {_names(row.hosts)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@dataclass(frozen=True)
class HostRow:
    """One bhosts/lsload/lshosts row: a host's facts and job counts."""

    name: str
    slots: int
    memory_mb: int
    max_jobs: int | None = None
    status: str = "ok"
    njobs: int = 0
    run: int = 0
    ssusp: int = 0
    ususp: int = 0
    rsv: int = 0
    free_slots: int | None = None
    host_type: str = "X86_64"
    model: str = "-"
    cpu_factor: float = 1.0

    @property
    def max_display(self) -> int:
        """The MAX cell: the configured MXJ, or the slot count without one."""
        return self.max_jobs if self.max_jobs is not None else self.slots

    @property
    def free_display(self) -> int:
        return self.free_slots if self.free_slots is not None else self.slots


_BHOSTS_COLUMNS = [
    ("HOST_NAME", 20), ("STATUS", 12), ("JL/U", 10), ("MAX", 8),
    ("NJOBS", 8), ("RUN", 8), ("SSUSP", 8), ("USUSP", 8), ("RSV", 8),
]


def bhosts_table(rows: list[HostRow], *, wide: bool = False) -> str:
    """The default bhosts table."""
    return _table(
        _BHOSTS_COLUMNS,
        [
            [
                row.name, row.status, "-", str(row.max_display),
                str(row.njobs), str(row.run), str(row.ssusp),
                str(row.ususp), str(row.rsv),
            ]
            for row in rows
        ],
        wide=wide,
    )


def _zero_load() -> HostLoad:
    return HostLoad(r15s=0.0, r1m=0.0, r15m=0.0, ut=0.0, it=100.0)


def _load_columns(with_slots: bool) -> list[tuple[str, int]]:
    columns = [
        ("r15s", 6), ("r1m", 6), ("r15m", 6), ("ut", 6), ("pg", 6),
        ("io", 6), ("ls", 6), ("it", 6), ("tmp", 10), ("swp", 10),
        ("mem", 10),
    ]
    return columns + [("slots", 8)] if with_slots else columns


def _load_values(load: HostLoad, row: HostRow | None) -> list[str]:
    values = [
        f"{load.r15s:.1f}", f"{load.r1m:.1f}", f"{load.r15m:.1f}",
        f"{load.ut:.0f}%", f"{load.pg:.1f}", str(load.io), str(load.ls),
        f"{load.it:.0f}%", load.tmp, load.swp, load.mem,
    ]
    if row is not None:
        values.append(str(row.free_display))
    return values


def _load_section(row: HostRow, load: HostLoad) -> str:
    """The ``CURRENT LOAD USED FOR SCHEDULING`` block of bhosts -l / lsload -l."""
    table = _table(_load_columns(True), [_load_values(load, row)])
    indented = "\n".join("     " + line for line in table.splitlines())
    return f"CURRENT LOAD USED FOR SCHEDULING:\n{indented}"


def bhosts_long(rows: list[HostRow], loads: Mapping[str, HostLoad]) -> str:
    """The bhosts long format, with each host's scheduling load."""
    blocks = []
    for row in rows:
        table = _table(
            [
                ("STATUS", 12), ("CPUF", 6), ("JL/U", 8), ("MAX", 6),
                ("NJOBS", 8), ("RUN", 6), ("SSUSP", 8), ("USUSP", 8),
                ("RSV", 6), ("DISPATCH_WINDOWS", 16),
            ],
            [
                [
                    row.status, f"{row.cpu_factor:.1f}", "-",
                    str(row.max_display), str(row.njobs), str(row.run),
                    str(row.ssusp), str(row.ususp), str(row.rsv), "-",
                ]
            ],
        )
        blocks.append(
            f"HOST: {row.name}\n{table}\n"
            f"{_load_section(row, loads.get(row.name) or _zero_load())}"
        )
    return "\n\n".join(blocks)


_LSLOAD_COLUMNS = [
    ("HOST_NAME", 20), ("status", 15), ("r15s", 6), ("r1m", 6),
    ("r15m", 6), ("ut", 6), ("pg", 6), ("ls", 6), ("it", 6),
    ("tmp", 10), ("swp", 10), ("mem", 10),
]


def lsload_table(
    rows: list[HostRow], loads: Mapping[str, HostLoad], *, wide: bool = False
) -> str:
    """The default lsload table."""
    table_rows = []
    for row in rows:
        load = loads.get(row.name) or _zero_load()
        table_rows.append(
            [
                row.name, row.status, f"{load.r15s:.1f}", f"{load.r1m:.1f}",
                f"{load.r15m:.1f}", f"{load.ut:.0f}%", f"{load.pg:.1f}",
                str(load.ls), f"{load.it:.0f}%", load.tmp, load.swp, load.mem,
            ]
        )
    return _table(_LSLOAD_COLUMNS, table_rows, wide=wide)


def lsload_long(rows: list[HostRow], loads: Mapping[str, HostLoad]) -> str:
    """The lsload long format: one scheduling-load section per host."""
    return "\n\n".join(
        f"HOST: {row.name}\n"
        f"{_load_section(row, loads.get(row.name) or _zero_load())}"
        for row in rows
    )


_LSHOSTS_COLUMNS = [
    ("HOST_NAME", 20), ("type", 12), ("model", 12), ("cpuf", 8),
    ("ncpus", 8), ("maxmem", 10), ("maxswp", 10), ("server", 10),
    ("RESOURCES", 10),
]


def _host_values(row: HostRow) -> list[str]:
    return [
        row.name, row.host_type, row.model, f"{row.cpu_factor:.1f}",
        str(row.slots), f"{row.memory_mb}M", "-", "Yes", "(mg)",
    ]


def lshosts_table(rows: list[HostRow], *, wide: bool = False) -> str:
    """The default lshosts table of static host facts."""
    return _table(
        _LSHOSTS_COLUMNS, [_host_values(row) for row in rows], wide=wide
    )


def lshosts_long(rows: list[HostRow]) -> str:
    """The lshosts long format: one labelled block per host."""
    blocks = []
    for row in rows:
        blocks.append(
            "\n".join(
                [
                    f"HOST: {row.name}",
                    f"HOST_NAME: {row.name}",
                    f"TYPE: {row.host_type}",
                    f"MODEL: {row.model}",
                    f"CPUF: {row.cpu_factor:.1f}",
                    f"NCPUS: {row.slots}",
                    f"MAXMEM: {row.memory_mb}M",
                    "MAXSWP: -",
                    "SERVER: Yes",
                    "RESOURCES: (mg)",
                ]
            )
        )
    return "\n\n".join(blocks)


@dataclass(frozen=True)
class UserRow:
    """One busers row: a user's active job counts."""

    user: str
    njobs: int = 0
    pend: int = 0
    run: int = 0
    ssusp: int = 0
    ususp: int = 0
    rsv: int = 0


_BUSERS_COLUMNS = [
    ("USER/GROUP", 15), ("JL/P", 10), ("MAX", 10), ("NJOBS", 10),
    ("PEND", 10), ("RUN", 10), ("SSUSP", 10), ("USUSP", 10), ("RSV", 10),
]


def busers_table(rows: list[UserRow], *, wide: bool = False) -> str:
    """The default busers table."""
    return _table(
        _BUSERS_COLUMNS,
        [
            [
                row.user, "-", "-", str(row.njobs), str(row.pend),
                str(row.run), str(row.ssusp), str(row.ususp), str(row.rsv),
            ]
            for row in rows
        ],
        wide=wide,
    )


def busers_long(rows: list[UserRow]) -> str:
    """The busers long format: one labelled block per user."""
    return "\n\n".join(
        "\n".join(
            [
                f"USER: {row.user}",
                "JL/P: -",
                "MAX: -",
                f"NJOBS: {row.njobs} PEND: {row.pend} RUN: {row.run}"
                f" SSUSP: {row.ssusp} USUSP: {row.ususp} RSV: {row.rsv}",
            ]
        )
        for row in rows
    )


def lsid_text(*, version: str, cluster_name: str, master_name: str) -> str:
    """The lsid display, honest about being the emulator."""
    return (
        f"{EMULATOR_NAME} {version}\n"
        f"My cluster name is {cluster_name}\n"
        f"My master name is {master_name}"
    )


@dataclass(frozen=True)
class ClusterParams:
    """The effective parameters bparams displays."""

    default_queues: str
    mbd_sleep_s: float
    checking_s: float
    accept_interval: str = "0"
    all_params: tuple[tuple[str, str], ...] = ()


def _num(value: float) -> str:
    return f"{value:g}"


def _accept_seconds(params: ClusterParams) -> float:
    try:
        return float(params.accept_interval) * params.mbd_sleep_s
    except ValueError:
        return 0.0


def bparams_short(params: ClusterParams) -> str:
    """The default bparams summary."""
    return "\n".join(
        [
            f"Default Queues:  {params.default_queues}",
            "MBD_SLEEP_TIME used for calculations:"
            f"  {_num(params.mbd_sleep_s)} seconds",
            f"Job Checking Interval:  {_num(params.checking_s)} seconds",
            f"Job Accepting Interval:  {_num(_accept_seconds(params))} seconds",
        ]
    )


def bparams_long(params: ClusterParams) -> str:
    """The bparams long format, describing each parameter it shows."""
    return "\n".join(
        [
            "System default queues for automatic queue selection:",
            f"    DEFAULT_QUEUE = {params.default_queues}",
            "Amount of time in seconds used for calculating parameter values:",
            f"    MBD_SLEEP_TIME = {_num(params.mbd_sleep_s)} (seconds)",
            "The interval for checking jobs by slave batch daemon:",
            f"    SBD_SLEEP_TIME = {_num(params.checking_s)} (seconds)",
            "The interval for a host to accept two batch jobs subsequently:",
            f"    JOB_ACCEPT_INTERVAL = {params.accept_interval}"
            " (* MBD_SLEEP_TIME)",
        ]
    )


def bparams_all(params: ClusterParams) -> str:
    """The bparams -a format: every effective parameter and its value."""
    return "\n".join(
        f"    {key} = {value}" for key, value in params.all_params
    )
