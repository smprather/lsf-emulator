"""Integration tests for bhist against a real daemon."""

import time
from pathlib import Path

from lsf_emulator.models import DONE, EXIT
from lsf_emulator.store import Store


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def wait_finished(root: Path, job_id: int):
    def finished():
        store = Store(root / "work" / "state.db")
        try:
            job = store.get_job(job_id)
        finally:
            store.close()
        return job if job is not None and job.status in (DONE, EXIT) else None

    return wait_until(finished)


def numbers_of(line: str) -> dict[str, int]:
    fields = line.split()
    keys = ("PEND", "PSUSP", "RUN", "USUSP", "SSUSP", "UNKWN", "TOTAL")
    return dict(zip(keys, (int(value) for value in fields[-7:])))


def test_finished_job_state_totals(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.3").returncode == 0
    assert wait_finished(root, 1) is not None
    result = cli("lsf_emulator.cli.bhist", "1")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "Summary of time in seconds spent in various states:"
    assert lines[1].startswith("JOBID")
    row = numbers_of(lines[2])
    assert row["PEND"] + row["RUN"] == row["TOTAL"]
    assert row["TOTAL"] >= row["RUN"]


def test_running_jobs_are_included_by_default(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "5").returncode == 0
    result = cli("lsf_emulator.cli.bhist")
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert len(lines) == 3
    assert lines[2].split()[0] == "1"
    row = numbers_of(lines[2])
    assert row["PEND"] + row["RUN"] == row["TOTAL"]


def seed_old_job(root: Path, age_hours: float) -> None:
    from lsf_emulator.models import Job

    now = time.time()
    old = now - age_hours * 3600
    job = Job(
        id=1, index=0, array_id=None, name="old", user="me", queue="normal",
        project="default", status=EXIT, submit_time=old, start_time=old,
        end_time=old + 1, exit_code=0, term_signal=None, slots=1,
        mem_request_mb=0, mem_limit_mb=None, runtime_limit_s=None,
        command="true", cwd=str(root), stdin_path=None, stdout_path=None,
        stderr_path=None, output_spool="", error_spool="", pgid=None,
        exec_host=None, priority=0, reason="",
    )
    store = Store(root / "work" / "state.db")
    try:
        store.add_job(job)
        store.set_status(1, 0, EXIT, now=old + 1, exit_code=0)
    finally:
        store.close()


def test_the_one_week_window_hides_old_jobs(root_env, run_cli, start_instance, monkeypatch):
    seed_old_job(root_env, age_hours=8 * 24)
    start_instance()
    hidden = run_cli("lsf_emulator.cli.bhist", "-a")
    assert hidden.returncode == 1
    assert hidden.stdout == "No job found\n"
    monkeypatch.setenv("LSB_BHIST_HOURS", "200")
    shown = run_cli("lsf_emulator.cli.bhist", "-a")
    assert shown.returncode == 0
    assert "old" in shown.stdout


def test_missing_id_is_reported(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bhist", "999")
    assert result.returncode == 1
    assert result.stderr == "Job <999> is not found\n"


def test_missing_array_element_is_reported(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "arr[1-2]", "sleep", "0.5").returncode == 0
    result = cli("lsf_emulator.cli.bhist", "1[5]")
    assert result.returncode == 1
    assert result.stderr == "Job <1[5]> is not found\n"
