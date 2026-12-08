"""Unit tests for LSF-like output formatting."""

import calendar
import time

import pytest

from lsfem.models import DONE, PEND, RUN, Job
from lsfem.output import bjobs_table, format_time, truncate_name, version_line

#: 2024-12-08 02:40:00 UTC, as epoch seconds.
FIXED_TIME = calendar.timegm((2024, 12, 8, 2, 40, 0))


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def make_job(**overrides):
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=RUN,
        submit_time=FIXED_TIME,
        start_time=None,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=1,
        mem_request_mb=0,
        mem_limit_mb=None,
        runtime_limit_s=None,
        command="true",
        cwd="/tmp",
        stdin_path=None,
        stdout_path=None,
        stderr_path=None,
        output_spool="",
        error_spool="",
        pgid=None,
        exec_host=None,
        priority=0,
        reason="",
    )
    values.update(overrides)
    return Job(**values)


def test_format_time_is_lsf_style():
    assert format_time(FIXED_TIME) == "Dec  8 02:40"


def test_truncate_name_marks_the_cut():
    assert truncate_name("verylongjobname", 11) == "*ongjobname"
    assert truncate_name("short", 11) == "short"


def test_bjobs_table_matches_lsf_layout():
    jobs = [
        make_job(id=1, status=RUN, exec_host="h"),
        make_job(id=2, status=PEND, name="other", exec_host=None),
    ]
    assert bjobs_table(jobs, host="h") == (
        "JOBID   USER    STAT  QUEUE      FROM_HOST   EXEC_HOST   JOB_NAME   SUBMIT_TIME\n"
        "1       me      RUN   normal     h           h           job        Dec  8 02:40\n"
        "2       me      PEND  normal     h                       other      Dec  8 02:40"
    )


def test_wide_mode_keeps_long_names():
    long_name = "a" * 20
    table = bjobs_table([make_job(name=long_name, exec_host="h")], host="h", wide=True)
    assert long_name in table
    assert "*" not in table


def test_version_line_names_the_emulator():
    assert version_line("bjobs") == "bjobs 0.1.0 (LSF emulator)"
