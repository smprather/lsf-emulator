"""Integration tests for bjobs against a real daemon."""

import getpass
import time
from pathlib import Path

from lsf_emulator.models import DONE, EXIT, RUN
from lsf_emulator.store import Store


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def read_job(root: Path, job_id: int):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id)
    finally:
        store.close()


def wait_finished(root: Path, job_id: int):
    def finished():
        store = Store(root / "work" / "state.db")
        try:
            job = store.get_job(job_id)
        finally:
            store.close()
        return job if job is not None and job.status in (DONE, EXIT) else None

    return wait_until(finished)


def test_no_jobs_prints_the_lsf_message(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bjobs")
    assert result.returncode == 1
    assert result.stdout == "No job found\n"


def test_a_running_job_is_displayed(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.5").returncode == 0
    result = cli("lsf_emulator.cli.bjobs")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("JOBID")
    assert "RUN" in lines[1]
    assert "sleep 0.5" in lines[1]


def test_finished_jobs_hide_from_bare_bjobs_but_not_from_an_id(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
    assert wait_finished(root, 1) is not None
    bare = cli("lsf_emulator.cli.bjobs")
    assert bare.returncode == 1
    assert bare.stdout == "No job found\n"
    by_id = cli("lsf_emulator.cli.bjobs", "1")
    assert by_id.returncode == 0
    assert "DONE" in by_id.stdout


def test_a_shows_finished_jobs(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
    assert wait_finished(root, 1) is not None
    result = cli("lsf_emulator.cli.bjobs", "-a")
    assert result.returncode == 0
    assert "DONE" in result.stdout


def test_d_shows_only_finished_jobs(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "sleep", "5").returncode == 0
    assert wait_finished(root, 1) is not None
    result = cli("lsf_emulator.cli.bjobs", "-d")
    assert result.returncode == 0
    assert "DONE" in result.stdout
    assert "RUN" not in result.stdout


def test_p_and_r_filter_by_state(instance):
    _, cli = instance
    # One job takes every slot, so the second one must stay pending.
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "5").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "5").returncode == 0
    running = cli("lsf_emulator.cli.bjobs", "-r")
    assert running.returncode == 0
    assert "RUN" in running.stdout
    pending = cli("lsf_emulator.cli.bjobs", "-p")
    assert pending.returncode == 0
    assert "PEND" in pending.stdout


def test_name_and_user_filters(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "named", "sleep", "0.5").returncode == 0
    assert "named" in cli("lsf_emulator.cli.bjobs", "-J", "named").stdout
    assert cli("lsf_emulator.cli.bjobs", "-J", "other").stdout == "No job found\n"
    assert "named" in cli("lsf_emulator.cli.bjobs", "-u", getpass.getuser()).stdout
    assert "named" in cli("lsf_emulator.cli.bjobs", "-u", "all").stdout


def test_missing_id_is_reported(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bjobs", "999")
    assert result.returncode == 1
    assert result.stderr == "Job <999> is not found\n"


def test_missing_array_element_is_reported(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "arr[1-2]", "sleep", "0.5").returncode == 0
    found = cli("lsf_emulator.cli.bjobs", "1[2]")
    assert found.returncode == 0
    assert "1[2]" in found.stdout
    result = cli("lsf_emulator.cli.bjobs", "1[5]")
    assert result.returncode == 1
    assert result.stderr == "Job <1[5]> is not found\n"


def test_p_r_d_filters_union(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
    assert wait_finished(root, 1) is not None
    assert cli("lsf_emulator.cli.bsub", "sleep", "5").returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == RUN) is not None

    result = cli("lsf_emulator.cli.bjobs", "-d", "-r")
    assert result.returncode == 0, result.stderr
    assert "DONE" in result.stdout
    assert "RUN" in result.stdout


def test_long_format_shows_details_and_usage(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
    assert wait_finished(root, 1) is not None
    result = cli("lsf_emulator.cli.bjobs", "-l", "1")
    assert result.returncode == 0, result.stderr
    assert "Job <1>, User " in result.stdout
    assert "Status <DONE>" in result.stdout
    assert "Submitted from host" in result.stdout
    assert "Started on" in result.stdout
    assert "Done successfully. The CPU time used is" in result.stdout


def test_long_format_of_a_pending_job_shows_why(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "5").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "5").returncode == 0
    result = cli("lsf_emulator.cli.bjobs", "-l", "-p")
    assert result.returncode == 0, result.stderr
    assert "PENDING REASON" in result.stdout
    assert "The job was not dispatched for reason: Not enough job slots." in result.stdout


def test_long_format_reports_the_requested_processors(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bjobs", "-l", "1")
    assert result.returncode == 0, result.stderr
    assert "4 Processors Requested;" in result.stdout
    assert "Started on 4 Hosts/Processors <4*" in result.stdout
