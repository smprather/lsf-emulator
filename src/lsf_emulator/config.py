"""Root directory discovery and LSF-style configuration."""

import grp
import hashlib
import math
import os
import platform
import pwd
import re
import shlex
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import LsfError

DEFAULT_QUEUE = "normal"

# Unix domain sockets are limited to roughly 108 bytes on Linux.
_SOCKET_PATH_LIMIT = 100


@dataclass(frozen=True)
class Roots:
    """The directories an LSF emulator installation lives in."""

    root: Path
    conf: Path
    work: Path
    log: Path

    @classmethod
    def discover(cls, env: Mapping[str, str] | None = None) -> "Roots":
        env = os.environ if env is None else env
        root_value = env.get("LSF_EMULATOR_ROOT")
        root = Path(root_value or Path.home() / ".lsf-emulator").expanduser()
        conf_value = None if root_value else env.get("LSF_ENVDIR")
        conf = Path(conf_value).expanduser() if conf_value else root / "conf"
        return cls(root=root, conf=conf, work=root / "work", log=root / "log")

    def ensure(self) -> None:
        """Create missing instance directories with owner-only permissions."""
        for directory in (self.root, self.conf, self.work, self.log):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def socket_path(self) -> Path:
        """The daemon socket, falling back to /tmp when the path is too long."""
        path = self.work / "mbatchd.sock"
        if len(str(path)) > _SOCKET_PATH_LIMIT:
            digest = hashlib.sha1(str(self.root).encode()).hexdigest()[:8]
            return Path(f"/tmp/lsf-emulator-{os.getuid()}-{digest}.sock")
        return path

    @property
    def state_db(self) -> Path:
        return self.work / "state.db"

    @property
    def pid_file(self) -> Path:
        return self.work / "mbatchd.pid"

    @property
    def lock_file(self) -> Path:
        return self.work / "mbatchd.lock"

    @property
    def startup_lock(self) -> Path:
        return self.work / "startup.lock"

    @property
    def jobs_dir(self) -> Path:
        return self.work / "jobs"


@dataclass(frozen=True)
class QueueConfig:
    name: str
    priority: int = 30
    description: str = ""
    hosts: tuple[str, ...] = ()
    users: tuple[str, ...] = ()
    qjob_limit: int | None = None
    ujob_limit: int | None = None
    max_jobs: int | None = None
    #: ``PJOB_LIMIT`` / ``HJOB_LIMIT``: displayed by bqueues, not enforced.
    pjob_limit: int | None = None
    hjob_limit: int | None = None
    #: ``PEND_TIME_LIMIT`` in seconds; None means no limit.
    pend_time_limit_s: int | None = None


def queue_allows_user(queue: QueueConfig, user: str) -> bool:
    """Whether ``user`` may submit to ``queue`` under its ``USERS`` list.

    An empty list admits everyone, as do ``all`` and the user's own name. An
    ``@group`` entry admits users whose primary group has that name. Groups a
    user belongs to only secondarily are not consulted: the emulator runs as
    one user on one host.
    """
    if not queue.users or "all" in queue.users or user in queue.users:
        return True
    groups = {entry[1:] for entry in queue.users if entry.startswith("@")}
    if not groups:
        return False
    try:
        primary = grp.getgrgid(pwd.getpwnam(user).pw_gid).gr_name
    except (KeyError, OSError):
        return False
    return primary in groups


@dataclass(frozen=True)
class HostConfig:
    name: str
    slots: int
    memory_mb: int
    max_jobs: int | None = None
    host_type: str = ""
    model: str = "-"
    ncpus: int = 1
    osrel: int = 0
    resources: tuple[str, ...] = ()
    emulated: bool = False
    hidden_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Settings:
    cluster_name: str
    unit_for_limits: str
    stdout_direct: bool
    sched_interval: float
    queues: tuple[QueueConfig, ...]
    hosts: tuple[HostConfig, ...]
    default_queue: str = DEFAULT_QUEUE
    #: The ``lsb.params`` key/value pairs, in file order.
    params: tuple[tuple[str, str], ...] = ()

    def queue(self, name: str) -> QueueConfig | None:
        for queue in self.queues:
            if queue.name == name:
                return queue
        return None

    def host(self) -> HostConfig:
        return self.hosts[0]


