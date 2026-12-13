"""Integration tests for bjobs output formats against a real daemon."""

import json
import time
from pathlib import Path

import pytest

from lsf_emulator.models import RUN
from lsf_emulator.store import Store


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def read_job(root: Path, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def test_bjobs_o_custom_fields(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "probe", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bjobs", "-o", "JOBID STAT JOB_NAME")
    assert result.returncode == 0, result.stderr
    header, row = result.stdout.splitlines()
    assert header.split() == ["JOBID", "STAT", "JOB_NAME"]
    assert row.split() == ["1", "RUN", "probe"]


def test_bjobs_noheader_preserves_table_rows(instance):
    _, cli = instance
    submitted = cli("lsf_emulator.cli.bsub", "-K", "-J", "a-long-job-name", "true")
    assert submitted.returncode == 0, submitted.stderr

    for options in ((), ("-w",), ("-o", "jobid stat")):
        headed = cli("lsf_emulator.cli.bjobs", "-a", *options)
        assert headed.returncode == 0, headed.stderr
        header, row = headed.stdout.splitlines(keepends=True)
        assert header.startswith("JOBID ")
        assert row.split()[0] == "1"
        assert "DONE" in row.split()

        result = cli("lsf_emulator.cli.bjobs", "-a", *options, "-noheader")
        assert result.returncode == 0, result.stderr
        assert result.stdout == row


def test_bjobs_noheader_prints_only_the_pending_reason(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-n", "5", "true").returncode == 0
    reason = "Not enough job slots"
    assert wait_until(lambda: read_job(root, 1).reason == reason)

    result = cli("lsf_emulator.cli.bjobs", "-o", "pend_reason", "-noheader", "1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{reason}\n"


@pytest.mark.parametrize("output_format", ["-json", "-l"])
def test_bjobs_noheader_rejects_incompatible_formats(run_cli, output_format):
    result = run_cli("lsf_emulator.cli.bjobs", output_format, "-noheader")
    assert result.returncode == 255
    assert result.stdout == ""
    assert f"-noheader cannot be combined with {output_format}" in result.stderr


def test_bjobs_json_parses(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "probe", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bjobs", "-json", "-J", "probe")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["COMMAND"] == "bjobs"
    assert data["JOBS"] == 1
    assert data["RECORDS"][0]["JOBID"] == "1"
    assert data["RECORDS"][0]["STAT"] == RUN
    assert data["RECORDS"][0]["JOB_NAME"] == "probe"


def test_bjobs_o_fields_with_json(instance):
    # Real LSF usage: -o selects the fields, -json formats one RECORDS envelope.
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "probe", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bjobs", "-o", "JOBID STAT JOB_NAME", "-json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["RECORDS"] == [{"JOBID": "1", "STAT": RUN, "JOB_NAME": "probe"}]


def test_bjobs_json_empty_result_is_an_empty_envelope(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bjobs", "-json")
    assert result.returncode == 1
    assert json.loads(result.stdout) == {"COMMAND": "bjobs", "JOBS": 0, "RECORDS": []}
