"""Unit tests for the bstop, bresume, bwait and bpeek parsers."""

import getpass

import pytest

from lsf_emulator.cli.bpeek import parse_bpeek
from lsf_emulator.cli.bresume import parse_bresume
from lsf_emulator.cli.bstop import parse_bstop
from lsf_emulator.cli.bwait import parse_bwait
from lsf_emulator.errors import LsfError


@pytest.mark.parametrize("parse", [parse_bstop, parse_bresume])
def test_stop_resume_parse_selectors(parse):
    opts = parse(["12[2]", "-J", "named", "-q", "q1"])
    assert opts.ids == ((12, 2),)
    assert opts.name == "named"
    assert opts.queue == "q1"
    assert opts.user == getpass.getuser()


@pytest.mark.parametrize("parse", [parse_bstop, parse_bresume])
def test_stop_resume_user_all(parse):
    assert parse(["-u", "all", "1"]).user is None


@pytest.mark.parametrize("parse", [parse_bstop, parse_bresume, parse_bwait, parse_bpeek])
def test_unsupported_option_fails_loudly(parse):
    with pytest.raises(LsfError, match="not supported"):
        parse(["-Z", "1"])


def test_bwait_parse():
    opts = parse_bwait(["-a", "-J", "named", "3[1-2]"])
    assert opts.ids == ((3, 1), (3, 2))
    assert opts.user is None
    assert opts.name == "named"


def test_bpeek_parse():
    opts = parse_bpeek(["-u", "alice", "7"])
    assert opts.ids == ((7, None),)
    assert opts.user == "alice"
