"""mbatchd: the daemon that owns LSF emulator state.

The daemon is started by double-forking so it outlives the command that
launched it. Two flocks guard the lifecycle: ``startup.lock`` serializes
starters, and ``mbatchd.lock`` is held for the daemon's whole life, which is
what makes "is it running?" answerable even with a stale pid file.
"""

import contextlib
import fcntl
import logging
import os
import signal
import socket
import socketserver
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .config import Roots, Settings, load_settings, write_default_config
from .errors import LsfError
from .protocol import decode, encode, response_error, response_ok
from .store import Store

#: How long `start` waits for the daemon to accept connections.
START_TIMEOUT = 10.0

_POLL_INTERVAL = 0.05


@dataclass(frozen=True)
class DaemonStatus:
    running: bool
    pid: int | None = None


def status(roots: Roots) -> DaemonStatus:
    """Report whether mbatchd is running for this root."""
    pid = _read_pid(roots.pid_file)
    if pid is None or not _pid_alive(pid):
        return DaemonStatus(running=False)
    if not _lock_held(roots.lock_file):
        # A live pid without the daemon lock is a stale (or recycled) pid.
        return DaemonStatus(running=False)
    return DaemonStatus(running=True, pid=pid)


def start(roots: Roots, *, wait: bool = True) -> DaemonStatus:
    """Start mbatchd if it is not running and return its status."""
    roots.ensure()
    with _locked(roots.startup_lock) as lock_fd:
        current = status(roots)
        if current.running:
            return current
        write_default_config(roots)
        # Parse the config in the starter so a bad value fails fast with a
        # clear message instead of a startup timeout.
        load_settings(roots)
        _remove_stale(roots)
        _spawn(roots, lock_fd)
        if not wait:
            return status(roots)
        try:
            return _wait_ready(roots, START_TIMEOUT)
        except LsfError:
            with contextlib.suppress(Exception):
                stop(roots, timeout=1.0)
            raise


def stop(roots: Roots, *, timeout: float = 10.0) -> bool:
    """Stop mbatchd, escalating from shutdown to TERM and KILL.

    Returns False when no daemon was running.
    """
    current = status(roots)
    if not current.running:
        return False
    pid = current.pid
    # Imported here because client.py imports this module.
    from .client import call

    with contextlib.suppress(LsfError):
        call(roots, "shutdown", autostart=False, timeout=min(timeout, 5.0))
    if not _wait_gone(pid, timeout):
        _signal(pid, signal.SIGTERM)
        if not _wait_gone(pid, 2.0):
            _signal(pid, signal.SIGKILL)
            if not _wait_gone(pid, 2.0):
                raise LsfError(f"mbatchd (pid {pid}) did not stop.")
    if not status(roots).running:
        _remove_stale(roots)
    return True


def serve(roots: Roots) -> None:
    """Run mbatchd in the current process until it is asked to shut down."""
    roots.ensure()
    _configure_logging(roots)
    lock_fd = _acquire_lock(roots.lock_file)
    if lock_fd is None:
        logging.info("another mbatchd already owns the lock; exiting")
        return
    try:
        write_default_config(roots)
        _write_pid(roots)
        settings = load_settings(roots)
        store = Store(roots.state_db)
        try:
            Daemon(roots, settings, store).serve_forever()
        finally:
            store.close()
    finally:
        with contextlib.suppress(FileNotFoundError):
            roots.pid_file.unlink()
        os.close(lock_fd)


class Daemon:
    """Dispatches protocol requests to their handlers."""

    def __init__(self, roots: Roots, settings: Settings, store: Store) -> None:
        self.roots = roots
        self.settings = settings
        self.store = store
        self.stopping = False
        self._handlers = {
            "status": self._status,
            "shutdown": self._shutdown,
        }

    def handle(self, req: dict) -> dict:
        """Turn one request into one response message."""
        cmd = req.get("cmd")
        handler = self._handlers.get(cmd)
        if handler is None:
            return response_error(f"Unknown command: {cmd}")
        try:
            return response_ok(handler(req.get("args") or {}))
        except LsfError as exc:
            return response_error(exc.message, exc.exit_code)
        except Exception:
            logging.exception("mbatchd failed to handle %r", req)
            return response_error("Internal error.")

    def _status(self, args: dict) -> dict:
        return {"running": True, "pid": os.getpid()}

    def _shutdown(self, args: dict) -> dict:
        self.stopping = True
        return {"stopping": True}

    def serve_forever(self) -> None:
        """Serve requests until a client asks for shutdown."""
        path = self.roots.socket_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        server = _Server(path, self)
        logging.info("mbatchd listening on %s (pid %d)", path, os.getpid())
        try:
            server.serve_forever()
        finally:
            server.server_close()
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            logging.info("mbatchd stopped")


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    # The shutdown handler runs in a worker thread and calls shutdown();
    # joining that thread from server_close() would deadlock.
    block_on_close = False

    def __init__(self, path: Path, daemon: Daemon) -> None:
        self.daemon = daemon
        super().__init__(str(path), _RequestHandler)


class _RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline()
        if not line:
            return
        try:
            req = decode(line)
        except LsfError as exc:
            self.wfile.write(encode(response_error(exc.message, exc.exit_code)))
            return
        daemon = self.server.daemon
        self.wfile.write(encode(daemon.handle(req)))
        self.wfile.flush()
        if daemon.stopping:
            self.server.shutdown()


def _spawn(roots: Roots, inherited_fd: int) -> None:
    """Double-fork a daemon that survives the caller."""
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        return
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        # The daemon must not keep the startup lock alive.
        os.close(inherited_fd)
        _redirect_stdio()
        # Drop every other descriptor inherited from the launching process.
        os.closerange(3, os.sysconf("SC_OPEN_MAX"))
        serve(roots)
    except BaseException:
        logging.exception("mbatchd failed to start")
    finally:
        os._exit(0)


def _redirect_stdio() -> None:
    devnull = os.open(os.devnull, os.O_RDWR)
    try:
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
    finally:
        if devnull > 2:
            os.close(devnull)


def _wait_ready(roots: Roots, timeout: float) -> DaemonStatus:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = status(roots)
        if current.running and _socket_ready(roots):
            return current
        time.sleep(_POLL_INTERVAL)
    raise LsfError(f"mbatchd failed to start; see {roots.log / 'mbatchd.log'}")


def _socket_ready(roots: Roots) -> bool:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(0.2)
    try:
        sock.connect(str(roots.socket_path()))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def _wait_gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(_POLL_INTERVAL)
    return not _pid_alive(pid)


def _signal(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, sig)


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # kill(0) also succeeds for zombies, which are dead for our purposes.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rsplit(")", 1)[-1].split()[0] != "Z"


def _lock_held(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _acquire_lock(path: Path) -> int | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _write_pid(roots: Roots) -> None:
    tmp = roots.pid_file.with_suffix(".tmp")
    tmp.write_text(f"{os.getpid()}\n")
    os.replace(tmp, roots.pid_file)


def _remove_stale(roots: Roots) -> None:
    for path in (roots.pid_file, roots.socket_path()):
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def _configure_logging(roots: Roots) -> None:
    roots.log.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(roots.log / "mbatchd.log"),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        force=True,
    )
