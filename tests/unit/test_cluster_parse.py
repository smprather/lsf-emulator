"""Unit tests for the M2 cluster-view option parsing."""

import pytest

from lsf_emulator.cli.bhosts import parse_bhosts
from lsf_emulator.cli.bparams import parse_bparams
from lsf_emulator.cli.bqueues import parse_bqueues
from lsf_emulator.cli.busers import parse_busers
from lsf_emulator.cli.lsid import parse_lsid
from lsf_emulator.cli.lshosts import parse_lshosts
from lsf_emulator.cli.lsload import parse_lsload
from lsf_emulator.errors import LsfError


def test_bqueues_parse():
    opts = parse_bqueues(["-l", "-w", "normal", "idle"])
    assert opts.long and opts.wide
    assert opts.names == ("normal", "idle")


def test_bhosts_parse():
    opts = parse_bhosts(["hosta"])
    assert opts.names == ("hosta",)
    assert not opts.long and not opts.wide


def test_lsload_parse_accepts_all_flag():
    opts = parse_lsload(["-a", "-w"])
    assert opts.all_hosts and opts.wide
    assert opts.names == ()


def test_lshosts_parse():
    opts = parse_lshosts(["-l", "hosta"])
    assert opts.long
    assert opts.names == ("hosta",)


def test_busers_parse():
    assert parse_busers(["all"]).names == ("all",)
    assert parse_busers([]).names == ()


def test_bparams_parse():
    opts = parse_bparams(["-a", "-l"])
    assert opts.all and opts.long
    assert parse_bparams([]) == parse_bparams([])


def test_lsid_parse_accepts_no_arguments():
    assert parse_lsid([]) is None


def test_unsupported_options_fail_loudly():
    for parse, argv in [
        (parse_bqueues, ["-Z"]),
        (parse_bhosts, ["-Z"]),
        (parse_lsload, ["-Z"]),
        (parse_lshosts, ["-Z"]),
        (parse_busers, ["-Z"]),
        (parse_bparams, ["-Z"]),
        (parse_bparams, ["normal"]),
        (parse_lsid, ["-Z"]),
        (parse_lsid, ["something"]),
        # -V is handled by each main before parsing, never by the parser.
        (parse_bqueues, ["-V"]),
    ]:
        with pytest.raises(LsfError, match="not supported"):
            parse(argv)
