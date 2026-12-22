"""Unit tests for LSF-like output formatting."""

import calendar
import time

import pytest

from lsf_emulator.models import DONE, EXIT, PEND, RUN, Job
from lsf_emulator.output import (
    bjobs_long,
    bjobs_table,
    format_time,
    truncate_name,
    version_line,
)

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
    assert version_line("bjobs") == "bjobs 0.4.1 (LSF emulator)"


def test_long_format_for_a_finished_job():
    job = make_job(
        status=DONE,
        command="sleep 1",
        cwd="/tmp/x",
        submit_time=FIXED_TIME,
        start_time=FIXED_TIME + 1,
        end_time=FIXED_TIME + 2,
        exit_code=0,
        exec_host="h",
        cpu_s=0.5,
    )
    assert bjobs_long([job], host="h", home="/home/me") == (
        "Job <1>, User <me>, Project <default>, Status <DONE>, Queue <normal>, Command <sleep 1>\n"
        "                     Sun Dec  8 02:40:00: Submitted from host <h>, CWD </tmp/x>;\n"
        "                     Sun Dec  8 02:40:01: Started on <h>, Execution Home </home/me>, Execution CWD </tmp/x>;\n"
        "                     Sun Dec  8 02:40:02: Done successfully. The CPU time used is 0.5 seconds."
    )


def test_long_format_names_the_processor_count_above_one_slot():
    job = make_job(
        status=RUN, slots=4, cwd="/tmp/x",
        submit_time=FIXED_TIME, start_time=FIXED_TIME + 1, exec_host="h",
    )
    block = bjobs_long([job], host="h", home="/home/me")
    assert "CWD </tmp/x>, 4 Processors Requested;" in block
    assert "Started on 4 Hosts/Processors <4*h>, Execution Home" in block


def test_long_format_for_a_pending_job_shows_the_reason():
    job = make_job(status=PEND, reason="Not enough job slots", exec_host=None)
    block = bjobs_long([job], host="h", home="/home/me")
    assert "Status <PEND>" in block
    assert "PENDING REASON\nThe job was not dispatched for reason: Not enough job slots." in block
    assert "Started on" not in block


def test_long_format_for_a_killed_job():
    job = make_job(
        status=EXIT, term_signal=15, reason="TERM_ADMIN", exit_code=None,
        end_time=FIXED_TIME + 3, exec_host="h",
    )
    block = bjobs_long([job], host="h", home="/home/me")
    assert "Killed by TERM_ADMIN." in block


def test_long_format_for_a_pending_limit_exit():
    job = make_job(
        status=EXIT, reason="pending time limit reached",
        end_time=FIXED_TIME + 3,
    )
    block = bjobs_long([job], host="h", home="/home/me")
    assert "Killed: pending time limit reached." in block


def test_long_format_reports_an_uncreatable_output_file():
    job = make_job(
        status=DONE,
        output_note="Output file </x/out> could not be created on execution host <h>",
    )
    block = bjobs_long([job], host="h", home="/home/me")
    assert "Output file </x/out> could not be created on execution host <h>;" in block
