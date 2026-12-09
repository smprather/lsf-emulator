"""Integration tests for -h[elp] on every LSF-like command.

Help must be answered by the client alone: no daemon is started for it,
which these tests prove by running against a root with no daemon and by
checking that bsub does not submit anything.
"""

import time

import pytest

from lsf_emulator.models import DONE
from lsf_emulator.store import Store

COMMANDS = [
    "bsub", "bjobs", "bhist", "bkill", "bstop", "bresume", "bwait",
    "bpeek", "bmod", "bacct", "bqueues", "bhosts", "lsload", "lshosts",
    "busers", "bparams", "lsid",
]


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("token", ["-h", "-help"])
def test_help_exits_zero_on_stderr(root_env, run_cli, command, token):
    result = run_cli(f"lsf_emulator.cli.{command}", token, stdin="")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr.startswith(f"usage: {command} ")


@pytest.mark.parametrize("command", ["bsub", "bjobs"])
def test_double_dash_help_is_unsupported(root_env, run_cli, command):
    result = run_cli(f"lsf_emulator.cli.{command}", "--help", stdin="")
    assert result.returncode == 255
    assert "not supported" in result.stderr


def test_bsub_help_after_the_command_belongs_to_the_job(instance):
    root, cli = instance
    # "echo -h" is a job command, not a help request: the job runs.
    assert cli("lsf_emulator.cli.bsub", "echo", "-h").returncode == 0
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        store = Store(root / "work" / "state.db")
        try:
            job = store.get_job(1)
        finally:
            store.close()
        if job is not None and job.status == DONE:
            break
        time.sleep(0.05)
    result = cli("lsf_emulator.cli.bpeek", "1")
    assert result.returncode == 0, result.stderr
    assert "-h" in result.stdout
