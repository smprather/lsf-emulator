import pytest

from lsf_emulator.errors import LsfError
from lsf_emulator.protocol import (
    PROTOCOL_VERSION,
    decode,
    encode,
    request,
    response_error,
    response_ok,
)


def test_request_roundtrip():
    message = request("status", verbose=True)
    assert message == {
        "v": PROTOCOL_VERSION,
        "cmd": "status",
        "args": {"verbose": True},
    }
    assert decode(encode(message)) == message


def test_ok_response_roundtrip():
    message = response_ok({"running": True, "pid": 42})
    assert decode(encode(message)) == message


def test_ok_response_defaults_to_empty_result():
    assert response_ok()["result"] == {}


def test_error_response_roundtrip():
    message = response_error("Queue <foo> does not exist.", exit_code=1)
    assert decode(encode(message)) == message
    assert message["error"] == {
        "code": 1,
        "message": "Queue <foo> does not exist.",
    }


def test_error_response_defaults_to_exit_code_255():
    assert response_error("boom")["error"]["code"] == 255


def test_encode_is_newline_terminated():
    assert encode(request("status")).endswith(b"\n")


@pytest.mark.parametrize(
    "line",
    [
        b"not json",
        b'{"v": 2, "cmd": "x"}',
        b'{"cmd": "x"}',
        b"[]",
    ],
)
def test_decode_rejects_bad_messages(line):
    with pytest.raises(LsfError) as excinfo:
        decode(line)
    assert excinfo.value.message == "Protocol error."
