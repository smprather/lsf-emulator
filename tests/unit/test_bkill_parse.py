"""Unit tests for bkill's argument parsing."""

import signal

import pytest

from lsf_emulator.cli.bkill import parse_bkill
from lsf_emulator.errors import LsfError


def test_defaults():
    opts = parse_bkill([])
    assert opts.ids == ()
    assert opts.name is None
    assert opts.queue is None
    assert opts.user is None
    assert opts.pending_only is False
    assert opts.running_only is False
    assert opts.signal == signal.SIGTERM


def test_every_option_is_captured():
    opts = parse_bkill(
        ["-s", "STOP", "-J", "x", "-q", "normal", "-u", "me", "-p", "1"]
    )
    assert opts.signal == signal.SIGSTOP
    assert opts.name == "x"
    assert opts.queue == "normal"
    assert opts.user == "me"
    assert opts.pending_only is True
    assert opts.ids == ((1, None),)


def test_zero_selects_everything():
    assert parse_bkill(["0"]).ids == ((0, None),)


def test_invalid_signal_fails_loudly():
    with pytest.raises(LsfError):
        parse_bkill(["-s", "nope", "1"])
