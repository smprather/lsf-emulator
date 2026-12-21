"""Unit tests for the bacct and bmod parsers and bhist -l."""

import getpass

import pytest

from lsf_emulator.cli.bacct import parse_bacct
from lsf_emulator.cli.bhist import parse_bhist
from lsf_emulator.cli.bmod import build_fields, parse_bmod
from lsf_emulator.errors import LsfError


def test_bacct_parse():
    opts = parse_bacct(["-a", "-l", "-J", "named", "3"])
    assert opts.ids == ((3, None),)
    assert opts.user is None
    assert opts.name == "named"
    assert opts.long is True


def test_bacct_default_user_is_current():
    assert parse_bacct([]).user == getpass.getuser()


def test_bhist_long_flag():
    assert parse_bhist(["-l", "1"]).long is True
    assert parse_bhist(["1"]).long is False


def test_bmod_parse_and_fields():
    opts = parse_bmod(["-q", "other", "-n", "2", "-R", "rusage[mem=512M]", "7[1]"])
    assert opts.ids == ((7, 1),)
    fields = build_fields(opts.values, "MB")
    assert fields["queue"] == "other"
    assert fields["slots"] == 2
    assert fields["mem_request_mb"] == 512


def test_bmod_without_changes_fails():
    with pytest.raises(LsfError, match="No modification"):
        parse_bmod(["7"])


def test_bmod_bad_slots_fails():
    with pytest.raises(LsfError, match="Invalid value"):
        build_fields(parse_bmod(["-n", "0", "7"]).values, "MB")


def test_bmod_overwrite_output_options():
    opts = parse_bmod(["-oo", "out.log", "-eo", "err.log", "7"])
    fields = build_fields(opts.values, "MB")
    assert fields["stdout"] == "out.log"
    assert fields["stdout_overwrite"] is True
    assert fields["stderr"] == "err.log"
    assert fields["stderr_overwrite"] is True


def test_bmod_last_output_option_wins():
    opts = parse_bmod(["-oo", "a", "-o", "b", "-eo", "c", "-e", "d", "7"])
    fields = build_fields(opts.values, "MB")
    assert fields["stdout"] == "b"
    assert fields["stdout_overwrite"] is False
    assert fields["stderr"] == "d"
    assert fields["stderr_overwrite"] is False


def test_bmod_sets_and_clears_the_pending_time_limit():
    fields = build_fields(parse_bmod(["-ptl", "1:30", "7"]).values, "MB")
    assert fields["pending_limit_s"] == 5400
    fields = build_fields(parse_bmod(["-ptln", "7"]).values, "MB")
    assert fields["pending_limit_s"] is None


def test_bmod_bad_pending_time_limit_fails():
    with pytest.raises(LsfError, match="Invalid pending time limit"):
        build_fields(parse_bmod(["-ptl", "soon", "7"]).values, "MB")
