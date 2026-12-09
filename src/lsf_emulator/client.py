"""The client side of the mbatchd protocol."""

import socket
import time

from . import daemon
from .config import Roots
from .errors import LsfError
from .protocol import decode, encode, request

_NOT_RUNNING = "mbatchd is not running."
_POLL_INTERVAL = 0.05


def call(
    roots: Roots,
    cmd: str,
    *,
    autostart: bool = True,
    timeout: float | None = 5.0,
    **args,
) -> dict:
    """Send one request and return its result, raising LsfError on failure."""
    message = request(cmd, **args)
    try:
        sock = _connect(roots, timeout)
    except OSError:
        if not autostart:
            raise LsfError(_NOT_RUNNING) from None
        ensure_daemon(roots)
        try:
            sock = _connect(roots, timeout)
        except OSError:
            raise LsfError(_NOT_RUNNING) from None
    try:
        with sock:
            return _exchange(sock, message)
    except LsfError as exc:
        # An older daemon rejects commands it has never heard of. That is a
        # version skew, not a user error: say so, and name the way out.
        if exc.message.startswith("Unknown command:"):
            raise LsfError(
                "mbatchd is running an older version and does not understand"
                f" this request. Restart it with: lsf-emulator daemon restart",
                exc.exit_code,
            ) from None
        raise
    except OSError:
        raise LsfError("mbatchd did not respond.") from None


def ensure_daemon(roots: Roots, timeout: float = 10.0) -> None:
    """Start mbatchd if needed and wait until it answers requests."""
    if not daemon.status(roots).running:
        # The starter holds the startup lock until the socket accepts
        # connections, so concurrent clients cannot spawn a second daemon.
        daemon.start(roots)
    # A pid file alone is not readiness: serve() writes it before the socket
    # listens, so always wait until the daemon actually answers. Without
    # this, concurrent first clients race the starter and fail spuriously.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with _connect(roots, timeout=1.0) as sock:
                _exchange(sock, request("status"))
        except OSError:
            time.sleep(_POLL_INTERVAL)
        else:
            return
    raise LsfError("mbatchd failed to start.")


def _connect(roots: Roots, timeout: float | None) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if timeout is not None:
            sock.settimeout(timeout)
        sock.connect(str(roots.socket_path()))
    except BaseException:
        sock.close()
        raise
    return sock


def _exchange(sock: socket.socket, message: dict) -> dict:
    sock.sendall(encode(message))
    data = b""
    while not data.endswith(b"\n"):
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    if not data:
        raise LsfError("Protocol error.")
    response = decode(data)
    if not response.get("ok"):
        error = response.get("error") or {}
        raise LsfError(error.get("message", "Unknown error."), error.get("code", 255))
    return response.get("result") or {}
