"""Unit tests for bsub -w dependency expressions and -cwd/-outdir parsing."""

import pytest

from lsf_emulator.cli.bsub import parse_bsub
from lsf_emulator.errors import LsfError
from lsf_emulator.models import DONE, EXIT, PEND, RUN, Job
from lsf_emulator.scheduler import dependencies_satisfied, dependency_selectors


def make_job(job_id, index=0, status=PEND, exit_code=None, array_id=None):
    return Job(
        id=job_id, index=index, array_id=array_id, name="j", user="alice",
        queue="normal", project="default", status=status, submit_time=0.0,
        start_time=None, end_time=None, exit_code=exit_code, term_signal=None,
        slots=1, mem_request_mb=0, mem_limit_mb=None, runtime_limit_s=None,
        command="true", cwd="/tmp", stdin_path=None, stdout_path=None,
        stderr_path=None, output_spool="/tmp/o", error_spool="/tmp/e",
        pgid=None, exec_host=None, priority=0, reason="",
    )


def by_id(*jobs):
    grouped = {}
    for job in jobs:
        grouped.setdefault(job.id, []).append(job)
    return grouped


def test_done_and_ended():
    running = by_id(make_job(1, status=RUN), make_job(2, status=DONE, exit_code=0))
    assert not dependencies_satisfied("done(1)", running)
    assert dependencies_satisfied("done(2)", running)
    assert dependencies_satisfied("ended(2)", running)
    assert not dependencies_satisfied("ended(1)", running)


def test_exit_code_condition():
    jobs = by_id(make_job(1, status=EXIT, exit_code=3))
    assert dependencies_satisfied("exit(1,3)", jobs)
    assert not dependencies_satisfied("exit(1,0)", jobs)
    assert not dependencies_satisfied("done(1)", jobs)


def test_boolean_operators_and_parentheses():
    jobs = by_id(
        make_job(1, status=DONE, exit_code=0),
        make_job(2, status=EXIT, exit_code=5),
    )
    assert dependencies_satisfied("done(1) && exit(2,5)", jobs)
    assert dependencies_satisfied("done(1)||done(2)", jobs)
    assert not dependencies_satisfied("done(1)&&done(2)", jobs)
    assert not dependencies_satisfied("!done(1)", jobs)
    assert dependencies_satisfied("!(done(2))", jobs)


def test_array_specs_require_every_element():
    jobs = by_id(
        make_job(7, 1, DONE, 0, 7), make_job(7, 2, PEND, None, 7)
    )
    assert not dependencies_satisfied("done(7)", jobs)
    assert not dependencies_satisfied("done(7[1-2])", jobs)
    assert dependencies_satisfied("done(7[1])", jobs)


def test_unknown_job_is_not_satisfied():
    assert not dependencies_satisfied("done(99)", by_id(make_job(1)))


def test_selectors_are_collected():
    assert dependency_selectors("done(1) && exit(2[3-4],1)") == [
        (1, None), (2, 3), (2, 4),
    ]


@pytest.mark.parametrize(
    "expr", ["done(1", "foo(1)", "exit(1)", "done(1,2)", "done()", "done(1) & done(2)"]
)
def test_bad_syntax_fails_loudly(expr):
    with pytest.raises(LsfError, match="Invalid dependency"):
        dependency_selectors(expr)


def test_bsub_parse_w_cwd_outdir():
    opts = parse_bsub(
        ["-w", "done(1)", "-cwd", "sub", "-outdir", "out", "true"], None
    )
    assert opts.dependencies == "done(1)"
    assert opts.cwd.endswith("/sub")
    assert opts.stdout.endswith("/out/%J.%I.out")
    assert opts.stderr.endswith("/out/%J.%I.err")


def test_bsub_explicit_output_beats_outdir():
    opts = parse_bsub(["-outdir", "out", "-o", "mine.out", "true"], None)
    assert opts.stdout == "mine.out"
    assert opts.stderr.endswith("/out/%J.%I.err")
