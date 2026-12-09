import pytest

from lsf_emulator.errors import LsfError
from lsf_emulator.models import (
    PEND,
    Job,
    JobName,
    job_from_dict,
    parse_job_name,
)

BAD_JOB_NAME = "Bad job name. Job not submitted."


def test_parse_job_name_plain():
    assert parse_job_name("plain") == JobName("plain", None, 0)


def test_parse_job_name_range():
    assert parse_job_name("a[1-5]").indices == (1, 2, 3, 4, 5)


def test_parse_job_name_range_with_step():
    assert parse_job_name("a[1-10:3]").indices == (1, 4, 7, 10)


def test_parse_job_name_comma_list():
    assert parse_job_name("a[1,3,5]").indices == (1, 3, 5)


def test_parse_job_name_range_with_max_running():
    assert parse_job_name("a[2-4]%2") == JobName("a", (2, 3, 4), 2)


@pytest.mark.parametrize(
    "text",
    ["a[0]", "a[5-1]", "a[]", "a[1-", "a[x]", "a[1,1]", "a[1-3]%x", "a[1-3]\n"],
)
def test_parse_job_name_rejects_bad_array_syntax(text):
    with pytest.raises(LsfError) as excinfo:
        parse_job_name(text)
    assert excinfo.value.message == BAD_JOB_NAME


def make_job(**overrides):
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=PEND,
        submit_time=0.0,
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


def test_display_id_for_array_element():
    assert make_job(id=12, index=4, array_id=12).display_id() == "12[4]"


def test_display_id_for_standalone_job():
    assert make_job(id=12, index=0, array_id=None).display_id() == "12"


def test_job_from_dict_fills_newer_fields_with_defaults():
    job = make_job()
    data = {k: v for k, v in vars(job).items()
            if k not in ("cpu_s", "maxrss_kb", "dependencies")}
    rebuilt = job_from_dict(data)
    assert rebuilt.cpu_s is None
    assert rebuilt.maxrss_kb is None
    assert rebuilt.dependencies == ""
    assert rebuilt.id == job.id


def test_job_from_dict_missing_required_field_fails():
    data = vars(make_job())
    del data["command"]
    with pytest.raises(KeyError, match="command"):
        job_from_dict(data)
