"""The ``lsf-emulator`` administration command."""

import shutil
import sys
from pathlib import Path

from . import EMULATOR_NAME, __version__, daemon
from .config import KNOWN_LSF_CONF_KEYS, Roots, load_settings, parse_lsf_conf
from .errors import LsfError

_USAGE = """\
usage: lsf-emulator <command> [args]

commands:
  daemon start|stop|restart|status
  config show|check
  reset
  version
"""


def main(argv: list[str] | None = None) -> int:
    """Run the command and return its exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        return _dispatch(args)
    except LsfError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code


def _dispatch(args: list[str]) -> int:
    if not args:
        print(_USAGE, file=sys.stderr, end="")
        return 2
    command, rest = args[0], args[1:]
    if command in ("-h", "--help"):
        print(_USAGE, end="")
        return 0
    if command == "version" and not rest:
        print(f"lsf-emulator {__version__} ({EMULATOR_NAME})")
        return 0
    if command == "daemon":
        return _daemon(rest)
    if command == "config":
        return _config(rest)
    if command == "reset" and not rest:
        return _reset()
    raise LsfError(f"lsf-emulator: unknown command: {' '.join(args)}", exit_code=2)


def _daemon(args: list[str]) -> int:
    if not args:
        raise LsfError("lsf-emulator: daemon requires an action", exit_code=2)
    if args[0] in ("-h", "--help"):
        print(_USAGE, end="")
        return 0
    action, rest = args[0], args[1:]
    if rest:
        raise LsfError(f"lsf-emulator: unexpected arguments: {' '.join(rest)}", exit_code=2)
    roots = Roots.discover()
    if action == "start":
        before = daemon.status(roots)
        if before.running:
            print(f"mbatchd is already running (pid {before.pid})")
            return 0
        current = daemon.start(roots)
        print(f"mbatchd started (pid {current.pid})")
        return 0
    if action == "stop":
        if daemon.stop(roots):
            print("mbatchd stopped")
            return 0
        print("mbatchd is not running")
        return 1
    if action == "restart":
        if daemon.stop(roots):
            print("mbatchd stopped")
        current = daemon.start(roots)
        print(f"mbatchd started (pid {current.pid})")
        return 0
    if action == "status":
        current = daemon.status(roots)
        if current.running:
            print(f"mbatchd is running (pid {current.pid})")
            return 0
        print("mbatchd is not running")
        return 1
    raise LsfError(f"lsf-emulator: unknown daemon action: {action}", exit_code=2)


def _config(args: list[str]) -> int:
    if not args:
        raise LsfError("lsf-emulator: config requires an action", exit_code=2)
    if args[0] in ("-h", "--help"):
        print(_USAGE, end="")
        return 0
    action, rest = args[0], args[1:]
    if rest:
        raise LsfError(f"lsf-emulator: unexpected arguments: {' '.join(rest)}", exit_code=2)
    roots = Roots.discover()
    if action == "show":
        return _config_show(roots)
    if action == "check":
        return _config_check(roots)
    raise LsfError(f"lsf-emulator: unknown config action: {action}", exit_code=2)


def _config_show(roots: Roots) -> int:
    settings = load_settings(roots)
    host = settings.host()
    lines = [
        f"LSF_CLUSTER_NAME = {settings.cluster_name}",
        f"LSF_UNIT_FOR_LIMITS = {settings.unit_for_limits}",
        f"LSB_STDOUT_DIRECT = {'Y' if settings.stdout_direct else 'N'}",
        f"LSB_SCHED_INTERVAL = {settings.sched_interval}",
        f"LSF_EMULATOR_HOST_SLOTS = {host.slots}",
        f"LSF_EMULATOR_HOST_MEMORY_MB = {host.memory_mb}",
        f"DEFAULT_QUEUE = {settings.default_queue}",
        f"HOST {host.name} SLOTS {host.slots} MEMORY_MB {host.memory_mb}",
    ]
    lines.extend(
        f"QUEUE {queue.name} PRIORITY {queue.priority}" for queue in settings.queues
    )
    print("\n".join(lines))
    return 0


def _config_check(roots: Roots) -> int:
    try:
        load_settings(roots)
    except LsfError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code
    unknown = _unknown_lsf_conf_keys(roots)
    if unknown:
        for key in unknown:
            print(f"Unknown lsf.conf key: {key}", file=sys.stderr)
        return 255
    print("Configuration OK")
    return 0


def _unknown_lsf_conf_keys(roots: Roots) -> list[str]:
    """Keys in ``lsf.conf`` the emulator does not honour, in file order."""
    path = roots.conf / "lsf.conf"
    if not path.is_file():
        return []
    try:
        conf = parse_lsf_conf(path.read_text())
    except OSError:
        return []
    return [key for key in conf if key not in KNOWN_LSF_CONF_KEYS]


def _reset() -> int:
    roots = Roots.discover()
    if daemon.status(roots).running:
        daemon.stop(roots)
    for path in (
        roots.state_db,
        Path(f"{roots.state_db}-wal"),
        Path(f"{roots.state_db}-shm"),
    ):
        path.unlink(missing_ok=True)
    shutil.rmtree(roots.jobs_dir, ignore_errors=True)
    print("State reset.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