def parse_lsf_conf(text: str) -> dict[str, str]:
    """Parse ``KEY = VALUE`` lines, ignoring comments and blank lines."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = value.strip()
    return values


#: The ``lsf.conf`` keys this emulator honours. ``lsf-emulator config check`` lists
#: any other key found in the file instead of dropping it silently.
KNOWN_LSF_CONF_KEYS = frozenset(
    {
        "LSF_CLUSTER_NAME",
        "LSF_UNIT_FOR_LIMITS",
        "LSB_STDOUT_DIRECT",
        "LSB_SCHED_INTERVAL",
        "LSF_EMULATOR_HOST_SLOTS",
        "LSF_EMULATOR_HOST_MEMORY_MB",
    }
)


def _key_value(line: str) -> tuple[str, str] | None:
    """A ``KEY = VALUE`` or ``KEY VALUE`` line as an upper-cased pair."""
    if "=" in line:
        key, value = line.split("=", 1)
    else:
        parts = line.split(None, 1)
        if len(parts) != 2:
            return None
        key, value = parts
    key = key.strip().upper()
    if not key:
        return None
    return key, value.strip()


def _strip_comment(value: str) -> str:
    """A value with a trailing ``# comment`` removed."""
    return value.split(" #", 1)[0].rstrip()


def _limit_value(raw: str | None, key: str, queue_name: str) -> int | None:
    """A queue limit: ``-``, ``()`` and ``0`` all mean no limit."""
    if raw is None:
        return None
    text = _strip_comment(raw).strip()
    if text in ("", "-", "()"):
        return None
    try:
        value = int(text)
    except ValueError:
        raise LsfError(
            f"Invalid {key} value {raw!r} for queue <{queue_name}> in lsb.queues."
        ) from None
    if value < 0:
        raise LsfError(
            f"Invalid {key} value {raw!r} for queue <{queue_name}> in lsb.queues."
        )
    return value or None


def _pend_limit_value(raw: str | None, key: str, queue_name: str) -> int | None:
    """A queue pending time limit in seconds; ``-``/``()``/``0`` mean none."""
    if raw is None:
        return None
    text = _strip_comment(raw).strip()
    if text in ("", "-", "()"):
        return None
    try:
        minutes = parse_minutes(text)
    except ValueError:
        raise LsfError(
            f"Invalid {key} value {raw!r} for queue <{queue_name}> in lsb.queues."
        ) from None
    return minutes * 60 or None


def _queue_from_raw(raw: dict[str, str], seen: set[str]) -> QueueConfig:
    name = raw.get("QUEUE_NAME", "").strip()
    if not name:
        raise LsfError("Queue definition in lsb.queues is missing QUEUE_NAME.")
    if name in seen:
        raise LsfError(f"Duplicate queue <{name}> in lsb.queues.")
    seen.add(name)
    priority_text = _strip_comment(raw.get("PRIORITY", "")).strip()
    if priority_text:
        try:
            priority = int(priority_text)
        except ValueError:
            raise LsfError(
                f"Invalid PRIORITY value {raw['PRIORITY']!r}"
                f" for queue <{name}> in lsb.queues."
            ) from None
    else:
        priority = 30

    def words(key: str) -> tuple[str, ...]:
        text = _strip_comment(raw.get(key, ""))
        return tuple(word for word in text.replace(",", " ").split() if word)

    return QueueConfig(
        name=name,
        priority=priority,
        description=raw.get("DESCRIPTION", "").strip(),
        hosts=words("HOSTS"),
        users=words("USERS"),
        qjob_limit=_limit_value(raw.get("QJOB_LIMIT"), "QJOB_LIMIT", name),
        ujob_limit=_limit_value(raw.get("UJOB_LIMIT"), "UJOB_LIMIT", name),
        max_jobs=_limit_value(raw.get("MAX_JOBS"), "MAX_JOBS", name),
        pjob_limit=_limit_value(raw.get("PJOB_LIMIT"), "PJOB_LIMIT", name),
        hjob_limit=_limit_value(raw.get("HJOB_LIMIT"), "HJOB_LIMIT", name),
        pend_time_limit_s=_pend_limit_value(raw.get("PEND_TIME_LIMIT"), "PEND_TIME_LIMIT", name),
    )


