"""The JSON-line protocol spoken between mbatchd and its clients."""

import json

from .errors import LsfError

PROTOCOL_VERSION = 1

#: The message every client sees when it cannot make sense of a reply.
PROTOCOL_ERROR = "Protocol error."


def request(cmd: str, **args) -> dict:
    """Build a request message."""
    return {"v": PROTOCOL_VERSION, "cmd": cmd, "args": args}


def response_ok(result: dict | None = None) -> dict:
    """Build a successful response message."""
    return {
        "v": PROTOCOL_VERSION,
        "ok": True,
        "result": result if result is not None else {},
    }


def response_error(message: str, exit_code: int = 255) -> dict:
    """Build an error response message."""
    return {
        "v": PROTOCOL_VERSION,
        "ok": False,
        "error": {"code": exit_code, "message": message},
    }


def encode(message: dict) -> bytes:
    """Encode a message as one newline-terminated UTF-8 line."""
    return (json.dumps(message) + "\n").encode()


def decode(line: bytes) -> dict:
    """Decode one protocol line, rejecting anything malformed or foreign."""
    try:
        message = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise LsfError(PROTOCOL_ERROR) from None
    if not isinstance(message, dict) or message.get("v") != PROTOCOL_VERSION:
        raise LsfError(PROTOCOL_ERROR)
    return message
