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


def test_bwait_uses_the_initial_selection_after_rename(monkeypatch):
    from types import SimpleNamespace

    from lsf_emulator.cli import bwait

    pending = SimpleNamespace(id=1, index=0, status="PEND")
    finished = SimpleNamespace(id=1, index=0, status="DONE")
    polls = []

    def query(_roots, options):
        polls.append(options)
        assert len(polls) < 3, "bwait lost the renamed job"
        return [pending] if len(polls) == 1 else ([] if options.name else [finished])

    monkeypatch.setattr(bwait, "_query", query)
    monkeypatch.setattr(bwait.time, "sleep", lambda _seconds: None)
    assert bwait._wait(None, bwait.parse_bwait(["-J", "original"])) == 0
    assert polls[-1].ids == ((1, 0),)
