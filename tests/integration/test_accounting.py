"""Integration tests for bacct, bhist -l and bmod."""

import time
from pathlib import Path

import pytest

from lsf_emulator.models import DONE, RUN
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


def test_bacct_shows_finished_jobs(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "true").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None

    result = cli("lsf_emulator.cli.bacct", "1")
    assert result.returncode == 0, result.stderr
    header, row = result.stdout.splitlines()
    assert header.startswith("JOBID")
    assert row.startswith("1")
    assert "DONE" in row


def test_bacct_long_shows_exit_and_usage(instance):
    root, cli = instance
    assert cli(
        "lsf_emulator.cli.bsub", "sh", "-c", "exit 4"
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == "EXIT") is not None

    result = cli("lsf_emulator.cli.bacct", "-l", "1")
    assert result.returncode == 0, result.stderr
    assert "Exited with exit code 4." in result.stdout
    assert "CPU time used is" in result.stdout


def test_bhist_long_lists_transitions(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "true").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None

    result = cli("lsf_emulator.cli.bhist", "-l", "1")
    assert result.returncode == 0, result.stderr
    assert "Job <1>" in result.stdout
    assert "PEND" in result.stdout
    assert "DONE" in result.stdout


@pytest.fixture
def two_queues(root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n"
    )
    (conf / "lsb.queues").write_text(
        "Begin Queue\nQUEUE_NAME = normal\nPRIORITY = 30\nEnd Queue\n"
        "Begin Queue\nQUEUE_NAME = other\nPRIORITY = 20\nEnd Queue\n"
    )
    start_instance()
    return root_env, run_cli


def test_bmod_changes_a_pending_job(two_queues):
    root, cli = two_queues
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "true").returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == "PEND") is not None

    result = cli("lsf_emulator.cli.bmod", "-q", "other", "-n", "1", "2")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <2> is modified\n"
    job = read_job(root, 2)
    assert job.queue == "other"
    assert job.slots == 1


def test_bmod_running_job_is_not_modified(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bmod", "-n", "2", "1")
    assert result.returncode == 1
    assert "Job <1> is not modified." in result.stderr
    assert read_job(root, 1).slots == 1


def test_bmod_missing_job(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bmod", "-n", "2", "999")
    assert result.returncode == 1
    assert "Job <999> is not found" in result.stderr


def test_bmod_to_unknown_queue_is_not_modified(two_queues):
    root, cli = two_queues
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "true").returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == "PEND") is not None

    result = cli("lsf_emulator.cli.bmod", "-q", "nosuch", "2")
    assert result.returncode == 1
    assert "Job <2> is not modified." in result.stderr
    assert read_job(root, 2).queue == "normal"
