"""Unit tests for bjobs -o field lists and -json."""

import json

import pytest

from lsf_emulator.cli.bjobs import parse_bjobs
from lsf_emulator.errors import LsfError
from lsf_emulator.models import RUN, Job
from lsf_emulator.output import bjobs_custom, bjobs_json


def make_job(**overrides) -> Job:
    values = dict(
        id=12, index=3, array_id=12, name="probe", user="alice",
        queue="normal", project="default", status=RUN, submit_time=0.0,
        start_time=1.0, end_time=None, exit_code=None, term_signal=None,
        slots=2, mem_request_mb=512, mem_limit_mb=None, runtime_limit_s=None,
        command="sleep 5", cwd="/tmp", stdin_path=None, stdout_path=None,
        stderr_path=None, output_spool="/tmp/out", error_spool="/tmp/err",
        pgid=999, exec_host="myhost", priority=0, reason="",
    )
    values.update(overrides)
    return Job(**values)


def test_parse_o_splits_fields_on_commas_and_spaces():
    opts = parse_bjobs(["-o", "JOBID,STAT JOB_NAME"])
    assert opts.fields == ("JOBID", "STAT", "JOB_NAME")


def test_parse_json_flag():
    assert parse_bjobs(["-json"]).json is True


def test_parse_o_and_json_combine():
    # Real LSF: -o selects the fields, -json formats them (bjobs -o FMT -json).
    opts = parse_bjobs(["-o", "JOBID STAT", "-json"])
    assert opts.json is True
    assert opts.fields == ("JOBID", "STAT")


def test_custom_table_uses_requested_fields_in_order():
    text = bjobs_custom([make_job()], ["STAT", "JOBID"], host="myhost")
    header, row = text.splitlines()
    assert header.split() == ["STAT", "JOBID"]
    assert row.split() == ["RUN", "12[3]"]


def test_custom_unknown_field_fails_loudly():
    with pytest.raises(LsfError, match="Unknown output field"):
        bjobs_custom([make_job()], ["NOSUCH"], host="myhost")


def test_json_envelope_with_requested_fields():
    data = json.loads(bjobs_json([make_job()], ["JOBID", "STAT", "JOB_NAME"], host="myhost"))
    assert data["COMMAND"] == "bjobs"
    assert data["JOBS"] == 1
    assert data["RECORDS"] == [{"JOBID": "12[3]", "STAT": RUN, "JOB_NAME": "probe"}]


def test_json_without_fields_uses_the_default_fields():
    data = json.loads(bjobs_json([make_job()], host="myhost"))
    record = data["RECORDS"][0]
    assert list(record) == [
        "JOBID", "USER", "STAT", "QUEUE", "FROM_HOST", "EXEC_HOST", "JOB_NAME", "SUBMIT_TIME",
    ]
    assert record["JOBID"] == "12[3]" and record["STAT"] == RUN and record["JOB_NAME"] == "probe"


def test_json_unknown_field_fails_loudly():
    with pytest.raises(LsfError, match="Unknown output field"):
        bjobs_json([make_job()], ["NOSUCH"], host="myhost")
