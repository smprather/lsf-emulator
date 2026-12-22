"""Integration tests for bstop, bresume, bwait and bpeek."""

import time
from pathlib import Path

import pytest

from lsf_emulator.models import DONE, PSUSP, RUN, USUSP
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


@pytest.fixture
def one_slot(root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n"
    )
    start_instance()
    return root_env, run_cli


def test_bstop_pending_job_is_psusp_and_resume_runs_it(one_slot):
    root, cli = one_slot
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    marker = root / "ran"
    assert cli("lsf_emulator.cli.bsub", "touch", str(marker)).returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == "PEND") is not None

    result = cli("lsf_emulator.cli.bstop", "2")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <2> is being suspended\n"
    assert read_job(root, 2).status == PSUSP

    # Resuming returns the job to PEND; it runs once the slot frees up.
    result = cli("lsf_emulator.cli.bresume", "2")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <2> is being resumed\n"
    assert read_job(root, 2).status == "PEND"
    assert cli("lsf_emulator.cli.bkill", "1").returncode == 0
    assert wait_until(marker.exists)
    assert wait_until(lambda: read_job(root, 2).status == DONE) is not None


def test_bstop_running_job_is_ususp_and_resume_continues_it(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "1").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    assert cli("lsf_emulator.cli.bstop", "1").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == USUSP) is not None
    assert cli("lsf_emulator.cli.bresume", "1").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None


def test_bstop_missing_job(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bstop", "999")
    assert result.returncode == 1
    assert "Job <999> is not found" in result.stderr


def test_bare_bstop_and_bresume_need_a_selector(instance):
    _, cli = instance
    for module in ("lsf_emulator.cli.bstop", "lsf_emulator.cli.bresume"):
        result = cli(module)
        assert result.returncode == 255
        assert result.stderr == "No job ID specified.\n"


def test_bwait_returns_the_job_exit_code(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sh", "-c", "exit 3").returncode == 0
    result = cli("lsf_emulator.cli.bwait", "1")
    assert result.returncode == 3


def test_bwait_zero_for_a_successful_job(instance):
    _, cli = instance
    assert cli("lsf_emulator.cli.bsub", "true").returncode == 0
    assert cli("lsf_emulator.cli.bwait", "1").returncode == 0


def test_bwait_missing_job(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bwait", "999")
    assert result.returncode == 1
    assert "Job <999> is not found" in result.stderr


def test_bpeek_shows_finished_output(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "echo", "hello-out").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None
    result = cli("lsf_emulator.cli.bpeek", "1")
    assert result.returncode == 0, result.stderr
    assert "hello-out" in result.stdout


def test_bpeek_missing_job(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bpeek", "999")
    assert result.returncode == 1
    assert "Job <999> is not found" in result.stderr


def test_bpeek_bare_needs_a_selector(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bpeek")
    assert result.returncode == 255
    assert result.stderr == "No job ID specified.\n"
