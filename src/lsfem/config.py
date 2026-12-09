"""Root directory discovery and LSF-style configuration."""

import hashlib
import math
import os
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
        root = Path(env.get("LSFEM_ROOT") or Path.home() / ".lsfem").expanduser()
        conf_value = env.get("LSF_ENVDIR")
        conf = Path(conf_value).expanduser() if conf_value else root / "conf"
        return cls(root=root, conf=conf, work=root / "work", log=root / "log")

    def ensure(self) -> None:
        """Create the instance directories, private to the owner (mode 0700)."""
        for directory in (self.root, self.conf, self.work, self.log):
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)

    def socket_path(self) -> Path:
        """The daemon socket, falling back to /tmp when the path is too long."""
        path = self.work / "mbatchd.sock"
        if len(str(path)) > _SOCKET_PATH_LIMIT:
            digest = hashlib.sha1(str(self.root).encode()).hexdigest()[:8]
            return Path(f"/tmp/lsfem-{os.getuid()}-{digest}.sock")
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


@dataclass(frozen=True)
class HostConfig:
    name: str
    slots: int
    memory_mb: int
    max_jobs: int | None = None


@dataclass(frozen=True)
class Settings:
    cluster_name: str
    unit_for_limits: str
    stdout_direct: bool
    sched_interval: float
    queues: tuple[QueueConfig, ...]
    hosts: tuple[HostConfig, ...]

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
    Unknown keys are ignored here (``lsfem config check`` reports them).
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

    slots = _int_setting(conf, "LSFEM_HOST_SLOTS", os.cpu_count() or 1)
    if slots <= 0:
        raise LsfError(f"Invalid LSFEM_HOST_SLOTS value: {slots!r}")
    memory_mb = _int_setting(conf, "LSFEM_HOST_MEMORY_MB", _total_memory_mb())
    if memory_mb <= 0:
        raise LsfError(f"Invalid LSFEM_HOST_MEMORY_MB value: {memory_mb!r}")
    unit = conf.get("LSF_UNIT_FOR_LIMITS", "MB").strip().upper()
    if unit not in _MEMORY_UNITS:
        raise LsfError(f"Invalid LSF_UNIT_FOR_LIMITS value: {unit!r}")

    return Settings(
        cluster_name=conf.get("LSF_CLUSTER_NAME", "lsfem"),
        unit_for_limits=unit,
        stdout_direct=_as_bool("LSB_STDOUT_DIRECT", conf.get("LSB_STDOUT_DIRECT", "Y")),
        sched_interval=_sched_interval(conf.get("LSB_SCHED_INTERVAL", "1.0")),
        queues=(QueueConfig(name=DEFAULT_QUEUE, priority=30),),
        hosts=(HostConfig(name=socket.gethostname(), slots=slots, memory_mb=memory_mb),),
    )


_DEFAULT_CONFIG = """\
# LSF emulator configuration.
LSF_CLUSTER_NAME = lsfem
LSF_UNIT_FOR_LIMITS = MB
LSB_STDOUT_DIRECT = Y
LSB_SCHED_INTERVAL = 1.0

# Override the detected host resources if needed.
# LSFEM_HOST_SLOTS = 4
# LSFEM_HOST_MEMORY_MB = 8192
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


def _sched_interval(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise LsfError(f"Invalid LSB_SCHED_INTERVAL value: {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise LsfError(f"Invalid LSB_SCHED_INTERVAL value: {raw!r}")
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
