"""Unit tests for the -h[elp] scanner and the per-command help texts."""

import pytest

from lsf_emulator.cli.common import print_help_if_requested
from lsf_emulator.cli.helptext import COMMAND_HELP, HELP_VALUE_OPTIONS

TEXT = "usage: demo [options]\n"


def test_help_tokens_print_to_stderr(capsys):
    assert print_help_if_requested(["-h"], TEXT)
    assert capsys.readouterr().err == TEXT


@pytest.mark.parametrize("token", ["-help", "-h"])
def test_help_spellings(token):
    assert print_help_if_requested([token, "all"], TEXT)


def test_double_dash_help_is_not_a_help_token(capsys):
    # IBM documents -h[elp] only; --help stays an unsupported option.
    assert not print_help_if_requested(["--help"], TEXT)
    assert capsys.readouterr().err == ""


def test_scan_skips_option_values():
    argv = ["-J", "-h", "-help"]
    assert print_help_if_requested(argv, TEXT, value_options=frozenset({"-J"}))


def test_scan_stops_at_double_dash():
    assert not print_help_if_requested(["--", "-h"], TEXT)


def test_scan_stops_at_positional_when_asked():
    argv = ["sleep", "-h"]
    assert not print_help_if_requested(argv, TEXT, stop_at_positional=True)
    assert print_help_if_requested(argv, TEXT)


def test_every_command_has_help_text():
    expected = {
        "bsub", "bjobs", "bhist", "bkill", "bstop", "bresume", "bwait",
        "bpeek", "bmod", "bacct", "bqueues", "bhosts", "lsload", "lshosts",
        "busers", "bparams", "lsid",
    }
    assert set(COMMAND_HELP) == expected
    for name, text in COMMAND_HELP.items():
        assert text.startswith(f"usage: {name} "), name
        assert "-h[elp]" in text, name


def test_help_value_option_keys_are_known_commands():
    assert set(HELP_VALUE_OPTIONS) <= set(COMMAND_HELP)