def parse_lsb_queues(text: str) -> tuple[QueueConfig, ...]:
    """The queues defined by an ``lsb.queues`` file's Begin/End blocks.

    Keys other than the honoured subset (``NICE``, ``FAIRSHARE``, load
    thresholds, and so on) are ignored here: the emulator neither enforces
    them nor can display them, and real-world files are full of them.
    """
    queues: list[QueueConfig] = []
    seen: set[str] = set()
    current: dict[str, str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lowered = stripped.lower()
        if lowered == "begin queue":
            if current is not None:
                raise LsfError("Missing End Queue in lsb.queues.")
            current = {}
            continue
        if lowered == "end queue":
            if current is not None:
                queues.append(_queue_from_raw(current, seen))
                current = None
            continue
        if current is None:
            continue
        pair = _key_value(stripped)
        if pair is not None:
            current[pair[0]] = pair[1]
    if current is not None:
        raise LsfError("Missing End Queue in lsb.queues.")
    return tuple(queues)


def parse_lsb_hosts(text: str) -> tuple[tuple[str, dict[str, str]], ...]:
    """The rows of an ``lsb.hosts`` Begin Host section, keyed by column name.

    The first non-comment line of the section names the columns; each row's
    values map onto them in order, and a trailing ``#`` comment is dropped.
    """
    rows: list[tuple[str, dict[str, str]]] = []
    header: list[str] | None = None
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered == "begin host":
            in_section = True
            header = None
            continue
        if lowered == "end host":
            in_section = False
            continue
        if not in_section or not stripped or stripped.startswith("#"):
            continue
        tokens = re.findall(r"\([^()]*\)|\S+", stripped.split("#", 1)[0])
        if not tokens:
            continue
        if header is None:
            header = tokens
            continue
        columns = {
            header[index]: tokens[index]
            for index in range(min(len(header), len(tokens)))
        }
        if "HOST_NAME" in columns:
            rows.append((columns["HOST_NAME"], columns))
    return tuple(rows)


def parse_lsb_params(text: str) -> dict[str, str]:
    """The key/value pairs of an ``lsb.params`` Begin Parameters section."""
    params: dict[str, str] = {}
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered == "begin parameters":
            in_section = True
            continue
        if lowered == "end parameters":
            in_section = False
            continue
        if not in_section or not stripped or stripped.startswith("#"):
            continue
        pair = _key_value(stripped)
        if pair is not None:
            params[pair[0]] = _strip_comment(pair[1]).strip()
    return params


def parse_minutes(text: str) -> int:
    """Minutes from LSF's ``[hour:]minute`` limit syntax."""
    parts = text.split(":")
    try:
        if len(parts) == 1:
            minutes = int(parts[0])
        elif len(parts) == 2:
            minutes = int(parts[0]) * 60 + int(parts[1])
        else:
            raise ValueError(text)
    except ValueError:
        raise ValueError(text) from None
    if minutes < 0:
        raise ValueError(text)
    return minutes


def memory_to_mb(value: int | float, unit: str) -> int:
    """Convert a memory amount in an LSF unit into whole megabytes.

    LSF accepts KB/K through ZB/Z for memory requirements and limits and
    rounds converted values up, so a fractional result rounds up too.
    """
    factor = _UNIT_KB.get(unit.strip().upper())
    if factor is None:
        raise LsfError(f"Invalid memory unit <{unit}>.")
    return math.ceil(value * factor / 1024)


def load_settings(roots: Roots) -> Settings:
    """Read ``lsf.conf`` and build the settings later components consume.

    This is read-only: it never creates directories or config files.
    Unknown keys are ignored here (``lsf-emulator config check`` reports them).
    """
    conf_path = roots.conf / "lsf.conf"
    conf: dict[str, str] = {}
    if conf_path.is_file():
        try:
            conf = parse_lsf_conf(conf_path.read_text())
        except OSError as exc:
            raise LsfError(
                f"Cannot read {conf_path}: {exc.strerror or exc}"
            ) from None

    params_text = _read_batch_file(roots, "lsb.params")
    params = parse_lsb_params(params_text) if params_text is not None else {}
    queues_text = _read_batch_file(roots, "lsb.queues")
    queues = parse_lsb_queues(queues_text) if queues_text is not None else ()
    if not queues:
        queues = (QueueConfig(name=DEFAULT_QUEUE, priority=30),)
    hosts_text = _read_batch_file(roots, "lsb.hosts")
    host_rows = parse_lsb_hosts(hosts_text) if hosts_text else ()
    mxj = _mxj_for_host(host_rows)
    hostname = socket.gethostname()

    if conf.get("LSF_EMULATOR_HOST_SLOTS", "").strip():
        slots = _int_setting(conf, "LSF_EMULATOR_HOST_SLOTS", 0)
        if slots <= 0:
            raise LsfError(f"Invalid LSF_EMULATOR_HOST_SLOTS value: {slots!r}")
    elif mxj is not None:
        slots = mxj
    else:
        slots = os.cpu_count() or 1
    memory_mb = _int_setting(conf, "LSF_EMULATOR_HOST_MEMORY_MB", _total_memory_mb())
    if memory_mb <= 0:
        raise LsfError(f"Invalid LSF_EMULATOR_HOST_MEMORY_MB value: {memory_mb!r}")
    unit = conf.get("LSF_UNIT_FOR_LIMITS", "MB").strip().upper()
    if unit not in _MEMORY_UNITS:
        raise LsfError(f"Invalid LSF_UNIT_FOR_LIMITS value: {unit!r}")

    default_queue = _default_queue(params, queues)
    interval_key = "LSB_SCHED_INTERVAL"
    interval_raw = conf.get("LSB_SCHED_INTERVAL", "").strip()
    if not interval_raw and params.get("MBD_SLEEP_TIME"):
        interval_key = "MBD_SLEEP_TIME"
        interval_raw = params["MBD_SLEEP_TIME"]

    return Settings(
        cluster_name=conf.get("LSF_CLUSTER_NAME", "lsf-emulator"),
        unit_for_limits=unit,
        stdout_direct=_as_bool("LSB_STDOUT_DIRECT", conf.get("LSB_STDOUT_DIRECT", "Y")),
        sched_interval=_sched_interval(interval_raw or "1.0", interval_key),
        queues=queues,
        hosts=_configured_hosts(host_rows, hostname, slots, memory_mb, mxj),
        default_queue=default_queue,
        params=tuple(params.items()),
    )


def _read_batch_file(roots: Roots, name: str) -> str | None:
    """A batch config file's text, or None when the file does not exist."""
    path = roots.conf / name
    if not path.is_file():
        return None
    try:
        return path.read_text()
    except OSError as exc:
        raise LsfError(f"Cannot read {path}: {exc.strerror or exc}") from None


def _mxj_for_host(
    rows: tuple[tuple[str, dict[str, str]], ...],
) -> int | None:
    """This host's MXJ: its own row wins, then the ``default`` row's.

    Tokens that are not a positive integer (``!``, ``()``, ``-``) mean "no
    MXJ set" and leave the slot count to the other settings.
    """
    columns = _host_columns(rows, socket.gethostname())
    try:
        value = int(columns.get("MXJ", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def _host_columns(
    rows: tuple[tuple[str, dict[str, str]], ...], hostname: str,
) -> dict[str, str]:
    chosen: dict[str, str] | None = None
    fallback: dict[str, str] | None = None
    for name, columns in rows:
        if name.lower() == hostname.lower():
            chosen = columns
        elif name.lower() == "default":
            fallback = columns
    return chosen if chosen is not None else (fallback or {})


def _configured_hosts(
    rows: tuple[tuple[str, dict[str, str]], ...],
    hostname: str, slots: int, memory_mb: int, mxj: int | None,
) -> tuple[HostConfig, ...]:
    try:
        osrel = int(platform.freedesktop_os_release().get("VERSION_ID", "0").split(".")[0])
    except (OSError, ValueError):
        osrel = 0
    default_type = platform.machine().upper() or "X86_64"

    def value(columns: dict[str, str], key: str, default: str) -> str:
        raw = columns.get(key, "")
        return default if raw in ("", "!", "-", "()") else raw

    def words(columns: dict[str, str], key: str) -> tuple[str, ...]:
        try:
            return tuple(shlex.split(value(columns, key, "").removeprefix("(").removesuffix(")")))
        except ValueError:
            raise LsfError(f"Invalid {key} in lsb.hosts.") from None

    def number(columns: dict[str, str], key: str, default: int, minimum: int = 1) -> int:
        try:
            result = int(value(columns, key, str(default)))
        except ValueError:
            result = -1
        if result < minimum:
            raise LsfError(f"Invalid {key} in lsb.hosts.")
        return result

    def build(name: str, columns: dict[str, str], host_slots: int,
              max_jobs: int | None, emulated: bool) -> HostConfig:
        hidden = []
        for raw in words(columns, "HIDDEN_PATHS") if emulated else ():
            path = Path(raw)
            if not path.is_absolute() or path == Path("/") or not path.is_dir():
                raise LsfError(f"Host <{name}> needs an absolute directory for HIDDEN_PATHS: {raw}")
            resolved = path.resolve()
            if resolved == Path("/"):
                raise LsfError(f"Host <{name}> cannot hide the filesystem root.")
            hidden.append(resolved)
        cpu_count = host_slots if emulated else (os.cpu_count() or 1)
        return HostConfig(
            name, host_slots, number(columns, "MAXMEM", memory_mb), max_jobs,
            host_type=value(columns, "TYPE", default_type), model=value(columns, "MODEL", "-"),
            ncpus=number(columns, "NCPUS", cpu_count), osrel=number(columns, "OSREL", osrel, 0),
            resources=words(columns, "RESOURCES"), emulated=emulated,
            hidden_paths=tuple(sorted(set(hidden), key=lambda path: (len(path.parts), path))),
        )

    local_columns = _host_columns(rows, hostname)
    hosts = [build(hostname, local_columns, slots, mxj, False)]
    names = {hostname.lower()}
    for name, columns in rows:
        if not _as_bool("EMULATED", value(columns, "EMULATED", "N")):
            continue
        if name.lower() in names or name.lower() == "default":
            raise LsfError(f"Duplicate or reserved emulated host name <{name}>.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,63}", name):
            raise LsfError(f"Invalid emulated host name <{name}>.")
        host_slots = number(columns, "MXJ", slots)
        hosts.append(build(name, columns, host_slots, host_slots, True))
        names.add(name.lower())
    return tuple(hosts)


def _default_queue(params: Mapping[str, str], queues: tuple[QueueConfig, ...]) -> str:
    """The queue ``bsub`` uses without ``-q``, validated against ``queues``."""
    raw = params.get("DEFAULT_QUEUE", "").split()
    if raw:
        default_queue = raw[0]
    elif any(queue.name == DEFAULT_QUEUE for queue in queues):
        default_queue = DEFAULT_QUEUE
    else:
        default_queue = queues[0].name
    if not any(queue.name == default_queue for queue in queues):
        raise LsfError(
            f"DEFAULT_QUEUE <{default_queue}> in lsb.params does not match"
            " any queue in lsb.queues."
        )
    return default_queue


_DEFAULT_CONFIG = """\
# LSF emulator configuration.
LSF_CLUSTER_NAME = lsf-emulator
LSF_UNIT_FOR_LIMITS = MB
LSB_STDOUT_DIRECT = Y
# Override MBD_SLEEP_TIME (or the one-second default) if needed.
# LSB_SCHED_INTERVAL = 1.0

# Override the detected host resources if needed.
# LSF_EMULATOR_HOST_SLOTS = 4
# LSF_EMULATOR_HOST_MEMORY_MB = 8192
"""


def write_default_config(roots: Roots) -> None:
    """Write a default ``lsf.conf`` unless one already exists."""
    roots.conf.mkdir(parents=True, exist_ok=True)
    path = roots.conf / "lsf.conf"
    if not path.exists():
        path.write_text(_DEFAULT_CONFIG)


#: Kilobytes per memory unit, as LSF accepts them.
_UNIT_KB = {
    "KB": 1,
    "MB": 1024,
    "GB": 1024**2,
    "TB": 1024**3,
    "PB": 1024**4,
    "EB": 1024**5,
    "ZB": 1024**6,
}

_MEMORY_UNITS = frozenset(_UNIT_KB)

_BOOL_VALUES = {
    "y": True,
    "yes": True,
    "true": True,
    "1": True,
    "n": False,
    "no": False,
    "false": False,
    "0": False,
}


def _as_bool(key: str, raw: str) -> bool:
    value = _BOOL_VALUES.get(raw.strip().lower())
    if value is None:
        raise LsfError(f"Invalid {key} value: {raw!r}")
    return value


def _sched_interval(raw: str, key: str = "LSB_SCHED_INTERVAL") -> float:
    try:
        value = float(raw)
    except ValueError:
        raise LsfError(f"Invalid {key} value: {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise LsfError(f"Invalid {key} value: {raw!r}")
    return value


def _int_setting(conf: Mapping[str, str], key: str, default: int) -> int:
    raw = conf.get(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise LsfError(f"Invalid {key} value: {raw!r}") from None


def _total_memory_mb() -> int:
    try:
        meminfo = Path("/proc/meminfo").read_text()
    except OSError:
        return 1024
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            fields = line.split()
            if len(fields) >= 2 and fields[1].isdigit():
                return memory_to_mb(int(fields[1]), "KB")
    return 1024
